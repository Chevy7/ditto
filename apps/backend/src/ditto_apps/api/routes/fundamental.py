"""
基本面数据 API 路由 (挂载在 /instruments/{instrument_id}/fundamentals).

maturity: experimental
"""

from __future__ import annotations

import asyncio
from datetime import date as date_type
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.queries.dataset_coverage import DatasetCoverageQueryFacade
from ditto_application.queries.fundamental import FundamentalQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, Field

from ditto_apps.api.errors import DateRangeError, FutureDateError
from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.api.utils.identifier import resolve_identifier_or_404
from ditto_apps.models.capital import (
    DisclosureRowsResponse,
    to_disclosure_rows,
)
from ditto_apps.models.common import (
    APIResponse,
    DataCoverageInfo,
)

router = APIRouter(prefix="/instruments", tags=["instruments"])

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _reject_future_date(value: date_type | None, field_name: str) -> None:
    """如果日期为未来日期则抛出 FutureDateError."""
    if value is not None and value > datetime.now(_SHANGHAI_TZ).date():
        raise FutureDateError(field_name=field_name, date_value=value.isoformat())


class _FundamentalsQueryParams(BaseModel):
    start_date: date_type = Field(description="开始日期 (YYYY-MM-DD)")
    end_date: date_type = Field(description="结束日期 (YYYY-MM-DD)")
    as_of_date: date_type | None = Field(
        default=None, description="PIT 观察截止日期 (YYYY-MM-DD)"
    )
    phase: QueryPhase = Field(default="POST_CLOSE", description="日内时相")
    allow_experimental_data: bool = Field(
        default=False, description="显式允许 experimental 数据集进入研究态查询"
    )


@router.get(
    "/{instrument_id}/fundamentals",
    response_model=APIResponse[DisclosureRowsResponse],
    operation_id="instruments_get_fundamentals",
)
@inject
async def get_fundamentals(
    instrument_id: Annotated[int, Path(gt=0, description="标的 ID")],
    params: Annotated[_FundamentalsQueryParams, Query()],
    fundamental_facade: Annotated[FundamentalQueryFacade, FromComponent()],
    coverage_facade: Annotated[DatasetCoverageQueryFacade, FromComponent()],
    metadata_facade: Annotated[MetadataQueryFacade, FromComponent()],
) -> APIResponse[DisclosureRowsResponse]:
    """逐标的财务指标窗口读(report_date 窗口; 110 指标列透传)."""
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
    _reject_future_date(as_of_date, "as_of_date")
    effective_as_of = (
        clock_daily_end_bound(as_of_date, phase) if as_of_date is not None else None
    )
    resolved_id = resolve_identifier_or_404(
        metadata_facade,
        instrument_id=instrument_id,
        standard_ticker=None,
        ticker=None,
        as_of_date=end_date,
        domain="fundamental",
    )
    df = await asyncio.to_thread(
        fundamental_facade.get_fina_indicator,
        resolved_id,
        start_date.isoformat(),
        end_date.isoformat(),
        effective_as_of.isoformat() if effective_as_of else None,
        allow_experimental_data=allow_experimental_data,
    )
    semantics = "pit_asof" if effective_as_of else "latest_available"
    return APIResponse(
        read_semantics=semantics,
        data=DisclosureRowsResponse(
            rows=to_disclosure_rows(df),
            read_semantics=semantics,
            data_coverage=_disclosure_coverage(coverage_facade, "fina_indicator"),
        ),
    )


def _disclosure_coverage(
    coverage_facade: DatasetCoverageQueryFacade, dataset: str
) -> DataCoverageInfo | None:
    limit = coverage_facade.get(dataset)
    if limit is None:
        return None
    return DataCoverageInfo.from_view(limit)
