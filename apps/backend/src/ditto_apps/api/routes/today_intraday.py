"""Non-PIT Today live market breadth pulse route (zero-network outside session)."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Literal

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.queries.intraday import LivePulseQueryService
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Query

from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.intraday import LivePulseResponse

__all__ = ["router"]

router = APIRouter(prefix="/today", tags=["today"])


@router.get(
    "/live-pulse",
    response_model=APIResponse[LivePulseResponse],
    operation_id="today_get_live_pulse",
)
@inject
async def get_today_live_pulse(
    service: Annotated[LivePulseQueryService, FromComponent()],
    clock_mode: Annotated[Literal["live", "historical"], Query()] = "live",
    as_of_date: Annotated[date | None, Query()] = None,
    phase: Annotated[QueryPhase, Query()] = "POST_CLOSE",
) -> APIResponse[LivePulseResponse]:
    """Return live market breadth during session; zero-network short-circuit else."""
    effective_as_of = (
        clock_daily_end_bound(as_of_date, phase) if as_of_date is not None else None
    )
    view = await asyncio.to_thread(
        service.get_live_pulse,
        clock_mode=clock_mode,
        as_of_date=effective_as_of,
    )
    return APIResponse(
        read_semantics="pit_asof" if clock_mode == "historical" else "latest_available",
        data=LivePulseResponse(
            freshness_semantics=view.freshness_semantics,
            market_session=view.market_session,
            short_circuited=view.short_circuited,
            short_circuit_reason=view.short_circuit_reason,
            fetched_at=view.fetched_at.isoformat(),
            degraded_reason=view.degraded_reason,
            up_count=view.up_count,
            down_count=view.down_count,
            neutral_count=view.neutral_count,
            suspended_count=view.suspended_count,
            total_count=view.total_count,
            up_ratio=view.up_ratio,
            limit_up_count=view.limit_up_count,
            limit_down_count=view.limit_down_count,
            total_amount_cny=view.total_amount_cny,
            total_volume_shares=view.total_volume_shares,
            total_market_cap_cny=view.total_market_cap_cny,
        ),
    )
