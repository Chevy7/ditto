"""Multi-strategy StrategyPortfolio & cross-strategy netting HTTP routes."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Literal, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import (
    AppConflictError,
    AppError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.strategy.portfolio_service import (
    CreateStrategyPortfolioInput,
    JointCashSimulationInput,
    PortfolioMemberInput,
    StrategyPortfolioService,
    UpdateStrategyPortfolioInput,
)
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableEntityError,
)
from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.models.common import APIResponse, DeleteReceipt
from ditto_apps.models.strategy_portfolios import (
    CreateStrategyPortfolioRequest,
    GenerateNettedSignalsRequest,
    JointCashSimulationResponse,
    PortfolioMemberRequest,
    SimulateJointCashRequest,
    StrategyPortfolioAnalyticsResponse,
    StrategyPortfolioListResponse,
    StrategyPortfolioNettedSignalsResponse,
    StrategyPortfolioResponse,
    UpdateStrategyPortfolioRequest,
)

router = APIRouter(prefix="/strategy-portfolios", tags=["strategy-portfolios"])


def _raise_portfolio_error(exc: Exception) -> Never:
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    if isinstance(exc, AppConflictError):
        code = str(exc.details.get("code") or "STRATEGY_PORTFOLIO_CONFLICT")
        details = {k: v for k, v in exc.details.items() if k != "code"} or None
        raise ConflictError(str(exc), error_code=code, details=details) from exc
    if isinstance(exc, AppValidationError):
        raise UnprocessableEntityError(
            str(exc),
            error_code="STRATEGY_PORTFOLIO_INVALID",
        ) from exc
    raise UnprocessableEntityError(
        str(exc),
        error_code="STRATEGY_PORTFOLIO_ERROR",
    ) from exc


def _to_member_inputs(
    members: list[PortfolioMemberRequest],
) -> tuple[PortfolioMemberInput, ...]:
    return tuple(
        PortfolioMemberInput(
            strategy_id=m.strategy_id,
            fixed_weight=m.fixed_weight,
            enabled=m.enabled,
        )
        for m in members
    )


@router.get(
    "",
    response_model=APIResponse[StrategyPortfolioListResponse],
    operation_id="strategy_portfolios_list",
)
@inject
async def list_strategy_portfolios(
    service: Annotated[StrategyPortfolioService, FromComponent()],
    portfolio_status: Annotated[
        Literal["active", "paused", "archived"] | None, Query(alias="status")
    ] = None,
) -> APIResponse[StrategyPortfolioListResponse]:
    """List multi-strategy portfolios optionally filtered by lifecycle status."""
    views = await asyncio.to_thread(service.list_portfolios, status=portfolio_status)
    return APIResponse(
        read_semantics="latest_available",
        data=StrategyPortfolioListResponse(
            portfolios=tuple(StrategyPortfolioResponse.model_validate(v) for v in views)
        ),
    )


@router.post(
    "",
    response_model=APIResponse[StrategyPortfolioResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="strategy_portfolios_create",
)
@inject
async def create_strategy_portfolio(
    body: CreateStrategyPortfolioRequest,
    service: Annotated[StrategyPortfolioService, FromComponent()],
) -> APIResponse[StrategyPortfolioResponse]:
    """Create a 2-5 Active-strategy portfolio for unified netting."""
    try:
        view = await asyncio.to_thread(
            service.create_portfolio,
            CreateStrategyPortfolioInput(
                portfolio_id=body.portfolio_id,
                name=body.name,
                weighting_mode=body.weighting_mode,
                rebalance_sync_mode=body.rebalance_sync_mode,
                members=_to_member_inputs(body.members),
            ),
        )
    except AppError as exc:
        _raise_portfolio_error(exc)
    return APIResponse(
        data=StrategyPortfolioResponse.model_validate(view),
        read_semantics="latest_available",
    )


@router.get(
    "/{portfolio_id}",
    response_model=APIResponse[StrategyPortfolioResponse],
    operation_id="strategy_portfolios_get",
)
@inject
async def get_strategy_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=128)],
    service: Annotated[StrategyPortfolioService, FromComponent()],
) -> APIResponse[StrategyPortfolioResponse]:
    """Retrieve one multi-strategy portfolio with member metadata."""
    try:
        view = await asyncio.to_thread(service.get_portfolio, portfolio_id)
    except AppError as exc:
        _raise_portfolio_error(exc)
    return APIResponse(
        data=StrategyPortfolioResponse.model_validate(view),
        read_semantics="latest_available",
    )


@router.put(
    "/{portfolio_id}",
    response_model=APIResponse[StrategyPortfolioResponse],
    operation_id="strategy_portfolios_update",
)
@inject
async def update_strategy_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=128)],
    body: UpdateStrategyPortfolioRequest,
    service: Annotated[StrategyPortfolioService, FromComponent()],
) -> APIResponse[StrategyPortfolioResponse]:
    """Update a portfolio's weighting mode, sync mode, status, and members."""
    try:
        view = await asyncio.to_thread(
            service.update_portfolio,
            portfolio_id,
            UpdateStrategyPortfolioInput(
                name=body.name,
                weighting_mode=body.weighting_mode,
                rebalance_sync_mode=body.rebalance_sync_mode,
                status=body.status,
                members=_to_member_inputs(body.members),
            ),
        )
    except AppError as exc:
        _raise_portfolio_error(exc)
    return APIResponse(
        data=StrategyPortfolioResponse.model_validate(view),
        read_semantics="latest_available",
    )


@router.delete(
    "/{portfolio_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="strategy_portfolios_delete",
)
@inject
async def delete_strategy_portfolio(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=128)],
    service: Annotated[StrategyPortfolioService, FromComponent()],
) -> APIResponse[DeleteReceipt]:
    """Delete a multi-strategy portfolio and its member weights."""
    try:
        deleted = await asyncio.to_thread(service.delete_portfolio, portfolio_id)
    except AppError as exc:
        _raise_portfolio_error(exc)
    if not deleted:
        raise NotFoundError(f"StrategyPortfolio '{portfolio_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=portfolio_id))


@router.get(
    "/{portfolio_id}/analytics",
    response_model=APIResponse[StrategyPortfolioAnalyticsResponse],
    operation_id="strategy_portfolios_get_analytics",
)
@inject
async def get_strategy_portfolio_analytics(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=128)],
    service: Annotated[StrategyPortfolioService, FromComponent()],
    as_of_date: Annotated[date | None, Query()] = None,
    phase: Annotated[QueryPhase, Query()] = "POST_CLOSE",
    lookback_days: Annotated[int, Query(ge=5, le=500)] = 60,
    rolling_window: Annotated[int, Query(ge=2, le=120)] = 20,
) -> APIResponse[StrategyPortfolioAnalyticsResponse]:
    """Compute PIT-safe member weights, pairwise correlation matrix & combined NAV."""
    effective_as_of = (
        clock_daily_end_bound(as_of_date, phase) if as_of_date is not None else None
    )
    try:
        view = await asyncio.to_thread(
            service.get_analytics,
            portfolio_id,
            as_of_date=effective_as_of,
            lookback_days=lookback_days,
            rolling_window=rolling_window,
        )
    except AppError as exc:
        _raise_portfolio_error(exc)
    return APIResponse(
        data=StrategyPortfolioAnalyticsResponse.model_validate(view),
        read_semantics="pit_asof" if as_of_date is not None else "latest_available",
    )


@router.post(
    "/{portfolio_id}/netted-signals",
    response_model=APIResponse[StrategyPortfolioNettedSignalsResponse],
    operation_id="strategy_portfolios_netted_signals",
)
@inject
async def generate_strategy_portfolio_netted_signals(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=128)],
    body: GenerateNettedSignalsRequest,
    service: Annotated[StrategyPortfolioService, FromComponent()],
) -> APIResponse[StrategyPortfolioNettedSignalsResponse]:
    """Generate unified cross-strategy netted signal package & turnover savings."""
    try:
        view = await asyncio.to_thread(
            service.generate_netted_signals,
            portfolio_id,
            signal_date=body.signal_date,
            total_capital_cny=body.total_capital_cny,
            persist=body.persist,
        )
    except AppError as exc:
        _raise_portfolio_error(exc)
    return APIResponse(data=StrategyPortfolioNettedSignalsResponse.model_validate(view))


@router.post(
    "/{portfolio_id}/simulate-joint",
    response_model=APIResponse[JointCashSimulationResponse],
    operation_id="strategy_portfolios_simulate_joint",
)
@inject
async def simulate_strategy_portfolio_joint_cash(
    portfolio_id: Annotated[str, Path(min_length=1, max_length=128)],
    body: SimulateJointCashRequest,
    service: Annotated[StrategyPortfolioService, FromComponent()],
) -> APIResponse[JointCashSimulationResponse]:
    """Run joint-cash multi-strategy netting simulation with GC001/futures overlays."""
    try:
        res = await asyncio.to_thread(
            service.simulate_joint_cash_backtest,
            portfolio_id,
            JointCashSimulationInput(
                start_date=body.start_date,
                end_date=body.end_date,
                as_of_date=body.as_of_date,
                initial_cash_cny=body.initial_cash_cny,
                commission_rate=body.commission_rate,
                slippage_bps=body.slippage_bps,
                enable_gc001=body.enable_gc001,
                gc001_default_annual_rate=body.gc001_default_annual_rate,
                hedge_product=body.hedge_product,
                target_beta=body.target_beta,
                futures_margin_ratio=body.futures_margin_ratio,
            ),
        )
    except AppError as exc:
        _raise_portfolio_error(exc)
    return APIResponse(data=JointCashSimulationResponse.model_validate(res))
