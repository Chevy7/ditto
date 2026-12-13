"""Dual-speed backtest orchestration: Track 1, 2D sweep, WF, capacity, DSR/PBO."""

from __future__ import annotations

import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

import numpy as np
import numpy.typing as npt
import polars as pl
from ditto_backtest.tearsheet_analytics import (
    DEFAULT_CAPACITY_LEVELS,
    CapacityCurvePoint,
    TearsheetAnalytics,
    build_tearsheet_analytics,
    compute_capacity_curve,
)
from ditto_backtest.vectorized.engine import (
    VectorizedBacktestEngine,
    build_panel_from_dataframe,
)
from ditto_backtest.vectorized.models import (
    ParameterAxis,
    ParameterSweepResult,
    PriceMode,
    RebalanceFreq,
    VectorizedBacktestConfig,
    VectorizedBacktestResult,
    VectorizedMarketPanel,
)
from ditto_backtest.vectorized.parameter_sweep import (
    CONFIG_SWEEP_KEYS,
    apply_named_param,
    run_parameter_sweep_2d,
)
from ditto_data.state.control_store import StateControlStore
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.contracts import CompiledDerivedExpression
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_kernel.query_clock import QueryClock

from ditto_application.factor_engine.panel_builder import (
    AssetClass,
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_application.factor_engine.pipeline import (
    PreprocessConfig,
    apply_factor_preprocessing,
    wrap_compile_error,
)
from ditto_application.factor_engine.tradable_mask import (
    TRADABLE_MASK_COL,
    TradableMaskConfig,
    apply_tradable_mask,
)
from ditto_application.validation_contracts import (
    CscvPboView,
    DeflatedSharpeView,
    ValidationToolsPort,
    WalkForwardFoldSpec,
    WalkForwardSummaryView,
)

__all__ = [
    "CapacityCurveOutput",
    "CapacityCurveRequest",
    "ClassicBacktestRecipe",
    "DualSpeedBacktestService",
    "DualSpeedScreenConfig",
    "FastScreenOutput",
    "FastScreenRequest",
    "MonthlyReturnRowView",
    "ParameterSweepOutput",
    "ParameterSweepRequest",
    "TearsheetAnalyticsView",
    "WalkForwardOutput",
    "WalkForwardRequest",
    "list_classic_backtest_recipes",
]


class MonthlyReturnRowView(Protocol):
    """Structural view of one calendar year monthly returns row."""

    @property
    def year(self) -> int:
        """Calendar year."""
        ...

    @property
    def months(self) -> Mapping[int, float | None]:
        """Month number (1..12) to monthly return (%)."""
        ...

    @property
    def ytd_pct(self) -> float:
        """Compounded calendar year-to-date return (%)."""
        ...


class TearsheetAnalyticsView(Protocol):
    """Application-owned structural view of extended tearsheet analytics."""

    @property
    def top_drawdowns(self) -> tuple[object, ...]:
        """Top drawdown episodes."""
        ...

    @property
    def monthly_returns(self) -> tuple[MonthlyReturnRowView, ...]:
        """Calendar year x 12 months return rows."""
        ...

    @property
    def rolling_metrics(self) -> tuple[object, ...]:
        """Rolling 60d/120d Sharpe & Beta series."""
        ...

    @property
    def regime_performance(self) -> tuple[object, ...]:
        """Market regime segmented performance rows."""
        ...

    @property
    def capacity_curve(self) -> tuple[object, ...]:
        """Capital tier capacity stress points."""
        ...


@dataclass(frozen=True, slots=True)
class DualSpeedScreenConfig:
    """Application-owned Track 1 screening assumptions (maps to vectorized engine)."""

    initial_cash: float = 1_000_000.0
    rebalance_freq: RebalanceFreq = "weekly"
    rebalance_interval_days: int | None = None
    price_mode: PriceMode = "next_open"
    top_k: int = 20
    exit_rank: int | None = None
    commission_rate: float = 0.0003
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    base_slippage_bps: float = 2.0
    impact_y: float = 0.25
    max_adv_participation: float = 0.05
    is_etf: bool = False

    def to_vectorized(self, *, is_etf: bool) -> VectorizedBacktestConfig:
        """Convert to concrete Track 1 VectorizedBacktestConfig."""
        return VectorizedBacktestConfig(
            initial_cash=self.initial_cash,
            rebalance_freq=self.rebalance_freq,
            rebalance_interval_days=self.rebalance_interval_days,
            price_mode=self.price_mode,
            top_k=self.top_k,
            exit_rank=self.exit_rank,
            commission_rate=self.commission_rate,
            stamp_duty_rate=self.stamp_duty_rate,
            transfer_fee_rate=self.transfer_fee_rate,
            base_slippage_bps=self.base_slippage_bps,
            impact_y=self.impact_y,
            max_adv_participation=self.max_adv_participation,
            is_etf=is_etf,
        )


_CONFIG_SWEEP_KEYS = CONFIG_SWEEP_KEYS
_MIN_CSCV_TRIALS = 2
_MIN_CSCV_DATES = 16


@dataclass(frozen=True, slots=True)
class ClassicBacktestRecipe:
    """Built-in A-share classic strategy recipe for zero-config cold-start screening."""

    recipe_id: str
    title: str
    description: str
    asset_class: AssetClass
    expression: str
    rebalance_freq: RebalanceFreq
    top_k: int
    price_mode: PriceMode
    impact_y: float
    max_adv_participation: float
    sweep_param_x_name: str
    sweep_param_x_values: tuple[float | int, ...]
    sweep_param_y_name: str
    sweep_param_y_values: tuple[float | int, ...]
    expression_template: str


def list_classic_backtest_recipes() -> tuple[ClassicBacktestRecipe, ...]:
    """Return the 3 built-in A-share classic backtest recipes."""
    return (
        ClassicBacktestRecipe(
            recipe_id="etf_slope_r2_rotation",
            title="ETF 斜率xR2动量轮动",
            description=(
                "使用对数价格滚动斜率乘以拟合优度 R2 捕捉稳定趋势 ETF, "
                "周度调仓 Top-K 等权。"
            ),
            asset_class="etf",
            expression=("ts_slope(log(etf.close), 20) * ts_r2(log(etf.close), 20)"),
            rebalance_freq="weekly",
            top_k=3,
            price_mode="next_open",
            impact_y=0.20,
            max_adv_participation=0.05,
            sweep_param_x_name="window",
            sweep_param_x_values=(10, 15, 20, 30, 60),
            sweep_param_y_name="top_k",
            sweep_param_y_values=(1, 2, 3, 4, 5),
            expression_template=(
                "ts_slope(log(etf.close), {window}) * ts_r2(log(etf.close), {window})"
            ),
        ),
        ClassicBacktestRecipe(
            recipe_id="a_share_quality_low_vol",
            title="A股质量低波成长",
            description=(
                "高 ROE_TTM 叠加上行低波动率横截面标准化合成, 月度调仓全市场选股。"
            ),
            asset_class="stock",
            expression=(
                "0.5 * cs_zscore(fin.roe_ttm) "
                "- 0.5 * cs_zscore(ts_std(ts_pct_change(eq.close, 1), 20))"
            ),
            rebalance_freq="monthly",
            top_k=20,
            price_mode="next_vwap",
            impact_y=0.25,
            max_adv_participation=0.05,
            sweep_param_x_name="vol_window",
            sweep_param_x_values=(10, 20, 30, 40, 60),
            sweep_param_y_name="top_k",
            sweep_param_y_values=(10, 15, 20, 30, 50),
            expression_template=(
                "0.5 * cs_zscore(fin.roe_ttm) "
                "- 0.5 * cs_zscore("
                "ts_std(ts_pct_change(eq.close, 1), {vol_window}))"
            ),
        ),
        ClassicBacktestRecipe(
            recipe_id="industry_flow_momentum",
            title="行业轮动资金流",
            description=(
                "结合短期动量与 20 日趋势斜率筛选强势板块龙头, 周度调仓控制换手。"
            ),
            asset_class="stock",
            expression=(
                "0.5 * cs_zscore(ts_mean(ts_pct_change(eq.close, 1), 5)) "
                "+ 0.5 * cs_zscore(ts_slope(log(eq.close), 20))"
            ),
            rebalance_freq="weekly",
            top_k=15,
            price_mode="next_open",
            impact_y=0.25,
            max_adv_participation=0.05,
            sweep_param_x_name="mom_window",
            sweep_param_x_values=(3, 5, 10, 15, 20),
            sweep_param_y_name="top_k",
            sweep_param_y_values=(10, 15, 20, 25, 30),
            expression_template=(
                "0.5 * cs_zscore(ts_mean(ts_pct_change(eq.close, 1), {mom_window})) "
                "+ 0.5 * cs_zscore(ts_slope(log(eq.close), 20))"
            ),
        ),
    )


@dataclass(frozen=True, slots=True)
class FastScreenRequest:
    """Request for Track 1 vectorized fast-screen execution."""

    expression: str
    clock: QueryClock
    start_date: date
    end_date: date
    asset_class: AssetClass = "stock"
    strategy_family: str = "adhoc_fast_screen"
    instrument_ids: tuple[int, ...] | None = None
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)
    config: DualSpeedScreenConfig = field(default_factory=DualSpeedScreenConfig)
    record_trial: bool = True


@dataclass(frozen=True, slots=True)
class FastScreenOutput:
    """Track 1 fast-screen output with tearsheet analytics and cumulative DSR."""

    result: VectorizedBacktestResult
    tearsheet: TearsheetAnalytics
    dsr: DeflatedSharpeView
    trial_count: int
    strategy_family: str
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class ParameterSweepRequest:
    """Request for Track 1 2D parameter plateau sweep with DSR & CSCV PBO."""

    expression_template: str
    clock: QueryClock
    start_date: date
    end_date: date
    param_x_name: str
    param_x_values: tuple[float | int, ...]
    param_y_name: str
    param_y_values: tuple[float | int, ...]
    asset_class: AssetClass = "stock"
    strategy_family: str = "adhoc_sweep"
    instrument_ids: tuple[int, ...] | None = None
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)
    base_config: DualSpeedScreenConfig = field(default_factory=DualSpeedScreenConfig)
    record_trials: bool = True


@dataclass(frozen=True, slots=True)
class ParameterSweepOutput:
    """Complete 2D parameter heatmap + DSR + CSCV PBO result."""

    sweep: ParameterSweepResult
    dsr: DeflatedSharpeView | None
    pbo: CscvPboView | None
    trial_count: int
    strategy_family: str


@dataclass(frozen=True, slots=True)
class WalkForwardRequest:
    """Request for flexible Walk-Forward validation with Purge & Embargo."""

    expression_template: str
    clock: QueryClock
    start_date: date
    end_date: date
    param_name: str = "top_k"
    param_values: tuple[float | int | str, ...] = (10, 20, 30)
    asset_class: AssetClass = "stock"
    strategy_family: str = "adhoc_walk_forward"
    instrument_ids: tuple[int, ...] | None = None
    train_days: int = 244
    test_days: int = 60
    step_days: int | None = None
    purge_days: int = 5
    embargo_days: int = 5
    expanding: bool = False
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)
    base_config: DualSpeedScreenConfig = field(default_factory=DualSpeedScreenConfig)


@dataclass(frozen=True, slots=True)
class WalkForwardOutput:
    """Aggregated Walk-Forward OOS verification result + DSR."""

    summary: WalkForwardSummaryView
    dsr: DeflatedSharpeView
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class CapacityCurveRequest:
    """Request for strategy capacity stress curve across capital tiers."""

    expression: str
    clock: QueryClock
    start_date: date
    end_date: date
    asset_class: AssetClass = "stock"
    instrument_ids: tuple[int, ...] | None = None
    capital_levels: tuple[float, ...] = DEFAULT_CAPACITY_LEVELS
    mask: TradableMaskConfig = field(default_factory=TradableMaskConfig)
    preprocess: PreprocessConfig = field(default_factory=PreprocessConfig)
    base_config: DualSpeedScreenConfig = field(default_factory=DualSpeedScreenConfig)


@dataclass(frozen=True, slots=True)
class CapacityCurveOutput:
    """Capital-tier degradation curve result."""

    points: tuple[CapacityCurvePoint, ...]
    elapsed_ms: float


def _render_template(
    template: str,
    params: Mapping[str, float | int | str],
) -> str:
    rendered = template
    for key, val in params.items():
        rendered = rendered.replace("{" + key + "}", str(val))
    return rendered


def _apply_config_param(
    cfg: VectorizedBacktestConfig,
    name: str,
    value: float | int | str,
) -> VectorizedBacktestConfig:
    if isinstance(value, str):
        return cfg
    return apply_named_param(cfg, name, value)


def _extract_signal_matrix(
    frame: pl.DataFrame,
    panel: VectorizedMarketPanel,
    *,
    factor_col: str = "factor_value",
) -> npt.NDArray[np.float64]:
    """Pivot long ``(trade_date, instrument_id, factor_value)`` to ``(T, N)``."""
    t_len = len(panel.dates)
    n_len = len(panel.instrument_ids)
    mat = np.full((t_len, n_len), np.nan, dtype=np.float64)
    if frame.is_empty() or t_len == 0 or n_len == 0:
        return mat

    date_idx = {d: i for i, d in enumerate(panel.dates)}
    inst_idx = {iid: j for j, iid in enumerate(panel.instrument_ids)}
    sub = frame.select(
        pl.col("trade_date").cast(pl.String).alias("__d"),
        pl.col("instrument_id").cast(pl.Int64).alias("__i"),
        pl.col(factor_col).cast(pl.Float64, strict=False).alias("__v"),
    )
    for d_str, iid, val in zip(
        sub["__d"].to_list(),
        sub["__i"].to_list(),
        sub["__v"].to_list(),
        strict=True,
    ):
        ti = date_idx.get(d_str)
        ni = inst_idx.get(int(iid)) if iid is not None else None
        if ti is not None and ni is not None and val is not None:
            fval = float(val)
            if math.isfinite(fval):
                mat[ti, ni] = fval
    return mat


def _slice_panel(
    panel: VectorizedMarketPanel,
    indices: Sequence[int],
) -> VectorizedMarketPanel:
    idx = np.asarray(indices, dtype=np.int64)
    return VectorizedMarketPanel(
        dates=tuple(panel.dates[int(i)] for i in idx),
        instrument_ids=panel.instrument_ids,
        open=np.ascontiguousarray(panel.open[idx]),
        close=np.ascontiguousarray(panel.close[idx]),
        vwap=np.ascontiguousarray(panel.vwap[idx]),
        is_suspended=np.ascontiguousarray(panel.is_suspended[idx]),
        is_one_word_limit=np.ascontiguousarray(panel.is_one_word_limit[idx]),
        is_limit_up=np.ascontiguousarray(panel.is_limit_up[idx]),
        is_limit_down=np.ascontiguousarray(panel.is_limit_down[idx]),
        adv_20d=np.ascontiguousarray(panel.adv_20d[idx]),
        volatility_20d=np.ascontiguousarray(panel.volatility_20d[idx]),
    )


class DualSpeedBacktestService:
    """Application facade uniting FactorPanelBuilder, Track 1 engine, and DSR/PBO."""

    def __init__(
        self,
        *,
        panel_builder: FactorPanelBuilder,
        control_store: StateControlStore,
        validation: ValidationToolsPort,
        compiler: ExpressionCompiler | None = None,
    ) -> None:
        self._panel_builder = panel_builder
        self._control_store = control_store
        self._validation = validation
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._engine = VectorizedBacktestEngine()

    def list_recipes(self) -> tuple[ClassicBacktestRecipe, ...]:
        """Return built-in classic A-share/ETF backtest recipes."""
        return list_classic_backtest_recipes()

    def _compile(
        self,
        expression: str,
        *,
        key: str = "dual_speed",
    ) -> CompiledDerivedExpression:
        spec = DerivedSpec(
            id=f"factor.{key}",
            version=1,
            role=DerivedRole.FACTOR,
            materialization_profile=MaterializationProfile.SERIES,
            expression=expression,
        )
        try:
            return self._compiler.get_or_compile(
                spec,
                membership_column=TRADABLE_MASK_COL,
            )
        except ExpressionCompileError as exc:
            raise wrap_compile_error(exc) from exc

    def _load_evaluated_panel(
        self,
        *,
        expressions: Sequence[str],
        clock: QueryClock,
        start_date: date,
        end_date: date,
        asset_class: AssetClass,
        instrument_ids: tuple[int, ...] | None,
        mask: TradableMaskConfig,
    ) -> tuple[pl.DataFrame, VectorizedMarketPanel, pl.DataFrame]:
        compiled_list = [
            self._compile(expr, key=f"ds_{i}") for i, expr in enumerate(expressions)
        ]
        all_deps = tuple(
            dict.fromkeys(
                dep for comp in compiled_list for dep in comp.analysis.dependencies
            )
        )
        max_lb = max((comp.analysis.lookback for comp in compiled_list), default=0)
        raw_panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                asset_class=asset_class,
                dependencies=all_deps,
                lookback_days=max_lb,
                instrument_ids=instrument_ids,
                mask_config=mask,
            )
        )
        masked_panel, _ = apply_tradable_mask(raw_panel, mask)
        cutoff = min(end_date, clock.as_of_date)
        window_df = (
            masked_panel.filter(
                (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= cutoff)
            )
            if not masked_panel.is_empty()
            else masked_panel
        )
        vec_panel, _ = build_panel_from_dataframe(window_df)
        return masked_panel, vec_panel, window_df

    def _evaluate_signal_on_panel(
        self,
        expression: str,
        *,
        full_masked_panel: pl.DataFrame,
        vec_panel: VectorizedMarketPanel,
        start_date: date,
        cutoff: date,
        preprocess: PreprocessConfig,
    ) -> npt.NDArray[np.float64]:
        if full_masked_panel.is_empty() or not vec_panel.dates:
            return np.empty((len(vec_panel.dates), len(vec_panel.instrument_ids)))
        comp = self._compile(expression, key="eval")
        evaluated = comp.evaluate(full_masked_panel, output="factor_value")
        pre = apply_factor_preprocessing(
            evaluated,
            factor_col="factor_value",
            config=preprocess,
        )
        in_win = pre.filter(
            (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= cutoff)
        )
        return _extract_signal_matrix(in_win, vec_panel, factor_col="factor_value")

    def run_fast_screen(self, request: FastScreenRequest) -> FastScreenOutput:
        """Run Track 1 vectorized screening, record trial counter, and compute DSR."""
        t0 = time.perf_counter()
        masked_panel, vec_panel, _ = self._load_evaluated_panel(
            expressions=(request.expression,),
            clock=request.clock,
            start_date=request.start_date,
            end_date=request.end_date,
            asset_class=request.asset_class,
            instrument_ids=request.instrument_ids,
            mask=request.mask,
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        signals = self._evaluate_signal_on_panel(
            request.expression,
            full_masked_panel=masked_panel,
            vec_panel=vec_panel,
            start_date=request.start_date,
            cutoff=cutoff,
            preprocess=request.preprocess,
        )
        cfg = request.config.to_vectorized(is_etf=(request.asset_class == "etf"))
        res = self._engine.run(vec_panel, signals=signals, config=cfg)

        trial_count, trial_samples = self._record_or_read_trials(
            request.strategy_family,
            [res.sharpe],
            record=request.record_trial,
            min_count=1,
        )

        dsr = self._validation.compute_deflated_sharpe(
            res.daily_returns,
            n_trials=trial_count,
            trial_sharpes=trial_samples,
        )
        nav_series = tuple(zip(res.dates, res.nav, strict=True))
        tearsheet = build_tearsheet_analytics(
            nav_series,
            initial_cash=cfg.initial_cash,
        )
        return FastScreenOutput(
            result=res,
            tearsheet=tearsheet,
            dsr=dsr,
            trial_count=trial_count,
            strategy_family=request.strategy_family,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def _record_or_read_trials(
        self,
        strategy_family: str,
        sharpes: Sequence[float],
        *,
        record: bool,
        min_count: int = 1,
    ) -> tuple[int, tuple[float, ...]]:
        if record:
            counter = self._control_store.record_strategy_trials(
                strategy_family,
                sharpes,
            )
            return max(min_count, counter.trial_count), counter.sharpe_samples
        existing = self._control_store.get_strategy_trial_counter(strategy_family)
        if existing is not None:
            return max(min_count, existing.trial_count), existing.sharpe_samples
        return max(min_count, len(sharpes)), tuple(sharpes)

    def _compute_sweep_validation(
        self,
        sweep: ParameterSweepResult,
        *,
        trial_count: int,
        trial_samples: Sequence[float],
    ) -> tuple[DeflatedSharpeView | None, CscvPboView | None]:
        if not sweep.cells:
            return None, None
        best_cell = max(sweep.cells, key=lambda c: c.sharpe)
        dsr = self._validation.compute_deflated_sharpe(
            best_cell.daily_returns,
            n_trials=trial_count,
            trial_sharpes=trial_samples,
        )
        ret_cols = [
            np.asarray(c.daily_returns, dtype=np.float64)
            for c in sweep.cells
            if len(c.daily_returns) >= _MIN_CSCV_DATES
        ]
        pbo: CscvPboView | None = None
        if len(ret_cols) >= _MIN_CSCV_TRIALS:
            min_len = min(col.size for col in ret_cols)
            if min_len >= _MIN_CSCV_DATES:
                mat = np.column_stack([col[:min_len] for col in ret_cols])
                pbo = self._validation.compute_cscv_pbo(mat.tolist(), n_partitions=8)
        return dsr, pbo

    def run_parameter_sweep(
        self,
        request: ParameterSweepRequest,
    ) -> ParameterSweepOutput:
        """Run 2D parameter sweep, persist cumulative trials, and compute DSR/PBO."""
        rendered_exprs = list(
            dict.fromkeys(
                _render_template(
                    request.expression_template,
                    {request.param_x_name: vx, request.param_y_name: vy},
                )
                for vx in request.param_x_values
                for vy in request.param_y_values
            )
        )
        masked_panel, vec_panel, _ = self._load_evaluated_panel(
            expressions=rendered_exprs,
            clock=request.clock,
            start_date=request.start_date,
            end_date=request.end_date,
            asset_class=request.asset_class,
            instrument_ids=request.instrument_ids,
            mask=request.mask,
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        expr_cache = {
            expr: self._evaluate_signal_on_panel(
                expr,
                full_masked_panel=masked_panel,
                vec_panel=vec_panel,
                start_date=request.start_date,
                cutoff=cutoff,
                preprocess=request.preprocess,
            )
            for expr in rendered_exprs
        }

        base_cfg = request.base_config.to_vectorized(
            is_etf=(request.asset_class == "etf")
        )

        def _cell_factory(
            vx: float | int,
            vy: float | int,
            cfg: VectorizedBacktestConfig,
        ) -> tuple[VectorizedBacktestConfig, npt.NDArray[np.float64] | None]:
            updated = cfg
            if request.param_x_name in _CONFIG_SWEEP_KEYS:
                updated = _apply_config_param(updated, request.param_x_name, vx)
            if request.param_y_name in _CONFIG_SWEEP_KEYS:
                updated = _apply_config_param(updated, request.param_y_name, vy)
            expr = _render_template(
                request.expression_template,
                {request.param_x_name: vx, request.param_y_name: vy},
            )
            return updated, expr_cache[expr]

        sweep = run_parameter_sweep_2d(
            vec_panel,
            x_axis=ParameterAxis(
                name=request.param_x_name,
                values=request.param_x_values,
            ),
            y_axis=ParameterAxis(
                name=request.param_y_name,
                values=request.param_y_values,
            ),
            base_config=base_cfg,
            cell_factory=_cell_factory,
            engine=self._engine,
        )
        trial_count, trial_samples = self._record_or_read_trials(
            request.strategy_family,
            sweep.trial_sharpes,
            record=request.record_trials,
            min_count=max(1, len(sweep.cells)),
        )
        dsr, pbo = self._compute_sweep_validation(
            sweep,
            trial_count=trial_count,
            trial_samples=trial_samples,
        )
        return ParameterSweepOutput(
            sweep=sweep,
            dsr=dsr,
            pbo=pbo,
            trial_count=trial_count,
            strategy_family=request.strategy_family,
        )

    def run_walk_forward(self, request: WalkForwardRequest) -> WalkForwardOutput:
        """Execute flexible Walk-Forward validation with Purge & Embargo."""
        t0 = time.perf_counter()
        rendered_exprs = list(
            dict.fromkeys(
                _render_template(request.expression_template, {request.param_name: val})
                for val in request.param_values
            )
        )
        masked_panel, vec_panel, _ = self._load_evaluated_panel(
            expressions=rendered_exprs,
            clock=request.clock,
            start_date=request.start_date,
            end_date=request.end_date,
            asset_class=request.asset_class,
            instrument_ids=request.instrument_ids,
            mask=request.mask,
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        expr_signals = {
            expr: self._evaluate_signal_on_panel(
                expr,
                full_masked_panel=masked_panel,
                vec_panel=vec_panel,
                start_date=request.start_date,
                cutoff=cutoff,
                preprocess=request.preprocess,
            )
            for expr in rendered_exprs
        }

        splits = self._validation.build_walk_forward_splits(
            vec_panel.dates,
            train_days=request.train_days,
            test_days=request.test_days,
            step_days=request.step_days,
            purge_days=request.purge_days,
            embargo_days=request.embargo_days,
            expanding=request.expanding,
        )
        base_cfg = request.base_config.to_vectorized(
            is_etf=(request.asset_class == "etf")
        )

        fold_metrics: list[WalkForwardFoldSpec] = []
        stitched_oos_by_date: dict[str, float] = {}
        is_trial_sharpes: list[float] = []
        for split in splits:
            train_panel = _slice_panel(vec_panel, split.train_indices)
            test_panel = _slice_panel(vec_panel, split.test_indices)
            train_idx = np.asarray(split.train_indices, dtype=np.int64)
            test_idx = np.asarray(split.test_indices, dtype=np.int64)

            best_val = request.param_values[0]
            best_is_sharpe = -math.inf
            best_cfg = base_cfg
            best_expr = rendered_exprs[0]

            for val in request.param_values:
                expr = _render_template(
                    request.expression_template, {request.param_name: val}
                )
                cfg = (
                    _apply_config_param(base_cfg, request.param_name, val)
                    if request.param_name in _CONFIG_SWEEP_KEYS
                    else base_cfg
                )
                is_res = self._engine.run(
                    train_panel,
                    signals=expr_signals[expr][train_idx],
                    config=cfg,
                )
                is_trial_sharpes.append(is_res.sharpe)
                if is_res.sharpe > best_is_sharpe:
                    best_is_sharpe = is_res.sharpe
                    best_val = val
                    best_cfg = cfg
                    best_expr = expr

            oos_res = self._engine.run(
                test_panel,
                signals=expr_signals[best_expr][test_idx],
                config=best_cfg,
            )
            # Deduplicate overlapping OOS dates so step_days + embargo_days < test_days
            # never double-compounds sessions or inflates DSR observation count.
            for oos_dt, oos_ret in zip(
                oos_res.dates, oos_res.daily_returns, strict=True
            ):
                stitched_oos_by_date.setdefault(oos_dt, oos_ret)
            fold_metrics.append(
                WalkForwardFoldSpec(
                    fold_index=split.fold_index,
                    train_start=split.train_start,
                    train_end=split.train_end,
                    test_start=split.test_start,
                    test_end=split.test_end,
                    in_sample_sharpe=(
                        0.0 if not math.isfinite(best_is_sharpe) else best_is_sharpe
                    ),
                    out_of_sample_sharpe=oos_res.sharpe,
                    out_of_sample_annual_return_pct=oos_res.annual_return * 100.0,
                    out_of_sample_max_drawdown_pct=oos_res.max_drawdown * 100.0,
                    best_params={request.param_name: best_val},
                )
            )

        stitched_oos_rets = [
            stitched_oos_by_date[dt] for dt in sorted(stitched_oos_by_date)
        ]
        summary = self._validation.summarize_walk_forward(
            fold_metrics,
            combined_oos_daily_returns=stitched_oos_rets,
        )
        trial_count, trial_samples = self._record_or_read_trials(
            request.strategy_family,
            is_trial_sharpes,
            record=bool(is_trial_sharpes),
            min_count=max(1, len(request.param_values)),
        )
        dsr = self._validation.compute_deflated_sharpe(
            stitched_oos_rets,
            n_trials=trial_count,
            trial_sharpes=trial_samples,
        )
        return WalkForwardOutput(
            summary=summary,
            dsr=dsr,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def run_capacity_curve(
        self,
        request: CapacityCurveRequest,
    ) -> CapacityCurveOutput:
        """Compute 500k / 5M / 20M CNY capacity degradation curve on one panel."""
        t0 = time.perf_counter()
        masked_panel, vec_panel, _ = self._load_evaluated_panel(
            expressions=(request.expression,),
            clock=request.clock,
            start_date=request.start_date,
            end_date=request.end_date,
            asset_class=request.asset_class,
            instrument_ids=request.instrument_ids,
            mask=request.mask,
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        signals = self._evaluate_signal_on_panel(
            request.expression,
            full_masked_panel=masked_panel,
            vec_panel=vec_panel,
            start_date=request.start_date,
            cutoff=cutoff,
            preprocess=request.preprocess,
        )
        cfg = request.base_config.to_vectorized(is_etf=(request.asset_class == "etf"))
        points = compute_capacity_curve(
            vec_panel,
            signals=signals,
            base_config=cfg,
            capital_levels=request.capital_levels,
        )
        return CapacityCurveOutput(
            points=points,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )
