"""Pydantic request and response models for the in-memory Factor Lab API."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models._rate_helpers import map_domain_payload

__all__ = [
    "AnnualIcRowResponse",
    "CrossSectionEntryResponse",
    "DeviationBarItemResponse",
    "DropOneContributionResponse",
    "FactorCombineItemRequest",
    "FactorCombineRequest",
    "FactorCombineResponse",
    "FactorCorrelationMatrixResponse",
    "FactorCorrelationRequest",
    "FactorEvaluateRequest",
    "FactorEvaluateResponse",
    "FactorLabPresetResponse",
    "FactorMaskConfigRequest",
    "FactorPreprocessConfigRequest",
    "FactorSchemaDictionaryResponse",
    "FamaMacBethSummaryResponse",
    "HorizonDecayPointResponse",
    "MonthlyIcPointResponse",
    "OperatorDocResponse",
    "QuantilePerformanceResponse",
    "RankAutocorrPointResponse",
    "RegimeIcPointResponse",
    "RollingIrPointResponse",
    "RollingRidgeFoldResponse",
    "SchemaFieldDocResponse",
    "StrategyBlock2DraftResponse",
    "TradableMaskSummaryResponse",
]

type AssetClassParam = Literal["stock", "etf"]
type CombineMethodParam = Literal[
    "equal_weight",
    "icir_weighted",
    "sequential_orthogonalize",
    "rolling_ridge",
]
type NeutralizationModeParam = Literal["none", "industry_size", "cne6_lite"]
type MacroRegimeDimensionParam = Literal[
    "erp", "net_liquidity", "breadth", "volatility"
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
    neutralization_mode: NeutralizationModeParam = "none"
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


class FactorEvaluateRequest(BaseModel):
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
    ridge_train_window: int = Field(default=60, ge=15, le=504)
    ridge_rebalance_step: int = Field(default=20, ge=1, le=244)
    ridge_alphas: tuple[float, ...] = (0.1, 1.0, 10.0, 100.0)
    rolling_ir_window: int = Field(default=60, ge=5, le=244)
    cost_bps_one_way: float = Field(default=15.0, ge=0.0, le=500.0)
    top_k: int = Field(default=20, ge=1, le=200)
    regime_dimension: MacroRegimeDimensionParam = "erp"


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
    ticker: str
    name: str
    industry: str
    factor_value: float
    close: float | None = None
    circ_mv: float | None = None
    change_rate: float | None = None

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        return map_domain_payload(
            data,
            renames={"ts_code": "ticker", "pct_change": "change_rate"},
        )


class DeviationBarItemResponse(BaseModel):
    """Top-K weight minus universe weight deviation item."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    label: str
    top_weight: float
    universe_weight: float
    deviation: float


class FamaMacBethSummaryResponse(BaseModel):
    """Fama-MacBeth cross-sectional regression summary with Newey-West HAC t-stat."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    mean_slope: float
    nw_t_stat: float
    p_value: float
    periods: int
    nw_lags: int = 0
    r_squared_avg: float = 0.0


class AnnualIcRowResponse(BaseModel):
    """Year-by-year Rank IC, ICIR, and hit rate stability row."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    year: int
    mean_ic: float
    ic_ir: float
    hit_rate: float
    days: int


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
    # Horizons the numbers were computed over: under a next_open entry a 1-day
    # request is a 2-session holding (T+1), and the response says so.
    holding_period: int
    decay_horizons: tuple[int, ...]
    fama_macbeth: FamaMacBethSummaryResponse | None = None
    annual_ic_matrix: tuple[AnnualIcRowResponse, ...] = ()
    regime_source: Literal["macro_quadrant", "return_20d_fallback"] = (
        "return_20d_fallback"
    )
    regime_dimension: str | None = None
    regime_fallback_reason: str | None = None


class FactorCombineItemRequest(BaseModel):
    """Named factor expression item."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    expression: str = Field(min_length=1, max_length=4096)


class FactorCorrelationRequest(BaseModel):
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


class FactorCombineRequest(BaseModel):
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
    ridge_train_window: int = Field(default=60, ge=15, le=504)
    ridge_rebalance_step: int = Field(default=20, ge=1, le=244)
    ridge_alphas: tuple[float, ...] = (0.1, 1.0, 10.0, 100.0)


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


class RollingRidgeFoldResponse(BaseModel):
    """Single walk-forward Ridge fold regularization alpha and factor weights."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    effective_date: str
    train_start_date: str
    train_end_date: str
    alpha: float
    weights: dict[str, float]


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
    rolling_weights: tuple[RollingRidgeFoldResponse, ...] = ()


class CustomFactorUpsertRequest(BaseModel):
    """Create or update a persistent custom factor expression in workstation.sqlite."""

    model_config = ConfigDict(extra="forbid")

    factor_id: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=80)
    expression: str = Field(min_length=1, max_length=2000)
    asset_class: AssetClassParam = "stock"
    category: str = Field(default="custom", max_length=40)
    description: str = Field(default="", max_length=500)
    tags: tuple[str, ...] = ()
    last_ic: float | None = None
    last_icir: float | None = None


class CustomFactorLibraryItemResponse(BaseModel):
    """Persisted custom factor entry stored in workstation.sqlite."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    factor_id: str
    name: str
    expression: str
    asset_class: AssetClassParam
    category: str
    description: str
    tags: tuple[str, ...]
    last_ic: float | None = None
    last_icir: float | None = None
    created_at: str
    updated_at: str


class ExternalAlphaSignalRegisterRequest(BaseModel):
    """Register a local PIT-validated Parquet/CSV external alpha signal table."""

    model_config = ConfigDict(extra="forbid")

    signal_name: str = Field(min_length=1, max_length=64)
    file_path: str = Field(min_length=1, max_length=512)
    asset_class: AssetClassParam = "stock"
    description: str = Field(default="", max_length=500)


class ExternalAlphaSignalResponse(BaseModel):
    """Registered external alpha signal table metadata."""

    model_config = ConfigDict(extra="forbid", from_attributes=True)

    signal_name: str
    storage_path: str
    file_format: Literal["parquet", "csv"]
    asset_class: AssetClassParam
    description: str
    row_count: int
    instrument_count: int
    min_trade_date: date | None = None
    max_trade_date: date | None = None
    has_available_at: bool
    checksum_sha256: str
    registered_at: str
    updated_at: str


class DeleteResearchItemResponse(BaseModel):
    """Deletion receipt for custom factor or external signal registration."""

    model_config = ConfigDict(extra="forbid")

    deleted: bool
    item_id: str
