"""Operator maintenance service for explicit Tier-2.5 intraday cache pruning."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, Protocol
from zoneinfo import ZoneInfo

__all__ = [
    "IntradayCacheHealthSnapshot",
    "IntradayCachePruneReceipt",
    "IntradayCachePrunerPort",
    "PruneIntradayCacheHandler",
]

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")


def _default_cst_now() -> datetime:
    return datetime.now(_SHANGHAI_TZ)


def _to_cst(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_SHANGHAI_TZ)
    return dt.astimezone(_SHANGHAI_TZ)


class _PruneReportLike(Protocol):
    @property
    def scanned_files(self) -> int: ...
    @property
    def total_bytes_before(self) -> int: ...
    @property
    def total_bytes_after(self) -> int: ...
    @property
    def evicted_files(self) -> tuple[str, ...]: ...
    @property
    def skipped_due_to_lock(self) -> bool: ...


class _CacheStatsLike(Protocol):
    @property
    def total_bytes(self) -> int: ...
    @property
    def max_total_bytes(self) -> int: ...
    @property
    def bars_file_count(self) -> int: ...
    @property
    def ticks_file_count(self) -> int: ...
    @property
    def cache_hits(self) -> int: ...
    @property
    def cache_misses(self) -> int: ...


class IntradayCachePrunerPort(Protocol):
    """Minimal storage port for physical Tier-2.5 intraday cache pruning."""

    def prune(self, *, blocking: bool = True) -> _PruneReportLike:
        """Execute physical LRU cache eviction under the configured quota."""
        ...

    def stats(self) -> _CacheStatsLike:
        """Read current cache disk usage, file counts, and hit/miss stats."""
        ...


@dataclass(frozen=True, slots=True)
class IntradayCacheHealthSnapshot:
    """Post-prune disk quota, file counts, and hit/miss counters."""

    total_bytes: int
    max_total_bytes: int
    usage_ratio: float
    bars_file_count: int
    ticks_file_count: int
    cache_hits: int
    cache_misses: int
    hit_rate: float | None


@dataclass(frozen=True, slots=True)
class IntradayCachePruneReceipt:
    """Command receipt for ``POST /api/v1/system/intraday-cache/prune``."""

    freshness_semantics: Literal["intraday_cached_non_pit"]
    pruned_at: datetime
    scanned_files: int
    total_bytes_before: int
    total_bytes_after: int
    bytes_reclaimed: int
    evicted_count: int
    evicted_files: tuple[str, ...]
    skipped_due_to_lock: bool
    cache_after: IntradayCacheHealthSnapshot


def _to_cache_health(stats: _CacheStatsLike) -> IntradayCacheHealthSnapshot:
    usage = (
        stats.total_bytes / stats.max_total_bytes if stats.max_total_bytes > 0 else 0.0
    )
    total_lookups = stats.cache_hits + stats.cache_misses
    hit_rate = (stats.cache_hits / total_lookups) if total_lookups > 0 else None
    return IntradayCacheHealthSnapshot(
        total_bytes=stats.total_bytes,
        max_total_bytes=stats.max_total_bytes,
        usage_ratio=round(usage, 6),
        bars_file_count=stats.bars_file_count,
        ticks_file_count=stats.ticks_file_count,
        cache_hits=stats.cache_hits,
        cache_misses=stats.cache_misses,
        hit_rate=round(hit_rate, 6) if hit_rate is not None else None,
    )


class PruneIntradayCacheHandler:
    """Write/delete operator handler for explicit Tier-2.5 intraday LRU/TTL pruning."""

    def __init__(
        self,
        *,
        pruner: IntradayCachePrunerPort,
        cst_clock: Callable[[], datetime] = _default_cst_now,
    ) -> None:
        self._pruner = pruner
        self._cst_clock = cst_clock

    def prune_cache(self, *, blocking: bool = True) -> IntradayCachePruneReceipt:
        """Run explicit LRU/TTL pruning over ``cache_root/intraday``."""
        now_cst = _to_cst(self._cst_clock())
        report = self._pruner.prune(blocking=blocking)
        stats_after = _to_cache_health(self._pruner.stats())
        reclaimed = max(0, report.total_bytes_before - report.total_bytes_after)
        return IntradayCachePruneReceipt(
            freshness_semantics="intraday_cached_non_pit",
            pruned_at=now_cst,
            scanned_files=report.scanned_files,
            total_bytes_before=report.total_bytes_before,
            total_bytes_after=report.total_bytes_after,
            bytes_reclaimed=reclaimed,
            evicted_count=len(report.evicted_files),
            evicted_files=report.evicted_files,
            skipped_due_to_lock=report.skipped_due_to_lock,
            cache_after=stats_after,
        )
