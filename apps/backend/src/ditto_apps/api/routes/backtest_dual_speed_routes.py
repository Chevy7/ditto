"""Dual-speed backtest & validation HTTP routes (/api/v1/backtests/*)."""

from __future__ import annotations

import asyncio
import contextlib
import threading
from collections.abc import Callable
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppError, AppValidationError
from ditto_application.processes.execution.dual_speed_backtest import (
    CapacityCurveRequest as AppCapacityCurveRequest,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
    DualSpeedScreenConfig,
    TearsheetAnalyticsView,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    FastScreenRequest as AppFastScreenRequest,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    ParameterSweepRequest as AppParameterSweepRequest,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    WalkForwardRequest as AppWalkForwardRequest,
)
from ditto_application.processes.research.factor_lab import (
    build_preprocess_config,
    build_tradable_mask_config,
)
from fastapi import APIRouter, Request

from ditto_apps.api.errors import raise_business_error
from ditto_apps.api.routes._factor_common import (
    raise_factor_validation_error,
    resolve_window_clock,
)
from ditto_apps.models.backtest_dual_speed import (
    CapacityCurvePointResponse,
    CapacityCurveRequest,
    CapacityCurveResponse,
    ClassicBacktestRecipeResponse,
    CscvPboResponse,
    DeflatedSharpeResponse,
    DrawdownAnatomyResponse,
    FastScreenRequest,
    FastScreenResponse,
    MonthlyReturnRowResponse,
    ParameterSweepCellResponse,
    ParameterSweepRequest,
    ParameterSweepResponse,
    RegimePerformanceRowResponse,
    RollingMetricPointResponse,
    TearsheetAnalyticsResponse,
    WalkForwardFoldResponse,
    WalkForwardRequest,
    WalkForwardResponse,
)
from ditto_apps.models.common import APIResponse
from ditto_apps.models.unit_normalization import pct_to_rate, pct_to_rate_required

router = APIRouter(prefix="/backtests", tags=["backtests"])


def _to_tearsheet_response(
    ts: TearsheetAnalyticsView,
) -> TearsheetAnalyticsResponse:
    return TearsheetAnalyticsResponse(
        top_drawdowns=[
            DrawdownAnatomyResponse.model_validate(d) for d in ts.top_drawdowns
        ],
        monthly_returns=[
            MonthlyReturnRowResponse(
                year=m.year,
                months={str(k): pct_to_rate(v) for k, v in m.months.items()},
                ytd_rate=pct_to_rate_required(m.ytd_pct),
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


@router.get(
    "/recipes",
    response_model=APIResponse[list[ClassicBacktestRecipeResponse]],
    operation_id="backtests_list_classic_recipes",
)
@inject
async def list_classic_recipes(
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[list[ClassicBacktestRecipeResponse]]:
    """Return built-in classic A-share & ETF backtest recipes."""
    recipes = await asyncio.to_thread(service.list_recipes)
    return APIResponse(
        data=[ClassicBacktestRecipeResponse.model_validate(r) for r in recipes],
        read_semantics="frozen_snapshot",
    )


@router.post(
    "/fast-screen",
    response_model=APIResponse[FastScreenResponse],
    operation_id="backtests_run_fast_screen",
)
@inject
async def run_fast_screen(
    body: FastScreenRequest,
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[FastScreenResponse]:
    """Run Track 1 vectorized fast-screen (<3s 10y full market) with DSR & tearsheet."""
    clock = resolve_window_clock(body.start_date, body.end_date, body.as_of_date)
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
    req = AppFastScreenRequest(
        expression=body.expression,
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        asset_class=body.asset_class,
        strategy_family=body.strategy_family,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
        config=cfg,
        record_trial=body.record_trial,
    )
    try:
        out = await asyncio.to_thread(service.run_fast_screen, req)
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    res = out.result
    return APIResponse(
        data=FastScreenResponse(
            strategy_family=out.strategy_family,
            trial_count=out.trial_count,
            elapsed_ms=out.elapsed_ms,
            total_return_rate=res.total_return,
            annual_return_rate=res.annual_return,
            annual_volatility_rate=res.annual_volatility,
            sharpe=res.sharpe,
            calmar=res.calmar,
            max_drawdown_rate=res.max_drawdown,
            total_turnover=res.total_turnover,
            total_fees=res.total_fees,
            total_slippage=res.total_slippage,
            cost_drag_rate=pct_to_rate_required(res.cost_drag_pct),
            adv_capped_orders=res.adv_capped_orders,
            blocked_orders=res.blocked_buys + res.blocked_sells,
            nav_series=list(zip(res.dates, res.nav, strict=True)),
            dsr=DeflatedSharpeResponse.model_validate(out.dsr).model_copy(
                update={
                    "trial_incremented": out.trial_incremented,
                    "trial_note": out.trial_note,
                }
            ),
            tearsheet=_to_tearsheet_response(out.tearsheet),
            trial_incremented=out.trial_incremented,
            trial_note=out.trial_note,
        )
    )


async def _run_cancellable_in_thread[T](
    http_request: Request,
    fn: Callable[[threading.Event], T],
) -> T:
    """Run blocking heavy compute in a worker thread with HTTP disconnect cancel."""
    cancel_event = threading.Event()
    worker = asyncio.create_task(asyncio.to_thread(fn, cancel_event))

    async def _watch_disconnect() -> None:
        while not worker.done():
            if await http_request.is_disconnected():
                cancel_event.set()
                return
            await asyncio.sleep(0.05)

    watcher = asyncio.create_task(_watch_disconnect())
    try:
        return await worker
    except asyncio.CancelledError:
        cancel_event.set()
        raise
    finally:
        watcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await watcher


@router.post(
    "/parameter-sweep",
    response_model=APIResponse[ParameterSweepResponse],
    operation_id="backtests_run_parameter_sweep",
)
@inject
async def run_parameter_sweep(
    http_request: Request,
    body: ParameterSweepRequest,
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[ParameterSweepResponse]:
    """Run Track 1 2D parameter plateau heatmap with cumulative DSR & CSCV PBO."""
    clock = resolve_window_clock(body.start_date, body.end_date, body.as_of_date)
    cfg = DualSpeedScreenConfig(
        initial_cash=body.initial_cash,
        rebalance_freq=body.rebalance_freq,
        price_mode=body.price_mode,
        top_k=body.top_k,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
        is_etf=(body.asset_class == "etf"),
    )
    req = AppParameterSweepRequest(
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
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
        base_config=cfg,
        record_trials=body.record_trials,
    )
    try:
        out = await _run_cancellable_in_thread(
            http_request,
            lambda cancel_ev: service.run_parameter_sweep(req, cancel_event=cancel_ev),
        )
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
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
                    annual_return_rate=c.annual_return,
                    max_drawdown_rate=c.max_drawdown,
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
    http_request: Request,
    body: WalkForwardRequest,
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[WalkForwardResponse]:
    """Run flexible Walk-Forward validation with Purge & Embargo."""
    clock = resolve_window_clock(body.start_date, body.end_date, body.as_of_date)
    cfg = DualSpeedScreenConfig(
        initial_cash=body.initial_cash,
        rebalance_freq=body.rebalance_freq,
        price_mode=body.price_mode,
        top_k=body.top_k,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
        is_etf=(body.asset_class == "etf"),
    )
    req = AppWalkForwardRequest(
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
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
        base_config=cfg,
    )
    try:
        out = await _run_cancellable_in_thread(
            http_request,
            lambda cancel_ev: service.run_walk_forward(req, cancel_event=cancel_ev),
        )
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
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
                    out_of_sample_annual_return_rate=pct_to_rate_required(
                        f.out_of_sample_annual_return_pct
                    ),
                    out_of_sample_max_drawdown_rate=pct_to_rate_required(
                        f.out_of_sample_max_drawdown_pct
                    ),
                    best_params=dict(f.best_params),
                )
                for f in s.folds
            ),
            oos_sharpe_mean=s.oos_sharpe_mean,
            oos_sharpe_median=s.oos_sharpe_median,
            oos_positive_fold_ratio=s.oos_positive_fold_ratio,
            is_oos_sharpe_ratio=s.is_oos_sharpe_ratio,
            combined_oos_return_rate=pct_to_rate_required(s.combined_oos_return_pct),
            combined_oos_sharpe=s.combined_oos_sharpe,
            dsr=DeflatedSharpeResponse.model_validate(out.dsr).model_copy(
                update={
                    "trial_incremented": out.trial_incremented,
                    "trial_note": out.trial_note,
                }
            ),
            elapsed_ms=out.elapsed_ms,
            verification_status=out.verification_status,
            required_min_days=out.required_min_days,
            observed_days=out.observed_days,
        )
    )


@router.post(
    "/capacity-curve",
    response_model=APIResponse[CapacityCurveResponse],
    operation_id="backtests_compute_capacity_curve",
)
@inject
async def compute_capacity_curve_route(
    body: CapacityCurveRequest,
    service: Annotated[DualSpeedBacktestService, FromComponent()],
) -> APIResponse[CapacityCurveResponse]:
    """Compute strategy capacity curve across capital tiers (e.g. 500k/5M/20M CNY)."""
    clock = resolve_window_clock(body.start_date, body.end_date, body.as_of_date)
    cfg = DualSpeedScreenConfig(
        rebalance_freq=body.rebalance_freq,
        price_mode=body.price_mode,
        top_k=body.top_k,
        impact_y=body.impact_y,
        max_adv_participation=body.max_adv_participation,
        is_etf=(body.asset_class == "etf"),
    )
    req = AppCapacityCurveRequest(
        expression=body.expression,
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        asset_class=body.asset_class,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        capital_levels=tuple(float(x) for x in body.capital_levels),
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
        base_config=cfg,
    )
    try:
        out = await asyncio.to_thread(service.run_capacity_curve, req)
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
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
