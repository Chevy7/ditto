"""Tier-2.5 atomic 5m bar Parquet cache with Singleflight, resampling, and fallback."""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Final
from zoneinfo import ZoneInfo

import polars as pl
from ditto_platform.foundation.concurrency import FileLockManager
from ditto_platform.foundation.observability import logger

from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.errors import SourceFetchError
from ditto_data.intraday_cache.lru import (
    collect_cache_stats,
    prune_intraday_cache,
    touch_mtime_throttled,
)
from ditto_data.intraday_cache.protocols import (
    BARS_5M_SCHEMA,
    AdjFactorReaderPort,
    CachePruneReport,
    IntradayAdjustment,
    IntradayBarFetchResult,
    IntradayBarSourcePort,
    IntradayBarsResponse,
    IntradayCacheStats,
    IntradayFallbackBarSourcePort,
    IntradayFallbackPeriod,
    IntradayFreshnessSemantics,
    IntradayPeriod,
    align_5m_session_ends,
    has_valid_turnover,
    on_session_grid,
    session_atoms,
)
from ditto_data.intraday_cache.resampler import (
    apply_qfq_adjustment,
    resample_5m_bars,
)
from ditto_data.intraday_cache.singleflight import SingleflightGroup

__all__ = ["IntradayBarCacheStore"]

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
_ZSTD_LEVEL: Final = 3
_BARS_PER_DAY: Final = 48
_DEFAULT_FETCH_COUNT: Final = 800
_MAX_FETCH_COUNT: Final = 4800
_FALLBACK_PERIODS: Final[frozenset[str]] = frozenset({"15m", "60m"})


@dataclass(frozen=True, slots=True)
class _BarQueryCtx:
    instrument_id: int
    symbol: str
    period: IntradayPeriod
    adjustment: IntradayAdjustment
    as_of_date: date | None
    now_cst: datetime


def _default_cst_now() -> datetime:
    return datetime.now(_SHANGHAI_TZ)


def _to_cst(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_SHANGHAI_TZ)
    return dt.astimezone(_SHANGHAI_TZ)


def _empty_response_bars() -> pl.DataFrame:
    schema = dict(BARS_5M_SCHEMA)
    schema["is_complete"] = pl.Boolean()
    return pl.DataFrame(schema=schema)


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


def _read_parquet_if_exists(path: Path) -> pl.DataFrame | None:
    if not path.is_file():
        return None
    try:
        return align_5m_session_ends(
            pl.read_parquet(path).cast(BARS_5M_SCHEMA), one_feed=False
        )
    except FileNotFoundError:
        return None


def _day_has_complete_close(cached: pl.DataFrame, target_day: date) -> bool:
    day_rows = cached.filter(pl.col("trade_date") == target_day, on_session_grid())
    if day_rows.is_empty() or not day_rows.select(has_valid_turnover().all()).item():
        return False
    max_bar_end = day_rows.get_column("bar_end").max()
    if not isinstance(max_bar_end, datetime):
        return False
    eod_cutoff = datetime(
        target_day.year,
        target_day.month,
        target_day.day,
        15,
        0,
        0,
        tzinfo=_SHANGHAI_TZ,
    )
    return _to_cst(max_bar_end) >= eod_cutoff


def _has_complete_historical_coverage(
    cached: pl.DataFrame,
    as_of_date: date,
) -> bool:
    latest_cached_day = cached.get_column("trade_date").max()
    if not isinstance(latest_cached_day, date) or latest_cached_day < as_of_date:
        return False
    same_day = cached.filter(pl.col("trade_date") == as_of_date)
    if not same_day.is_empty():
        return _day_has_complete_close(cached, as_of_date)
    # as_of_date had no bars (weekend/holiday/suspension) while later days are cached:
    # confirm the most recent cached session before as_of_date (if any) closed at 15:00.
    prior_days = cached.filter(pl.col("trade_date") < as_of_date)
    if prior_days.is_empty():
        return latest_cached_day > as_of_date
    prior_latest = prior_days.get_column("trade_date").max()
    if isinstance(prior_latest, date):
        return _day_has_complete_close(cached, prior_latest)
    return False


class IntradayBarCacheStore:
    """
    Per-symbol Zstd-3 closed 5m Parquet cache under ``cache_root/intraday``.

    Enforces:
    * Closed-only disk persistence (in-flight bar is memory-only, NEVER persisted).
    * Per-symbol Singleflight + per-symbol ``FileLockManager`` + atomic replace.
    * Lossless Polars resampling to 5m/15m/30m/60m/120m + optional read-only QFQ.
    * Historical ``as_of_date`` hard truncation at ``15:00+08:00``.
    * Degraded Tencent ``ifzq`` fallback (15m/60m) + clean ``fallback_to_daily``.
    """

    def __init__(
        self,
        *,
        settings: IntradayCacheSettings,
        primary_source: IntradayBarSourcePort,
        fallback_source: IntradayFallbackBarSourcePort | None = None,
        adj_factor_reader: AdjFactorReaderPort | None = None,
        protected_instruments_provider: Callable[[], frozenset[int]] | None = None,
        cst_clock: Callable[[], datetime] = _default_cst_now,
        epoch_clock: Callable[[], float] = time.time,
    ) -> None:
        self._settings = settings
        self._primary = primary_source
        self._fallback = fallback_source
        self._adj_reader = adj_factor_reader
        self._protected_provider = protected_instruments_provider
        self._cst_clock = cst_clock
        self._epoch_clock = epoch_clock
        self._locks = FileLockManager(settings.locks_dir)
        self._singleflight: SingleflightGroup[
            tuple[int, str], IntradayBarFetchResult
        ] = SingleflightGroup()
        self._metrics_lock = threading.Lock()
        self._hits = 0
        self._misses = 0
        self._writes_since_prune = 0

    def _bar_path(self, instrument_id: int) -> Path:
        return self._settings.bars_dir / f"{instrument_id}.parquet"

    def _record_hit(self) -> None:
        with self._metrics_lock:
            self._hits += 1

    def _record_miss(self) -> None:
        with self._metrics_lock:
            self._misses += 1

    def _maybe_lazy_prune(self) -> None:
        should_prune = False
        with self._metrics_lock:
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

    def _persist_closed_5m_bars(
        self,
        instrument_id: int,
        closed_bars: pl.DataFrame,
        *,
        now_cst: datetime,
    ) -> pl.DataFrame:
        strictly_closed = closed_bars.cast(BARS_5M_SCHEMA).filter(
            pl.col("bar_end") <= now_cst
        )
        path = self._bar_path(instrument_id)
        with self._locks.acquire(f"bars_{instrument_id}", timeout=15.0):
            existing = _read_parquet_if_exists(path)
            if existing is None or existing.is_empty():
                merged = strictly_closed
            elif strictly_closed.is_empty():
                merged = existing
            else:
                merged = pl.concat([existing, strictly_closed], how="vertical")
            merged = (
                merged.unique(subset=["bar_end"], keep="last").sort("bar_end")
                if not merged.is_empty()
                else pl.DataFrame(schema=BARS_5M_SCHEMA)
            )
            if not merged.is_empty():
                _atomic_write_parquet(merged, path)
        if not strictly_closed.is_empty():
            self._maybe_lazy_prune()
        return merged

    def _compute_fetch_count(
        self,
        existing: pl.DataFrame | None,
        *,
        now_cst: datetime,
        as_of_date: date | None = None,
    ) -> int:
        if existing is None or existing.is_empty():
            return _DEFAULT_FETCH_COUNT
        latest_day = existing.get_column("trade_date").max()
        if not isinstance(latest_day, date):
            return _DEFAULT_FETCH_COUNT
        anchor_day = (
            min(latest_day, as_of_date) if as_of_date is not None else latest_day
        )
        delta_days = max(0, (now_cst.date() - anchor_day).days)
        incremental = (delta_days + 2) * _BARS_PER_DAY
        return max(_BARS_PER_DAY, min(_MAX_FETCH_COUNT, incremental))

    def read_cached_5m_bars(
        self,
        *,
        instrument_id: int,
        as_of_date: date | None = None,
    ) -> pl.DataFrame:
        """Read locally cached closed 5m Parquet bars with zero network calls."""
        cached = _read_parquet_if_exists(self._bar_path(instrument_id))
        if cached is None or cached.is_empty():
            return _empty_response_bars()
        truncated = _truncate_to_as_of_date(cached, as_of_date)
        if truncated.is_empty():
            return _empty_response_bars()
        return session_atoms(truncated).sort("bar_end")

    def get_bars(
        self,
        *,
        instrument_id: int,
        symbol: str,
        period: IntradayPeriod = "5m",
        adjustment: IntradayAdjustment = "none",
        as_of_date: date | None = None,
        refresh: bool = True,
    ) -> IntradayBarsResponse:
        """Read intraday bars with live overlay, resampling, QFQ, and fallback."""
        now_cst = _to_cst(self._cst_clock())
        ctx = _BarQueryCtx(
            instrument_id=instrument_id,
            symbol=symbol,
            period=period,
            adjustment=adjustment,
            as_of_date=as_of_date,
            now_cst=now_cst,
        )
        path = self._bar_path(instrument_id)
        cached = _read_parquet_if_exists(path)
        is_historical = as_of_date is not None and as_of_date < now_cst.date()

        if cached is not None and not cached.is_empty():
            touch_mtime_throttled(
                path,
                now_epoch=self._epoch_clock(),
                min_interval_seconds=self._settings.mtime_touch_interval_seconds,
            )
            if not refresh or (
                is_historical
                and as_of_date is not None
                and _has_complete_historical_coverage(cached, as_of_date)
            ):
                self._record_hit()
                return self._finalize_5m_response(
                    ctx,
                    closed_5m=cached,
                    in_progress_5m=None,
                    source="cache",
                    cache_hit=True,
                )

        self._record_miss()
        needed_count = self._compute_fetch_count(
            cached,
            now_cst=now_cst,
            as_of_date=as_of_date,
        )
        try:
            fetched = self._singleflight.do(
                (instrument_id, symbol),
                lambda: self._primary.fetch_5m_bars(
                    symbol,
                    count=needed_count,
                    now_cst=now_cst,
                ),
            )
        except SourceFetchError as primary_exc:
            return self._handle_primary_failure(ctx, primary_error=primary_exc)

        merged_closed = self._persist_closed_5m_bars(
            instrument_id,
            fetched.closed_bars,
            now_cst=now_cst,
        )
        in_flight = None if is_historical else fetched.in_progress_bar
        return self._finalize_5m_response(
            ctx,
            closed_5m=merged_closed,
            in_progress_5m=in_flight,
            source=fetched.source,
            cache_hit=False,
        )

    def _finalize_5m_response(
        self,
        ctx: _BarQueryCtx,
        *,
        closed_5m: pl.DataFrame,
        in_progress_5m: pl.DataFrame | None,
        source: str,
        cache_hit: bool,
    ) -> IntradayBarsResponse:
        closed_tagged = closed_5m.with_columns(pl.lit(True).alias("is_complete"))
        has_live = in_progress_5m is not None and not in_progress_5m.is_empty()
        if has_live and in_progress_5m is not None:
            live_tagged = in_progress_5m.cast(BARS_5M_SCHEMA).with_columns(
                pl.lit(False).alias("is_complete")
            )
            combined = pl.concat([closed_tagged, live_tagged], how="vertical").sort(
                "bar_end"
            )
        else:
            combined = closed_tagged

        combined = _truncate_to_as_of_date(combined, ctx.as_of_date)
        resampled = resample_5m_bars(combined, ctx.period, now_cst=ctx.now_cst)
        adjusted = self._maybe_apply_qfq(resampled, ctx)
        # A truncated historical bucket is not evidence of a live overlay.
        forming = not adjusted.is_empty() and adjusted["bar_end"][-1] > ctx.now_cst
        freshness: IntradayFreshnessSemantics = (
            "intraday_live_overlay" if forming else "intraday_cached_closed"
        )
        return IntradayBarsResponse(
            instrument_id=ctx.instrument_id,
            symbol=ctx.symbol,
            period=ctx.period,
            adjustment=ctx.adjustment,
            bars=adjusted,
            freshness_semantics=freshness,
            source=source,
            fetched_at=ctx.now_cst,
            cache_hit=cache_hit,
        )

    def _handle_primary_failure(
        self,
        ctx: _BarQueryCtx,
        *,
        primary_error: SourceFetchError,
    ) -> IntradayBarsResponse:
        logger.warning(
            "Primary intraday bar source failed; evaluating emergency fallback",
            event="intraday_primary_bar_failed",
            symbol=ctx.symbol,
            period=ctx.period,
            error=str(primary_error),
        )
        if self._fallback is not None and ctx.period in _FALLBACK_PERIODS:
            fallback_period: IntradayFallbackPeriod = (
                "15m" if ctx.period == "15m" else "60m"
            )
            try:
                fb = self._fallback.fetch_bars(
                    ctx.symbol,
                    period=fallback_period,
                    now_cst=ctx.now_cst,
                )
                return self._build_fallback_response(
                    ctx,
                    fallback_result=fb,
                    primary_error=primary_error,
                )
            except SourceFetchError as fb_exc:
                reason = f"primary={primary_error}; fallback={fb_exc}"
        else:
            reason = str(primary_error)

        return IntradayBarsResponse(
            instrument_id=ctx.instrument_id,
            symbol=ctx.symbol,
            period=ctx.period,
            adjustment=ctx.adjustment,
            bars=_empty_response_bars(),
            freshness_semantics="degraded_daily_fallback",
            source="none",
            fetched_at=ctx.now_cst,
            degraded_source=None,
            degraded_reason=reason,
            fallback_to_daily=True,
            is_partial_depth=True,
            cache_hit=False,
        )

    def _build_fallback_response(
        self,
        ctx: _BarQueryCtx,
        *,
        fallback_result: IntradayBarFetchResult,
        primary_error: SourceFetchError,
    ) -> IntradayBarsResponse:
        is_historical = (
            ctx.as_of_date is not None and ctx.as_of_date < ctx.now_cst.date()
        )
        closed_tagged = fallback_result.closed_bars.cast(BARS_5M_SCHEMA).with_columns(
            pl.lit(True).alias("is_complete")
        )
        in_flight = None if is_historical else fallback_result.in_progress_bar
        if in_flight is not None and not in_flight.is_empty():
            live_tagged = in_flight.cast(BARS_5M_SCHEMA).with_columns(
                pl.lit(False).alias("is_complete")
            )
            combined = pl.concat([closed_tagged, live_tagged], how="vertical").sort(
                "bar_end"
            )
        else:
            combined = closed_tagged
        combined = _truncate_to_as_of_date(combined, ctx.as_of_date)
        adjusted = self._maybe_apply_qfq(combined, ctx)
        return IntradayBarsResponse(
            instrument_id=ctx.instrument_id,
            symbol=ctx.symbol,
            period=ctx.period,
            adjustment=ctx.adjustment,
            bars=adjusted,
            freshness_semantics="degraded_tencent_fallback",
            source=fallback_result.source,
            fetched_at=fallback_result.fetched_at,
            degraded_source=fallback_result.degraded_source or fallback_result.source,
            degraded_reason=str(primary_error),
            fallback_to_daily=False,
            is_partial_depth=fallback_result.is_partial_depth,
            cache_hit=False,
        )

    def _maybe_apply_qfq(
        self,
        bars: pl.DataFrame,
        ctx: _BarQueryCtx,
    ) -> pl.DataFrame:
        if ctx.adjustment == "none" or bars.is_empty():
            return bars
        resolved_factors = None
        if self._adj_reader is not None:
            min_day = bars.get_column("trade_date").min()
            max_day = bars.get_column("trade_date").max()
            if isinstance(min_day, date) and isinstance(max_day, date):
                end_day = ctx.as_of_date if ctx.as_of_date is not None else max_day
                resolved_factors = self._adj_reader.read_adj_factors(
                    ctx.instrument_id,
                    start_date=min_day,
                    end_date=end_day,
                )
        return apply_qfq_adjustment(
            bars,
            adj_factors=resolved_factors or {},
            anchor_date=ctx.as_of_date,
        )

    def prune(
        self,
        *,
        protected_instrument_ids: frozenset[int] | None = None,
        blocking: bool = True,
    ) -> CachePruneReport:
        """Explicitly run LRU/TTL pruning over ``cache_root/intraday``."""
        protected = (
            protected_instrument_ids
            if protected_instrument_ids is not None
            else (
                self._protected_provider()
                if self._protected_provider is not None
                else frozenset()
            )
        )
        return prune_intraday_cache(
            self._settings.cache_dir,
            max_total_bytes=self._settings.max_total_bytes,
            lock_manager=self._locks,
            protected_instrument_ids=protected,
            ttl_days=(
                self._settings.bars_ttl_days,
                self._settings.ticks_ttl_days,
            ),
            now_epoch=self._epoch_clock(),
            blocking=blocking,
        )

    def stats(self) -> IntradayCacheStats:
        """Return current cache disk footprint and hit/miss counters."""
        with self._metrics_lock:
            hits, misses = self._hits, self._misses
        return collect_cache_stats(
            self._settings.cache_dir,
            max_total_bytes=self._settings.max_total_bytes,
            cache_hits=hits,
            cache_misses=misses,
        )


def _truncate_to_as_of_date(
    bars: pl.DataFrame,
    as_of_date: date | None,
) -> pl.DataFrame:
    if as_of_date is None or bars.is_empty():
        return bars
    cutoff = datetime(
        as_of_date.year,
        as_of_date.month,
        as_of_date.day,
        15,
        0,
        0,
        tzinfo=_SHANGHAI_TZ,
    )
    return bars.filter(
        (pl.col("trade_date") <= as_of_date) & (pl.col("bar_end") <= cutoff)
    )
