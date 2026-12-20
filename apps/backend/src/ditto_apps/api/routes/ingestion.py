"""
数据摄取状态 API 路由.

maturity: infrastructure
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from fastapi import APIRouter, Query

from ditto_apps.models.close_session import (
    CloseDatasetEvidence,
    CloseMarginEvidence,
    CloseReadinessResponse,
    WorkstationBaselineStatus,
)
from ditto_apps.models.common import APIResponse

router = APIRouter(prefix="/system", tags=["system"])
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_CLOSE_CORE_LAKE_DATASETS: tuple[str, ...] = (
    "eq_bars_daily",
    "eq_valuation_daily",
    "etf_bars_nav_daily",
    "idx_bars_daily",
    "idx_valuation_daily",
    "eq_moneyflow_daily",
)
_WORKSTATION_BASELINE_SCOPES: tuple[tuple[str, str], ...] = (
    ("csi_a_share", "eq_bars_daily"),
    ("csi_etf_broad", "etf_bars_nav_daily"),
)
_READY_WATERMARK_STATUSES: frozenset[str] = frozenset({"ready", "degraded"})


async def run_blocking[**P, R](
    func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run blocking application work off the event loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


def _build_lake_close_readiness(
    health_service: SystemDataHealthQueryService,
    metadata_facade: MetadataQueryFacade,
    trade_date: date | None,
) -> CloseReadinessResponse:
    """Project Lake v2 watermarks onto the CloseReadinessResponse wire schema."""
    health = health_service.get_data_health()
    checked_at = datetime.now(_SHANGHAI_TZ)
    target = trade_date or health.current_clock.as_of_date
    raw_cal = metadata_facade.calendar_status(target.isoformat())
    cal_status: Literal["open", "closed", "missing"] = (
        "open" if raw_cal == "open" else "closed" if raw_cal == "closed" else "missing"
    )
    by_key = {entry.dataset_key: entry for entry in health.datasets}
    evidences: list[CloseDatasetEvidence] = []
    for ds_key in _CLOSE_CORE_LAKE_DATASETS:
        entry = by_key.get(ds_key)
        ready = (
            entry is not None
            and entry.latest_business_date is not None
            and entry.latest_business_date >= target
            and entry.status in {"ready", "degraded"}
        )
        updated = (
            datetime.fromisoformat(entry.updated_at).astimezone(UTC)
            if entry is not None and entry.updated_at
            else None
        )
        evidences.append(
            CloseDatasetEvidence(
                dataset=ds_key,
                ready=ready,
                reason=None
                if ready
                else (
                    entry.degraded_reason
                    if entry is not None and entry.degraded_reason
                    else "TARGET_ROWS_MISSING"
                ),
                snapshot_id=(
                    f"lake-v2:{ds_key}:gen-{entry.lake_generation_id}"
                    if entry is not None and entry.lake_generation_id > 0
                    else None
                ),
                request_start=target.isoformat(),
                request_end=target.isoformat(),
                completed_at=updated,
                observed_at=updated,
                valid_rows=entry.row_count if entry is not None else 0,
            )
        )
    margin_entry = by_key.get("eq_margin_daily")
    margin_ready = (
        margin_entry is not None
        and margin_entry.latest_business_date is not None
        and margin_entry.latest_business_date >= target
    )
    overall_status: Literal["ready", "incomplete", "skipped"] = (
        "skipped"
        if cal_status == "closed"
        else "ready"
        if evidences and all(item.ready for item in evidences)
        else "incomplete"
    )
    scope_through: dict[str, date] = {}
    baseline_parts: list[str] = []
    for scope_name, ds_key in _WORKSTATION_BASELINE_SCOPES:
        entry = by_key.get(ds_key)
        if (
            entry is not None
            and entry.latest_business_date is not None
            and entry.status in _READY_WATERMARK_STATUSES
        ):
            scope_through[scope_name] = entry.latest_business_date
            baseline_parts.append(
                f"{scope_name}:{ds_key}:gen-{entry.lake_generation_id}:{entry.latest_business_date.isoformat()}"
            )
    workstation_baseline: WorkstationBaselineStatus | None = None
    if scope_through:
        basic_entry = by_key.get("eq_valuation_daily")
        listed_share_through = (
            basic_entry.latest_business_date
            if (
                basic_entry is not None
                and basic_entry.latest_business_date is not None
                and basic_entry.status in _READY_WATERMARK_STATUSES
            )
            else scope_through.get("csi_a_share")
        )
        baseline_id = hashlib.sha256(
            "|".join(baseline_parts).encode("utf-8")
        ).hexdigest()
        workstation_baseline = WorkstationBaselineStatus(
            baseline_id=baseline_id,
            scope_through=scope_through,
            listed_share_through=listed_share_through,
        )
    return CloseReadinessResponse(
        trade_date=target,
        checked_at=checked_at,
        status=overall_status,
        calendar_status=cal_status,
        purpose="lake_v2_close_readiness",
        source="lake_v2",
        datasets=evidences,
        margin=CloseMarginEvidence(
            trade_date=margin_entry.latest_business_date
            if margin_entry is not None
            else None,
            status="ready" if margin_ready else "pending",
            latest_status=margin_entry.status if margin_entry is not None else None,
        ),
        mail=[],
        deadlines=[],
        workstation_baseline=workstation_baseline,
    )


@router.get(
    "/close-readiness",
    response_model=APIResponse[CloseReadinessResponse],
    operation_id="system_get_close_readiness",
)
@inject
async def get_close_readiness(
    health_service: Annotated[SystemDataHealthQueryService, FromComponent()],
    metadata_facade: Annotated[MetadataQueryFacade, FromComponent()],
    trade_date: Annotated[date | None, Query(description="目标交易日 (上海)")] = None,
    view: Annotated[
        Literal["live", "receipt"],
        Query(description="归档复核或读回最近核验回执"),
    ] = "live",
) -> APIResponse[CloseReadinessResponse]:
    """Show Lake v2 close readiness for the selected trading session."""
    del view
    report = await run_blocking(
        _build_lake_close_readiness, health_service, metadata_facade, trade_date
    )
    return APIResponse(data=report, read_semantics="latest_available")
