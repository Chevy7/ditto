"""Pydantic request and response models for the in-memory Factor Lab API."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CrossSectionEntryResponse",
    "DeviationBarItemResponse",
    "DropOneContributionResponse",
    "FactorCombineItemRequest",
    "FactorCombineRequestBody",
    "FactorCombineResponse",
    "FactorCorrelationMatrixResponse",
    "FactorCorrelationRequestBody",
    "FactorEvaluateRequestBody",
    "FactorEvaluateResponse",
    "FactorLabPresetResponse",
    "FactorMaskConfigRequest",
    "FactorPreprocessConfigRequest",
    "FactorSchemaDictionaryResponse",
    "HorizonDecayPointResponse",
    "MonthlyIcPointResponse",
    "OperatorDocResponse",
    "QuantilePerformanceResponse",
    "RankAutocorrPointResponse",
    "RegimeIcPointResponse",
    "RollingIrPointResponse",
    "SchemaFieldDocResponse",
    "StrategyBlock2DraftResponse",
    "TradableMaskSummaryResponse",
]

type AssetClassParam = Literal["stock", "etf"]
type CombineMethodParam = Literal[
    "equal_weight", "icir_weighted", "sequential_orthogonalize"
]


class FactorMaskConfigRequest(BaseModel):
    """A-share tradable universe & minefield exclusion switches."""

    model_config = ConfigDict(extra="forbid")

    exclude_st: bool = True
    exclude_suspended: bool = True
    min_listing_days: int = Field(default=60, ge=0, le=5000)
    exclude_one_word_limit: bool = True
    allowed_boards: tuple[str, ...] = ("MAIN", "CHINEXT", "STAR", "BSE")
    min_adv_20d: float = Field(default=0.0, ge=0.0)
    exclude_recent_unlock_30d: bool = False
    exclude_recent_holder_reduce_30d: bool = False
    exclude_recent_earnings_loss_30d: bool = False


class FactorPreprocessConfigRequest(BaseModel):
    """Canonical factor preprocessing toggles (MAD -> fill -> neutralize -> zscore)."""

    model_config = ConfigDict(extra="forbid")

    winsorize_mad: bool = True
    mad_multiplier: float = Field(default=3.0, gt=0.0, le=20.0)
    fill_industry_median: bool = True
    neutralize_industry_size: bool = False
    standardize: bool = True


class SchemaFieldDocResponse(BaseModel):
    """Single Lake v2 field reference entry."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    name: str
    namespace: str
    label: str
    unit: str
    dataset: str
    wave: str
    pit_rule: str


class OperatorDocResponse(BaseModel):
    """Single registered DSL operator reference entry."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    name: str
    category: str
    signature: str
    min_args: int
    max_args: int
    description: str


class FactorSchemaDictionaryResponse(BaseModel):
    """Complete Lake v2 field & DSL operator reference for the IDE."""

    model_config = ConfigDict(extra="forbid")

    fields: tuple[SchemaFieldDocResponse, ...]
    operators: tuple[OperatorDocResponse, ...]


class FactorLabPresetResponse(BaseModel):
    """One cold-start preset factor expression."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    preset_id: str
    name: str
    asset_class: Literal["stock", "etf"]
    expression: str
    description: str
    holding_period: int
    n_quantiles: int


class FactorEvaluateRequestBody(BaseModel):
    """Request to evaluate a DSL factor expression strictly in memory."""

    model_config = ConfigDict(extra="forbid")

    expression: str = Field(min_length=1, max_length=4096)
    start_date: date
    end_date: date
    as_of_date: date | None = None
    asset_class: AssetClassParam = "stock"
    instrument_ids: list[int] | None = None
    benchmark_code: str | None = None
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )
    holding_period: int = Field(default=5, ge=1, le=244)
    n_quantiles: int = Field(default=5, ge=2, le=10)
    rolling_ir_window: int = Field(default=60, ge=5, le=244)
    cost_bps_one_way: float = Field(default=15.0, ge=0.0, le=500.0)
    top_k: int = Field(default=20, ge=1, le=200)


class TradableMaskSummaryResponse(BaseModel):
    """Breakdown of rows filtered out by the A-share tradable mask."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    total_rows: int
    eligible_rows: int
    excluded_st: int
    excluded_suspended: int
    excluded_new_listing: int
    excluded_one_word_limit: int
    excluded_board: int
    excluded_low_adv: int
    excluded_unlock: int
    excluded_holder_reduce: int
    excluded_earnings_loss: int


class QuantilePerformanceResponse(BaseModel):
    """Single quantile bucket summary."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    quantile: int
    annual_return: float
    mean_period_return: float
    avg_count: float


class HorizonDecayPointResponse(BaseModel):
    """IC and long-only excess across forward holding horizons."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    horizon: int
    mean_ic: float
    ic_ir: float
    long_only_excess_annual: float


class RankAutocorrPointResponse(BaseModel):
    """Cross-sectional signal rank autocorrelation at a lag."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    lag: int
    autocorr: float


class RegimeIcPointResponse(BaseModel):
    """Factor IC and long-only excess segmented by market/macro regime."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    regime: str
    mean_ic: float
    ic_ir: float
    long_only_excess_annual: float
    days: int


class MonthlyIcPointResponse(BaseModel):
    """Calendar month average IC cell."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    year: int
    month: int
    mean_ic: float
    days: int


class RollingIrPointResponse(BaseModel):
    """Single date on the daily IC / rolling IR curve."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    trade_date: str
    ic: float | None = None
    rolling_ir: float | None = None


class CrossSectionEntryResponse(BaseModel):
    """Latest cross-section top/bottom ranked security."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    instrument_id: int
    ts_code: str
    name: str
    industry: str
    factor_value: float
    close: float | None = None
    circ_mv: float | None = None
    pct_change: float | None = None


class DeviationBarItemResponse(BaseModel):
    """Top-K weight minus universe weight deviation item."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    label: str
    top_weight: float
    universe_weight: float
    deviation: float


class FactorEvaluateResponse(BaseModel):
    """Complete Factor Lab single-factor A-share practical diagnostics output."""

    model_config = ConfigDict(extra="forbid")

    expression: str
    dependencies: tuple[str, ...]
    lookback: int
    elapsed_ms: float
    mask_summary: TradableMaskSummaryResponse
    n_dates: int
    avg_cross_section: float
    mean_rank_ic: float
    ic_std: float
    ic_ir: float
    ic_t_stat: float
    ic_win_rate: float
    mean_pearson_ic: float
    long_only_top_annual_return: float
    long_only_excess_annual: float
    long_only_net_excess_annual: float
    long_only_excess_sharpe: float
    avg_top_turnover: float
    monotonicity: float
    quantiles: tuple[QuantilePerformanceResponse, ...]
    dates: tuple[str, ...]
    ic_series: tuple[RollingIrPointResponse, ...]
    monthly_ic: tuple[MonthlyIcPointResponse, ...]
    quantile_nav: dict[str, tuple[float | None, ...]]
    long_only_excess_nav: tuple[float | None, ...]
    long_only_net_excess_nav: tuple[float | None, ...]
    horizon_decay: tuple[HorizonDecayPointResponse, ...]
    rank_autocorrelation: tuple[RankAutocorrPointResponse, ...]
    regime_ic: tuple[RegimeIcPointResponse, ...]
    latest_date: str | None = None
    top_holdings: tuple[CrossSectionEntryResponse, ...]
    bottom_holdings: tuple[CrossSectionEntryResponse, ...]
    industry_deviations: tuple[DeviationBarItemResponse, ...]
    mcap_deviations: tuple[DeviationBarItemResponse, ...]


class FactorCombineItemRequest(BaseModel):
    """Named factor expression item."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    expression: str = Field(min_length=1, max_length=4096)


class FactorCorrelationRequestBody(BaseModel):
    """Request to compute pairwise Spearman factor correlation matrix."""

    model_config = ConfigDict(extra="forbid")

    factors: list[FactorCombineItemRequest] = Field(min_length=2, max_length=12)
    start_date: date
    end_date: date
    as_of_date: date | None = None
    asset_class: AssetClassParam = "stock"
    instrument_ids: list[int] | None = None
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )


class FactorCorrelationMatrixResponse(BaseModel):
    """Pairwise cross-sectional Spearman rank correlation matrix."""

    model_config = ConfigDict(extra="forbid")

    factor_names: tuple[str, ...]
    matrix: tuple[tuple[float, ...], ...]
    n_dates: int


class FactorCombineRequestBody(BaseModel):
    """Request to combine 2-6 factors with Drop-One marginal attribution."""

    model_config = ConfigDict(extra="forbid")

    factors: list[FactorCombineItemRequest] = Field(min_length=2, max_length=6)
    start_date: date
    end_date: date
    as_of_date: date | None = None
    method: CombineMethodParam = "equal_weight"
    asset_class: AssetClassParam = "stock"
    instrument_ids: list[int] | None = None
    mask: FactorMaskConfigRequest = Field(default_factory=FactorMaskConfigRequest)
    preprocess: FactorPreprocessConfigRequest = Field(
        default_factory=FactorPreprocessConfigRequest
    )
    holding_period: int = Field(default=5, ge=1, le=244)
    n_quantiles: int = Field(default=5, ge=2, le=10)


class DropOneContributionResponse(BaseModel):
    """Marginal contribution of a single factor via leave-one-out removal."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    factor_name: str
    weight: float
    full_ic: float
    without_ic: float
    delta_ic: float
    full_ir: float
    without_ir: float
    delta_ir: float
    full_long_only_excess: float
    without_long_only_excess: float
    delta_long_only_excess: float


class StrategyBlock2FactorResponse(BaseModel):
    """Single weighted factor entry inside a Strategy Studio Block 2 handoff draft."""

    model_config = ConfigDict(extra="forbid")

    name: str
    expression: str
    weight: float


class StrategyBlock2DraftResponse(BaseModel):
    """Handoff draft payload for Strategy Studio Block 2."""

    model_config = ConfigDict(extra="forbid")

    combine_method: CombineMethodParam
    asset_class: AssetClassParam
    factors: list[StrategyBlock2FactorResponse]
    holding_period: int
    composite_expression: str


class FactorCombineResponse(BaseModel):
    """Multi-factor combination & Drop-One attribution output."""

    model_config = ConfigDict(extra="forbid")

    method: CombineMethodParam
    weights: dict[str, float]
    composite_ic: float
    composite_ir: float
    composite_long_only_excess: float
    n_dates: int
    drop_one: tuple[DropOneContributionResponse, ...]
    block2_draft: StrategyBlock2DraftResponse
