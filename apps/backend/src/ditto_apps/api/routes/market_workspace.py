"""HTTP routes for Watchlist CRUD, Legacy Import, Observations & Dual-Context."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Literal, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import (
    AppCommandError,
    AppError,
    AppNotFoundError,
    AppQueryError,
)
from ditto_application.processes.markets.market_workspace import (
    CreateObservationCommand,
    LegacyWatchlistItemInput,
    MarketWorkspaceService,
    UpsertWatchlistItemCommand,
)
from ditto_kernel.query_clock import QueryClock
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.common import APIResponse, DeleteReceipt
from ditto_apps.models.market_workspace import (
    BatchUpsertWatchlistRequest,
    CreateObservationRequest,
    DualContextCandidateResponse,
    DualContextPlanProgressResponse,
    DualContextTemporalTriadResponse,
    DualContextTodayPlanResponse,
    ImportLegacyWatchlistRequest,
    ImportLegacyWatchlistResponse,
    InstrumentDualContextResponse,
    InstrumentObservationListResponse,
    InstrumentObservationResponse,
    UpsertWatchlistItemRequest,
    WatchlistItemListResponse,
    WatchlistItemResponse,
)
from ditto_apps.models.system_ops import QueryClockBoundaryResponse

__all__ = ["instruments_router", "router"]

router = APIRouter(prefix="/markets", tags=["markets"])
instruments_router = APIRouter(prefix="/instruments", tags=["instruments"])


def _raise_market_ws_error(exc: Exception) -> Never:
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    code = (
        str(exc.details.get("code", "MARKET_WORKSPACE_INVALID"))
        if isinstance(exc, (AppCommandError, AppQueryError))
        else "MARKET_WORKSPACE_INVALID"
    )
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


@router.get(
    "/watchlist/items",
    response_model=APIResponse[WatchlistItemListResponse],
    operation_id="markets_list_watchlist_items",
)
@inject
async def list_watchlist_items(
    service: Annotated[MarketWorkspaceService, FromComponent()],
    account_id: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[WatchlistItemListResponse]:
    """List SQLite-persisted watchlist items with price ruler & today plan progress."""
    items = await asyncio.to_thread(service.list_watchlist_items, account_id=account_id)
    return APIResponse(
        read_semantics="latest_available",
        data=WatchlistItemListResponse(
            items=tuple(WatchlistItemResponse.model_validate(item) for item in items)
        ),
    )


@router.put(
    "/watchlist/items",
    response_model=APIResponse[WatchlistItemListResponse],
    operation_id="markets_batch_upsert_watchlist_items",
)
@inject
async def batch_upsert_watchlist_items(
    body: BatchUpsertWatchlistRequest,
    service: Annotated[MarketWorkspaceService, FromComponent()],
) -> APIResponse[WatchlistItemListResponse]:
    """Batch upsert watchlist items (including drag-and-drop sort order)."""
    try:
        items = await asyncio.to_thread(
            service.batch_upsert_watchlist_items,
            tuple(
                UpsertWatchlistItemCommand(
                    instrument_id=it.instrument_id,
                    sort_order=it.sort_order,
                    planned_entry=it.planned_entry,
                    planned_stop=it.planned_stop,
                    planned_target=it.planned_target,
                    thesis=it.thesis,
                    invalidation_condition=it.invalidation_condition,
                )
                for it in body.items
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_market_ws_error(exc)
    return APIResponse(
        data=WatchlistItemListResponse(
            items=tuple(WatchlistItemResponse.model_validate(item) for item in items)
        )
    )


@router.put(
    "/watchlist/items/{instrument_id}",
    response_model=APIResponse[WatchlistItemResponse],
    operation_id="markets_upsert_watchlist_item",
)
@inject
async def upsert_watchlist_item(
    instrument_id: Annotated[int, Path(gt=0)],
    body: UpsertWatchlistItemRequest,
    service: Annotated[MarketWorkspaceService, FromComponent()],
) -> APIResponse[WatchlistItemResponse]:
    """Insert or update one watchlist item in workstation.sqlite."""
    try:
        item = await asyncio.to_thread(
            service.upsert_watchlist_item,
            UpsertWatchlistItemCommand(
                instrument_id=instrument_id,
                sort_order=body.sort_order,
                planned_entry=body.planned_entry,
                planned_stop=body.planned_stop,
                planned_target=body.planned_target,
                thesis=body.thesis,
                invalidation_condition=body.invalidation_condition,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_market_ws_error(exc)
    return APIResponse(data=WatchlistItemResponse.model_validate(item))


@router.delete(
    "/watchlist/items/{instrument_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="markets_delete_watchlist_item",
)
@inject
async def delete_watchlist_item(
    instrument_id: Annotated[int, Path(gt=0)],
    service: Annotated[MarketWorkspaceService, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """Delete one watchlist item from workstation.sqlite."""
    try:
        deleted = await asyncio.to_thread(service.delete_watchlist_item, instrument_id)
    except (AppError, ValueError) as exc:
        _raise_market_ws_error(exc)
    if not deleted:
        raise NotFoundError(f"Watchlist item '{instrument_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=str(instrument_id)))


@router.post(
    "/watchlist/import-legacy",
    response_model=APIResponse[ImportLegacyWatchlistResponse],
    operation_id="markets_import_legacy_watchlist",
)
@inject
async def import_legacy_watchlist(
    body: ImportLegacyWatchlistRequest,
    service: Annotated[MarketWorkspaceService, FromComponent()],
) -> APIResponse[ImportLegacyWatchlistResponse]:
    """Idempotently migrate browser localStorage watchlist items into SQLite."""
    try:
        res = await asyncio.to_thread(
            service.import_legacy_watchlist,
            tuple(
                LegacyWatchlistItemInput(
                    instrument_id=it.instrument_id,
                    sort_order=it.sort_order,
                    planned_entry=it.planned_entry,
                    planned_stop=it.planned_stop,
                    planned_target=it.planned_target,
                    thesis=it.thesis,
                    invalidation_condition=it.invalidation_condition,
                )
                for it in body.items
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_market_ws_error(exc)
    return APIResponse(
        data=ImportLegacyWatchlistResponse(
            imported_count=res.imported_count,
            skipped_count=res.skipped_count,
            items=tuple(
                WatchlistItemResponse.model_validate(item) for item in res.items
            ),
        )
    )


@router.get(
    "/observations",
    response_model=APIResponse[InstrumentObservationListResponse],
    operation_id="markets_list_observations",
)
@inject
async def list_instrument_observations(
    service: Annotated[MarketWorkspaceService, FromComponent()],
    instrument_id: Annotated[int | None, Query(gt=0)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> APIResponse[InstrumentObservationListResponse]:
    """List independent instrument observations persisted in workstation.sqlite."""
    rows = await asyncio.to_thread(
        service.list_observations,
        instrument_id=instrument_id,
        limit=limit,
    )
    return APIResponse(
        read_semantics="latest_available",
        data=InstrumentObservationListResponse(
            observations=tuple(
                InstrumentObservationResponse.model_validate(r) for r in rows
            )
        ),
    )


@router.post(
    "/observations",
    response_model=APIResponse[InstrumentObservationResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="markets_create_observation",
)
@inject
async def create_instrument_observation(
    body: CreateObservationRequest,
    service: Annotated[MarketWorkspaceService, FromComponent()],
) -> APIResponse[InstrumentObservationResponse]:
    """Save an independent instrument observation with explicit dual-temporal dates."""
    try:
        saved = await asyncio.to_thread(
            service.create_observation,
            CreateObservationCommand(
                observation_id=body.observation_id,
                instrument_id=body.instrument_id,
                basis_close_date=body.basis_close_date,
                earliest_executable_date=body.earliest_executable_date,
                source_view=body.source_view,
                thesis=body.thesis,
                invalidation_condition=body.invalidation_condition,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_market_ws_error(exc)
    return APIResponse(data=InstrumentObservationResponse.model_validate(saved))


@router.delete(
    "/observations/{observation_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="markets_delete_observation",
)
@inject
async def delete_instrument_observation(
    observation_id: Annotated[str, Path(min_length=1)],
    service: Annotated[MarketWorkspaceService, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """Delete one saved instrument observation."""
    try:
        deleted = await asyncio.to_thread(service.delete_observation, observation_id)
    except (AppError, ValueError) as exc:
        _raise_market_ws_error(exc)
    if not deleted:
        raise NotFoundError(f"Observation '{observation_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=observation_id))


@instruments_router.get(
    "/{instrument_id}/dual-context",
    response_model=APIResponse[InstrumentDualContextResponse],
    operation_id="instruments_get_dual_context",
)
@inject
async def get_instrument_dual_context(
    instrument_id: Annotated[int, Path(gt=0)],
    service: Annotated[MarketWorkspaceService, FromComponent()],
    as_of_date: Annotated[date | None, Query()] = None,
    phase: Annotated[Literal["PRE_OPEN", "POST_CLOSE"] | None, Query()] = None,
    account_id: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[InstrumentDualContextResponse]:
    """Return candidate_object and today_plan_object for zero-shift Chart switch."""
    if (as_of_date is None) != (phase is None):
        raise UnprocessableEntityError(
            "as_of_date and phase must be provided together as a QueryClock pair",
            error_code="DUAL_CONTEXT_INVALID",
        )
    clock = (
        QueryClock(as_of_date=as_of_date, phase=phase)
        if as_of_date is not None and phase is not None
        else None
    )
    try:
        view = await asyncio.to_thread(
            service.get_instrument_dual_context,
            instrument_id,
            clock=clock,
            account_id=account_id,
        )
    except (AppError, ValueError) as exc:
        _raise_market_ws_error(exc)

    return APIResponse(
        data=InstrumentDualContextResponse(
            instrument_id=view.instrument_id,
            ticker=view.ts_code,
            name=view.name,
            asset_class=view.asset_class,
            is_suspended=view.is_suspended,
            clock=QueryClockBoundaryResponse(
                as_of_date=view.clock.as_of_date.isoformat(),
                phase=view.clock.phase,
            ),
            has_both_objects=view.has_both_objects,
            candidate_object=(
                DualContextCandidateResponse(
                    source=view.candidate_object.source,
                    temporal_context=DualContextTemporalTriadResponse.model_validate(
                        view.candidate_object.temporal_context
                    ),
                    screener_id=view.candidate_object.screener_id,
                    screener_name=view.candidate_object.screener_name,
                    rank=view.candidate_object.rank,
                    prev_rank=view.candidate_object.prev_rank,
                    stay_days=view.candidate_object.stay_days,
                    entry_rank_threshold=view.candidate_object.entry_rank_threshold,
                    exit_rank_threshold=view.candidate_object.exit_rank_threshold,
                    score=view.candidate_object.score,
                    planned_entry=view.candidate_object.planned_entry,
                    planned_stop=view.candidate_object.planned_stop,
                    planned_target=view.candidate_object.planned_target,
                    thesis=view.candidate_object.thesis,
                    invalidation_condition=view.candidate_object.invalidation_condition,
                    latest_observation_id=view.candidate_object.latest_observation_id,
                )
                if view.candidate_object is not None
                else None
            ),
            today_plan_object=(
                DualContextTodayPlanResponse(
                    source=view.today_plan_object.source,
                    plan_id=view.today_plan_object.plan_id,
                    account_id=view.today_plan_object.account_id,
                    signal_date=view.today_plan_object.signal_date,
                    basis_close_date=view.today_plan_object.basis_close_date,
                    earliest_executable_date=view.today_plan_object.earliest_executable_date,
                    side=view.today_plan_object.side,
                    planned_shares=view.today_plan_object.planned_shares,
                    plan_price=view.today_plan_object.plan_price,
                    stop_price=view.today_plan_object.stop_price,
                    target_price=view.today_plan_object.target_price,
                    risk_1r=view.today_plan_object.risk_1r,
                    status=view.today_plan_object.status,
                    progress=(
                        DualContextPlanProgressResponse.model_validate(
                            view.today_plan_object.progress
                        )
                        if view.today_plan_object.progress is not None
                        else None
                    ),
                )
                if view.today_plan_object is not None
                else None
            ),
        ),
        read_semantics="pit_asof",
    )
