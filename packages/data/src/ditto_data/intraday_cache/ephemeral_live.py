"""Tier-3 pure-memory ephemeral live quote & market-pulse store (zero disk writes)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from datetime import time as dt_time
from typing import Final
from zoneinfo import ZoneInfo

from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.intraday_cache.protocols import (
    EphemeralLiveSourcePort,
    LiveAuctionData,
    LiveBatchQuote,
    LiveFullQuote,
    LiveMarketStat,
    LiveVolumeComparison,
)
from ditto_data.intraday_cache.singleflight import SingleflightGroup

__all__ = ["EphemeralLiveStore"]

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
_AUCTION_FREEZE_TIME: Final = dt_time(9, 30, 0)
_SWEEP_SIZE_THRESHOLD: Final[int] = 512


@dataclass(frozen=True, slots=True)
class _CacheEntry[V]:
    value: V
    expires_at: float | None  # None means frozen for the remainder of the session


def _default_cst_now() -> datetime:
    return datetime.now(_SHANGHAI_TZ)


def _to_cst(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_SHANGHAI_TZ)
    return dt.astimezone(_SHANGHAI_TZ)


def _dedupe_and_filter_symbols(
    symbols: Sequence[str],
    active_listed: frozenset[str] | None,
) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in symbols:
        sym = raw.strip().upper()
        if not sym or sym in seen:
            continue
        if active_listed is not None and sym not in active_listed:
            continue
        seen.add(sym)
        out.append(sym)
    return out


class EphemeralLiveStore:
    """
    Tier-3 pure-memory Singleflight + TTL store (strictly zero disk writes).

    TTL defaults:
    * ``batch_quotes``: 3s (pre-filters listed symbols, shards by <=50)
    * ``full_quotes``: 5s (pre-filters listed symbols, shards by <=50)
    * ``auction_data``: 3s before 09:30 CST, frozen for the day from 09:30+
    * ``market_stat``: 10s
    * ``volume_comparison``: 15s
    * ``suspended`` / ``st``: 300s
    """

    def __init__(
        self,
        *,
        settings: IntradayCacheSettings,
        source: EphemeralLiveSourcePort,
        active_symbols_provider: Callable[[], frozenset[str]] | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
        cst_clock: Callable[[], datetime] = _default_cst_now,
    ) -> None:
        self._settings = settings
        self._source = source
        self._active_provider = active_symbols_provider
        self._mono = monotonic_clock
        self._cst = cst_clock
        self._lock = threading.Lock()
        self._batch_quotes: dict[str, _CacheEntry[LiveBatchQuote]] = {}
        self._full_quotes: dict[str, _CacheEntry[LiveFullQuote]] = {}
        self._auctions: dict[tuple[str, date], _CacheEntry[LiveAuctionData]] = {}
        self._volume_cmp: dict[str, _CacheEntry[LiveVolumeComparison]] = {}
        self._market_stat: _CacheEntry[LiveMarketStat] | None = None
        self._suspended: _CacheEntry[frozenset[str]] | None = None
        self._st: _CacheEntry[frozenset[str]] | None = None
        self._sf: SingleflightGroup[object, object] = SingleflightGroup()
        self._last_sweep_day: date | None = None

    def _sweep_expired_locked(self, now: float, today: date) -> int:
        """Evict expired TTL entries and prior-session frozen auction rows."""
        removed = 0
        for cache_map in (self._batch_quotes, self._full_quotes, self._volume_cmp):
            expired_keys = [
                k
                for k, entry in cache_map.items()
                if entry.expires_at is not None and now >= entry.expires_at
            ]
            for k in expired_keys:
                cache_map.pop(k, None)
            removed += len(expired_keys)
        stale_auctions = [
            k
            for k, entry in self._auctions.items()
            if k[1] < today
            or (entry.expires_at is not None and now >= entry.expires_at)
        ]
        for k in stale_auctions:
            self._auctions.pop(k, None)
        removed += len(stale_auctions)
        self._last_sweep_day = today
        return removed

    def sweep_expired(self) -> int:
        """Explicitly evict expired quotes and previous-day auction snapshots."""
        now = self._mono()
        today = _to_cst(self._cst()).date()
        with self._lock:
            return self._sweep_expired_locked(now, today)

    def _is_fresh[V](self, entry: _CacheEntry[V] | None, now: float) -> bool:
        if entry is None:
            return False
        if entry.expires_at is None:
            return True
        return now < entry.expires_at

    def _resolve_active_listed(
        self,
        override: frozenset[str] | None,
    ) -> frozenset[str] | None:
        if override is not None:
            return frozenset(sym.strip().upper() for sym in override)
        if self._active_provider is not None:
            return frozenset(sym.strip().upper() for sym in self._active_provider())
        return None

    def get_batch_quotes(
        self,
        symbols: Sequence[str],
        *,
        active_listed_symbols: frozenset[str] | None = None,
    ) -> dict[str, LiveBatchQuote]:
        """Fetch lightweight batch quotes (TTL 3s), pre-filtered & sharded <=50."""
        listed = self._resolve_active_listed(active_listed_symbols)
        filtered = _dedupe_and_filter_symbols(symbols, listed)
        if not filtered:
            return {}
        now = self._mono()
        result: dict[str, LiveBatchQuote] = {}
        missing: list[str] = []
        with self._lock:
            for sym in filtered:
                entry = self._batch_quotes.get(sym)
                if entry is not None and self._is_fresh(entry, now):
                    result[sym] = entry.value
                else:
                    missing.append(sym)
        if missing:
            shard_size = self._settings.max_batch_symbols
            ttl = self._settings.batch_quote_ttl_seconds
            for idx in range(0, len(missing), shard_size):
                shard = tuple(missing[idx : idx + shard_size])
                fetched_obj = self._sf.do(
                    ("batch_quotes", shard),
                    lambda chunk=shard: self._source.fetch_batch_quotes(chunk),
                )
                fetched = fetched_obj if isinstance(fetched_obj, dict) else {}
                exp = self._mono() + ttl
                today = _to_cst(self._cst()).date()
                with self._lock:
                    if (
                        self._last_sweep_day != today
                        or len(self._batch_quotes) > _SWEEP_SIZE_THRESHOLD
                    ):
                        self._sweep_expired_locked(self._mono(), today)
                    for sym, quote in fetched.items():
                        if isinstance(sym, str) and isinstance(quote, LiveBatchQuote):
                            self._batch_quotes[sym] = _CacheEntry(quote, exp)
                            result[sym] = quote
        return result

    def get_full_quotes(
        self,
        symbols: Sequence[str],
        *,
        active_listed_symbols: frozenset[str] | None = None,
    ) -> dict[str, LiveFullQuote]:
        """Fetch 5-level depth quotes (TTL 5s), pre-filtered & sharded <=50."""
        listed = self._resolve_active_listed(active_listed_symbols)
        filtered = _dedupe_and_filter_symbols(symbols, listed)
        if not filtered:
            return {}
        now = self._mono()
        result: dict[str, LiveFullQuote] = {}
        missing: list[str] = []
        with self._lock:
            for sym in filtered:
                entry = self._full_quotes.get(sym)
                if entry is not None and self._is_fresh(entry, now):
                    result[sym] = entry.value
                else:
                    missing.append(sym)
        if missing:
            shard_size = self._settings.max_batch_symbols
            ttl = self._settings.live_quote_ttl_seconds
            for idx in range(0, len(missing), shard_size):
                shard = tuple(missing[idx : idx + shard_size])
                fetched_obj = self._sf.do(
                    ("full_quotes", shard),
                    lambda chunk=shard: self._source.fetch_full_quotes(chunk),
                )
                fetched = fetched_obj if isinstance(fetched_obj, dict) else {}
                exp = self._mono() + ttl
                today = _to_cst(self._cst()).date()
                with self._lock:
                    if (
                        self._last_sweep_day != today
                        or len(self._full_quotes) > _SWEEP_SIZE_THRESHOLD
                    ):
                        self._sweep_expired_locked(self._mono(), today)
                    for sym, quote in fetched.items():
                        if isinstance(sym, str) and isinstance(quote, LiveFullQuote):
                            self._full_quotes[sym] = _CacheEntry(quote, exp)
                            result[sym] = quote
        return result

    def get_auction_data(
        self,
        symbol: str,
        *,
        trade_date: date | None = None,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> LiveAuctionData:
        """Fetch call-auction data (TTL 3s before 09:30 CST, frozen 09:30+)."""
        now_cst = _to_cst(self._cst())
        day = trade_date or now_cst.date()
        sym = symbol.strip().upper()
        key = (sym, day)
        now = self._mono()
        with self._lock:
            cached = self._auctions.get(key)
            if cached is not None and self._is_fresh(cached, now):
                return cached.value

        fetched_obj = self._sf.do(
            ("auction", key),
            lambda: self._source.fetch_auction_data(
                sym,
                trade_date=trade_date,
                asset_class=asset_class,
                ref_price=ref_price,
            ),
        )
        if not isinstance(fetched_obj, LiveAuctionData):
            raise TypeError("Expected LiveAuctionData from live source")
        should_freeze = (
            fetched_obj.frozen
            or day < now_cst.date()
            or (day == now_cst.date() and now_cst.time() >= _AUCTION_FREEZE_TIME)
        )
        expires_at = (
            None if should_freeze else self._mono() + self._settings.auction_ttl_seconds
        )
        today = now_cst.date()
        with self._lock:
            if self._last_sweep_day != today:
                self._sweep_expired_locked(self._mono(), today)
            self._auctions[key] = _CacheEntry(fetched_obj, expires_at)
        return fetched_obj

    def get_market_stat(self) -> LiveMarketStat:
        """Fetch whole-market breadth pulse (TTL 10s)."""
        now = self._mono()
        with self._lock:
            if self._market_stat is not None and self._is_fresh(self._market_stat, now):
                return self._market_stat.value
        fetched_obj = self._sf.do(
            ("market_stat",),
            self._source.fetch_market_stat,
        )
        if not isinstance(fetched_obj, LiveMarketStat):
            raise TypeError("Expected LiveMarketStat from live source")
        exp = self._mono() + self._settings.live_pulse_ttl_seconds
        with self._lock:
            self._market_stat = _CacheEntry(fetched_obj, exp)
        return fetched_obj

    def get_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
        """Fetch intraday cumulative volume comparison (TTL 15s)."""
        sym = symbol.strip().upper()
        now = self._mono()
        with self._lock:
            cached = self._volume_cmp.get(sym)
            if cached is not None and self._is_fresh(cached, now):
                return cached.value
        fetched_obj = self._sf.do(
            ("volume_comparison", sym),
            lambda: self._source.fetch_volume_comparison(sym),
        )
        if not isinstance(fetched_obj, LiveVolumeComparison):
            raise TypeError("Expected LiveVolumeComparison from live source")
        exp = self._mono() + self._settings.volume_comparison_ttl_seconds
        with self._lock:
            self._volume_cmp[sym] = _CacheEntry(fetched_obj, exp)
        return fetched_obj

    def get_suspended_codes(self) -> frozenset[str]:
        """Fetch currently suspended canonical A-share symbols (TTL 300s)."""
        now = self._mono()
        with self._lock:
            if self._suspended is not None and self._is_fresh(self._suspended, now):
                return self._suspended.value
        fetched_obj = self._sf.do(
            ("suspended_codes",),
            self._source.fetch_suspended_codes,
        )
        codes = fetched_obj if isinstance(fetched_obj, frozenset) else frozenset()
        typed_codes = frozenset(str(c) for c in codes)
        exp = self._mono() + self._settings.status_list_ttl_seconds
        with self._lock:
            self._suspended = _CacheEntry(typed_codes, exp)
        return typed_codes

    def get_st_codes(self) -> frozenset[str]:
        """Fetch current ST/*ST canonical A-share symbols (TTL 300s)."""
        now = self._mono()
        with self._lock:
            if self._st is not None and self._is_fresh(self._st, now):
                return self._st.value
        fetched_obj = self._sf.do(
            ("st_codes",),
            self._source.fetch_st_codes,
        )
        codes = fetched_obj if isinstance(fetched_obj, frozenset) else frozenset()
        typed_codes = frozenset(str(c) for c in codes)
        exp = self._mono() + self._settings.status_list_ttl_seconds
        with self._lock:
            self._st = _CacheEntry(typed_codes, exp)
        return typed_codes

    def clear(self) -> None:
        """Clear all in-memory ephemeral caches."""
        with self._lock:
            self._batch_quotes.clear()
            self._full_quotes.clear()
            self._auctions.clear()
            self._volume_cmp.clear()
            self._market_stat = None
            self._suspended = None
            self._st = None
