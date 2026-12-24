"""Application orchestration for Stage N4C backtest robustness stress 3-pack."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import pairwise
from typing import Final

from ditto_backtest.robustness import (
    DEFAULT_BLOCK_SIZE,
    DEFAULT_BOOTSTRAP_SAMPLES,
    DEFAULT_BOOTSTRAP_SEED,
    DEFAULT_COST_MULTIPLIERS,
    BlockBootstrapResult,
    CostSensitivityResult,
    RebalanceTimingSensitivityResult,
    run_block_bootstrap,
    run_cost_sensitivity,
    run_rebalance_timing_sensitivity,
)
from ditto_features.panel.panel_builder import AssetClass
from ditto_features.panel.pipeline import PreprocessConfig
from ditto_features.panel.tradable_mask import TradableMaskConfig
from ditto_kernel.query_clock import QueryClock
from ditto_strategy.specs.models import ScreenerFilterRule, StrategySpec
from ditto_strategy.specs.store import StrategySpecStorePort

from ditto_application.exceptions import (
    AppCommandError,
    AppErrorCategory,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
    DualSpeedScreenConfig,
    FastScreenRequest,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    spec_to_mask_config,
    spec_to_preprocess_config,
)

__all__ = [
    "BacktestRobustnessService",
    "BlockBootstrapOutput",
    "BlockBootstrapRequest",
    "CostSensitivityOutput",
    "CostSensitivityRequest",
    "RebalanceTimingOutput",
    "RebalanceTimingRequest",
]

type NavSeriesLoader = Callable[[str], Sequence[Mapping[str, object]]]
_MIN_NAV_POINTS: Final[int] = 3


@dataclass(frozen=True, slots=True)
class RebalanceTimingRequest:
    """Request for 5-slot weekday rebalance-timing sensitivity evaluation."""

    clock: QueryClock
    start_date: date
    end_date: date
    strategy_id: str | None = None
    expression: str | None = None
    asset_class: AssetClass = "stock"
    instrument_ids: tuple[int, ...] | None = None
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)
    config: DualSpeedScreenConfig = field(default_factory=DualSpeedScreenConfig)
    slots: tuple[int, ...] = (0, 1, 2, 3, 4)


@dataclass(frozen=True, slots=True)
class RebalanceTimingOutput:
    """Rebalance-timing luck matrix output with timing metadata."""

    strategy_id: str | None
    rebalance_freq: str
    result: RebalanceTimingSensitivityResult
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class CostSensitivityRequest:
    """Request for slippage & impact multiplier cost sensitivity curve."""

    clock: QueryClock
    start_date: date
    end_date: date
    strategy_id: str | None = None
    expression: str | None = None
    asset_class: AssetClass = "stock"
    instrument_ids: tuple[int, ...] | None = None
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)
    config: DualSpeedScreenConfig = field(default_factory=DualSpeedScreenConfig)
    multipliers: tuple[float, ...] = DEFAULT_COST_MULTIPLIERS


@dataclass(frozen=True, slots=True)
class CostSensitivityOutput:
    """Cost sensitivity curve output with timing metadata."""

    strategy_id: str | None
    result: CostSensitivityResult
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class BlockBootstrapRequest:
    """Request for deterministic 10-day Block Bootstrap Monte Carlo stress."""

    run_id: str | None = None
    daily_returns: tuple[float, ...] | None = None
    block_size: int = DEFAULT_BLOCK_SIZE
    n_samples: int = DEFAULT_BOOTSTRAP_SAMPLES
    seed: int = DEFAULT_BOOTSTRAP_SEED
    initial_nav: float = 1.0


@dataclass(frozen=True, slots=True)
class BlockBootstrapOutput:
    """Block Bootstrap Monte Carlo output with source attribution."""

    source: str
    run_id: str | None
    result: BlockBootstrapResult
    elapsed_ms: float


def _spec_to_screen_config(
    spec: StrategySpec,
    *,
    initial_cash: float,
) -> DualSpeedScreenConfig:
    return DualSpeedScreenConfig(
        initial_cash=initial_cash,
        rebalance_freq=spec.allocation.rebalance_freq,
        rebalance_interval_days=spec.allocation.rebalance_interval_days,
        price_mode=spec.execution.price_mode,
        top_k=spec.allocation.enter_rank,
        exit_rank=spec.allocation.exit_rank,
        allocation_method=spec.allocation.allocation_method,
        cash_target=spec.allocation.cash_target,
        max_single_weight=spec.allocation.max_single_weight,
        min_weight=spec.allocation.min_weight,
        turnover_penalty_lambda=spec.allocation.turnover_penalty_lambda,
        max_industry_weight=spec.allocation.max_industry_weight,
        macro_regime_filter=spec.regime.macro_regime_filter,
        breadth_min_ratio=spec.regime.breadth_min_ratio,
        april_small_cap_empty=spec.regime.april_small_cap_empty,
        benchmark_ma_window=spec.regime.benchmark_ma_window,
        trailing_stop_rate=spec.regime.trailing_stop_rate,
        trailing_stop_mode=spec.regime.trailing_stop_mode,
        trailing_stop_value=spec.regime.trailing_stop_value,
        target_vol_annual=spec.regime.target_vol_annual,
        defensive_asset_instrument_id=spec.regime.defensive_asset_instrument_id,
        commission_rate=spec.execution.commission_rate,
        stamp_duty_rate=spec.execution.stamp_duty_rate,
        transfer_fee_rate=spec.execution.transfer_fee_rate,
        base_slippage_bps=spec.execution.base_slippage_bps,
        impact_model=spec.execution.impact_model,
        impact_y=(
            spec.execution.impact_y
            if spec.execution.impact_model == "square_root"
            else 0.0
        ),
        max_adv_participation=spec.execution.max_adv_participation,
        is_etf=(spec.universe.asset_class == "etf"),
    )


def _nav_rows_to_daily_returns(rows: Sequence[Mapping[str, object]]) -> list[float]:
    navs: list[float] = []
    for row in rows:
        raw = row.get("nav")
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            continue
        val = float(raw)
        if math.isfinite(val) and val > 0.0:
            navs.append(val)
    if len(navs) < _MIN_NAV_POINTS:
        raise AppValidationError(
            "persisted backtest NAV series has fewer than 3 points for block bootstrap"
        )
    return [(curr / prev) - 1.0 for prev, curr in pairwise(navs)]


class BacktestRobustnessService:
    """Orchestrate robustness 3-pack over Track 1 panels or persisted backtest runs."""

    def __init__(
        self,
        *,
        dual_speed: DualSpeedBacktestService,
        strategy_store: StrategySpecStorePort | None = None,
        nav_series_loader: NavSeriesLoader | None = None,
    ) -> None:
        self._dual_speed = dual_speed
        self._strategy_store = strategy_store
        self._nav_series_loader = nav_series_loader

    def _resolve_screen_request(
        self,
        request: RebalanceTimingRequest | CostSensitivityRequest,
    ) -> FastScreenRequest:
        if request.strategy_id is not None:
            if self._strategy_store is None:
                raise AppCommandError(
                    "strategy store is not configured",
                    category=AppErrorCategory.BAD_REQUEST,
                )
            spec = self._strategy_store.get(request.strategy_id)
            if spec is None:
                raise AppNotFoundError(f"strategy v3 not found: {request.strategy_id}")
            resolved_cfg = _spec_to_screen_config(
                spec, initial_cash=request.config.initial_cash
            )
            resolved_expr = (
                request.expression.strip()
                if request.expression is not None and request.expression.strip()
                else spec.alpha.composite_expression
            )
            filter_rules: tuple[ScreenerFilterRule, ...] = spec.alpha.filter_rules
            return FastScreenRequest(
                expression=resolved_expr,
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=spec.universe.asset_class,
                strategy_family=spec.strategy_id,
                instrument_ids=(
                    request.instrument_ids
                    if request.instrument_ids is not None
                    else spec.universe.instrument_ids
                ),
                mask=spec_to_mask_config(spec),
                preprocess=spec_to_preprocess_config(spec),
                config=resolved_cfg,
                min_market_cap=spec.universe.min_market_cap,
                max_market_cap=spec.universe.max_market_cap,
                filter_rules=filter_rules,
                spec_hash=spec.spec_hash,
                record_trial=False,
            )

        if request.expression is None or not request.expression.strip():
            raise AppValidationError("either strategy_id or expression is required")
        return FastScreenRequest(
            expression=request.expression.strip(),
            clock=request.clock,
            start_date=request.start_date,
            end_date=request.end_date,
            asset_class=request.asset_class,
            strategy_family="robustness_stress",
            instrument_ids=request.instrument_ids,
            mask=request.mask,
            preprocess=request.preprocess,
            config=request.config,
            record_trial=False,
        )

    def run_rebalance_timing_sensitivity(
        self,
        request: RebalanceTimingRequest,
    ) -> RebalanceTimingOutput:
        """Run 5-slot weekday rebalance-timing sensitivity matrix under PIT clock."""
        t0 = time.perf_counter()
        screen_req = self._resolve_screen_request(request)
        panel, signals = self._dual_speed.prepare_panel_and_signals(screen_req)
        vec_cfg = screen_req.config.to_vectorized(
            is_etf=(screen_req.asset_class == "etf")
        )
        try:
            res = run_rebalance_timing_sensitivity(
                panel,
                signals=signals,
                base_config=vec_cfg,
                slots=request.slots,
            )
        except ValueError as exc:
            raise AppValidationError(str(exc)) from exc
        return RebalanceTimingOutput(
            strategy_id=request.strategy_id,
            rebalance_freq=vec_cfg.rebalance_freq,
            result=res,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    def run_cost_sensitivity(
        self,
        request: CostSensitivityRequest,
    ) -> CostSensitivityOutput:
        """Run slippage & impact multiplier cost sensitivity decay curve."""
        t0 = time.perf_counter()
        screen_req = self._resolve_screen_request(request)
        panel, signals = self._dual_speed.prepare_panel_and_signals(screen_req)
        vec_cfg = screen_req.config.to_vectorized(
            is_etf=(screen_req.asset_class == "etf")
        )
        try:
            res = run_cost_sensitivity(
                panel,
                signals=signals,
                base_config=vec_cfg,
                multipliers=request.multipliers,
            )
        except ValueError as exc:
            raise AppValidationError(str(exc)) from exc
        return CostSensitivityOutput(
            strategy_id=request.strategy_id,
            result=res,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )

    def run_block_bootstrap(
        self,
        request: BlockBootstrapRequest,
    ) -> BlockBootstrapOutput:
        """Run deterministic Block Bootstrap over a run_id or daily_returns."""
        t0 = time.perf_counter()
        if request.daily_returns is not None and len(request.daily_returns) > 0:
            returns: Sequence[float] = request.daily_returns
            source = "daily_returns"
            resolved_run_id = request.run_id
        elif request.run_id is not None and request.run_id.strip():
            run_id = request.run_id.strip()
            if self._nav_series_loader is None:
                raise AppCommandError(
                    "backtest NAV loader is not configured",
                    category=AppErrorCategory.BAD_REQUEST,
                )
            nav_rows = self._nav_series_loader(run_id)
            if not nav_rows:
                raise AppNotFoundError(
                    f"persisted backtest NAV series not found for run_id: {run_id}"
                )
            returns = _nav_rows_to_daily_returns(nav_rows)
            source = "run_id"
            resolved_run_id = run_id
        else:
            raise AppValidationError("either run_id or daily_returns must be provided")

        try:
            res = run_block_bootstrap(
                returns,
                block_size=request.block_size,
                n_samples=request.n_samples,
                seed=request.seed,
                initial_nav=request.initial_nav,
            )
        except ValueError as exc:
            raise AppValidationError(str(exc)) from exc

        return BlockBootstrapOutput(
            source=source,
            run_id=resolved_run_id,
            result=res,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 2),
        )
