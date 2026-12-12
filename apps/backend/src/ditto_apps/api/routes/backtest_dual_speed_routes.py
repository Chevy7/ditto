"""Dual-speed backtest & validation HTTP routes (/api/v1/backtests/*)."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppError, AppValidationError
from ditto_application.factor_engine.pipeline import PreprocessConfig
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_application.processes.execution.dual_speed_backtest import (
    CapacityCurveRequest,
    DualSpeedBacktestService,
    DualSpeedScreenConfig,
    FastScreenRequest,
    ParameterSweepRequest,
    TearsheetAnalyticsView,
    WalkForwardRequest,
)
from ditto_kernel.query_clock import QueryClock
from fastapi import APIRouter

from ditto_apps.api.errors import UnprocessableEntityError, raise_business_error
from ditto_apps.models.backtest_dual_speed import (
    CapacityCurvePointResponse,
    CapacityCurveRequestBody,
    CapacityCurveResponse,
    ClassicBacktestRecipeResponse,
    CscvPboResponse,
    DeflatedSharpeResponse,
    DrawdownAnatomyResponse,
    FastScreenRequestBody,
    FastScreenResponse,
    MonthlyReturnRowResponse,
    ParameterSweepCellResponse,
    ParameterSweepRequestBody,
    ParameterSweepResponse,
    RegimePerformanceRowResponse,
    RollingMetricPointResponse,
    TearsheetAnalyticsResponse,
    WalkForwardFoldResponse,
    WalkForwardRequestBody,
    WalkForwardResponse,
)
from ditto_apps.models.common import APIResponse
from ditto_apps.models.factor_lab import (
    FactorMaskConfigRequest,
    FactorPreprocessConfigRequest,
)

router = APIRouter(prefix="/backtests", tags=["backtests"])


def _to_mask(req: FactorMaskConfigRequest) -> TradableMaskConfig:
    return TradableMaskConfig(
        exclude_st=req.exclude_st,
        exclude_suspended=req.exclude_suspended,
        min_listing_days=req.min_listing_days,
        exclude_one_word_limit=req.exclude_one_word_limit,
        allowed_boards=req.allowed_boards,
        min_adv_20d=req.min_adv_20d,
        exclude_recent_unlock_30d=req.exclude_recent_unlock_30d,
        exclude_recent_holder_reduce_30d=req.exclude_recent_holder_reduce_30d,
        exclude_recent_earnings_loss_30d=req.exclude_recent_earnings_loss_30d,
    )


def _to_preprocess(req: FactorPreprocessConfigRequest) -> PreprocessConfig:
    return PreprocessConfig(
        winsorize_mad=req.winsorize_mad,
        mad_multiplier=req.mad_multiplier,
        fill_industry_median=req.fill_industry_median,
        neutralize_industry_size=req.neutralize_industry_size,
        standardize=req.standardize,
    )


def _to_tearsheet_response(
    ts: TearsheetAnalyticsView,
) -> TearsheetAnalyticsResponse:
    return TearsheetAnalyticsResponse(
        top_drawdowns=tuple(
            DrawdownAnatomyResponse.model_validate(d) for d in ts.top_drawdowns
        ),
        monthly_returns=tuple(
            MonthlyReturnRowResponse(
                year=m.year,
                months={str(k): v for k, v in m.months.items()},
                ytd_pct=m.ytd_pct,
            )
            for m in ts.monthly_returns
        ),
        rolling_metrics=tuple(
            RollingMetricPointResponse.model_validate(r) for r in ts.rolling_metrics
        ),
        regime_performance=tuple(
            RegimePerformanceRowResponse.model_validate(g)
            for g in ts.regime_performance
        ),
        capacity_curve=tuple(
            CapacityCurvePointResponse.model_validate(c) for c in ts.capacity_curve
        ),
    )


@router.get(
    "/recipes",
    response_model=APIResponse[tuple[ClassicBacktestRecipeResponse, ...]],
    operation_id="backtests_list_classic_recipes",
)
@inject
async def list_classic_recipes(
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[tuple[ClassicBacktestRecipeResponse, ...]]:
    """Return built-in classic A-share & ETF backtest recipes."""
    recipes = await asyncio.to_thread(service.list_recipes)
    return APIResponse(
        data=tuple(ClassicBacktestRecipeResponse.model_validate(r) for r in recipes)
    )


@router.post(
    "/fast-screen",
    response_model=APIResponse[FastScreenResponse],
    operation_id="backtests_run_fast_screen",
)
@inject
async def run_fast_screen(
    body: FastScreenRequestBody,
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[FastScreenResponse]:
    """Run Track 1 vectorized fast-screen (<3s 10y full market) with DSR & tearsheet."""
    if body.start_date > body.end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    clock = QueryClock.post_close(body.as_of_date or body.end_date)
    cfg = DualSpeedScreenConfig(
        initial_cash=body.initial_cash,
        rebalance_freq=body.rebalance_freq,
        rebalance_interval_days=body.rebalance_interval_days,
        price_mode=body.price_mode,
        top_k=body.top_k,
        commission_rate=body.commission_rate,
        stamp_duty_rate=body.stamp_duty_rate,
        transfer_fee_rate=body.transfer_fee_rate,
        base_slippage_bps=body.base_slippage_bps,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
        is_etf=(body.asset_class == "etf"),
    )
    req = FastScreenRequest(
        expression=body.expression,
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        asset_class=body.asset_class,
        strategy_family=body.strategy_family,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        mask=_to_mask(body.mask),
        preprocess=_to_preprocess(body.preprocess),
        config=cfg,
        record_trial=body.record_trial,
    )
    try:
        out = await asyncio.to_thread(service.run_fast_screen, req)
    except AppValidationError as exc:
        raise UnprocessableEntityError(
            str(exc), error_code="FACTOR_EXPRESSION_COMPILE_ERROR"
        ) from exc
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    res = out.result
    return APIResponse(
        data=FastScreenResponse(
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
            tearsheet=_to_tearsheet_response(out.tearsheet),
        )
    )


@router.post(
    "/parameter-sweep",
    response_model=APIResponse[ParameterSweepResponse],
    operation_id="backtests_run_parameter_sweep",
)
@inject
async def run_parameter_sweep(
    body: ParameterSweepRequestBody,
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[ParameterSweepResponse]:
    """Run Track 1 2D parameter plateau heatmap with cumulative DSR & CSCV PBO."""
    if body.start_date > body.end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    clock = QueryClock.post_close(body.as_of_date or body.end_date)
    cfg = DualSpeedScreenConfig(
        initial_cash=body.initial_cash,
        rebalance_freq=body.rebalance_freq,
        price_mode=body.price_mode,
        top_k=body.top_k,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
        is_etf=(body.asset_class == "etf"),
    )
    req = ParameterSweepRequest(
        expression_template=body.expression_template,
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        param_x_name=body.param_x_name,
        param_x_values=tuple(body.param_x_values),
        param_y_name=body.param_y_name,
        param_y_values=tuple(body.param_y_values),
        asset_class=body.asset_class,
        strategy_family=body.strategy_family,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        mask=_to_mask(body.mask),
        preprocess=_to_preprocess(body.preprocess),
        base_config=cfg,
        record_trials=body.record_trials,
    )
    try:
        out = await asyncio.to_thread(service.run_parameter_sweep, req)
    except AppValidationError as exc:
        raise UnprocessableEntityError(
            str(exc), error_code="FACTOR_EXPRESSION_COMPILE_ERROR"
        ) from exc
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    sw = out.sweep
    nx = len(sw.x_axis.values)
    ny = len(sw.y_axis.values)
    grid_rows: list[list[float]] = [[0.0] * nx for _ in range(ny)]
    for cell in sw.cells:
        grid_rows[cell.y_index][cell.x_index] = cell.sharpe
    return APIResponse(
        data=ParameterSweepResponse(
            strategy_family=out.strategy_family,
            trial_count=out.trial_count,
            param_x_name=sw.x_axis.name,
            param_x_values=sw.x_axis.values,
            param_y_name=sw.y_axis.name,
            param_y_values=sw.y_axis.values,
            cells=tuple(
                ParameterSweepCellResponse(
                    x_index=c.x_index,
                    y_index=c.y_index,
                    param_x=c.x_value,
                    param_y=c.y_value,
                    sharpe=c.sharpe,
                    annual_return_pct=c.annual_return * 100.0,
                    max_drawdown_pct=c.max_drawdown * 100.0,
                    calmar=c.calmar,
                    total_turnover=c.total_turnover,
                    nav_preview=list(c.nav_preview),
                )
                for c in sw.cells
            ),
            sharpe_grid=tuple(tuple(row) for row in grid_rows),
            plateau_smoothness_score=sw.plateau_smoothness_score,
            best_x_index=sw.best_cell.x_index if sw.best_cell is not None else None,
            best_y_index=sw.best_cell.y_index if sw.best_cell is not None else None,
            elapsed_ms=sw.elapsed_ms,
            dsr=(
                DeflatedSharpeResponse.model_validate(out.dsr)
                if out.dsr is not None
                else None
            ),
            pbo=(
                CscvPboResponse.model_validate(out.pbo) if out.pbo is not None else None
            ),
        )
    )


@router.post(
    "/walk-forward",
    response_model=APIResponse[WalkForwardResponse],
    operation_id="backtests_run_walk_forward",
)
@inject
async def run_walk_forward(
    body: WalkForwardRequestBody,
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[WalkForwardResponse]:
    """Run flexible Walk-Forward validation with Purge & Embargo."""
    if body.start_date > body.end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    clock = QueryClock.post_close(body.as_of_date or body.end_date)
    cfg = DualSpeedScreenConfig(
        initial_cash=body.initial_cash,
        rebalance_freq=body.rebalance_freq,
        price_mode=body.price_mode,
        top_k=body.top_k,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
        is_etf=(body.asset_class == "etf"),
    )
    req = WalkForwardRequest(
        expression_template=body.expression_template,
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        param_name=body.param_name,
        param_values=tuple(body.param_values),
        asset_class=body.asset_class,
        strategy_family=body.strategy_family,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        train_days=body.train_days,
        test_days=body.test_days,
        step_days=body.step_days,
        purge_days=body.purge_days,
        embargo_days=body.embargo_days,
        expanding=body.expanding,
        mask=_to_mask(body.mask),
        preprocess=_to_preprocess(body.preprocess),
        base_config=cfg,
    )
    try:
        out = await asyncio.to_thread(service.run_walk_forward, req)
    except AppValidationError as exc:
        raise UnprocessableEntityError(
            str(exc), error_code="FACTOR_EXPRESSION_COMPILE_ERROR"
        ) from exc
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    s = out.summary
    return APIResponse(
        data=WalkForwardResponse(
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
    )


@router.post(
    "/capacity-curve",
    response_model=APIResponse[CapacityCurveResponse],
    operation_id="backtests_compute_capacity_curve",
)
@inject
async def compute_capacity_curve_route(
    body: CapacityCurveRequestBody,
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[CapacityCurveResponse]:
    """Compute strategy capacity curve across capital tiers (e.g. 500k/5M/20M CNY)."""
    if body.start_date > body.end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    clock = QueryClock.post_close(body.as_of_date or body.end_date)
    cfg = DualSpeedScreenConfig(
        rebalance_freq=body.rebalance_freq,
        price_mode=body.price_mode,
        top_k=body.top_k,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
        is_etf=(body.asset_class == "etf"),
    )
    req = CapacityCurveRequest(
        expression=body.expression,
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        asset_class=body.asset_class,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        capital_levels=tuple(float(x) for x in body.capital_levels),
        mask=_to_mask(body.mask),
        preprocess=_to_preprocess(body.preprocess),
        base_config=cfg,
    )
    try:
        out = await asyncio.to_thread(service.run_capacity_curve, req)
    except AppValidationError as exc:
        raise UnprocessableEntityError(
            str(exc), error_code="FACTOR_EXPRESSION_COMPILE_ERROR"
        ) from exc
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    return APIResponse(
        data=CapacityCurveResponse(
            points=tuple(
                CapacityCurvePointResponse.model_validate(p) for p in out.points
            ),
            elapsed_ms=out.elapsed_ms,
        )
    )
