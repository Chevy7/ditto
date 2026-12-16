"""Isolated intraday cache prune and source/cache health diagnostics service."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ditto_data.intraday_cache import (
    CachePruneReport,
    IntradayBarCacheStore,
    IntradayCacheStats,
)

from ditto_application.queries.intraday.session import (
    ApiIntradayFreshness,
    default_cst_now,
    to_cst,
)

__all__ = [
    "IntradayCacheHealthView",
    "IntradayCachePruneView",
    "IntradayOpsQueryService",
    "IntradaySourceHealthSnapshot",
    "IntradaySystemHealthView",
]

type IntradaySourceStatus = Literal[
    "ready", "degraded", "circuit_open", "standby", "disabled"
]


@dataclass(frozen=True, slots=True)
class IntradaySourceHealthSnapshot:
    """Protocol-neutral source latency and circuit-breaker snapshot."""

    provider: str
    enabled: bool
    status: IntradaySourceStatus
    circuit_open: bool
    consecutive_failures: int
    cooldown_remaining_seconds: float
    connected_clients: int
    last_latency_ms: float | None
    last_error: str | None


@dataclass(frozen=True, slots=True)
class IntradayCacheHealthView:
    """Disk quota, file counts, and hit/miss counters for Tier-2.5 intraday cache."""

    total_bytes: int
    max_total_bytes: int
    usage_ratio: float
    bars_file_count: int
    ticks_file_count: int
    cache_hits: int
    cache_misses: int
    hit_rate: float | None


@dataclass(frozen=True, slots=True)
class IntradaySystemHealthView:
    """Intraday diagnostics block attached to ``GET /api/v1/system/data-health``."""

    freshness_semantics: ApiIntradayFreshness
    primary_source: IntradaySourceHealthSnapshot
    fallback_source: IntradaySourceHealthSnapshot
    cache: IntradayCacheHealthView


@dataclass(frozen=True, slots=True)
class IntradayCachePruneView:
    """Response DTO for ``POST /api/v1/system/intraday-cache/prune``."""

    freshness_semantics: ApiIntradayFreshness
    pruned_at: datetime
    scanned_files: int
    total_bytes_before: int
    total_bytes_after: int
    bytes_reclaimed: int
    evicted_count: int
    evicted_files: tuple[str, ...]
    skipped_due_to_lock: bool
    cache_after: IntradayCacheHealthView


def _to_cache_health(stats: IntradayCacheStats) -> IntradayCacheHealthView:
    usage = (
        stats.total_bytes / stats.max_total_bytes if stats.max_total_bytes > 0 else 0.0
    )
    total_lookups = stats.cache_hits + stats.cache_misses
    hit_rate = (stats.cache_hits / total_lookups) if total_lookups > 0 else None
    return IntradayCacheHealthView(
        total_bytes=stats.total_bytes,
        max_total_bytes=stats.max_total_bytes,
        usage_ratio=round(usage, 6),
        bars_file_count=stats.bars_file_count,
        ticks_file_count=stats.ticks_file_count,
        cache_hits=stats.cache_hits,
        cache_misses=stats.cache_misses,
        hit_rate=round(hit_rate, 6) if hit_rate is not None else None,
    )


def _default_source_health() -> tuple[
    IntradaySourceHealthSnapshot, IntradaySourceHealthSnapshot
]:
    return (
        IntradaySourceHealthSnapshot(
            provider="eltdx",
            enabled=True,
            status="standby",
            circuit_open=False,
            consecutive_failures=0,
            cooldown_remaining_seconds=0.0,
            connected_clients=0,
            last_latency_ms=None,
            last_error=None,
        ),
        IntradaySourceHealthSnapshot(
            provider="tencent_ifzq",
            enabled=True,
            status="standby",
            circuit_open=False,
            consecutive_failures=0,
            cooldown_remaining_seconds=0.0,
            connected_clients=0,
            last_latency_ms=None,
            last_error=None,
        ),
    )


class IntradayOpsQueryService:
    """Manage explicit Tier-2.5 cache pruning and source/cache health diagnostics."""

    def __init__(
        self,
        *,
        bar_store: IntradayBarCacheStore,
        source_health_provider: (
            Callable[
                [], tuple[IntradaySourceHealthSnapshot, IntradaySourceHealthSnapshot]
            ]
            | None
        ) = None,
        cst_clock: Callable[[], datetime] = default_cst_now,
    ) -> None:
        self._bar_store = bar_store
        self._source_health_provider = source_health_provider or _default_source_health
        self._cst_clock = cst_clock

    def get_health(self) -> IntradaySystemHealthView:
        """Return source latency, circuit-breaker state, and cache quota/usage."""
        primary, fallback = self._source_health_provider()
        cache = _to_cache_health(self._bar_store.stats())
        return IntradaySystemHealthView(
            freshness_semantics="intraday_cached_non_pit",
            primary_source=primary,
            fallback_source=fallback,
            cache=cache,
        )

    def prune_cache(self, *, blocking: bool = True) -> IntradayCachePruneView:
        """Run explicit LRU/TTL pruning over ``cache_root/intraday``."""
        now_cst = to_cst(self._cst_clock())
        report: CachePruneReport = self._bar_store.prune(blocking=blocking)
        stats_after = _to_cache_health(self._bar_store.stats())
        reclaimed = max(0, report.total_bytes_before - report.total_bytes_after)
        return IntradayCachePruneView(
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
