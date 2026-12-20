"""Backtest robustness stress 3-pack HTTP routes (/api/v1/backtests/*)."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppError, AppNotFoundError, AppValidationError
from ditto_application.processes.execution.backtest_robustness import (
    BacktestRobustnessService,
    RebalanceTimingRequest,
)
from ditto_application.processes.execution.backtest_robustness import (
    BlockBootstrapRequest as AppBlockBootstrapRequest,
)
from ditto_application.processes.execution.backtest_robustness import (
    CostSensitivityRequest as AppCostSensitivityRequest,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedScreenConfig,
)
from ditto_application.processes.research.factor_lab import (
    build_preprocess_config,
    build_tradable_mask_config,
)
from fastapi import APIRouter

from ditto_apps.api.errors import NotFoundError, raise_business_error
from ditto_apps.api.routes._factor_common import (
    raise_factor_validation_error,
    resolve_window_clock,
)
from ditto_apps.models.backtest_robustness import (
    BlockBootstrapRequest,
    BlockBootstrapResponse,
    BootstrapQuantilesResponse,
    CostSensitivityPointResponse,
    CostSensitivityRequest,
    CostSensitivityResponse,
    RebalanceTimingSensitivityRequest,
    RebalanceTimingSensitivityResponse,
    RebalanceTimingSlotResponse,
)
from ditto_apps.models.common import APIResponse
from ditto_apps.models.unit_normalization import pct_to_rate_required

__all__ = ["router"]

router = APIRouter(prefix="/backtests", tags=["backtests"])


def _scale_quantiles_pct_to_rate(raw: object) -> BootstrapQuantilesResponse:
    q = BootstrapQuantilesResponse.model_validate(raw)
    return BootstrapQuantilesResponse(
        p01=pct_to_rate_required(q.p01),
        p05=pct_to_rate_required(q.p05),
        p50=pct_to_rate_required(q.p50),
        p95=pct_to_rate_required(q.p95),
        p99=pct_to_rate_required(q.p99),
        mean=pct_to_rate_required(q.mean),
        std=pct_to_rate_required(q.std),
    )


@router.post(
    "/rebalance-timing-sensitivity",
    response_model=APIResponse[RebalanceTimingSensitivityResponse],
    operation_id="backtests_run_rebalance_timing_sensitivity",
)
@inject
async def run_rebalance_timing_sensitivity_route(
    body: RebalanceTimingSensitivityRequest,
    service: Annotated[BacktestRobustnessService, FromComponent()],
) -> APIResponse[RebalanceTimingSensitivityResponse]:
    """Evaluate 5-slot weekday rebalance-timing luck dispersion under PIT clock."""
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
    req = RebalanceTimingRequest(
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        strategy_id=body.strategy_id,
        expression=body.expression,
        asset_class=body.asset_class,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
        config=cfg,
        slots=tuple(body.slots),
    )
    try:
        out = await asyncio.to_thread(service.run_rebalance_timing_sensitivity, req)
    except AppNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    res = out.result
    return APIResponse(
        data=RebalanceTimingSensitivityResponse(
            strategy_id=out.strategy_id,
            rebalance_freq=out.rebalance_freq,
            slots=tuple(
                RebalanceTimingSlotResponse.model_validate(s) for s in res.slots
            ),
            sharpe_mean=res.sharpe_mean,
            sharpe_std=res.sharpe_std,
            sharpe_min=res.sharpe_min,
            sharpe_max=res.sharpe_max,
            sharpe_range=res.sharpe_range,
            annual_return_mean_rate=pct_to_rate_required(res.annual_return_mean_pct),
            annual_return_std_rate=pct_to_rate_required(res.annual_return_std_pct),
            annual_return_range_rate=pct_to_rate_required(res.annual_return_range_pct),
            max_drawdown_worst_rate=pct_to_rate_required(res.max_drawdown_worst_pct),
            best_slot_index=res.best_slot_index,
            worst_slot_index=res.worst_slot_index,
            robustness_grade=res.robustness_grade,
            assessment_note=res.assessment_note,
            elapsed_ms=out.elapsed_ms,
        ),
        read_semantics="pit_asof",
    )


@router.post(
    "/cost-sensitivity",
    response_model=APIResponse[CostSensitivityResponse],
    operation_id="backtests_run_cost_sensitivity",
)
@inject
async def run_cost_sensitivity_route(
    body: CostSensitivityRequest,
    service: Annotated[BacktestRobustnessService, FromComponent()],
) -> APIResponse[CostSensitivityResponse]:
    """Evaluate strategy return/Sharpe/drawdown across slippage & impact multipliers."""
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
    req = AppCostSensitivityRequest(
        clock=clock,
        start_date=body.start_date,
        end_date=body.end_date,
        strategy_id=body.strategy_id,
        expression=body.expression,
        asset_class=body.asset_class,
        instrument_ids=(
            tuple(body.instrument_ids) if body.instrument_ids is not None else None
        ),
        mask=build_tradable_mask_config(body.mask),
        preprocess=build_preprocess_config(body.preprocess),
        config=cfg,
        multipliers=tuple(float(m) for m in body.multipliers),
    )
    try:
        out = await asyncio.to_thread(service.run_cost_sensitivity, req)
    except AppNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    res = out.result
    return APIResponse(
        data=CostSensitivityResponse(
            strategy_id=out.strategy_id,
            points=tuple(
                CostSensitivityPointResponse.model_validate(p) for p in res.points
            ),
            breakeven_cost_multiple=res.breakeven_cost_multiple,
            breakeven_status=res.breakeven_status,
            baseline_sharpe=res.baseline_sharpe,
            worst_sharpe=res.worst_sharpe,
            elapsed_ms=out.elapsed_ms,
        ),
        read_semantics="pit_asof",
    )


@router.post(
    "/block-bootstrap",
    response_model=APIResponse[BlockBootstrapResponse],
    operation_id="backtests_run_block_bootstrap",
)
@inject
async def run_block_bootstrap_route(
    body: BlockBootstrapRequest,
    service: Annotated[BacktestRobustnessService, FromComponent()],
) -> APIResponse[BlockBootstrapResponse]:
    """Run deterministic 10-day Block Bootstrap Monte Carlo drawdown & NAV CIs."""
    req = AppBlockBootstrapRequest(
        run_id=body.run_id,
        daily_returns=(
            tuple(float(r) for r in body.daily_returns)
            if body.daily_returns is not None
            else None
        ),
        block_size=body.block_size,
        n_samples=body.n_samples,
        seed=body.seed,
        initial_nav=body.initial_nav,
    )
    try:
        out = await asyncio.to_thread(service.run_block_bootstrap, req)
    except AppNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except AppValidationError as exc:
        raise_factor_validation_error(exc)
    except (AppError, ValueError) as exc:
        raise_business_error(exc)

    res = out.result
    return APIResponse(
        data=BlockBootstrapResponse(
            source=out.source,
            run_id=out.run_id,
            seed=res.seed,
            block_size=res.block_size,
            effective_block_size=res.effective_block_size,
            n_samples=res.n_samples,
            n_observations=res.n_observations,
            initial_nav=res.initial_nav,
            observed_max_drawdown_rate=pct_to_rate_required(
                res.observed_max_drawdown_pct
            ),
            observed_terminal_return_rate=pct_to_rate_required(
                res.observed_terminal_return_pct
            ),
            observed_terminal_nav=res.observed_terminal_nav,
            observed_sharpe=res.observed_sharpe,
            observed_lag1_autocorr=res.observed_lag1_autocorr,
            bootstrap_mean_lag1_autocorr=res.bootstrap_mean_lag1_autocorr,
            prob_loss=res.prob_loss,
            max_drawdown_rate=_scale_quantiles_pct_to_rate(res.max_drawdown_pct),
            terminal_return_rate=_scale_quantiles_pct_to_rate(res.terminal_return_pct),
            terminal_nav=BootstrapQuantilesResponse.model_validate(res.terminal_nav),
            sharpe=BootstrapQuantilesResponse.model_validate(res.sharpe),
            elapsed_ms=out.elapsed_ms,
        )
    )
