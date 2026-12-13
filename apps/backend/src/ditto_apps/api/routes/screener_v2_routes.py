"""Screener v2 routes reusing StrategySpecV3 Block 1+2 (/api/v1/markets/screener/*)."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.strategy_v3.inputs import (
    AlphaFactorInput,
    AlphaRankingInput,
    ScreenerFilterRuleInput,
    ScreenerSpecInput,
    UniverseMaskInput,
)
from ditto_application.processes.strategy_v3.service import ScreenerV2Service
from fastapi import APIRouter, Query, status

from ditto_apps.api.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableEntityError,
)
from ditto_apps.api.routes._factor_common import raise_factor_validation_error
from ditto_apps.models.common import APIResponse
from ditto_apps.models.strategy_v3 import (
    AlphaRankingBlockBody,
    RunScreenerV2Body,
    ScreenerChangeListResponse,
    ScreenerRunSnapshotResponse,
    ScreenerSpecBody,
    ScreenerSpecResponse,
    ScreenerToStrategyDraftBody,
    ScreenerWatchedListResponse,
    StrategyV3Response,
    UniverseMaskBlockBody,
    UpsertWatchedScreenerBody,
)

router = APIRouter(prefix="/markets/screener", tags=["markets"])


def _raise_screener_error(exc: Exception) -> Never:
    if isinstance(exc, AppValidationError):
        raise_factor_validation_error(exc)
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    if isinstance(exc, AppConflictError):
        raise ConflictError(str(exc), error_code="SCREENER_V2_CONFLICT") from exc
    raise UnprocessableEntityError(
        str(exc),
        error_code="SCREENER_V2_INVALID",
    ) from exc


def _to_universe_input(body: UniverseMaskBlockBody) -> UniverseMaskInput:
    return UniverseMaskInput(
        asset_class=body.asset_class,
        universe_id=body.universe_id,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        exclude_st=body.exclude_st,
        exclude_suspended=body.exclude_suspended,
        min_listing_days=body.min_listing_days,
        exclude_one_word_limit=body.exclude_one_word_limit,
        allowed_boards=(
            tuple(body.allowed_boards) if body.allowed_boards is not None else None
        ),
        min_adv_20d=body.min_adv_20d,
        exclude_recent_unlock_30d=body.exclude_recent_unlock_30d,
        exclude_recent_holder_reduce_30d=body.exclude_recent_holder_reduce_30d,
        exclude_recent_earnings_loss_30d=body.exclude_recent_earnings_loss_30d,
        min_market_cap=body.min_market_cap,
        max_market_cap=body.max_market_cap,
    )


def _to_alpha_input(body: AlphaRankingBlockBody) -> AlphaRankingInput:
    return AlphaRankingInput(
        factors=tuple(
            AlphaFactorInput(
                name=f.name,
                expression=f.expression,
                weight=f.weight,
                direction=f.direction,
            )
            for f in body.factors
        ),
        composite_expression=body.composite_expression,
        combine_method=body.combine_method,
        holding_period=body.holding_period,
        winsorize_mad=body.winsorize_mad,
        standardize=body.standardize,
        neutralize_industry=body.neutralize_industry,
        neutralize_size=body.neutralize_size,
        top_k=body.top_k,
    )


def _to_screener_input(body: ScreenerSpecBody) -> ScreenerSpecInput:
    return ScreenerSpecInput(
        screener_id=body.screener_id,
        name=body.name,
        description=body.description,
        universe=_to_universe_input(body.universe),
        alpha=_to_alpha_input(body.alpha),
        filter_rules=tuple(
            ScreenerFilterRuleInput(
                column=r.column,
                operator=r.operator,
                threshold=r.threshold,
                label=r.label,
            )
            for r in body.filter_rules
        ),
    )


@router.post(
    "/run",
    response_model=APIResponse[ScreenerRunSnapshotResponse],
    operation_id="markets_screener_run",
)
@inject
async def run_screener_v2(
    body: RunScreenerV2Body,
    service: Annotated[ScreenerV2Service, FromComponent()],
) -> APIResponse[ScreenerRunSnapshotResponse]:
    """Execute Block 1+2 Screener v2 under an explicit PIT QueryClock."""
    try:
        snapshot = await asyncio.to_thread(
            service.run_screener_from_input,
            data=_to_screener_input(body.spec),
            as_of_date=body.as_of_date,
            phase=body.phase,
            save_run=body.save_run,
        )
    except (AppValidationError, AppCommandError, AppError, ValueError) as exc:
        _raise_screener_error(exc)
    return APIResponse(
        data=ScreenerRunSnapshotResponse.model_validate(snapshot),
        read_semantics="pit_asof",
    )


@router.get(
    "/changes",
    response_model=APIResponse[ScreenerChangeListResponse],
    operation_id="markets_screener_get_changes",
)
@inject
async def get_screener_daily_changes(
    observation_date: Annotated[date, Query(description="收盘观察日 (YYYY-MM-DD)")],
    service: Annotated[ScreenerV2Service, FromComponent()],
    screener_id: Annotated[list[str] | None, Query()] = None,
) -> APIResponse[ScreenerChangeListResponse]:
    """Return multi-screener aggregated Added/Exited daily change list."""
    try:
        change_list = await asyncio.to_thread(
            service.get_daily_changes,
            observation_date=observation_date,
            screener_ids=tuple(screener_id) if screener_id is not None else None,
        )
    except (AppError, ValueError) as exc:
        _raise_screener_error(exc)
    return APIResponse(
        data=ScreenerChangeListResponse.model_validate(change_list),
        read_semantics="pit_asof",
    )


@router.post(
    "/to-strategy-draft",
    response_model=APIResponse[StrategyV3Response],
    status_code=status.HTTP_201_CREATED,
    operation_id="markets_screener_to_strategy_draft",
)
@inject
async def screener_to_strategy_draft(
    body: ScreenerToStrategyDraftBody,
    service: Annotated[ScreenerV2Service, FromComponent()],
) -> APIResponse[StrategyV3Response]:
    """Losslessly convert Screener v2 Block 1+2 into a saved StrategySpecV3 Draft."""
    try:
        draft = await asyncio.to_thread(
            service.to_strategy_draft_from_input,
            data=_to_screener_input(body.spec),
            strategy_id=body.strategy_id,
            name=body.name,
            description=body.description,
        )
    except (AppError, ValueError) as exc:
        _raise_screener_error(exc)
    return APIResponse(data=StrategyV3Response.model_validate(draft))


@router.get(
    "/watched",
    response_model=APIResponse[ScreenerWatchedListResponse],
    operation_id="markets_screener_list_watched",
)
@inject
async def list_watched_screeners(
    service: Annotated[ScreenerV2Service, FromComponent()],
    enabled_only: Annotated[bool, Query()] = True,
) -> APIResponse[ScreenerWatchedListResponse]:
    """List daily post-close watched screeners."""
    specs = await asyncio.to_thread(
        service.list_watched_filters, enabled_only=enabled_only
    )
    return APIResponse(
        data=ScreenerWatchedListResponse(
            screeners=tuple(ScreenerSpecResponse.model_validate(s) for s in specs)
        )
    )


@router.post(
    "/watched",
    response_model=APIResponse[ScreenerSpecResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="markets_screener_upsert_watched",
)
@inject
async def upsert_watched_screener(
    body: UpsertWatchedScreenerBody,
    service: Annotated[ScreenerV2Service, FromComponent()],
) -> APIResponse[ScreenerSpecResponse]:
    """Register or update a daily post-close watched screener."""
    try:
        saved = await asyncio.to_thread(
            service.upsert_watched_filter_from_input,
            _to_screener_input(body.spec),
            enabled=body.enabled,
        )
    except (AppError, ValueError) as exc:
        _raise_screener_error(exc)
    return APIResponse(data=ScreenerSpecResponse.model_validate(saved))
