"""Pydantic request and response models for Dual-Speed Backtest & Validation API."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models.factor_lab import (
    AssetClassParam,
    FactorMaskConfigRequest,
    FactorPreprocessConfigRequest,
)
from ditto_apps.models.unit_normalization import map_domain_payload, pct_to_rate

__all__ = [
    "CapacityCurvePointResponse",
    "CapacityCurveRequest",
    "CapacityCurveResponse",
    "ClassicBacktestRecipeResponse",
    "CscvPboResponse",
    "DeflatedSharpeResponse",
    "DrawdownAnatomyResponse",
    "FastScreenRequest",
    "FastScreenResponse",
    "MonthlyReturnRowResponse",
    "ParameterSweepCellResponse",
    "ParameterSweepRequest",
    "ParameterSweepResponse",
    "RegimePerformanceRowResponse",
    "RollingMetricPointResponse",
    "TearsheetAnalyticsResponse",
    "WalkForwardFoldResponse",
    "WalkForwardRequest",
    "WalkForwardResponse",
]

type PriceModeParam = Literal["next_open", "next_vwap", "close"]
type RebalanceFreqParam = Literal["daily", "weekly", "monthly"]
type NumericSweepParam = float | int
type SweepParamValue = float | int | str


class ClassicBacktestRecipeResponse(BaseModel):
    """Built-in A-share/ETF cold-start backtest recipe."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    recipe_id: str
    title: str
    description: str
    asset_class: AssetClassParam
    expression: str
    rebalance_freq: RebalanceFreqParam
    top_k: int
    price_mode: PriceModeParam
    impact_y: float
    max_adv_participation: float
    sweep_param_x_name: str
    sweep_param_x_values: tuple[float | int, ...]
    sweep_param_y_name: str
    sweep_param_y_values: tuple[float | int, ...]
    expression_template: str


class DeflatedSharpeResponse(BaseModel):
    """Deflated Sharpe Ratio diagnostic (244 A-share days)."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    observed_sharpe: float
    expected_max_sharpe: float
    sharpe_std_error: float
    deflated_sharpe_prob: float
    n_trials: int
    n_observations: int
    skewness: float
    excess_kurtosis: float
    is_statistically_significant: bool
    trial_incremented: bool = False
    trial_note: str | None = None


class CscvPboResponse(BaseModel):
    """CSCV Probability of Backtest Overfitting summary."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    pbo: float
    logit_mean: float
    logit_median: float
    oos_rank_mean: float
    oos_sharpe_mean: float
    is_oos_rank_corr: float
    n_partitions: int
    n_combinations: int
    n_trials: int
    degradation_slope: float


class DrawdownAnatomyResponse(BaseModel):
    """Top drawdown episode breakdown."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    rank: int
    peak_date: str
    trough_date: str
    recovery_date: str | None = None
    depth_rate: float
    underwater_days: int
    top_drag_instrument: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={"depth_pct": "depth_rate"},
        )


class MonthlyReturnRowResponse(BaseModel):
    """Calendar year x 12 months return heatmap row."""

    model_config = ConfigDict(extra="forbid")

    year: int
    months: dict[str, float | None]
    ytd_rate: float

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        if isinstance(data, dict) and "ytd_rate" not in data and "ytd_pct" in data:
            payload = dict(data)
            raw_months = payload.get("months")
            if isinstance(raw_months, dict):
                payload["months"] = {
                    str(k): (
                        pct_to_rate(v)
                        if isinstance(v, (int, float)) and not isinstance(v, bool)
                        else v
                    )
                    for k, v in raw_months.items()
                }
            return map_domain_payload(
                payload,
                pct_to_rate_fields={"ytd_pct": "ytd_rate"},
            )
        return map_domain_payload(
            data,
            pct_to_rate_fields={"ytd_pct": "ytd_rate"},
        )


class RollingMetricPointResponse(BaseModel):
    """Single rolling 60d/120d Sharpe & Beta point."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    trade_date: str
    rolling_sharpe_60d: float | None = None
    rolling_sharpe_120d: float | None = None
    rolling_beta_60d: float | None = None
    rolling_excess_60d_rate: float | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={
                "rolling_excess_60d_pct": "rolling_excess_60d_rate",
            },
        )


class CapacityCurvePointResponse(BaseModel):
    """Performance degradation at one capital tier."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    capital_cny: float
    annual_return_rate: float
    sharpe: float
    max_drawdown_rate: float
    cost_drag_rate: float
    adv_capped_orders: int

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={
                "annual_return_pct": "annual_return_rate",
                "max_drawdown_pct": "max_drawdown_rate",
                "cost_drag_pct": "cost_drag_rate",
            },
        )


class RegimePerformanceRowResponse(BaseModel):
    """Market regime performance slice."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    regime: str
    days: int
    annual_return_rate: float
    annual_volatility_rate: float
    sharpe: float
    max_drawdown_rate: float
    win_rate: float

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            pct_to_rate_fields={
                "annual_return_pct": "annual_return_rate",
                "annual_volatility_pct": "annual_volatility_rate",
                "max_drawdown_pct": "max_drawdown_rate",
                "win_rate_pct": "win_rate",
            },
        )


class TearsheetAnalyticsResponse(BaseModel):
    """Extended 5-dimension tearsheet analytics."""

    model_config = ConfigDict(extra="forbid")

    top_drawdowns: list[DrawdownAnatomyResponse]
    monthly_returns: list[MonthlyReturnRowResponse]
    rolling_metrics: list[RollingMetricPointResponse]
    regime_performance: list[RegimePerformanceRowResponse]
    capacity_curve: list[CapacityCurvePointResponse] = Field(default_factory=list)


class FastScreenRequest(BaseModel):
    """Track 1 vectorized fast-screen request."""

    model_config = ConfigDict(extra="forbid")

    expression: str = Field(min_length=1, max_length=4096)
    start_date: date
    end_date: date
    as_of_date: date | None = None
    asset_class: AssetClassParam = "stock"
    strategy_family: str = Field(
        default="adhoc_fast_screen", min_length=1, max_length=128
    )
    instrument_ids: list[int] | None = None
    initial_cash: float = Field(default=1_000_000.0, gt=0.0)
    rebalance_freq: RebalanceFreqParam = "weekly"
    rebalance_interval_days: int | None = Field(default=None, ge=1, le=244)
    price_mode: PriceModeParam = "next_open"
    top_k: int = Field(default=20, ge=1, le=500)
    commission_rate: float = Field(default=0.0003, ge=0.0, le=0.05)
    stamp_duty_rate: float = Field(default=0.0005, ge=0.0, le=0.05)
    transfer_fee_rate: float = Field(default=0.00001, ge=0.0, le=0.01)
    base_slippage_bps: float = Field(default=2.0, ge=0.0, le=500.0)
    impact_y: float = Field(default=0.25, ge=0.0, le=5.0)
    max_adv_participation: float = Field(default=0.05, ge=0.0, le=1.0)
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )
    record_trial: bool = True


class FastScreenResponse(BaseModel):
    """Track 1 vectorized fast-screen result with tearsheet and DSR."""

    model_config = ConfigDict(extra="forbid")

    strategy_family: str
    trial_count: int
    elapsed_ms: float
    total_return_rate: float
    annual_return_rate: float
    annual_volatility_rate: float
    sharpe: float
    calmar: float
    max_drawdown_rate: float
    total_turnover: float
    total_fees: float
    total_slippage: float
    cost_drag_rate: float
    adv_capped_orders: int
    blocked_orders: int
    nav_series: list[tuple[str, float]]
    dsr: DeflatedSharpeResponse
    tearsheet: TearsheetAnalyticsResponse
    trial_incremented: bool = False
    trial_note: str | None = None


class ParameterSweepRequest(BaseModel):
    """2D parameter plateau heatmap sweep request."""

    model_config = ConfigDict(extra="forbid")

    expression_template: str = Field(min_length=1, max_length=4096)
    start_date: date
    end_date: date
    as_of_date: date | None = None
    param_x_name: str = Field(min_length=1, max_length=64)
    param_x_values: list[NumericSweepParam] = Field(min_length=1, max_length=10)
    param_y_name: str = Field(min_length=1, max_length=64)
    param_y_values: list[NumericSweepParam] = Field(min_length=1, max_length=10)
    asset_class: AssetClassParam = "stock"
    strategy_family: str = Field(default="adhoc_sweep", min_length=1, max_length=128)
    instrument_ids: list[int] | None = None
    initial_cash: float = Field(default=1_000_000.0, gt=0.0)
    rebalance_freq: RebalanceFreqParam = "weekly"
    price_mode: PriceModeParam = "next_open"
    top_k: int = Field(default=20, ge=1, le=500)
    impact_y: float = Field(default=0.25, ge=0.0, le=5.0)
    max_adv_participation: float = Field(default=0.05, ge=0.0, le=1.0)
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )
    record_trials: bool = True


class ParameterSweepCellResponse(BaseModel):
    """Single cell in a 2D parameter plateau heatmap."""

    model_config = ConfigDict(extra="forbid")

    x_index: int
    y_index: int
    param_x: NumericSweepParam
    param_y: NumericSweepParam
    sharpe: float
    annual_return_rate: float
    max_drawdown_rate: float
    calmar: float
    total_turnover: float
    nav_preview: list[float]


class ParameterSweepResponse(BaseModel):
    """Complete 2D heatmap + plateau smoothness + DSR + CSCV PBO response."""

    model_config = ConfigDict(extra="forbid")

    strategy_family: str
    trial_count: int
    param_x_name: str
    param_x_values: tuple[NumericSweepParam, ...]
    param_y_name: str
    param_y_values: tuple[NumericSweepParam, ...]
    cells: tuple[ParameterSweepCellResponse, ...]
    sharpe_grid: tuple[tuple[float, ...], ...]
    plateau_smoothness_score: float
    best_x_index: int | None = None
    best_y_index: int | None = None
    elapsed_ms: float
    dsr: DeflatedSharpeResponse | None = None
    pbo: CscvPboResponse | None = None


def _default_walk_forward_param_values() -> list[SweepParamValue]:
    return [10, 20, 30]


class WalkForwardRequest(BaseModel):
    """Flexible Walk-Forward Purge/Embargo request (zero 96m/37m hard gates)."""

    model_config = ConfigDict(extra="forbid")

    expression_template: str = Field(min_length=1, max_length=4096)
    start_date: date
    end_date: date
    as_of_date: date | None = None
    param_name: str = Field(default="top_k", min_length=1, max_length=64)
    param_values: list[SweepParamValue] = Field(
        default_factory=_default_walk_forward_param_values, min_length=1, max_length=15
    )
    asset_class: AssetClassParam = "stock"
    strategy_family: str = Field(
        default="adhoc_walk_forward", min_length=1, max_length=128
    )
    instrument_ids: list[int] | None = None
    train_days: int = Field(default=244, ge=10, le=2500)
    test_days: int = Field(default=60, ge=5, le=1000)
    step_days: int | None = Field(default=None, ge=5, le=1000)
    purge_days: int = Field(default=5, ge=0, le=120)
    embargo_days: int = Field(default=5, ge=0, le=120)
    expanding: bool = False
    initial_cash: float = Field(default=1_000_000.0, gt=0.0)
    rebalance_freq: RebalanceFreqParam = "weekly"
    price_mode: PriceModeParam = "next_open"
    top_k: int = Field(default=20, ge=1, le=500)
    impact_y: float = Field(default=0.25, ge=0.0, le=5.0)
    max_adv_participation: float = Field(default=0.05, ge=0.0, le=1.0)
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )


class WalkForwardFoldResponse(BaseModel):
    """Single Walk-Forward fold IS vs OOS result."""

    model_config = ConfigDict(extra="forbid")

    fold_index: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    in_sample_sharpe: float
    out_of_sample_sharpe: float
    out_of_sample_annual_return_rate: float
    out_of_sample_max_drawdown_rate: float
    best_params: dict[str, SweepParamValue]


class WalkForwardResponse(BaseModel):
    """Aggregated Walk-Forward validation & DSR response."""

    model_config = ConfigDict(extra="forbid")

    folds: tuple[WalkForwardFoldResponse, ...]
    oos_sharpe_mean: float
    oos_sharpe_median: float
    oos_positive_fold_ratio: float
    is_oos_sharpe_ratio: float
    combined_oos_return_rate: float
    combined_oos_sharpe: float
    dsr: DeflatedSharpeResponse
    elapsed_ms: float
    verification_status: Literal["verified", "insufficient_window"] = "verified"
    required_min_days: int | None = None
    observed_days: int | None = None


class CapacityCurveRequest(BaseModel):
    """Strategy capacity curve stress-test request."""

    model_config = ConfigDict(extra="forbid")

    expression: str = Field(min_length=1, max_length=4096)
    start_date: date
    end_date: date
    as_of_date: date | None = None
    asset_class: AssetClassParam = "stock"
    instrument_ids: list[int] | None = None
    capital_levels: list[float] = Field(
        default_factory=lambda: [500_000.0, 5_000_000.0, 20_000_000.0],
        min_length=1,
        max_length=10,
    )
    rebalance_freq: RebalanceFreqParam = "weekly"
    price_mode: PriceModeParam = "next_open"
    top_k: int = Field(default=20, ge=1, le=500)
    impact_y: float = Field(default=0.25, ge=0.0, le=5.0)
    max_adv_participation: float = Field(default=0.05, ge=0.0, le=1.0)
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )


class CapacityCurveResponse(BaseModel):
    """Capacity curve stress-test response."""

    model_config = ConfigDict(extra="forbid")

    points: tuple[CapacityCurvePointResponse, ...]
    elapsed_ms: float
