"""
Capital 域 API 路由 (挂载在 /instruments/{instrument_id}/capital-profile).

maturity: experimental
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time
from typing import Annotated
from zoneinfo import ZoneInfo

import polars as pl
from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.queries.capital_profile import (
    CapitalProfileQueryFacade,
)
from ditto_application.queries.capital_profile import (
    CapitalProfileRequest as AppCapitalProfileRequest,
)
from ditto_application.queries.dataset_coverage import DatasetCoverageQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, Field

from ditto_apps.api.errors import DateRangeError, UnprocessableEntityError
from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.api.utils.identifier import resolve_identifier_or_404
from ditto_apps.config.runtime import margin_first_fetch_effective_on
from ditto_apps.models.capital import (
    LEGACY_MARGIN_FRESHNESS,
    CapitalProfileResponse,
    MarginBlock,
    MoneyflowBlock,
    PledgeProfileResponse,
    PledgeProfileRow,
    TopInstBlock,
    TopListBlock,
    to_margin_profile_rows,
    to_moneyflow_rows,
    to_top_inst_rows,
    to_top_list_rows,
)
from ditto_apps.models.common import APIResponse, DataCoverageInfo

router = APIRouter(prefix="/instruments", tags=["instruments"])

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_MARGIN_FIRST_FETCH = time(9, 50)


def _coverage(
    coverage_facade: DatasetCoverageQueryFacade, dataset: str
) -> DataCoverageInfo | None:
    limit = coverage_facade.get(dataset)
    return DataCoverageInfo.from_view(limit) if limit is not None else None


def _block_sources(rows: pl.DataFrame) -> list[str]:
    """块内行来源去重升序(来源身份随画像传播)."""
    if rows.is_empty() or "source" not in rows.columns:
        return []
    return sorted(str(item) for item in rows["source"].unique().to_list())


_MAX_CAPITAL_PROFILE_WINDOW_DAYS = 366


class _CapitalProfileQueryParams(BaseModel):
    start_date: date = Field(description="窗口起点 (YYYY-MM-DD)")
    end_date: date = Field(description="窗口终点 (YYYY-MM-DD)")
    as_of_date: date | None = Field(
        default=None, description="PIT 观察截止日期 (YYYY-MM-DD)"
    )
    phase: QueryPhase = Field(default="POST_CLOSE", description="日内时相")
    allow_experimental_data: bool = Field(
        default=False, description="显式允许 experimental 数据集进入研究态查询"
    )


@router.get(
    "/{instrument_id}/capital-profile",
    response_model=APIResponse[CapitalProfileResponse],
    operation_id="instruments_get_capital_profile",
)
@inject
async def get_capital_profile(
    instrument_id: Annotated[int, Path(gt=0, description="标的 ID")],
    params: Annotated[_CapitalProfileQueryParams, Query()],
    profile_facade: Annotated[CapitalProfileQueryFacade, FromComponent()],
    coverage_facade: Annotated[DatasetCoverageQueryFacade, FromComponent()],
    metadata_facade: Annotated[MetadataQueryFacade, FromComponent()],
) -> APIResponse[CapitalProfileResponse]:
    """个股资金画像窗口及最近合格质押（统一 GET 单标的查询）."""
    start_date = params.start_date
    end_date = params.end_date
    as_of_date = params.as_of_date
    phase = params.phase
    allow_experimental_data = params.allow_experimental_data
    if start_date > end_date:
        raise DateRangeError(
            start_date=start_date.isoformat(),
            end_date=end_date.isoformat(),
        )
    if (end_date - start_date).days > _MAX_CAPITAL_PROFILE_WINDOW_DAYS:
        raise UnprocessableEntityError(
            f"date window must not exceed {_MAX_CAPITAL_PROFILE_WINDOW_DAYS} days",
            error_code="CAPITAL_PROFILE_WINDOW_TOO_WIDE",
        )
    effective_end = (
        clock_daily_end_bound(as_of_date, phase, end_date)
        if as_of_date is not None
        else end_date
    )
    if effective_end < start_date:
        raise DateRangeError(
            start_date=start_date.isoformat(),
            end_date=effective_end.isoformat(),
        )
    resolved_id = resolve_identifier_or_404(
        metadata_facade,
        instrument_id=instrument_id,
        standard_ticker=None,
        ticker=None,
        as_of_date=effective_end,
        domain="capital",
    )
    now = datetime.now(_SHANGHAI_TZ)
    effective = margin_first_fetch_effective_on()
    new_schedule = effective is not None and now.date() >= effective
    margin_through = (
        await asyncio.to_thread(_margin_due_through, metadata_facade, now)
        if new_schedule
        else now.date()
    )
    pledge_cutoff = (
        min(effective_end, now.date())
        if as_of_date is None
        else min(clock_daily_end_bound(as_of_date, phase), now.date())
    )
    result = await asyncio.to_thread(
        profile_facade.get_profile,
        AppCapitalProfileRequest(
            instrument_id=resolved_id,
            start=start_date,
            end=effective_end,
            allow_experimental_data=allow_experimental_data,
            today=margin_through,
            pledge_as_of=pledge_cutoff,
        ),
    )
    margin_refresh_schedule = (
        "下一开市日 09:50 首抓上一交易日两融, 21:55 补采"
        if new_schedule
        else LEGACY_MARGIN_FRESHNESS
    )
    pledge = result.pledge_ratio
    profile = CapitalProfileResponse(
        instrument_id=resolved_id,
        window={
            "start": start_date.isoformat(),
            "end": effective_end.isoformat(),
        },
        moneyflow=MoneyflowBlock(
            rows=to_moneyflow_rows(result.moneyflow.rows),
            latest_trade_date=result.moneyflow.latest_trade_date,
            sources=_block_sources(result.moneyflow.rows),
            data_coverage=_coverage(coverage_facade, "moneyflow"),
        ),
        top_list=TopListBlock(
            rows=to_top_list_rows(result.top_list.rows),
            latest_trade_date=result.top_list.latest_trade_date,
            sources=_block_sources(result.top_list.rows),
            data_coverage=_coverage(coverage_facade, "top_list"),
        ),
        top_inst=TopInstBlock(
            rows=to_top_inst_rows(result.top_inst.rows),
            latest_trade_date=result.top_inst.latest_trade_date,
            sources=_block_sources(result.top_inst.rows),
            data_coverage=_coverage(coverage_facade, "top_inst"),
        ),
        margin_trading=MarginBlock(
            rows=to_margin_profile_rows(result.margin_trading.rows),
            freshness_promise=margin_refresh_schedule,
            latest_trade_date=result.margin_trading.latest_trade_date,
            sources=_block_sources(result.margin_trading.rows),
            pending_trade_dates=list(result.margin_trading.pending_trade_dates),
            read_error=result.margin_trading.read_error,
            data_coverage=_coverage(coverage_facade, "margin_trading"),
        ),
        pledge_ratio=PledgeProfileResponse(
            as_of_date=pledge.as_of_date,
            expected_report_date=pledge.expected_report_date,
            latest=PledgeProfileRow.model_validate(pledge.rows.row(0, named=True))
            if pledge.rows.height
            else None,
            read_error=pledge.read_error,
        ),
    )
    return APIResponse(
        data=profile,
        read_semantics="pit_asof" if as_of_date is not None else "latest_available",
    )


def _margin_due_through(calendar: MetadataQueryFacade, now: datetime) -> date:
    """Only mark sessions due after their next proven open day's first attempt."""
    day = now.date()
    previous, known = calendar.previous_session_or_gap(day)
    if not known:
        return date.min
    if (
        calendar.calendar_status(day.isoformat()) == "open"
        and now.time() >= _MARGIN_FIRST_FETCH
    ):
        return previous
    prior_due, known = calendar.previous_session_or_gap(previous)
    return prior_due if known else date.min
