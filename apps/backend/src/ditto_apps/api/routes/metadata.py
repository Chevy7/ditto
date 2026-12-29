"""Instruments & ETF reference catalog API routes."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_kernel.instrument import AssetClass
from fastapi import APIRouter, Depends, Path, Query
from pydantic import Field

from ditto_apps.api.deps import pagination_params
from ditto_apps.api.query_clock import clock_daily_end_bound, clock_to_shanghai_cutoff
from ditto_apps.errors import BadRequestError, NotFoundError
from ditto_apps.models._iso_dates import format_utc_timestamp
from ditto_apps.models.envelope import (
    APIResponse,
    PaginationRequest,
    PaginationResponse,
)
from ditto_apps.models.metadata import (
    _NON_HTTP_REFERENCE_ASSET_CLASSES,
    ETFCandidateQueryParams,
    ETFCandidateResponse,
    Instrument,
    InstrumentCatalogSummaryResponse,
    to_instrument,
    to_instrument_list,
)

markets_router = APIRouter(prefix="/markets", tags=["markets"])
router = APIRouter(prefix="/instruments", tags=["instruments"])


@markets_router.get(
    "/etf-reference-snapshots",
    response_model=APIResponse[list[str]],
    operation_id="markets_list_etf_reference_snapshots",
)
@inject
async def list_etf_reference_snapshots(
    facade: Annotated[MetadataQueryFacade, FromComponent()],
    cutoff: datetime,
) -> APIResponse[list[str]]:
    """List source snapshots published by the selected knowledge cutoff."""
    if cutoff.tzinfo is None:
        raise BadRequestError("knowledge cutoff must include a UTC offset")
    try:
        formatted_cutoff = format_utc_timestamp(cutoff)
        snapshots = await asyncio.to_thread(
            facade.list_etf_reference_snapshots,
            cutoff=formatted_cutoff,
        )
    except (AppQueryError, ValueError) as exc:
        raise BadRequestError(str(exc)) from exc
    return APIResponse(data=snapshots, read_semantics="pit_asof")


@markets_router.get(
    "/etf-candidates",
    response_model=APIResponse[list[ETFCandidateResponse]],
    operation_id="markets_list_etf_candidates",
)
@inject
async def list_etf_candidates(
    facade: Annotated[MetadataQueryFacade, FromComponent()],
    query: Annotated[ETFCandidateQueryParams, Query()],
) -> APIResponse[list[ETFCandidateResponse]]:
    """Compare ETFs by exposure using one explicit published reference snapshot."""
    effective_cutoff = query.cutoff or clock_to_shanghai_cutoff(
        query.as_of_date, query.phase
    )
    if effective_cutoff.tzinfo is None:
        raise BadRequestError("knowledge cutoff must include a UTC offset")
    effective_asof = clock_daily_end_bound(query.as_of_date, query.phase)
    try:
        formatted_cutoff = format_utc_timestamp(effective_cutoff)
        rows = await asyncio.to_thread(
            facade.list_etf_candidates,
            asof=effective_asof.isoformat(),
            cutoff=formatted_cutoff,
            source_snapshot_id=query.source_snapshot_id,
            exposure=query.exposure,
            asset_exposure=query.asset_exposure,
            search=query.search,
            sort_field=query.sort_field,
        )
    except (AppQueryError, ValueError) as exc:
        raise BadRequestError(str(exc)) from exc
    return APIResponse(
        data=[ETFCandidateResponse.model_validate(asdict(row)) for row in rows],
        read_semantics="pit_asof",
    )


@router.get(
    "/summary",
    response_model=APIResponse[InstrumentCatalogSummaryResponse],
    operation_id="instruments_get_summary",
)
@inject
async def get_instruments_summary(
    facade: Annotated[MetadataQueryFacade, FromComponent()],
    asset_class: AssetClass | None = None,
    exchange: str | None = None,
    is_active: bool | None = None,
    search: str | None = None,
) -> APIResponse[InstrumentCatalogSummaryResponse]:
    """Return exact server-side total and per-exchange counts for filtered catalog."""
    asset_class_str = asset_class.value if asset_class else None
    total, counts = await asyncio.to_thread(
        facade.summarize_instruments,
        excluded_asset_classes=_NON_HTTP_REFERENCE_ASSET_CLASSES,
        asset_class=asset_class_str,
        exchange=exchange,
        is_active=is_active,
        search=search,
    )
    return APIResponse(
        data=InstrumentCatalogSummaryResponse(
            total=total,
            exchange_counts=counts,
        ),
        read_semantics="latest_available",
    )


@router.get(
    "/{instrument_id}",
    response_model=APIResponse[Instrument],
    operation_id="instruments_get_instrument",
)
@inject
async def get_instrument(
    instrument_id: Annotated[int, Path(gt=0)],
    facade: Annotated[MetadataQueryFacade, FromComponent()],
) -> APIResponse[Instrument]:
    """获取单个标的详情."""
    row = await asyncio.to_thread(facade.get_instrument, instrument_id)
    if row is None:
        raise NotFoundError("Instrument not found")
    return APIResponse(data=to_instrument(row), read_semantics="latest_available")


@router.get(
    "",
    response_model=APIResponse[list[Instrument]],
    operation_id="instruments_list_instruments",
)
@inject
async def list_instruments(
    facade: Annotated[MetadataQueryFacade, FromComponent()],
    asset_class: AssetClass | None = None,
    exchange: str | None = None,
    is_active: bool | None = None,
    search: str | None = None,
    instrument_ids: Annotated[
        list[Annotated[int, Field(gt=0, le=9_007_199_254_740_991)]] | None,
        Query(
            min_length=1,
            max_length=100,
            description="按主档编号过滤后再分页",
        ),
    ] = None,
    pagination: PaginationRequest = Depends(pagination_params),
) -> APIResponse[list[Instrument]]:
    """查询标的列表."""
    asset_class_str = asset_class.value if asset_class else None
    df = await asyncio.to_thread(
        facade.find_securities,
        excluded_asset_classes=_NON_HTTP_REFERENCE_ASSET_CLASSES,
        instrument_ids=instrument_ids,
        asset_class=asset_class_str,
        exchange=exchange,
        is_active=is_active,
        search=search,
    )
    # Polars takes a machine-sized offset. Keep the requested offset in the receipt.
    page = df.slice(min(pagination.offset, df.height), pagination.limit)
    return APIResponse(
        data=to_instrument_list(page),
        pagination=PaginationResponse(
            total=df.height, offset=pagination.offset, limit=pagination.limit
        ),
        read_semantics="latest_available",
    )
