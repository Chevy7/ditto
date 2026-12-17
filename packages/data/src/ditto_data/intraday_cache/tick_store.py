"""Tier-2.5 immutable per-symbol per-day closed tick Parquet cache."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from datetime import date, datetime
from datetime import time as dt_time
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

import polars as pl
from ditto_platform.foundation.concurrency import FileLockManager

from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.intraday_cache.lru import (
    prune_intraday_cache,
    touch_mtime_throttled,
)
from ditto_data.intraday_cache.protocols import (
    TICKS_SCHEMA,
    IntradayTickFetchResult,
    IntradayTickSourcePort,
)
from ditto_data.intraday_cache.singleflight import SingleflightGroup

__all__ = ["IntradayTickCacheStore"]

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
_CLOSED_TICK_PERSIST_CUTOFF: Final = dt_time(15, 5, 0)
_ZSTD_LEVEL: Final = 3


def _default_cst_now() -> datetime:
    return datetime.now(_SHANGHAI_TZ)


def _to_cst(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_SHANGHAI_TZ)
    return dt.astimezone(_SHANGHAI_TZ)


def _atomic_write_parquet(frame: pl.DataFrame, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.parent / f".{target.stem}.{uuid.uuid4().hex}.tmp.parquet"
    try:
        frame.write_parquet(
            tmp_path,
            compression="zstd",
            compression_level=_ZSTD_LEVEL,
        )
        tmp_path.replace(target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


class IntradayTickCacheStore:
    """
    Immutable historical single-day tick cache under ``cache_root/intraday/ticks``.

    Only strictly closed historical trading days (``trade_date < today_cst`` or
    ``trade_date == today_cst and now_cst >= 15:05``) are persisted to Parquet.
    Current-session ticks before ``15:05`` stay memory-only and never touch disk.
    """

    def __init__(
        self,
        *,
        settings: IntradayCacheSettings,
        source: IntradayTickSourcePort,
        protected_instruments_provider: Callable[[], frozenset[int]] | None = None,
        cst_clock: Callable[[], datetime] = _default_cst_now,
        epoch_clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._source = source
        self._protected_provider = protected_instruments_provider
        self._cst_clock = cst_clock
        self._epoch_clock = epoch_clock
        self._locks = FileLockManager(settings.locks_dir)
        self._singleflight: SingleflightGroup[
            tuple[int, date], IntradayTickFetchResult
        ] = SingleflightGroup()
        self._write_lock = threading.Lock()
        self._writes_since_prune = 0

    def _tick_path(self, instrument_id: int, trade_date: date) -> Path:
        return (
            self._settings.ticks_dir
            / str(instrument_id)
            / f"{trade_date.isoformat()}.parquet"
        )

    def _is_closed_persistable(self, trade_date: date, now_cst: datetime) -> bool:
        today_cst = now_cst.date()
        if trade_date < today_cst:
            return True
        return trade_date == today_cst and now_cst.time() >= _CLOSED_TICK_PERSIST_CUTOFF

    def _maybe_lazy_prune(self) -> None:
        should_prune = False
        with self._write_lock:
            self._writes_since_prune += 1
            if self._writes_since_prune >= self._settings.prune_every_n_writes:
                self._writes_since_prune = 0
                should_prune = True
        if should_prune:
            protected = (
                self._protected_provider()
                if self._protected_provider is not None
                else frozenset()
            )
            prune_intraday_cache(
                self._settings.cache_dir,
                max_total_bytes=self._settings.max_total_bytes,
                lock_manager=self._locks,
                protected_instrument_ids=protected,
                ttl_days=(
                    self._settings.bars_ttl_days,
                    self._settings.ticks_ttl_days,
                ),
                now_epoch=self._epoch_clock(),
                blocking=False,
            )

    def get_ticks(
        self,
        instrument_id: int,
        symbol: str,
        trade_date: date,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> pl.DataFrame:
        """Read cleaned single-day ticks (shares & CNY), persisting closed days only."""
        now_cst = _to_cst(self._cst_clock())
        if trade_date > now_cst.date():
            raise ValueError(
                "Cannot fetch intraday ticks for future trade_date "
                + trade_date.isoformat()
            )

        if not self._is_closed_persistable(trade_date, now_cst):
            result = self._singleflight.do(
                (instrument_id, trade_date),
                lambda: self._source.fetch_today_ticks(
                    symbol,
                    asset_class=asset_class,
                    ref_price=ref_price,
                ),
            )
            return result.ticks.cast(TICKS_SCHEMA)

        path = self._tick_path(instrument_id, trade_date)
        if path.is_file():
            try:
                cached_ticks = pl.read_parquet(path).cast(TICKS_SCHEMA)
            except FileNotFoundError:
                cached_ticks = None
            if cached_ticks is not None:
                touch_mtime_throttled(
                    path,
                    now_epoch=self._epoch_clock(),
                    min_interval_seconds=self._settings.mtime_touch_interval_seconds,
                )
                return cached_ticks

        result = self._singleflight.do(
            (instrument_id, trade_date),
            lambda: self._source.fetch_history_ticks(
                symbol,
                trade_date,
                asset_class=asset_class,
                ref_price=ref_price,
            ),
        )
        ticks_df = result.ticks.cast(TICKS_SCHEMA)
        if not ticks_df.is_empty():
            lock_name = f"ticks_{instrument_id}_{trade_date.isoformat()}"
            with self._locks.acquire(lock_name, timeout=15.0):
                if not path.is_file():
                    _atomic_write_parquet(ticks_df, path)
            self._maybe_lazy_prune()
        return ticks_df
