"""Dual-speed backtest orchestration: Track 1, 2D sweep, WF, capacity, DSR/PBO."""

from __future__ import annotations

import hashlib
import math
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import date, timedelta
from pathlib import Path
from typing import Literal, Protocol, TypeVar, cast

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
    signals_to_target_weights,
)
from ditto_backtest.vectorized.models import (
    AllocationMethod,
    MacroRegimeFilter,
    ParameterAxis,
    ParameterSweepResult,
    PriceMode,
    RebalanceFreq,
    TrailingStopMode,
    VectorizedBacktestConfig,
    VectorizedBacktestResult,
    VectorizedMarketPanel,
)
from ditto_backtest.vectorized.parameter_sweep import (
    CONFIG_SWEEP_KEYS,
    apply_named_param,
    run_parameter_sweep_2d,
)
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.aliases import normalize_dsl_column_name
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.expression.contracts import CompiledDerivedExpression
from ditto_features.expression.diagnostics import ExpressionCompileError
from ditto_features.panel.panel_builder import (
    AssetClass,
    FactorPanelBuilder,
    PanelBuildRequest,
)
from ditto_features.panel.pipeline import (
    PreprocessConfig,
    apply_factor_preprocessing,
    wrap_compile_error,
)
from ditto_features.panel.tradable_mask import (
    TRADABLE_MASK_COL,
    TradableMaskConfig,
    apply_tradable_mask,
)
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation import json_dumps_bytes
from ditto_strategy.macro_regime import evaluate_macro_risk_off_map
from ditto_strategy.specs.models import ScreenerFilterRule
from ditto_strategy.trial_counter import (
    StrategyTrialCounterStorePort,
    TrialCounterResetAudit,
    TrialDedupEntry,
    TrialScope,
)

from ditto_application.contracts.validation import (
    CscvPboView,
    DeflatedSharpeView,
    ValidationToolsPort,
    WalkForwardFoldSpec,
    WalkForwardSummaryView,
    WalkForwardVerificationStatus,
)
from ditto_application.exceptions import AppCommandError, AppValidationError
from ditto_application.processes.execution._pit_target_schedule import (
    format_pit_weight_schedule,
    select_pit_signal_rows,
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
    "extra_filter_dependencies",
    "list_classic_backtest_recipes",
    "mask_ineligible_scores",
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
    rebalance_weekday_offset: int | None = None
    price_mode: PriceMode = "next_open"
    top_k: int = 20
    exit_rank: int | None = None
    allocation_method: AllocationMethod | None = None
    cash_target: float = 0.0
    max_single_weight: float = 1.0
    min_weight: float = 0.0
    turnover_penalty_lambda: float | None = None
    max_industry_weight: float | None = None
    macro_regime_filter: MacroRegimeFilter = "none"
    breadth_min_pct: float | None = None
    april_small_cap_empty: bool = False
    benchmark_ma_window: int | None = None
    trailing_stop_pct: float | None = None
    trailing_stop_mode: TrailingStopMode = "none"
    trailing_stop_value: float | None = None
    target_vol_annual: float | None = None
    defensive_asset_instrument_id: int | None = None
    commission_rate: float = 0.0003
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    base_slippage_bps: float = 2.0
    impact_model: Literal["none", "square_root"] = "square_root"
    impact_y: float = 0.25
    max_adv_participation: float = 0.05
    is_etf: bool = False

    def to_vectorized(self, *, is_etf: bool) -> VectorizedBacktestConfig:
        """Convert to concrete Track 1 VectorizedBacktestConfig."""
        return VectorizedBacktestConfig(
            initial_cash=self.initial_cash,
            rebalance_freq=self.rebalance_freq,
            rebalance_interval_days=self.rebalance_interval_days,
            rebalance_weekday_offset=self.rebalance_weekday_offset,
            price_mode=self.price_mode,
            top_k=self.top_k,
            exit_rank=self.exit_rank,
            allocation_method=self.allocation_method,
            cash_target=self.cash_target,
            max_single_weight=self.max_single_weight,
            min_weight=self.min_weight,
            turnover_penalty_lambda=self.turnover_penalty_lambda,
            max_industry_weight=self.max_industry_weight,
            macro_regime_filter=self.macro_regime_filter,
            breadth_min_pct=self.breadth_min_pct,
            april_small_cap_empty=self.april_small_cap_empty,
            benchmark_ma_window=self.benchmark_ma_window,
            trailing_stop_pct=self.trailing_stop_pct,
            trailing_stop_mode=self.trailing_stop_mode,
            trailing_stop_value=self.trailing_stop_value,
            target_vol_annual=self.target_vol_annual,
            defensive_asset_instrument_id=self.defensive_asset_instrument_id,
            commission_rate=self.commission_rate,
            stamp_duty_rate=self.stamp_duty_rate,
            transfer_fee_rate=self.transfer_fee_rate,
            base_slippage_bps=self.base_slippage_bps,
            impact_model=self.impact_model,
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
    min_market_cap: float | None = None
    max_market_cap: float | None = None
    filter_rules: tuple[ScreenerFilterRule, ...] = ()
    spec_hash: str | None = None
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
    trial_incremented: bool = False
    trial_note: str | None = None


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
    min_market_cap: float | None = None
    max_market_cap: float | None = None
    filter_rules: tuple[ScreenerFilterRule, ...] = ()
    record_trials: bool = True


@dataclass(frozen=True, slots=True)
class ParameterSweepOutput:
    """Complete 2D parameter heatmap + DSR + CSCV PBO result."""

    sweep: ParameterSweepResult
    dsr: DeflatedSharpeView | None
    pbo: CscvPboView | None
    trial_count: int
    strategy_family: str
    trial_incremented: bool = False
    newly_recorded_trials: int = 0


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
    min_market_cap: float | None = None
    max_market_cap: float | None = None
    filter_rules: tuple[ScreenerFilterRule, ...] = ()
    spec_hash: str | None = None
    record_trials: bool = True


@dataclass(frozen=True, slots=True)
class WalkForwardOutput:
    """Aggregated Walk-Forward OOS verification result + DSR."""

    summary: WalkForwardSummaryView
    dsr: DeflatedSharpeView
    elapsed_ms: float
    verification_status: WalkForwardVerificationStatus = "verified"
    required_min_days: int | None = None
    observed_days: int | None = None
    trial_incremented: bool = False
    trial_note: str | None = None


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
    min_market_cap: float | None = None
    max_market_cap: float | None = None
    filter_rules: tuple[ScreenerFilterRule, ...] = ()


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
    *,
    defensive_asset_instrument_id: int | None = None,
) -> VectorizedMarketPanel:
    idx = np.asarray(indices, dtype=np.int64)
    first_i = int(idx[0]) if idx.size > 0 else 0
    pre_parts: list[npt.NDArray[np.float64]] = []
    if (
        panel.pre_window_index_close is not None
        and panel.pre_window_index_close.size > 0
    ):
        pre_parts.append(panel.pre_window_index_close.astype(np.float64, copy=False))
    if first_i > 0:
        if panel.benchmark_close is not None:
            pre_parts.append(
                panel.benchmark_close[:first_i].astype(np.float64, copy=False)
            )
        else:
            pre_close = panel.close[:first_i]
            finite = np.isfinite(pre_close) & (pre_close > 0.0)
            if (
                defensive_asset_instrument_id is not None
                and defensive_asset_instrument_id in panel.instrument_ids
            ):
                def_col = panel.instrument_ids.index(defensive_asset_instrument_id)
                finite = finite.copy()
                finite[:, def_col] = False
            # Compound equal-weight daily simple returns from pre_window anchor
            # so fold boundaries never suffer raw-price vs return-index scale jumps.
            anchor = 100.0
            if pre_parts and pre_parts[-1].size > 0:
                last_pre = float(pre_parts[-1][-1])
                if math.isfinite(last_pre) and last_pre > 0.0:
                    anchor = last_pre
            in_panel_prefix = np.empty(first_i, dtype=np.float64)
            level = anchor
            in_panel_prefix[0] = level
            for t in range(1, first_i):
                valid_pair = finite[t] & finite[t - 1]
                if np.any(valid_pair):
                    ew_ret = float(
                        np.mean(
                            pre_close[t, valid_pair] / pre_close[t - 1, valid_pair]
                            - 1.0
                        )
                    )
                    if math.isfinite(ew_ret):
                        level *= max(1.0 + ew_ret, 1e-6)
                in_panel_prefix[t] = level
            pre_parts.append(in_panel_prefix)
    sliced_pre_idx = (
        np.ascontiguousarray(np.concatenate(pre_parts)) if pre_parts else None
    )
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
        breadth_pct=(
            np.ascontiguousarray(panel.breadth_pct[idx])
            if panel.breadth_pct is not None
            else None
        ),
        pre_window_index_close=sliced_pre_idx,
        high=(
            np.ascontiguousarray(panel.high[idx]) if panel.high is not None else None
        ),
        low=(np.ascontiguousarray(panel.low[idx]) if panel.low is not None else None),
        atr_20=(
            np.ascontiguousarray(panel.atr_20[idx])
            if panel.atr_20 is not None
            else None
        ),
        industries=panel.industries,
        industries_by_date=(
            tuple(panel.industries_by_date[int(i)] for i in idx)
            if panel.industries_by_date is not None
            else None
        ),
        is_etf_mask=panel.is_etf_mask,
        t_plus_1_mask=panel.t_plus_1_mask,
        benchmark_close=(
            np.ascontiguousarray(panel.benchmark_close[idx])
            if panel.benchmark_close is not None
            else None
        ),
        is_macro_risk_off=(
            np.ascontiguousarray(panel.is_macro_risk_off[idx])
            if panel.is_macro_risk_off is not None
            else None
        ),
    )


def extra_filter_dependencies(
    *,
    min_market_cap: float | None,
    max_market_cap: float | None,
    filter_rules: Sequence[ScreenerFilterRule],
) -> tuple[str, ...]:
    """Return extra Lake v2 panel columns needed by market-cap & filter rules."""
    deps: list[str] = []
    if min_market_cap is not None or max_market_cap is not None:
        deps.append("eq.total_market_cap")
    for rule in filter_rules:
        col = normalize_dsl_column_name(rule.column.strip())
        if col.startswith(("eq.", "fin.", "etf.", "macro.")):
            deps.append(col)
    return tuple(dict.fromkeys(deps))


_extra_filter_dependencies = extra_filter_dependencies


def _config_required_lookback(cfg: DualSpeedScreenConfig) -> int:
    lb = 0
    if cfg.breadth_min_pct is not None:
        lb = max(lb, 20)
    if cfg.trailing_stop_mode == "atr_multiple" or cfg.target_vol_annual is not None:
        lb = max(lb, 25)
    if cfg.benchmark_ma_window is not None:
        lb = max(lb, int(cfg.benchmark_ma_window))
    if (
        cfg.allocation_method
        in (
            "risk_parity",
            "cvxpy_turnover_penalized",
            "cvxpy_cvar",
            "cvxpy_risk_parity",
        )
        or cfg.macro_regime_filter == "risk_on_only"
    ):
        lb = max(lb, 60)
    return lb


def _compute_panel_warmup_atr20(
    masked_panel: pl.DataFrame,
    *,
    vec_panel: VectorizedMarketPanel,
    start_date: date,
    cutoff: date,
) -> npt.NDArray[np.float64] | None:
    """Precompute strictly causal 20d ATR with warmup bars before ``start_date``."""
    if masked_panel.is_empty() or not vec_panel.dates or not vec_panel.instrument_ids:
        return None
    close_col = next(
        (
            c
            for c in ("adj_close", "eq.close", "etf.close", "close")
            if c in masked_panel.columns
        ),
        None,
    )
    if close_col is None:
        return None
    high_col = next(
        (
            c
            for c in ("eq.high", "etf.high", "market.high", "high")
            if c in masked_panel.columns
        ),
        None,
    )
    low_col = next(
        (
            c
            for c in ("eq.low", "etf.low", "market.low", "low")
            if c in masked_panel.columns
        ),
        None,
    )
    hist = masked_panel.filter(pl.col("trade_date") <= cutoff).sort(
        ["instrument_id", "trade_date"]
    )
    if hist.is_empty():
        return None
    c_expr = pl.col(close_col).cast(pl.Float64, strict=False)
    prev_c = c_expr.shift(1).over("instrument_id")
    if high_col is not None and low_col is not None:
        h_expr = pl.col(high_col).cast(pl.Float64, strict=False)
        l_expr = pl.col(low_col).cast(pl.Float64, strict=False)
        hl = (h_expr - l_expr).abs()
        hc = (h_expr - prev_c).abs()
        lc = (l_expr - prev_c).abs()
        tr_expr = (
            pl.when(prev_c.is_not_null())
            .then(pl.max_horizontal(hl, hc, lc))
            .otherwise(hl)
        )
    else:
        tr_expr = (c_expr - prev_c).abs()
    with_atr = hist.with_columns(
        tr_expr.rolling_mean(window_size=20, min_samples=2)
        .over("instrument_id")
        .alias("__atr20__")
    ).filter((pl.col("trade_date") >= start_date) & pl.col("__atr20__").is_not_null())
    mat = np.full(
        (len(vec_panel.dates), len(vec_panel.instrument_ids)),
        np.nan,
        dtype=np.float64,
    )
    if with_atr.is_empty():
        return mat
    date_idx = {d: i for i, d in enumerate(vec_panel.dates)}
    inst_idx = {iid: j for j, iid in enumerate(vec_panel.instrument_ids)}
    for row in with_atr.select("trade_date", "instrument_id", "__atr20__").iter_rows(
        named=True
    ):
        ti = date_idx.get(str(row["trade_date"]))
        ni = inst_idx.get(int(row["instrument_id"]))
        val = row["__atr20__"]
        if ti is not None and ni is not None and val is not None:
            fval = float(val)
            if math.isfinite(fval):
                mat[ti, ni] = fval
    return mat


def _append_defensive_etf_column(
    vec_panel: VectorizedMarketPanel,
    *,
    defensive_id: int,
    defensive_frame: pl.DataFrame,
    base_is_etf: bool,
) -> VectorizedMarketPanel:
    """Append one defensive ETF column aligned to ``vec_panel.dates``."""
    t_len = len(vec_panel.dates)
    n_len = len(vec_panel.instrument_ids)
    if (
        t_len == 0
        or defensive_id in vec_panel.instrument_ids
        or defensive_frame.is_empty()
    ):
        return vec_panel

    date_idx = {d: i for i, d in enumerate(vec_panel.dates)}
    cols = {
        "close": "adj_close" if "adj_close" in defensive_frame.columns else "close",
        "open": "adj_open" if "adj_open" in defensive_frame.columns else "open",
    }
    cols["vwap"] = (
        "adj_vwap" if "adj_vwap" in defensive_frame.columns else cols["close"]
    )
    cols["high"] = next(
        (c for c in ("etf.high", "high") if c in defensive_frame.columns), cols["close"]
    )
    cols["low"] = next(
        (c for c in ("etf.low", "low") if c in defensive_frame.columns), cols["close"]
    )

    col_close, col_open, col_vwap, col_high, col_low, col_adv = (
        np.full((t_len, 1), np.nan, dtype=np.float64) for _ in range(6)
    )
    col_susp, col_ow, col_lu, col_ld = (
        np.zeros((t_len, 1), dtype=np.bool_) for _ in range(4)
    )
    col_vol = np.full((t_len, 1), 0.01, dtype=np.float64)

    for row in defensive_frame.iter_rows(named=True):
        ti = date_idx.get(str(row["trade_date"]))
        if ti is None:
            continue
        c_val = row.get(cols["close"])
        if c_val is not None and math.isfinite(float(c_val)):
            cf = float(c_val)
            col_close[ti, 0] = cf
            col_open[ti, 0] = float(row.get(cols["open"]) or cf)
            col_vwap[ti, 0] = float(row.get(cols["vwap"]) or cf)
            col_high[ti, 0] = float(row.get(cols["high"]) or cf)
            col_low[ti, 0] = float(row.get(cols["low"]) or cf)
        col_susp[ti, 0] = bool(row.get("is_suspended", False))
        col_ow[ti, 0] = bool(row.get("is_one_word_limit", False))
        col_lu[ti, 0] = bool(row.get("is_limit_up", False))
        col_ld[ti, 0] = bool(row.get("is_limit_down", False))
        a_val = row.get("adv_20d")
        if a_val is not None and math.isfinite(float(a_val)):
            col_adv[ti, 0] = float(a_val)
        vol_val = row.get("volatility_20d")
        if vol_val is not None and math.isfinite(float(vol_val)):
            col_vol[ti, 0] = float(vol_val)

    base_etf_mask = (
        vec_panel.is_etf_mask
        if vec_panel.is_etf_mask is not None
        else np.full(n_len, base_is_etf, dtype=np.bool_)
    )
    new_etf_mask = np.concatenate([base_etf_mask, np.array([True], dtype=np.bool_)])
    new_high = (
        np.hstack([vec_panel.high, col_high]) if vec_panel.high is not None else None
    )
    new_low = np.hstack([vec_panel.low, col_low]) if vec_panel.low is not None else None
    new_atr = (
        np.hstack([vec_panel.atr_20, np.full((t_len, 1), np.nan, dtype=np.float64)])
        if vec_panel.atr_20 is not None
        else None
    )
    new_ind = (
        (*vec_panel.industries, "DefensiveETF")
        if vec_panel.industries is not None
        else None
    )
    new_ind_by_date = (
        tuple((*row, "DefensiveETF") for row in vec_panel.industries_by_date)
        if vec_panel.industries_by_date is not None
        else None
    )
    new_t_plus_1 = (
        np.append(vec_panel.t_plus_1_mask, False)
        if vec_panel.t_plus_1_mask is not None
        else None
    )
    return VectorizedMarketPanel(
        dates=vec_panel.dates,
        instrument_ids=(*vec_panel.instrument_ids, defensive_id),
        open=np.ascontiguousarray(np.hstack([vec_panel.open, col_open])),
        close=np.ascontiguousarray(np.hstack([vec_panel.close, col_close])),
        vwap=np.ascontiguousarray(np.hstack([vec_panel.vwap, col_vwap])),
        is_suspended=np.ascontiguousarray(
            np.hstack([vec_panel.is_suspended, col_susp])
        ),
        is_one_word_limit=np.ascontiguousarray(
            np.hstack([vec_panel.is_one_word_limit, col_ow])
        ),
        is_limit_up=np.ascontiguousarray(np.hstack([vec_panel.is_limit_up, col_lu])),
        is_limit_down=np.ascontiguousarray(
            np.hstack([vec_panel.is_limit_down, col_ld])
        ),
        adv_20d=np.ascontiguousarray(np.hstack([vec_panel.adv_20d, col_adv])),
        volatility_20d=np.ascontiguousarray(
            np.hstack([vec_panel.volatility_20d, col_vol])
        ),
        breadth_pct=vec_panel.breadth_pct,
        pre_window_index_close=vec_panel.pre_window_index_close,
        high=np.ascontiguousarray(new_high) if new_high is not None else None,
        low=np.ascontiguousarray(new_low) if new_low is not None else None,
        atr_20=np.ascontiguousarray(new_atr) if new_atr is not None else None,
        industries=new_ind,
        industries_by_date=new_ind_by_date,
        is_etf_mask=new_etf_mask,
        t_plus_1_mask=new_t_plus_1,
        benchmark_close=vec_panel.benchmark_close,
        is_macro_risk_off=vec_panel.is_macro_risk_off,
    )


def _compute_panel_warmup_regime(
    masked_panel: pl.DataFrame,
    *,
    vec_panel: VectorizedMarketPanel,
    start_date: date,
    cutoff: date,
) -> tuple[npt.NDArray[np.float64] | None, npt.NDArray[np.float64] | None]:
    """Precompute strictly causal breadth & pre-window equal-weight index."""
    if masked_panel.is_empty() or not vec_panel.dates:
        return None, None
    close_col = (
        "adj_close"
        if "adj_close" in masked_panel.columns
        else ("close" if "close" in masked_panel.columns else None)
    )
    if close_col is None:
        return None, None
    hist = masked_panel.filter(pl.col("trade_date") <= cutoff)
    if hist.is_empty():
        return None, None

    with_ma = hist.sort(["instrument_id", "trade_date"]).with_columns(
        pl.col(close_col)
        .cast(pl.Float64, strict=False)
        .rolling_mean(window_size=20, min_samples=5)
        .over("instrument_id")
        .alias("__ma20__")
    )
    tradable_expr = (
        pl.col(TRADABLE_MASK_COL).fill_null(False)
        if TRADABLE_MASK_COL in with_ma.columns
        else pl.lit(True)
    )
    valid_b = with_ma.filter(
        tradable_expr
        & pl.col("__ma20__").is_not_null()
        & pl.col(close_col).is_not_null()
        & (pl.col("trade_date") >= start_date)
    )
    breadth_arr = np.full(len(vec_panel.dates), np.nan, dtype=np.float64)
    if not valid_b.is_empty():
        grouped = (
            valid_b.with_columns(
                (pl.col(close_col) > pl.col("__ma20__")).cast(pl.Float64).alias("__up")
            )
            .group_by("trade_date")
            .agg((pl.col("__up").mean() * 100.0).alias("__breadth"))
        )
        date_idx = {d: i for i, d in enumerate(vec_panel.dates)}
        for row in grouped.iter_rows(named=True):
            ti = date_idx.get(str(row["trade_date"]))
            bval = row["__breadth"]
            if ti is not None and bval is not None:
                breadth_arr[ti] = float(bval)

    pre_df = (
        hist.filter(pl.col("trade_date") < start_date)
        .sort(["instrument_id", "trade_date"])
        .with_columns(
            pl.col(close_col)
            .cast(pl.Float64, strict=False)
            .pct_change()
            .over("instrument_id")
            .alias("__ret__")
        )
        .group_by("trade_date")
        .agg(pl.col("__ret__").mean().alias("__ew_ret__"))
        .sort("trade_date")
    )
    pre_idx: npt.NDArray[np.float64] | None = None
    if not pre_df.is_empty():
        ew_rets = pre_df["__ew_ret__"].fill_null(0.0).to_numpy().astype(np.float64)
        pre_levels = np.empty(ew_rets.size, dtype=np.float64)
        level = 100.0
        for i, r in enumerate(ew_rets):
            if i > 0 and math.isfinite(float(r)):
                level *= max(1.0 + float(r), 1e-6)
            pre_levels[i] = level
        pre_idx = pre_levels
    return breadth_arr, pre_idx


def _filter_rule_expr(
    frame: pl.DataFrame,
    rule: ScreenerFilterRule,
) -> pl.Expr:
    raw_name = rule.column.strip()
    canonical_name = normalize_dsl_column_name(raw_name)
    col_name = (
        canonical_name
        if canonical_name in frame.columns
        else (raw_name if raw_name in frame.columns else canonical_name)
    )
    if col_name not in frame.columns:
        raise AppCommandError(f"unknown filter rule column: {col_name!r}")
    col = pl.col(col_name).cast(pl.Float64, strict=False)
    op_map = {
        "gt": col > rule.threshold,
        "gte": col >= rule.threshold,
        "lt": col < rule.threshold,
        "lte": col <= rule.threshold,
    }
    return col.is_not_null() & op_map.get(rule.operator, col <= rule.threshold)


def mask_ineligible_scores(
    frame: pl.DataFrame,
    *,
    factor_col: str,
    min_market_cap: float | None,
    max_market_cap: float | None,
    filter_rules: Sequence[ScreenerFilterRule],
) -> pl.DataFrame:
    """Null out ``factor_col`` on ineligible rows while keeping price bars intact."""
    if frame.is_empty():
        return frame
    eligible: pl.Expr = (
        pl.col(TRADABLE_MASK_COL).fill_null(False)
        if TRADABLE_MASK_COL in frame.columns
        else pl.lit(True)
    )
    if min_market_cap is not None or max_market_cap is not None:
        mv_col = next(
            (
                c
                for c in (
                    "eq.total_market_cap",
                    "total_market_cap",
                    "eq.total_mv",
                    "total_mv",
                )
                if c in frame.columns
            ),
            None,
        )
        if mv_col is None:
            raise AppCommandError(
                "market-cap filter requires 'eq.total_market_cap' or "
                "'total_market_cap' column in panel"
            )
        mv = pl.col(mv_col).cast(pl.Float64, strict=False)
        eligible = eligible & mv.is_not_null() & mv.is_finite()
        if min_market_cap is not None:
            eligible = eligible & (mv >= min_market_cap)
        if max_market_cap is not None:
            eligible = eligible & (mv <= max_market_cap)

    for rule in filter_rules:
        eligible = eligible & _filter_rule_expr(frame, rule)

    return frame.with_columns(
        pl.when(eligible)
        .then(pl.col(factor_col))
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias(factor_col)
    )


_TResult = TypeVar("_TResult")
_MAX_CONCURRENT_HEAVY_COMPUTE = 4
_MAX_WAITERS_HEAVY_COMPUTE = 8


def _apply_screen_config_param(
    cfg: DualSpeedScreenConfig,
    name: str,
    value: float | int | str,
) -> DualSpeedScreenConfig:
    if isinstance(value, str):
        return cfg
    overrides: dict[str, Callable[[float | int], DualSpeedScreenConfig]] = {
        "top_k": lambda v: replace(cfg, top_k=max(1, int(v))),
        "rebalance_interval_days": lambda v: replace(
            cfg, rebalance_interval_days=max(1, int(v))
        ),
        "rebalance_days": lambda v: replace(
            cfg, rebalance_interval_days=max(1, int(v))
        ),
        "max_adv_participation": lambda v: replace(
            cfg, max_adv_participation=max(0.0, float(v))
        ),
        "base_slippage_bps": lambda v: replace(
            cfg, base_slippage_bps=max(0.0, float(v))
        ),
        "impact_y": lambda v: replace(cfg, impact_y=max(0.0, float(v))),
        "max_single_weight": lambda v: replace(
            cfg, max_single_weight=min(1.0, max(1e-6, float(v)))
        ),
        "cash_target": lambda v: replace(
            cfg, cash_target=min(0.999999, max(0.0, float(v)))
        ),
    }
    fn = overrides.get(name)
    return fn(value) if fn is not None else cfg


def _make_dedup_key(
    *,
    scope: TrialScope,
    strategy_family: str,
    spec_fingerprint: str,
    start_date: date,
    end_date: date,
) -> str:
    payload = {
        "scope": scope,
        "strategy_family": strategy_family.strip(),
        "spec_fingerprint": spec_fingerprint,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
    }
    digest = hashlib.sha256(json_dumps_bytes(payload, sort_keys=True)).hexdigest()
    return f"{scope}:sha256:{digest}"


@dataclass(frozen=True, slots=True)
class _CandidateFingerprintSpec:
    expression: str
    spec_hash: str | None
    asset_class: AssetClass
    instrument_ids: tuple[int, ...] | None
    mask: TradableMaskConfig
    preprocess: PreprocessConfig
    config: DualSpeedScreenConfig
    min_market_cap: float | None
    max_market_cap: float | None
    filter_rules: Sequence[ScreenerFilterRule]


def _canonical_candidate_fingerprint(spec: _CandidateFingerprintSpec) -> str:
    if spec.spec_hash:
        return spec.spec_hash
    payload = {
        "expression": spec.expression.strip(),
        "asset_class": spec.asset_class,
        "instrument_ids": (
            list(spec.instrument_ids) if spec.instrument_ids is not None else None
        ),
        "mask": asdict(spec.mask),
        "preprocess": asdict(spec.preprocess),
        "min_market_cap": spec.min_market_cap,
        "max_market_cap": spec.max_market_cap,
        "filter_rules": [r.to_canonical_dict() for r in spec.filter_rules],
        "config": asdict(spec.config),
    }
    digest = hashlib.sha256(json_dumps_bytes(payload, sort_keys=True)).hexdigest()
    return f"candidate:sha256:{digest}"


def _canonical_fast_screen_fingerprint(request: FastScreenRequest) -> str:
    return _canonical_candidate_fingerprint(
        _CandidateFingerprintSpec(
            expression=request.expression,
            spec_hash=request.spec_hash,
            asset_class=request.asset_class,
            instrument_ids=request.instrument_ids,
            mask=request.mask,
            preprocess=request.preprocess,
            config=request.config,
            min_market_cap=request.min_market_cap,
            max_market_cap=request.max_market_cap,
            filter_rules=request.filter_rules,
        )
    )


def _canonical_walk_forward_fingerprint(request: WalkForwardRequest) -> str:
    payload = {
        "spec_hash": request.spec_hash,
        "expression_template": request.expression_template.strip(),
        "asset_class": request.asset_class,
        "instrument_ids": (
            list(request.instrument_ids) if request.instrument_ids is not None else None
        ),
        "mask": asdict(request.mask),
        "preprocess": asdict(request.preprocess),
        "min_market_cap": request.min_market_cap,
        "max_market_cap": request.max_market_cap,
        "filter_rules": [r.to_canonical_dict() for r in request.filter_rules],
        "base_config": asdict(request.base_config),
        "train_days": int(request.train_days),
        "test_days": int(request.test_days),
        "step_days": (
            int(request.step_days) if request.step_days is not None else None
        ),
        "purge_days": int(request.purge_days),
        "embargo_days": int(request.embargo_days),
        "expanding": bool(request.expanding),
        "param_name": request.param_name,
        "param_values": list(request.param_values),
    }
    digest = hashlib.sha256(json_dumps_bytes(payload, sort_keys=True)).hexdigest()
    return f"walk-forward:sha256:{digest}"


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise AppCommandError(
            "Backtest computation cancelled by caller",
            code="COMPUTATION_CANCELLED",
        )


@dataclass(slots=True)
class _InFlightCall:
    done: threading.Event = field(default_factory=threading.Event)
    value: object = None
    error: BaseException | None = None


class _SingleflightBoundedGate:
    """Coalesce identical heavy interactive computations with a bounded queue."""

    def __init__(
        self,
        *,
        max_in_flight: int = _MAX_CONCURRENT_HEAVY_COMPUTE,
        max_waiters: int = _MAX_WAITERS_HEAVY_COMPUTE,
    ) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._max_in_flight = max_in_flight
        self._max_waiters = max_waiters
        self._active = 0
        self._waiting = 0
        self._inflight: dict[str, _InFlightCall] = {}

    def _acquire(self, key: str) -> tuple[_InFlightCall, bool]:
        with self._cond:
            if (existing := self._inflight.get(key)) is not None:
                return existing, False
            if self._active >= self._max_in_flight:
                if self._waiting >= self._max_waiters:
                    raise AppCommandError(
                        "Interactive backtest queue is full; retry shortly",
                        code="COMPUTATION_QUEUE_FULL",
                    )
                self._waiting += 1
                try:
                    while self._active >= self._max_in_flight:
                        self._cond.wait()
                finally:
                    self._waiting -= 1
                if (existing := self._inflight.get(key)) is not None:
                    return existing, False
            flight = _InFlightCall()
            self._inflight[key] = flight
            self._active += 1
            return flight, True

    def run(self, key: str, fn: Callable[[], _TResult]) -> _TResult:
        """Execute ``fn`` once per concurrent ``key`` under bounded concurrency."""
        flight, owner = self._acquire(key)
        if not owner:
            flight.done.wait()
            if flight.error is not None:
                raise flight.error
            return cast("_TResult", flight.value)

        try:
            result = fn()
            flight.value = result
            return result
        except BaseException as exc:
            flight.error = exc
            raise
        finally:
            with self._cond:
                self._inflight.pop(key, None)
                self._active -= 1
                flight.done.set()
                self._cond.notify_all()


@dataclass(frozen=True, slots=True)
class _PanelLoadSpec:
    expressions: Sequence[str]
    clock: QueryClock
    start_date: date
    end_date: date
    asset_class: AssetClass
    instrument_ids: tuple[int, ...] | None
    mask: TradableMaskConfig
    min_market_cap: float | None = None
    max_market_cap: float | None = None
    filter_rules: Sequence[ScreenerFilterRule] = ()
    extra_lookback: int = 0
    defensive_asset_instrument_id: int | None = None
    macro_regime_filter: MacroRegimeFilter = "none"


@dataclass(frozen=True, slots=True)
class _SignalEvalSpec:
    full_masked_panel: pl.DataFrame
    vec_panel: VectorizedMarketPanel
    start_date: date
    cutoff: date
    preprocess: PreprocessConfig
    min_market_cap: float | None = None
    max_market_cap: float | None = None
    filter_rules: Sequence[ScreenerFilterRule] = ()


class DualSpeedBacktestService:
    """Application facade uniting FactorPanelBuilder, Track 1 engine, and DSR/PBO."""

    def __init__(
        self,
        *,
        panel_builder: FactorPanelBuilder,
        validation: ValidationToolsPort,
        trial_counter_store: StrategyTrialCounterStorePort | None = None,
        state_root: Path | None = None,
        compiler: ExpressionCompiler | None = None,
    ) -> None:
        self._panel_builder = panel_builder
        self._trial_counter_store = trial_counter_store
        self._validation = validation
        self._compiler = compiler if compiler is not None else ExpressionCompiler()
        self._engine = VectorizedBacktestEngine()
        self._state_root = state_root
        self._compute_gate = _SingleflightBoundedGate()
        # In-memory fallback used ONLY when no SQLite trial_counter_store is wired.
        self._memory_dedup_keys: set[str] = set()
        self._memory_trial_counts: dict[str, int] = {}
        self._memory_trial_sharpes: dict[str, list[float]] = {}
        self._memory_lock = threading.Lock()

    @property
    def panel_builder(self) -> FactorPanelBuilder:
        """Expose the configured FactorPanelBuilder for StrategyV3 Track 2."""
        return self._panel_builder

    @property
    def validation_port(self) -> ValidationToolsPort:
        """Expose the ValidationToolsPort for StrategyV3 Track 2 DSR."""
        return self._validation

    def _record_entries_idempotent(
        self,
        *,
        strategy_family: str,
        entries: Sequence[TrialDedupEntry],
        trial_scope: TrialScope,
        record: bool,
        min_count: int = 1,
    ) -> tuple[int, tuple[float, ...], int]:
        family = strategy_family.strip()
        if self._trial_counter_store is not None:
            batch = self._trial_counter_store.record_strategy_trials_idempotent(
                family,
                entries,
                trial_scope=trial_scope,
                record=record,
            )
            samples = batch.counter.sharpe_samples
            if not samples and entries:
                samples = tuple(
                    float(e.sharpe)
                    for e in entries
                    if e.sharpe is not None and math.isfinite(float(e.sharpe))
                )
            return (
                max(min_count, batch.counter.trial_count),
                samples,
                batch.newly_recorded,
            )

        with self._memory_lock:
            existing_count = self._memory_trial_counts.get(family, 0)
            existing_samples = list(self._memory_trial_sharpes.get(family, []))
            newly_recorded = 0
            if record:
                for entry in entries:
                    if entry.dedup_key not in self._memory_dedup_keys:
                        self._memory_dedup_keys.add(entry.dedup_key)
                        newly_recorded += 1
                        if entry.sharpe is not None and math.isfinite(
                            float(entry.sharpe)
                        ):
                            existing_samples.append(float(entry.sharpe))
                if newly_recorded > 0:
                    existing_count += newly_recorded
                    self._memory_trial_counts[family] = existing_count
                    self._memory_trial_sharpes[family] = existing_samples[-1000:]
            if not existing_samples and entries:
                existing_samples = [
                    float(e.sharpe)
                    for e in entries
                    if e.sharpe is not None and math.isfinite(float(e.sharpe))
                ]
            return (
                max(min_count, existing_count),
                tuple(existing_samples),
                newly_recorded,
            )

    def record_or_dedup_trial(
        self,
        *,
        strategy_family: str,
        spec_fingerprint: str,
        start_date: date,
        end_date: date,
        sharpe: float,
        record: bool = True,
        already_persisted: bool = False,
    ) -> tuple[int, tuple[float, ...], bool, str]:
        """Record a candidate trial atomically once per (family, spec, window)."""
        dedup_key = _make_dedup_key(
            scope="candidate",
            strategy_family=strategy_family,
            spec_fingerprint=spec_fingerprint,
            start_date=start_date,
            end_date=end_date,
        )
        entry = TrialDedupEntry(
            dedup_key=dedup_key,
            spec_fingerprint=spec_fingerprint,
            sharpe=sharpe,
        )
        if not record:
            count, samples, _ = self._record_entries_idempotent(
                strategy_family=strategy_family,
                entries=(entry,),
                trial_scope="candidate",
                record=False,
                min_count=1,
            )
            return (
                count,
                samples,
                False,
                (
                    "Trial recording disabled (record_trial=false); "
                    "DSR evaluated against existing N."
                ),
            )
        if already_persisted:
            count, samples, _ = self._record_entries_idempotent(
                strategy_family=strategy_family,
                entries=(entry,),
                trial_scope="candidate",
                record=False,
                min_count=1,
            )
            return (
                count,
                samples,
                False,
                (
                    "Identical (strategy_family, spec_hash, start_date, end_date) "
                    f"re-run; trial count unchanged (N={count})."
                ),
            )
        count, samples, newly_recorded = self._record_entries_idempotent(
            strategy_family=strategy_family,
            entries=(entry,),
            trial_scope="candidate",
            record=True,
            min_count=1,
        )
        if newly_recorded == 0:
            return (
                count,
                samples,
                False,
                (
                    "Identical (strategy_family, spec_hash, start_date, end_date) "
                    f"re-run; trial count unchanged (N={count})."
                ),
            )
        return (
            count,
            samples,
            True,
            f"Recorded +1 new hypothesis trial for '{strategy_family}' (N={count}).",
        )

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
            err = wrap_compile_error(exc)
            raise AppValidationError(
                str(err),
                error_code=err.error_code,
                details=err.details,
            ) from exc

    def _resolve_macro_risk_off_mask(
        self,
        *,
        spec: _PanelLoadSpec,
        vec_panel: VectorizedMarketPanel,
    ) -> npt.NDArray[np.bool_] | None:
        if spec.macro_regime_filter != "risk_on_only" or not vec_panel.dates:
            return None
        macro_dates = [date.fromisoformat(d_str) for d_str in vec_panel.dates]
        risk_off_map = evaluate_macro_risk_off_map(
            lake_reader=self._panel_builder.aligned_lake_reader,
            reference_store=self._panel_builder.reference_store,
            dates=macro_dates,
            clock=spec.clock,
        )
        if risk_off_map is None:
            return None
        return np.asarray(
            [risk_off_map.get(d, False) for d in macro_dates],
            dtype=np.bool_,
        )

    def _load_evaluated_panel(
        self,
        spec: _PanelLoadSpec,
    ) -> tuple[pl.DataFrame, VectorizedMarketPanel, pl.DataFrame]:
        compiled_list = [
            self._compile(expr, key=f"ds_{i}")
            for i, expr in enumerate(spec.expressions)
        ]
        extra_deps = _extra_filter_dependencies(
            min_market_cap=spec.min_market_cap,
            max_market_cap=spec.max_market_cap,
            filter_rules=spec.filter_rules,
        )
        expr_deps = (
            dep for comp in compiled_list for dep in comp.analysis.dependencies
        )
        all_deps = tuple(dict.fromkeys([*expr_deps, *extra_deps]))
        max_lb = max(
            (comp.analysis.lookback for comp in compiled_list),
            default=0,
        )
        raw_panel = self._panel_builder.build_panel(
            PanelBuildRequest(
                clock=spec.clock,
                start_date=spec.start_date,
                end_date=spec.end_date,
                asset_class=spec.asset_class,
                dependencies=all_deps,
                lookback_days=max(max_lb, spec.extra_lookback),
                instrument_ids=spec.instrument_ids,
                mask_config=spec.mask,
            )
        )
        masked_panel, _ = apply_tradable_mask(raw_panel, spec.mask)
        cutoff = min(spec.end_date, spec.clock.as_of_date)
        window_df = (
            masked_panel.filter(
                (pl.col("trade_date") >= spec.start_date)
                & (pl.col("trade_date") <= cutoff)
            )
            if not masked_panel.is_empty()
            else masked_panel
        )
        vec_panel, _ = build_panel_from_dataframe(window_df)
        breadth_arr, pre_idx = _compute_panel_warmup_regime(
            masked_panel,
            vec_panel=vec_panel,
            start_date=spec.start_date,
            cutoff=cutoff,
        )
        bench_close_arr: npt.NDArray[np.float64] | None = None
        if vec_panel.dates:
            pad_days = max(max_lb, spec.extra_lookback)
            bench_start = spec.start_date - timedelta(days=int(pad_days * 1.6) + 30)
            bench_map = self._panel_builder.load_benchmark_close_series(
                clock=spec.clock,
                start_date=bench_start,
                end_date=cutoff,
            )
            if bench_map:
                bench_dates = sorted(bench_map)
                pre_bench = [bench_map[d] for d in bench_dates if d < spec.start_date]
                win_bench = np.full(len(vec_panel.dates), np.nan, dtype=np.float64)
                last_b = pre_bench[-1] if pre_bench else float("nan")
                has_win = False
                for i, d_str in enumerate(vec_panel.dates):
                    d_obj = date.fromisoformat(d_str)
                    if d_obj in bench_map:
                        last_b = bench_map[d_obj]
                        has_win = True
                    win_bench[i] = last_b
                if has_win:
                    bench_close_arr = win_bench
                    pre_idx = (
                        np.asarray(pre_bench, dtype=np.float64) if pre_bench else None
                    )
        atr20_arr = _compute_panel_warmup_atr20(
            masked_panel,
            vec_panel=vec_panel,
            start_date=spec.start_date,
            cutoff=cutoff,
        )
        macro_risk_off_arr = self._resolve_macro_risk_off_mask(
            spec=spec,
            vec_panel=vec_panel,
        )
        if (
            breadth_arr is not None
            or pre_idx is not None
            or atr20_arr is not None
            or bench_close_arr is not None
            or macro_risk_off_arr is not None
        ):
            vec_panel = replace(
                vec_panel,
                breadth_pct=breadth_arr,
                pre_window_index_close=pre_idx,
                atr_20=atr20_arr,
                benchmark_close=bench_close_arr,
                is_macro_risk_off=macro_risk_off_arr,
            )
        if (
            spec.defensive_asset_instrument_id is not None
            and spec.defensive_asset_instrument_id not in vec_panel.instrument_ids
            and vec_panel.dates
        ):
            def_df = self._panel_builder.build_panel(
                PanelBuildRequest(
                    clock=spec.clock,
                    start_date=spec.start_date,
                    end_date=spec.end_date,
                    asset_class="etf",
                    dependencies=(),
                    lookback_days=max(25, spec.extra_lookback),
                    instrument_ids=(spec.defensive_asset_instrument_id,),
                    mask_config=None,
                )
            )
            if not def_df.is_empty():
                def_win = def_df.filter(
                    (pl.col("trade_date") >= spec.start_date)
                    & (pl.col("trade_date") <= cutoff)
                )
                vec_panel = _append_defensive_etf_column(
                    vec_panel,
                    defensive_id=spec.defensive_asset_instrument_id,
                    defensive_frame=def_win,
                    base_is_etf=(spec.asset_class == "etf"),
                )
        return masked_panel, vec_panel, window_df

    def _evaluate_signal_on_panel(
        self,
        expression: str,
        spec: _SignalEvalSpec,
    ) -> npt.NDArray[np.float64]:
        if spec.full_masked_panel.is_empty() or not spec.vec_panel.dates:
            return np.empty(
                (len(spec.vec_panel.dates), len(spec.vec_panel.instrument_ids))
            )
        comp = self._compile(expression, key="eval")
        evaluated = comp.evaluate(spec.full_masked_panel, output="factor_value")
        pre = apply_factor_preprocessing(
            evaluated,
            factor_col="factor_value",
            config=spec.preprocess,
        )
        in_win = pre.filter(
            (pl.col("trade_date") >= spec.start_date)
            & (pl.col("trade_date") <= spec.cutoff)
        )
        eligible_win = mask_ineligible_scores(
            in_win,
            factor_col="factor_value",
            min_market_cap=spec.min_market_cap,
            max_market_cap=spec.max_market_cap,
            filter_rules=spec.filter_rules,
        )
        return _extract_signal_matrix(
            eligible_win, spec.vec_panel, factor_col="factor_value"
        )

    def prepare_panel_and_signals(
        self,
        request: FastScreenRequest,
    ) -> tuple[VectorizedMarketPanel, npt.NDArray[np.float64]]:
        """Build PIT-safe Track 1 market panel and preprocessed signal matrix."""
        masked_panel, vec_panel, _ = self._load_evaluated_panel(
            _PanelLoadSpec(
                expressions=(request.expression,),
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=request.asset_class,
                instrument_ids=request.instrument_ids,
                mask=request.mask,
                min_market_cap=request.min_market_cap,
                max_market_cap=request.max_market_cap,
                filter_rules=request.filter_rules,
                extra_lookback=_config_required_lookback(request.config),
                defensive_asset_instrument_id=request.config.defensive_asset_instrument_id,
                macro_regime_filter=request.config.macro_regime_filter,
            )
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        signals = self._evaluate_signal_on_panel(
            request.expression,
            _SignalEvalSpec(
                full_masked_panel=masked_panel,
                vec_panel=vec_panel,
                start_date=request.start_date,
                cutoff=cutoff,
                preprocess=request.preprocess,
                min_market_cap=request.min_market_cap,
                max_market_cap=request.max_market_cap,
                filter_rules=request.filter_rules,
            ),
        )
        return vec_panel, signals

    def generate_pit_target_weights(
        self,
        request: FastScreenRequest,
        *,
        rebalance_dates_override: frozenset[str] | None = None,
    ) -> dict[str, dict[int, float]]:
        """
        Generate strictly PIT next-session target weights from a StrategySpec.

        Signals evaluated at ``POST_CLOSE(D)`` are scheduled for execution on the
        next open trading session ``D+1`` (never at day ``D``'s own close), using
        the shared ``StrategyDecisionCore`` weight construction and regime filters.
        """
        min_panel_dates = 2
        ext_req = FastScreenRequest(
            expression=request.expression,
            clock=request.clock,
            start_date=request.start_date - timedelta(days=21),
            end_date=request.end_date,
            asset_class=request.asset_class,
            strategy_family=request.strategy_family,
            instrument_ids=request.instrument_ids,
            mask=request.mask,
            preprocess=request.preprocess,
            config=request.config,
            min_market_cap=request.min_market_cap,
            max_market_cap=request.max_market_cap,
            filter_rules=request.filter_rules,
            spec_hash=request.spec_hash,
            record_trial=False,
        )
        vec_panel, signals = self.prepare_panel_and_signals(ext_req)
        if len(vec_panel.dates) < min_panel_dates or not vec_panel.instrument_ids:
            return {}

        cfg = request.config.to_vectorized(is_etf=(request.asset_class == "etf"))
        active_sig_rows, exec_for_sig = select_pit_signal_rows(
            vec_panel.dates,
            start_iso=request.start_date.isoformat(),
            cutoff_iso=min(request.end_date, request.clock.as_of_date).isoformat(),
            cfg=cfg,
            rebalance_dates_override=rebalance_dates_override,
        )
        if not exec_for_sig:
            return {}

        weights_mat = signals_to_target_weights(
            signals,
            top_k=cfg.top_k,
            exit_rank=cfg.exit_rank,
            weight_scheme=cfg.weight_scheme,
            config=cfg,
            panel=vec_panel,
            active_rows=active_sig_rows,
        )
        return format_pit_weight_schedule(
            vec_panel=vec_panel,
            weights_mat=weights_mat,
            exec_for_sig=exec_for_sig,
            cfg=cfg,
        )

    def reset_trial_counters(
        self,
        *,
        archive_dir: Path | None = None,
        reason: str = "pre_v010_baseline_reset",
    ) -> TrialCounterResetAudit:
        """Archive and atomically reset DSR trial counters & dedup keys."""
        if self._trial_counter_store is None:
            raise AppCommandError(
                "No SQLite trial counter store configured for baseline reset",
                code="TRIAL_COUNTER_STORE_UNAVAILABLE",
            )
        target_archive = archive_dir
        if target_archive is None and self._state_root is not None:
            target_archive = self._state_root / "backups" / "trial_counter_resets"
        return self._trial_counter_store.reset_strategy_trial_counters(
            archive_dir=target_archive,
            reason=reason,
        )

    def run_fast_screen(self, request: FastScreenRequest) -> FastScreenOutput:
        """Run Track 1 vectorized screening, record trial counter, and compute DSR."""
        fingerprint = _canonical_fast_screen_fingerprint(request)
        sf_key = (
            f"fast_screen:{request.strategy_family.strip()}:{fingerprint}:"
            f"{request.start_date.isoformat()}:{request.end_date.isoformat()}:"
            f"{request.clock.as_of_date.isoformat()}:{request.record_trial}"
        )
        return self._compute_gate.run(
            sf_key, lambda: self._run_fast_screen_impl(request, fingerprint)
        )

    def _run_fast_screen_impl(
        self,
        request: FastScreenRequest,
        fingerprint: str,
    ) -> FastScreenOutput:
        t0 = time.perf_counter()
        masked_panel, vec_panel, _ = self._load_evaluated_panel(
            _PanelLoadSpec(
                expressions=(request.expression,),
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=request.asset_class,
                instrument_ids=request.instrument_ids,
                mask=request.mask,
                min_market_cap=request.min_market_cap,
                max_market_cap=request.max_market_cap,
                filter_rules=request.filter_rules,
                extra_lookback=_config_required_lookback(request.config),
                defensive_asset_instrument_id=request.config.defensive_asset_instrument_id,
                macro_regime_filter=request.config.macro_regime_filter,
            )
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        signals = self._evaluate_signal_on_panel(
            request.expression,
            _SignalEvalSpec(
                full_masked_panel=masked_panel,
                vec_panel=vec_panel,
                start_date=request.start_date,
                cutoff=cutoff,
                preprocess=request.preprocess,
                min_market_cap=request.min_market_cap,
                max_market_cap=request.max_market_cap,
                filter_rules=request.filter_rules,
            ),
        )
        cfg = request.config.to_vectorized(is_etf=(request.asset_class == "etf"))
        res = self._engine.run(vec_panel, signals=signals, config=cfg)

        trial_count, trial_samples, incremented, trial_note = (
            self.record_or_dedup_trial(
                strategy_family=request.strategy_family,
                spec_fingerprint=fingerprint,
                start_date=request.start_date,
                end_date=request.end_date,
                sharpe=res.sharpe,
                record=request.record_trial,
            )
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
            trial_incremented=incremented,
            trial_note=trial_note,
        )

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
        *,
        cancel_event: threading.Event | None = None,
    ) -> ParameterSweepOutput:
        """Run 2D parameter sweep with per-cell atomic dedup and DSR/PBO."""
        if cancel_event is not None:
            return self._run_parameter_sweep_impl(request, cancel_event=cancel_event)
        sweep_sig = hashlib.sha256(
            json_dumps_bytes(
                {
                    "family": request.strategy_family.strip(),
                    "template": request.expression_template.strip(),
                    "x": [request.param_x_name, list(request.param_x_values)],
                    "y": [request.param_y_name, list(request.param_y_values)],
                    "start": request.start_date.isoformat(),
                    "end": request.end_date.isoformat(),
                    "clock": request.clock.as_of_date.isoformat(),
                    "record": request.record_trials,
                    "config": asdict(request.base_config),
                },
                sort_keys=True,
            )
        ).hexdigest()
        return self._compute_gate.run(
            f"sweep:{sweep_sig}",
            lambda: self._run_parameter_sweep_impl(request, cancel_event=None),
        )

    def _run_parameter_sweep_impl(
        self,
        request: ParameterSweepRequest,
        *,
        cancel_event: threading.Event | None,
    ) -> ParameterSweepOutput:
        _check_cancel(cancel_event)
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
            _PanelLoadSpec(
                expressions=rendered_exprs,
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=request.asset_class,
                instrument_ids=request.instrument_ids,
                mask=request.mask,
                min_market_cap=request.min_market_cap,
                max_market_cap=request.max_market_cap,
                filter_rules=request.filter_rules,
                extra_lookback=_config_required_lookback(request.base_config),
                defensive_asset_instrument_id=request.base_config.defensive_asset_instrument_id,
                macro_regime_filter=request.base_config.macro_regime_filter,
            )
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        eval_spec = _SignalEvalSpec(
            full_masked_panel=masked_panel,
            vec_panel=vec_panel,
            start_date=request.start_date,
            cutoff=cutoff,
            preprocess=request.preprocess,
            min_market_cap=request.min_market_cap,
            max_market_cap=request.max_market_cap,
            filter_rules=request.filter_rules,
        )
        expr_cache: dict[str, npt.NDArray[np.float64]] = {}
        for expr in rendered_exprs:
            _check_cancel(cancel_event)
            expr_cache[expr] = self._evaluate_signal_on_panel(expr, eval_spec)

        base_cfg = request.base_config.to_vectorized(
            is_etf=(request.asset_class == "etf")
        )

        def _cell_factory(
            vx: float | int,
            vy: float | int,
            cfg: VectorizedBacktestConfig,
        ) -> tuple[VectorizedBacktestConfig, npt.NDArray[np.float64] | None]:
            _check_cancel(cancel_event)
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
        entries: list[TrialDedupEntry] = []
        for cell in sweep.cells:
            cell_expr = _render_template(
                request.expression_template,
                {
                    request.param_x_name: cell.x_value,
                    request.param_y_name: cell.y_value,
                },
            )
            cell_cfg = request.base_config
            if request.param_x_name in _CONFIG_SWEEP_KEYS:
                cell_cfg = _apply_screen_config_param(
                    cell_cfg, request.param_x_name, cell.x_value
                )
            if request.param_y_name in _CONFIG_SWEEP_KEYS:
                cell_cfg = _apply_screen_config_param(
                    cell_cfg, request.param_y_name, cell.y_value
                )
            cell_fp = _canonical_candidate_fingerprint(
                _CandidateFingerprintSpec(
                    expression=cell_expr,
                    spec_hash=None,
                    asset_class=request.asset_class,
                    instrument_ids=request.instrument_ids,
                    mask=request.mask,
                    preprocess=request.preprocess,
                    config=cell_cfg,
                    min_market_cap=request.min_market_cap,
                    max_market_cap=request.max_market_cap,
                    filter_rules=request.filter_rules,
                )
            )
            entries.append(
                TrialDedupEntry(
                    dedup_key=_make_dedup_key(
                        scope="candidate",
                        strategy_family=request.strategy_family,
                        spec_fingerprint=cell_fp,
                        start_date=request.start_date,
                        end_date=request.end_date,
                    ),
                    spec_fingerprint=cell_fp,
                    sharpe=cell.sharpe,
                )
            )
        trial_count, trial_samples, newly_recorded = self._record_entries_idempotent(
            strategy_family=request.strategy_family,
            entries=entries,
            trial_scope="candidate",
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
            trial_incremented=newly_recorded > 0,
            newly_recorded_trials=newly_recorded,
        )

    def run_walk_forward(
        self,
        request: WalkForwardRequest,
        *,
        cancel_event: threading.Event | None = None,
    ) -> WalkForwardOutput:
        """Execute flexible Walk-Forward validation with Purge & Embargo."""
        wf_fp = _canonical_walk_forward_fingerprint(request)
        if cancel_event is not None:
            return self._run_walk_forward_impl(
                request, wf_fingerprint=wf_fp, cancel_event=cancel_event
            )
        sf_key = (
            f"wf:{request.strategy_family.strip()}:{wf_fp}:"
            f"{request.start_date.isoformat()}:{request.end_date.isoformat()}:"
            f"{request.clock.as_of_date.isoformat()}:{request.record_trials}"
        )
        return self._compute_gate.run(
            sf_key,
            lambda: self._run_walk_forward_impl(
                request, wf_fingerprint=wf_fp, cancel_event=None
            ),
        )

    def _run_walk_forward_impl(
        self,
        request: WalkForwardRequest,
        *,
        wf_fingerprint: str,
        cancel_event: threading.Event | None,
    ) -> WalkForwardOutput:
        t0 = time.perf_counter()
        _check_cancel(cancel_event)
        rendered_exprs = list(
            dict.fromkeys(
                _render_template(request.expression_template, {request.param_name: val})
                for val in request.param_values
            )
        )
        masked_panel, vec_panel, _ = self._load_evaluated_panel(
            _PanelLoadSpec(
                expressions=rendered_exprs,
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=request.asset_class,
                instrument_ids=request.instrument_ids,
                mask=request.mask,
                min_market_cap=request.min_market_cap,
                max_market_cap=request.max_market_cap,
                filter_rules=request.filter_rules,
                extra_lookback=_config_required_lookback(request.base_config),
                defensive_asset_instrument_id=request.base_config.defensive_asset_instrument_id,
                macro_regime_filter=request.base_config.macro_regime_filter,
            )
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        eval_spec = _SignalEvalSpec(
            full_masked_panel=masked_panel,
            vec_panel=vec_panel,
            start_date=request.start_date,
            cutoff=cutoff,
            preprocess=request.preprocess,
            min_market_cap=request.min_market_cap,
            max_market_cap=request.max_market_cap,
            filter_rules=request.filter_rules,
        )
        expr_signals: dict[str, npt.NDArray[np.float64]] = {}
        for expr in rendered_exprs:
            _check_cancel(cancel_event)
            expr_signals[expr] = self._evaluate_signal_on_panel(expr, eval_spec)

        required_min_days = request.train_days + request.test_days
        observed_days = len(vec_panel.dates)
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
        for split in splits:
            _check_cancel(cancel_event)
            def_id = request.base_config.defensive_asset_instrument_id
            train_panel = _slice_panel(
                vec_panel,
                split.train_indices,
                defensive_asset_instrument_id=def_id,
            )
            test_panel = _slice_panel(
                vec_panel,
                split.test_indices,
                defensive_asset_instrument_id=def_id,
            )
            train_idx = np.asarray(split.train_indices, dtype=np.int64)
            test_idx = np.asarray(split.test_indices, dtype=np.int64)

            best_val = request.param_values[0]
            best_is_sharpe = -math.inf
            best_cfg = base_cfg
            best_expr = rendered_exprs[0]

            for val in request.param_values:
                _check_cancel(cancel_event)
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
            required_min_days=required_min_days,
            observed_days=observed_days,
        )
        trial_count, trial_samples, trial_incremented, trial_note = (
            self._record_walk_forward_trials(
                request=request,
                wf_fingerprint=wf_fingerprint,
                fold_count=len(fold_metrics),
                combined_oos_sharpe=summary.combined_oos_sharpe,
                observed_days=observed_days,
                required_min_days=required_min_days,
            )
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
            verification_status=summary.verification_status,
            required_min_days=required_min_days,
            observed_days=observed_days,
            trial_incremented=trial_incremented,
            trial_note=trial_note,
        )

    def _record_walk_forward_trials(
        self,
        *,
        request: WalkForwardRequest,
        wf_fingerprint: str,
        fold_count: int,
        combined_oos_sharpe: float,
        observed_days: int,
        required_min_days: int,
    ) -> tuple[int, tuple[float, ...], bool, str]:
        if fold_count <= 0:
            trial_count, trial_samples, _ = self._record_entries_idempotent(
                strategy_family=request.strategy_family,
                entries=(),
                trial_scope="walk_forward_design",
                record=False,
                min_count=1,
            )
            return (
                trial_count,
                trial_samples,
                False,
                (
                    f"Walk-Forward window insufficient ({observed_days} < "
                    f"{required_min_days} days); 0 folds, "
                    f"trial count unchanged (N={trial_count})."
                ),
            )
        entry = TrialDedupEntry(
            dedup_key=_make_dedup_key(
                scope="walk_forward_design",
                strategy_family=request.strategy_family,
                spec_fingerprint=wf_fingerprint,
                start_date=request.start_date,
                end_date=request.end_date,
            ),
            spec_fingerprint=wf_fingerprint,
            sharpe=combined_oos_sharpe,
        )
        if not request.record_trials:
            trial_count, trial_samples, _ = self._record_entries_idempotent(
                strategy_family=request.strategy_family,
                entries=(entry,),
                trial_scope="walk_forward_design",
                record=False,
                min_count=1,
            )
            return (
                trial_count,
                trial_samples,
                False,
                f"Walk-Forward trials not incremented (N={trial_count}).",
            )
        trial_count, trial_samples, newly_recorded = self._record_entries_idempotent(
            strategy_family=request.strategy_family,
            entries=(entry,),
            trial_scope="walk_forward_design",
            record=True,
            min_count=1,
        )
        if newly_recorded == 0:
            return (
                trial_count,
                trial_samples,
                False,
                (
                    "Identical Walk-Forward design and window already recorded; "
                    f"trial count unchanged (N={trial_count})."
                ),
            )
        return (
            trial_count,
            trial_samples,
            True,
            (
                "Recorded +1 Walk-Forward meta-strategy design trial "
                f"for '{request.strategy_family}' (N={trial_count})."
            ),
        )

    def run_capacity_curve(
        self,
        request: CapacityCurveRequest,
    ) -> CapacityCurveOutput:
        """Compute 500k / 5M / 20M CNY capacity degradation curve on one panel."""
        t0 = time.perf_counter()
        masked_panel, vec_panel, _ = self._load_evaluated_panel(
            _PanelLoadSpec(
                expressions=(request.expression,),
                clock=request.clock,
                start_date=request.start_date,
                end_date=request.end_date,
                asset_class=request.asset_class,
                instrument_ids=request.instrument_ids,
                mask=request.mask,
                min_market_cap=request.min_market_cap,
                max_market_cap=request.max_market_cap,
                filter_rules=request.filter_rules,
                extra_lookback=_config_required_lookback(request.base_config),
                defensive_asset_instrument_id=request.base_config.defensive_asset_instrument_id,
                macro_regime_filter=request.base_config.macro_regime_filter,
            )
        )
        cutoff = min(request.end_date, request.clock.as_of_date)
        signals = self._evaluate_signal_on_panel(
            request.expression,
            _SignalEvalSpec(
                full_masked_panel=masked_panel,
                vec_panel=vec_panel,
                start_date=request.start_date,
                cutoff=cutoff,
                preprocess=request.preprocess,
                min_market_cap=request.min_market_cap,
                max_market_cap=request.max_market_cap,
                filter_rules=request.filter_rules,
            ),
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
