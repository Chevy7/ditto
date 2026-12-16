"""Isolated live whole-market breadth pulse query service with strict short-circuit."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime

from ditto_data.errors import SourceFetchError
from ditto_data.intraday_cache import EphemeralLiveStore
from ditto_data.state.control_store import StateControlStore

from ditto_application.queries.intraday.session import (
    ApiIntradayFreshness,
    ClockMode,
    MarketSessionState,
    default_cst_now,
    evaluate_live_session_gate,
    to_cst,
)

__all__ = ["LivePulseQueryService", "LivePulseView"]


@dataclass(frozen=True, slots=True)
class LivePulseView:
    """Response DTO for ``GET /api/v1/today/live-pulse``."""

    freshness_semantics: ApiIntradayFreshness
    market_session: MarketSessionState
    short_circuited: bool
    short_circuit_reason: str | None
    fetched_at: datetime
    degraded_reason: str | None
    up_count: int | None
    down_count: int | None
    neutral_count: int | None
    suspended_count: int | None
    total_count: int | None
    up_ratio: float | None
    limit_up_count: int | None
    limit_down_count: int | None
    total_amount_cny: float | None
    total_volume_shares: float | None
    total_market_cap_cny: float | None


class LivePulseQueryService:
    """Whole-market live breadth pulse with zero-network closed/hist short-circuit."""

    def __init__(
        self,
        *,
        live_store: EphemeralLiveStore,
        control_store: StateControlStore,
        cst_clock: Callable[[], datetime] = default_cst_now,
    ) -> None:
        self._live_store = live_store
        self._store = control_store
        self._cst_clock = cst_clock

    def get_live_pulse(
        self,
        *,
        clock_mode: ClockMode = "live",
        as_of_date: date | None = None,
    ) -> LivePulseView:
        """Fetch live breadth during trading session; short-circuit otherwise."""
        now_cst = to_cst(self._cst_clock())
        gate = evaluate_live_session_gate(
            self._store,
            now_cst=now_cst,
            clock_mode=clock_mode,
            as_of_date=as_of_date,
        )
        if not gate.allow_live_network:
            return LivePulseView(
                freshness_semantics="intraday_live_ephemeral",
                market_session=gate.market_session,
                short_circuited=True,
                short_circuit_reason=gate.short_circuit_reason,
                fetched_at=now_cst,
                degraded_reason=None,
                up_count=None,
                down_count=None,
                neutral_count=None,
                suspended_count=None,
                total_count=None,
                up_ratio=None,
                limit_up_count=None,
                limit_down_count=None,
                total_amount_cny=None,
                total_volume_shares=None,
                total_market_cap_cny=None,
            )

        try:
            stat = self._live_store.get_market_stat()
        except SourceFetchError as exc:
            return LivePulseView(
                freshness_semantics="degraded_daily_fallback",
                market_session=gate.market_session,
                short_circuited=False,
                short_circuit_reason=None,
                fetched_at=now_cst,
                degraded_reason=str(exc),
                up_count=None,
                down_count=None,
                neutral_count=None,
                suspended_count=None,
                total_count=None,
                up_ratio=None,
                limit_up_count=None,
                limit_down_count=None,
                total_amount_cny=None,
                total_volume_shares=None,
                total_market_cap_cny=None,
            )

        active_total = stat.up_count + stat.down_count + stat.neutral_count
        up_ratio = (stat.up_count / active_total) if active_total > 0 else None
        return LivePulseView(
            freshness_semantics="intraday_live_ephemeral",
            market_session=gate.market_session,
            short_circuited=False,
            short_circuit_reason=None,
            fetched_at=to_cst(stat.fetched_at),
            degraded_reason=None,
            up_count=stat.up_count,
            down_count=stat.down_count,
            neutral_count=stat.neutral_count,
            suspended_count=stat.suspended_count,
            total_count=stat.total_count,
            up_ratio=up_ratio,
            limit_up_count=stat.limit_up_count,
            limit_down_count=stat.limit_down_count,
            total_amount_cny=stat.total_amount_cny,
            total_volume_shares=stat.total_volume_shares,
            total_market_cap_cny=stat.total_market_cap_cny,
        )
