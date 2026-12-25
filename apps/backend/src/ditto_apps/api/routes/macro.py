"""
Macro 域 API 路由.

maturity: experimental
"""

from __future__ import annotations

import asyncio
from typing import Annotated

import polars as pl
from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.queries.macro import MacroQueryFacade
from fastapi import APIRouter, Query

from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.macro import (
    Indicator,
    IndicatorRequest,
    to_indicator_list,
)

router = APIRouter(prefix="/markets/macro", tags=["markets"])


def _find_indicators(
    facade: MacroQueryFacade,
    query: IndicatorRequest,
) -> pl.DataFrame:
    start_str = query.start_date.isoformat() if query.start_date else None
    end_str = query.end_date.isoformat() if query.end_date else None
    return facade.find_indicators(
        indicators=query.indicators,
        start=start_str,
        end=end_str,
        category=query.category.value if query.category is not None else None,
        frequency=query.frequency.value if query.frequency is not None else None,
    )


def _list_indicators(
    facade: MacroQueryFacade,
    *,
    start: str,
    end: str,
    category: str | None = None,
) -> pl.DataFrame:
    return facade.list_indicators(
        start=start,
        end=end,
        category=category,
    )


@router.post(
    "/indicators",
    response_model=APIResponse[list[Indicator]],
    operation_id="markets_query_macro_indicators",
)
@inject
async def post_indicators(
    query: IndicatorRequest,
    facade: Annotated[MacroQueryFacade, FromComponent()],
) -> APIResponse[list[Indicator]]:
    """查询宏观指标数据（latest_available：库内现存行，#628 标注）。"""
    df = await asyncio.to_thread(_find_indicators, facade, query)
    indicators = to_indicator_list(df)
    return APIResponse(data=indicators, read_semantics="latest_available")


@router.get(
    "/indicators/metadata",
    response_model=APIResponse[list[Indicator]],
    operation_id="markets_get_macro_indicators_metadata",
)
@inject
async def get_indicators_metadata(
    facade: Annotated[MacroQueryFacade, FromComponent()],
    start_date: Annotated[str, Query(description="开始日期 (YYYY-MM-DD)")],
    end_date: Annotated[str, Query(description="结束日期 (YYYY-MM-DD)")],
    category: Annotated[str | None, Query(description="类别过滤")] = None,
) -> APIResponse[list[Indicator]]:
    """获取指标元数据列表。"""
    df = await asyncio.to_thread(
        _list_indicators,
        facade,
        start=start_date,
        end=end_date,
        category=category,
    )
    indicators = to_indicator_list(df)
    return APIResponse(data=indicators, read_semantics="latest_available")
