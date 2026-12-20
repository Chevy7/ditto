"""
基本面数据 API 路由.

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
from fastapi import APIRouter, Depends

from ditto_apps.api.errors import DateRangeError, FutureDateError
from ditto_apps.api.params import DateRangeQueryParams
from ditto_apps.api.utils.identifier import resolve_identifier_or_404
from ditto_apps.models.capital import (
    DisclosureRowsResponse,
    to_disclosure_rows,
)
from ditto_apps.models.common import (
    APIResponse,
    DataCoverageInfo,
)

router = APIRouter(prefix="/fundamental", tags=["fundamental"])

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _reject_future_date(value: date_type | None, field_name: str) -> None:
    """如果日期为未来日期则抛出 FutureDateError."""
    if value is not None and value > datetime.now(_SHANGHAI_TZ).date():
        raise FutureDateError(field_name=field_name, date_value=value.isoformat())


@router.get(
    "/indicators",
    response_model=APIResponse[DisclosureRowsResponse],
    operation_id="fundamental_get_indicators",
)
@inject
async def get_indicators(
    fundamental_facade: Annotated[FundamentalQueryFacade, FromComponent()],
    coverage_facade: Annotated[DatasetCoverageQueryFacade, FromComponent()],
    metadata_facade: Annotated[MetadataQueryFacade, FromComponent()],
    params: Annotated[DateRangeQueryParams, Depends()],
) -> APIResponse[DisclosureRowsResponse]:
    """
    逐标的财务指标窗口读(report_date 窗口;110 指标列透传).

    knowledge_date 为公告日。当前提供最新版本，带 as_of 的历史查询需有留存版本证据。
    """
    if params.start_date > params.end_date:
        raise DateRangeError(
            start_date=params.start_date.isoformat(),
            end_date=params.end_date.isoformat(),
        )
    _reject_future_date(params.as_of_date, "as_of_date")
    resolved_id = resolve_identifier_or_404(
        metadata_facade,
        instrument_id=params.instrument_id,
        standard_ticker=params.standard_ticker,
        ticker=params.ticker,
        as_of_date=params.end_date,
        domain="fundamental",
    )
    df = await asyncio.to_thread(
        fundamental_facade.get_fina_indicator,
        resolved_id,
        params.start_date.isoformat(),
        params.end_date.isoformat(),
        params.as_of_date.isoformat() if params.as_of_date else None,
        allow_experimental_data=params.allow_experimental_data,
    )
    return APIResponse(
        data=DisclosureRowsResponse(
            rows=to_disclosure_rows(df),
            read_semantics="pit_asof" if params.as_of_date else "latest_available",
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
