"""
Capital 域 API 路由.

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
    CapitalProfileRequest,
)
from ditto_application.queries.dataset_coverage import DatasetCoverageQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from fastapi import APIRouter

from ditto_apps.api.utils.identifier import resolve_identifier_or_404
from ditto_apps.config.runtime import margin_first_fetch_effective_on
from ditto_apps.models.capital import (
    LEGACY_MARGIN_FRESHNESS,
    CapitalProfileQuery,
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

router = APIRouter(prefix="/capital", tags=["capital"])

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


@router.post(
    "/profile",
    response_model=APIResponse[CapitalProfileResponse],
    operation_id="capital_post_profile",
)
@inject
async def post_capital_profile(
    query: CapitalProfileQuery,
    profile_facade: Annotated[CapitalProfileQueryFacade, FromComponent()],
    coverage_facade: Annotated[DatasetCoverageQueryFacade, FromComponent()],
    metadata_facade: Annotated[MetadataQueryFacade, FromComponent()],
) -> APIResponse[CapitalProfileResponse]:
    """
    个股资金画像窗口及最近合格质押.

    必需块 moneyflow/top_list/top_inst（latest_available＝库内现存行，无 PIT
    过滤）；可选块 margin_trading（latest_available）带实际末端与待补列表
    （待补窗为尾部 5 个交易日，与夜修滑窗对齐）。
    窗口块携带 data_coverage。质押按截至日查本地实际可见的最近合格期，
    连同应核期、实际观察、可用时点和规范版本返回。

    标识符三选一（优先级 instrument_id > standard_ticker > ticker），
    按 end_date 解析。资金画像数据均 experimental，须显式
    allow_experimental_data=true。

    Raises:
        NotFoundError: 404 如果标识符在 end_date 不可解析

    """
    resolved_id = resolve_identifier_or_404(
        metadata_facade,
        instrument_id=query.instrument_id,
        standard_ticker=query.standard_ticker,
        ticker=query.ticker,
        as_of_date=query.end_date,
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
    result = await asyncio.to_thread(
        profile_facade.get_profile,
        CapitalProfileRequest(
            instrument_id=resolved_id,
            start=query.start_date,
            end=query.end_date,
            allow_experimental_data=query.allow_experimental_data,
            today=margin_through,
            pledge_as_of=min(query.end_date, now.date()),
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
            "start": query.start_date.isoformat(),
            "end": query.end_date.isoformat(),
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
            latest=PledgeProfileRow.model_validate(
                _to_pledge_display_row(pledge.rows.row(0, named=True))
            )
            if pledge.rows.height
            else None,
            read_error=pledge.read_error,
        ),
    )
    return APIResponse(data=profile)


def _to_pledge_display_row(raw: dict[str, object]) -> dict[str, object]:
    """Convert canonical Lake v2 decimal ``pledge_ratio`` (0..1) to % for UI display."""
    row = dict(raw)
    ratio = row.get("pledge_ratio")
    if isinstance(ratio, (int, float)) and not isinstance(ratio, bool):
        row["pledge_ratio"] = round(float(ratio) * 100.0, 6)
    return row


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
