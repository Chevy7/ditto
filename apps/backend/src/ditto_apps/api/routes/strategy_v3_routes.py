"""5-block StrategySpecV3 Studio & lifecycle routes (/api/v1/strategies/v3/specs/*)."""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import (
    AppConflictError,
    AppError,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    FastScreenOutput,
    TearsheetAnalyticsView,
    WalkForwardOutput,
)
from ditto_application.processes.strategy_v3.inputs import (
    AllocationRebalanceInput,
    AlphaFactorInput,
    AlphaRankingInput,
    ExecutionAssumptionsInput,
    FullBacktestV3Request,
    RegimeExitInput,
    StrategyV3CreateInput,
    StrategyV3UpdateInput,
    UniverseMaskInput,
)
from ditto_application.processes.strategy_v3.service import StrategyV3Service
from fastapi import APIRouter, Path, Query, status

from ditto_apps.api.errors import (
    ConflictError,
    NotFoundError,
    UnprocessableEntityError,
)
from ditto_apps.api.routes._factor_common import raise_factor_validation_error
from ditto_apps.models.backtest_dual_speed import (
    CapacityCurvePointResponse,
    CapacityCurveResponse,
    DeflatedSharpeResponse,
    DrawdownAnatomyResponse,
    FastScreenResponse,
    MonthlyReturnRowResponse,
    RegimePerformanceRowResponse,
    RollingMetricPointResponse,
    TearsheetAnalyticsResponse,
    WalkForwardFoldResponse,
    WalkForwardResponse,
)
from ditto_apps.models.common import APIResponse
from ditto_apps.models.strategy_v3 import (
    ActivateStrategyV3Body,
    AllocationRebalanceBlockBody,
    AlphaRankingBlockBody,
    CloneStrategyV3Body,
    CreateStrategyV3Body,
    ExecutionAssumptionsBlockBody,
    RegimeExitBlockBody,
    RunStrategyV3FastScreenBody,
    RunStrategyV3FullBacktestBody,
    SpecFieldDiffResponse,
    StrategyV3DiffResponse,
    StrategyV3FullBacktestResponse,
    StrategyV3ListResponse,
    StrategyV3Response,
    UniverseMaskBlockBody,
    UpdateStrategyV3Body,
)

router = APIRouter(prefix="/strategies/v3/specs", tags=["strategies"])


def _raise_strategy_error(exc: Exception) -> Never:
    if isinstance(exc, AppValidationError):
        raise_factor_validation_error(exc)
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    if isinstance(exc, AppConflictError):
        raise ConflictError(str(exc), error_code="STRATEGY_V3_CONFLICT") from exc
    raise UnprocessableEntityError(
        str(exc),
        error_code="STRATEGY_V3_INVALID",
    ) from exc


def _to_universe(body: UniverseMaskBlockBody) -> UniverseMaskInput:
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


def _to_alpha(body: AlphaRankingBlockBody) -> AlphaRankingInput:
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


def _to_regime(body: RegimeExitBlockBody) -> RegimeExitInput:
    return RegimeExitInput(
        macro_regime_filter=body.macro_regime_filter,
        breadth_min_pct=body.breadth_min_pct,
        trailing_stop_pct=body.trailing_stop_pct,
        april_small_cap_empty=body.april_small_cap_empty,
        benchmark_ma_window=body.benchmark_ma_window,
    )


def _to_allocation(body: AllocationRebalanceBlockBody) -> AllocationRebalanceInput:
    return AllocationRebalanceInput(
        allocation_method=body.allocation_method,
        rebalance_freq=body.rebalance_freq,
        rebalance_interval_days=body.rebalance_interval_days,
        cash_target=body.cash_target,
        max_single_weight=body.max_single_weight,
        min_weight=body.min_weight,
        enter_rank=body.enter_rank,
        exit_rank=body.exit_rank,
    )


def _to_execution(body: ExecutionAssumptionsBlockBody) -> ExecutionAssumptionsInput:
    return ExecutionAssumptionsInput(
        price_mode=body.price_mode,
        commission_rate=body.commission_rate,
        stamp_duty_rate=body.stamp_duty_rate,
        transfer_fee_rate=body.transfer_fee_rate,
        base_slippage_bps=body.base_slippage_bps,
        impact_model=body.impact_model,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
    )


def _to_tearsheet(ts: TearsheetAnalyticsView) -> TearsheetAnalyticsResponse:
    return TearsheetAnalyticsResponse(
        top_drawdowns=[
            DrawdownAnatomyResponse.model_validate(d) for d in ts.top_drawdowns
        ],
        monthly_returns=[
            MonthlyReturnRowResponse(
                year=m.year,
                months={str(k): v for k, v in m.months.items()},
                ytd_pct=m.ytd_pct,
            )
            for m in ts.monthly_returns
        ],
        rolling_metrics=[
            RollingMetricPointResponse.model_validate(r) for r in ts.rolling_metrics
        ],
        regime_performance=[
            RegimePerformanceRowResponse.model_validate(g)
            for g in ts.regime_performance
        ],
        capacity_curve=[
            CapacityCurvePointResponse.model_validate(c) for c in ts.capacity_curve
        ],
    )


def _to_fast_screen_response(out: FastScreenOutput) -> FastScreenResponse:
    res = out.result
    return FastScreenResponse(
        strategy_family=out.strategy_family,
        trial_count=out.trial_count,
        elapsed_ms=out.elapsed_ms,
        total_return_pct=res.total_return * 100.0,
        annual_return_pct=res.annual_return * 100.0,
        annual_volatility_pct=res.annual_volatility * 100.0,
        sharpe=res.sharpe,
        calmar=res.calmar,
        max_drawdown_pct=res.max_drawdown * 100.0,
        total_turnover=res.total_turnover,
        total_fees=res.total_fees,
        total_slippage=res.total_slippage,
        cost_drag_pct=res.cost_drag_pct,
        adv_capped_orders=res.adv_capped_orders,
        blocked_orders=res.blocked_buys + res.blocked_sells,
        nav_series=list(zip(res.dates, res.nav, strict=True)),
        dsr=DeflatedSharpeResponse.model_validate(out.dsr),
        tearsheet=_to_tearsheet(out.tearsheet),
    )


def _to_walk_forward_response(out: WalkForwardOutput) -> WalkForwardResponse:
    s = out.summary
    return WalkForwardResponse(
        folds=tuple(
            WalkForwardFoldResponse(
                fold_index=f.fold_index,
                train_start=f.train_start,
                train_end=f.train_end,
                test_start=f.test_start,
                test_end=f.test_end,
                in_sample_sharpe=f.in_sample_sharpe,
                out_of_sample_sharpe=f.out_of_sample_sharpe,
                out_of_sample_annual_return_pct=f.out_of_sample_annual_return_pct,
                out_of_sample_max_drawdown_pct=f.out_of_sample_max_drawdown_pct,
                best_params=dict(f.best_params),
            )
            for f in s.folds
        ),
        oos_sharpe_mean=s.oos_sharpe_mean,
        oos_sharpe_median=s.oos_sharpe_median,
        oos_positive_fold_ratio=s.oos_positive_fold_ratio,
        is_oos_sharpe_ratio=s.is_oos_sharpe_ratio,
        combined_oos_return_pct=s.combined_oos_return_pct,
        combined_oos_sharpe=s.combined_oos_sharpe,
        dsr=DeflatedSharpeResponse.model_validate(out.dsr),
        elapsed_ms=out.elapsed_ms,
    )


@router.get(
    "",
    response_model=APIResponse[StrategyV3ListResponse],
    operation_id="strategies_v3_list",
)
@inject
async def list_strategies_v3(
    service: Annotated[StrategyV3Service, FromComponent()],
    state: Annotated[Literal["draft", "active", "archived"] | None, Query()] = None,
) -> APIResponse[StrategyV3ListResponse]:
    """List latest StrategySpecV3 records optionally filtered by lifecycle state."""
    items = await asyncio.to_thread(service.list_strategies, state=state)
    return APIResponse(
        data=StrategyV3ListResponse(
            strategies=tuple(StrategyV3Response.model_validate(s) for s in items)
        )
    )


@router.post(
    "",
    response_model=APIResponse[StrategyV3Response],
    status_code=status.HTTP_201_CREATED,
    operation_id="strategies_v3_create",
)
@inject
async def create_strategy_v3(
    body: CreateStrategyV3Body,
    service: Annotated[StrategyV3Service, FromComponent()],
) -> APIResponse[StrategyV3Response]:
    """Create a fresh version-1 Draft 5-block StrategySpecV3."""
    try:
        created = await asyncio.to_thread(
            service.create_from_input,
            StrategyV3CreateInput(
                strategy_id=body.strategy_id,
                name=body.name,
                description=body.description,
                universe=_to_universe(body.universe),
                alpha=_to_alpha(body.alpha),
                regime=_to_regime(body.regime) if body.regime is not None else None,
                allocation=(
                    _to_allocation(body.allocation)
                    if body.allocation is not None
                    else None
                ),
                execution=(
                    _to_execution(body.execution)
                    if body.execution is not None
                    else None
                ),
                auto_follow_paper=body.auto_follow_paper,
                paper_price_mode=body.paper_price_mode,
                source_screener_id=body.source_screener_id,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(data=StrategyV3Response.model_validate(created))


@router.get(
    "/{strategy_id}",
    response_model=APIResponse[StrategyV3Response],
    operation_id="strategies_v3_get",
)
@inject
async def get_strategy_v3(
    strategy_id: Annotated[str, Path(min_length=1)],
    service: Annotated[StrategyV3Service, FromComponent()],
    version: Annotated[int | None, Query(ge=1)] = None,
) -> APIResponse[StrategyV3Response]:
    """Read one exact 5-block StrategySpecV3 (latest or specific version)."""
    try:
        spec = await asyncio.to_thread(
            service.get_strategy, strategy_id, version=version
        )
    except (AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(data=StrategyV3Response.model_validate(spec))


@router.put(
    "/{strategy_id}",
    response_model=APIResponse[StrategyV3Response],
    operation_id="strategies_v3_update",
)
@inject
async def update_strategy_v3(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: UpdateStrategyV3Body,
    service: Annotated[StrategyV3Service, FromComponent()],
) -> APIResponse[StrategyV3Response]:
    """Update a Draft 5-block StrategySpecV3 in place (rejects Active/Archived)."""
    try:
        updated = await asyncio.to_thread(
            service.update_from_input,
            strategy_id,
            StrategyV3UpdateInput(
                name=body.name,
                description=body.description,
                universe=(
                    _to_universe(body.universe) if body.universe is not None else None
                ),
                alpha=_to_alpha(body.alpha) if body.alpha is not None else None,
                regime=_to_regime(body.regime) if body.regime is not None else None,
                allocation=(
                    _to_allocation(body.allocation)
                    if body.allocation is not None
                    else None
                ),
                execution=(
                    _to_execution(body.execution)
                    if body.execution is not None
                    else None
                ),
                auto_follow_paper=body.auto_follow_paper,
                paper_price_mode=body.paper_price_mode,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(data=StrategyV3Response.model_validate(updated))


@router.get(
    "/{strategy_id}/diff",
    response_model=APIResponse[StrategyV3DiffResponse],
    operation_id="strategies_v3_diff",
)
@inject
async def diff_strategy_v3(
    strategy_id: Annotated[str, Path(min_length=1)],
    service: Annotated[StrategyV3Service, FromComponent()],
    version: Annotated[int | None, Query(ge=1)] = None,
) -> APIResponse[StrategyV3DiffResponse]:
    """Compute field-level diff of a StrategySpecV3 relative to its parent version."""
    try:
        current, parent, diffs = await asyncio.to_thread(
            service.diff_from_parent, strategy_id, version=version
        )
    except (AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(
        data=StrategyV3DiffResponse(
            strategy_id=current.strategy_id,
            version=current.version,
            spec_hash=current.spec_hash,
            parent_version=parent.version if parent is not None else None,
            parent_spec_hash=parent.spec_hash if parent is not None else None,
            diffs=tuple(SpecFieldDiffResponse.model_validate(d) for d in diffs),
        )
    )


@router.post(
    "/{strategy_id}/activate",
    response_model=APIResponse[StrategyV3Response],
    operation_id="strategies_v3_activate",
)
@inject
async def activate_strategy_v3(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: ActivateStrategyV3Body,
    service: Annotated[StrategyV3Service, FromComponent()],
) -> APIResponse[StrategyV3Response]:
    """Transition Draft -> Active (idempotent on Active; rejects Archived)."""
    try:
        activated = await asyncio.to_thread(
            service.activate,
            strategy_id,
            auto_follow_paper=body.auto_follow_paper,
            paper_price_mode=body.paper_price_mode,
        )
    except (AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(data=StrategyV3Response.model_validate(activated))


@router.post(
    "/{strategy_id}/archive",
    response_model=APIResponse[StrategyV3Response],
    operation_id="strategies_v3_archive",
)
@inject
async def archive_strategy_v3(
    strategy_id: Annotated[str, Path(min_length=1)],
    service: Annotated[StrategyV3Service, FromComponent()],
) -> APIResponse[StrategyV3Response]:
    """Transition Draft or Active -> Archived."""
    try:
        archived = await asyncio.to_thread(service.archive, strategy_id)
    except (AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(data=StrategyV3Response.model_validate(archived))


@router.post(
    "/{strategy_id}/clone",
    response_model=APIResponse[StrategyV3Response],
    status_code=status.HTTP_201_CREATED,
    operation_id="strategies_v3_clone",
)
@inject
async def clone_strategy_v3(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: CloneStrategyV3Body,
    service: Annotated[StrategyV3Service, FromComponent()],
) -> APIResponse[StrategyV3Response]:
    """Clone any StrategySpecV3 state into a fresh Draft version."""
    try:
        cloned = await asyncio.to_thread(
            service.clone,
            strategy_id,
            new_strategy_id=body.new_strategy_id,
            new_name=body.new_name,
        )
    except (AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(data=StrategyV3Response.model_validate(cloned))


@router.post(
    "/{strategy_id}/fast-screen",
    response_model=APIResponse[FastScreenResponse],
    operation_id="strategies_v3_fast_screen",
)
@inject
async def fast_screen_strategy_v3(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: RunStrategyV3FastScreenBody,
    service: Annotated[StrategyV3Service, FromComponent()],
) -> APIResponse[FastScreenResponse]:
    """Run Track 1 vectorized fast-screen directly from a saved StrategySpecV3."""
    if body.end_date < body.start_date:
        raise UnprocessableEntityError(
            "end_date cannot precede start_date",
            error_code="STRATEGY_V3_INVALID",
        )
    try:
        out = await asyncio.to_thread(
            service.run_fast_screen,
            strategy_id,
            start_date=body.start_date,
            end_date=body.end_date,
            as_of_date=body.as_of_date,
            initial_cash=body.initial_cash,
            record_trial=body.record_trial,
        )
    except (AppValidationError, AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(data=_to_fast_screen_response(out), read_semantics="pit_asof")


@router.post(
    "/{strategy_id}/full-backtest",
    response_model=APIResponse[StrategyV3FullBacktestResponse],
    operation_id="strategies_v3_full_backtest",
)
@inject
async def full_backtest_strategy_v3(
    strategy_id: Annotated[str, Path(min_length=1)],
    body: RunStrategyV3FullBacktestBody,
    service: Annotated[StrategyV3Service, FromComponent()],
) -> APIResponse[StrategyV3FullBacktestResponse]:
    """Run Track-2 full backtest validation (impact + ADV + Buffer + WF + Capacity)."""
    if body.end_date < body.start_date:
        raise UnprocessableEntityError(
            "end_date cannot precede start_date",
            error_code="STRATEGY_V3_INVALID",
        )
    try:
        out = await asyncio.to_thread(
            service.run_full_backtest,
            strategy_id,
            FullBacktestV3Request(
                start_date=body.start_date,
                end_date=body.end_date,
                as_of_date=body.as_of_date,
                initial_cash=body.initial_cash,
                include_walk_forward=body.include_walk_forward,
                include_capacity_curve=body.include_capacity_curve,
                capital_tiers=tuple(float(x) for x in body.capital_tiers),
            ),
        )
    except (AppValidationError, AppError, ValueError) as exc:
        _raise_strategy_error(exc)
    return APIResponse(
        data=StrategyV3FullBacktestResponse(
            strategy_id=out.strategy_id,
            strategy_version=out.strategy_version,
            spec_hash=out.spec_hash,
            screen=_to_fast_screen_response(out.screen),
            walk_forward=(
                _to_walk_forward_response(out.walk_forward)
                if out.walk_forward is not None
                else None
            ),
            capacity=(
                CapacityCurveResponse(
                    points=tuple(
                        CapacityCurvePointResponse.model_validate(p)
                        for p in out.capacity.points
                    ),
                    elapsed_ms=out.capacity.elapsed_ms,
                )
                if out.capacity is not None
                else None
            ),
        ),
        read_semantics="pit_asof",
    )
