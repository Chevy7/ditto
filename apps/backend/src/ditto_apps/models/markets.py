"""Strict Pydantic query/response models for Markets and Risk-Minefield Profile."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ditto_apps.models.market_yields import YieldEvidenceResponse
from ditto_apps.models.system_ops import QueryClockBoundaryResponse
from ditto_apps.models.today import OptionalQueryClockParams

__all__ = [
    "AlfredVintageAnnotationResponse",
    "CnUsSpreadPointResponse",
    "CnUsSpreadQuadrantResponse",
    "ETFExcludedItemResponse",
    "ETFRotationGroupResponse",
    "ETFRotationItemResponse",
    "ETFRotationResponse",
    "EarningsEventResponse",
    "ErpBandPointResponse",
    "ErpBandQuadrantResponse",
    "FedLiquidityPointResponse",
    "FedLiquidityQuadrantResponse",
    "FuturesBasisLatestResponse",
    "FuturesBasisPointResponse",
    "FuturesSentimentQuadrantResponse",
    "HolderTradeEventResponse",
    "IndustryHeatmapConstituentResponse",
    "IndustryHeatmapGroupResponse",
    "IndustryHeatmapResponse",
    "InstrumentDQAnomalyResponse",
    "InstrumentRiskProfileQueryParams",
    "InstrumentRiskProfileResponse",
    "LimitSentimentPointResponse",
    "LiveMarketGroupKey",
    "LiveMarketGroupResponse",
    "LiveMarketOverviewResponse",
    "LiveMarketQuoteItemResponse",
    "LivePairedSpreadUnit",
    "LiveQuoteFreshnessState",
    "MacroOverviewResponse",
    "MacroPricePointResponse",
    "MacroQuadrantsQueryParams",
    "MacroQuadrantsResponse",
    "MarketsClockQueryParams",
    "RepurchaseEventResponse",
    "ShareFloatEventResponse",
]

_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True)


# ----------------------------------------------------------------------
# Query Parameter Models
# ----------------------------------------------------------------------


class MarketsClockQueryParams(OptionalQueryClockParams):
    """Optional paired ``QueryClock`` parameters for Markets endpoints."""

    projection: Literal["full", "overview"] = "full"


class MacroQuadrantsQueryParams(MarketsClockQueryParams):
    """HTTP query parameters for ``GET /api/v1/markets/macro-quadrants``."""

    lookback_years: int = Field(
        default=10,
        ge=1,
        le=30,
        description="Historical lookback window in years (1-30, default 10)",
    )


class InstrumentRiskProfileQueryParams(OptionalQueryClockParams):
    """HTTP query parameters for instrument risk-profile reads."""

    window_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="Event lookback/unlock window in calendar days (1-365, default 30)",
    )


# ----------------------------------------------------------------------
# Macro Quadrants Responses
# ----------------------------------------------------------------------


class ErpBandPointResponse(BaseModel):
    """Single historical point of CSI300 earnings yield vs CN 10Y yield."""

    model_config = _RESPONSE_CONFIG

    trade_date: str
    pe_ttm: float
    earnings_yield: float
    cn_10y_yield: float
    erp: float


class ErpBandQuadrantResponse(BaseModel):
    """Q1: CSI300 ERP 10Y percentile bands and current percentile rank."""

    model_config = _RESPONSE_CONFIG

    index_code: str
    latest_date: str | None = None
    latest_pe_ttm: float | None = None
    latest_earnings_yield: float | None = None
    latest_cn_10y_yield: float | None = None
    latest_erp: float | None = None
    p20: float | None = None
    p50: float | None = None
    p80: float | None = None
    current_percentile_rank: float | None = None
    effective_obs_count: int = 0
    calendar_obs_count: int = 0
    coverage_ratio: float | None = None
    cn_yield_date: str | None = None
    cn_yield: YieldEvidenceResponse | None = None
    points: list[ErpBandPointResponse] = Field(default_factory=list)


class CnUsSpreadPointResponse(BaseModel):
    """Single aligned observation of CN-US 10Y yield spread vs USDCNY."""

    model_config = _RESPONSE_CONFIG

    obs_date: str
    cn_10y_yield: float | None = None
    us_10y_yield: float | None = None
    cn_us_10y_spread: float | None = None
    usdcny: float | None = None


class CnUsSpreadQuadrantResponse(BaseModel):
    """Q2: CN-US 10Y spread vs USDCNY."""

    model_config = _RESPONSE_CONFIG

    latest_date: str | None = None
    cn_yield: YieldEvidenceResponse | None = None
    us_yield: YieldEvidenceResponse | None = None
    latest_cn_10y: float | None = None
    latest_us_10y: float | None = None
    latest_spread: float | None = None
    latest_usdcny: float | None = None
    fx_symbol: str | None = None
    points: list[CnUsSpreadPointResponse] = Field(default_factory=list)


class FedLiquidityPointResponse(BaseModel):
    """Single aligned observation of Fed net liquidity, real yield, gold, Nasdaq."""

    model_config = _RESPONSE_CONFIG

    obs_date: str
    walcl_bn_usd: float | None = None
    wtregen_bn_usd: float | None = None
    rrp_bn_usd: float | None = None
    fed_net_liquidity_bn_usd: float | None = None
    real_yield_10y: float | None = None
    gold_close: float | None = None
    nasdaq_close: float | None = None


class FedLiquidityQuadrantResponse(BaseModel):
    """Q3: Fed net liquidity + 10Y real yield vs Gold & Nasdaq."""

    model_config = _RESPONSE_CONFIG

    latest_date: str | None = None
    latest_fed_net_liquidity_bn_usd: float | None = None
    latest_walcl_bn_usd: float | None = None
    latest_wtregen_bn_usd: float | None = None
    latest_rrp_bn_usd: float | None = None
    latest_real_yield_10y: float | None = None
    latest_gold_close: float | None = None
    latest_nasdaq_close: float | None = None
    gold_symbol: str | None = None
    nasdaq_symbol: str | None = None
    points: list[FedLiquidityPointResponse] = Field(default_factory=list)


class FuturesBasisLatestResponse(BaseModel):
    """Latest PIT-visible basis snapshot for one China index futures product."""

    model_config = _RESPONSE_CONFIG

    product: str
    trade_date: str
    ticker: str
    spot_index_code: str
    futures_close: float | None = None
    spot_close: float | None = None
    basis: float | None = None
    basis_rate: float | None = None
    annualized_basis_rate: float | None = None


class FuturesBasisPointResponse(BaseModel):
    """Single daily cross-product annualized futures basis observation."""

    model_config = _RESPONSE_CONFIG

    trade_date: str
    im_annualized_basis: float | None = None
    ic_annualized_basis: float | None = None
    if_annualized_basis: float | None = None
    ih_annualized_basis: float | None = None


class LimitSentimentPointResponse(BaseModel):
    """Daily small-cap turnover share and limit-up/limit-down temperature."""

    model_config = _RESPONSE_CONFIG

    trade_date: str
    limit_up_count: int
    limit_down_count: int
    broken_limit_count: int
    limit_up_ratio: float | None = None
    small_cap_turnover_share: float | None = None


class AlfredVintageAnnotationResponse(BaseModel):
    """PIT-visible ALFRED revision annotation for a revised US FRED series."""

    model_config = _RESPONSE_CONFIG

    indicator_code: str
    series_id: str
    obs_date: str
    realtime_start: str
    previous_realtime_start: str
    previous_value: float
    revised_value: float
    revision_delta: float
    unit: str | None = None


class FuturesSentimentQuadrantResponse(BaseModel):
    """Q4: A-share futures basis, small-cap share, limit mood, ALFRED vintages."""

    model_config = _RESPONSE_CONFIG

    latest_date: str | None = None
    latest_basis: list[FuturesBasisLatestResponse] = Field(default_factory=list)
    basis_series: list[FuturesBasisPointResponse] = Field(default_factory=list)
    latest_small_cap_turnover_share: float | None = None
    latest_limit_up_count: int
    latest_limit_down_count: int
    latest_broken_limit_count: int
    sentiment_series: list[LimitSentimentPointResponse] = Field(default_factory=list)
    alfred_vintages: list[AlfredVintageAnnotationResponse] = Field(default_factory=list)


class MacroPricePointResponse(BaseModel):
    """Exact observations on one day, without carrying prices across markets."""

    model_config = _RESPONSE_CONFIG

    obs_date: str
    gold_close: float | None
    nasdaq_close: float | None


class MacroOverviewResponse(BaseModel):
    """Ten-year (by default) ERP metrics and up to three years of prices."""

    model_config = _RESPONSE_CONFIG

    projection: Literal["overview"]
    clock: QueryClockBoundaryResponse | None
    lake_generation_id: int | None = Field(ge=0)
    data_available: bool
    lookback_years: int
    q1_erp_bands: ErpBandQuadrantResponse
    gold_symbol: str | None
    nasdaq_symbol: str | None
    price_points: list[MacroPricePointResponse]


class MacroQuadrantsResponse(BaseModel):
    """Full response payload for ``GET /api/v1/markets/macro-quadrants``."""

    model_config = _RESPONSE_CONFIG

    clock: QueryClockBoundaryResponse | None = None
    lake_generation_id: int | None = Field(default=None, ge=0)
    data_available: bool
    lookback_years: int
    q1_erp_bands: ErpBandQuadrantResponse
    q2_cn_us_spread: CnUsSpreadQuadrantResponse
    q3_fed_liquidity: FedLiquidityQuadrantResponse
    q4_futures_sentiment: FuturesSentimentQuadrantResponse


# ----------------------------------------------------------------------
# Industry Heatmap Responses
# ----------------------------------------------------------------------


class IndustryHeatmapConstituentResponse(BaseModel):
    """Single constituent cell inside an SW L1 industry heatmap block."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    industry_code: str
    industry_name: str
    status: Literal["active", "suspended", "unclassified", "missing_quote", "flat_zero"]
    close: float | None = None
    pre_close: float | None = None
    change_rate: float | None = None
    amount: float | None = None
    circ_mv: float | None = None
    industry_net_flow: float | None = None
    adj_status: str | None = None


class IndustryHeatmapGroupResponse(BaseModel):
    """SW L1 industry aggregate with constituent breakdown and concentration."""

    model_config = _RESPONSE_CONFIG

    industry_code: str
    industry_name: str
    total_amount: float
    total_circ_mv: float
    weighted_change_rate: float | None = None
    industry_net_flow: float | None = None
    up_count: int
    down_count: int
    flat_count: int
    suspended_count: int
    missing_quote_count: int
    leader_concentration: float | None = None
    constituents: list[IndustryHeatmapConstituentResponse] = Field(default_factory=list)


class IndustryUnclassifiedSummaryResponse(BaseModel):
    """Securities lacking a PIT Shenwan L1 mapping (excluded from formal ranks)."""

    model_config = _RESPONSE_CONFIG

    stock_count: int = 0
    sample_tickers: list[str] = Field(default_factory=list)
    weighted_change_rate: float | None = None
    reason: str = "缺少申万一级行业区间映射"


class IndustryHeatmapResponse(BaseModel):
    """Full population totals, with constituents omitted in the overview."""

    model_config = _RESPONSE_CONFIG

    projection: Literal["full", "overview"]
    formal_industry_count: int = Field(ge=0)
    clock: QueryClockBoundaryResponse | None = None
    lake_generation_id: int | None = Field(default=None, ge=0)
    data_available: bool
    trade_date: str | None = None
    total_amount: float
    total_circ_mv: float
    industries: list[IndustryHeatmapGroupResponse] = Field(default_factory=list)
    advancing_formal_count: int = 0
    effective_formal_count: int = 0
    expected_formal_count: int = 31
    top_formal_industry_code: str | None = None
    top_formal_industry_name: str | None = None
    top_formal_change_rate: float | None = None
    unclassified_summary: IndustryUnclassifiedSummaryResponse | None = None


# ----------------------------------------------------------------------
# ETF Rotation Responses
# ----------------------------------------------------------------------


class ETFRotationItemResponse(BaseModel):
    """Single ETF momentum, volatility, flow, premium, and trading-rule row."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    asset_class_group: Literal[
        "broad_index",
        "sector_theme",
        "dividend",
        "bond",
        "gold_commodity",
        "cross_border_qdii",
    ]
    raw_etf_category: str | None = None
    trade_date: str | None = None
    close: float | None = None
    change_rate: float | None = None
    amount: float | None = None
    return_5d: float | None = None
    return_20d: float | None = None
    return_60d: float | None = None
    return_ytd: float | None = None
    slope_r2_20d: float | None = None
    vol_20d: float | None = None
    net_flow_5d_cny: float | None = None
    share_change_5d: float | None = None
    nav_premium_rate: float | None = None
    lagged_premium_rate: float | None = None
    nav_lag_days: int
    nav_as_of_date: str | None = None
    settlement_cycle: int | None = None
    price_limit_rate: float | None = None
    adj_status: str | None = None


class ETFRotationGroupResponse(BaseModel):
    """Canonical asset-class bucket inside the ETF rotation board."""

    model_config = _RESPONSE_CONFIG

    asset_class_group: Literal[
        "broad_index",
        "sector_theme",
        "dividend",
        "bond",
        "gold_commodity",
        "cross_border_qdii",
    ]
    count: int
    items: list[ETFRotationItemResponse] = Field(default_factory=list)


class ETFExcludedItemResponse(BaseModel):
    """Inspectable ETF candidate excluded from ranking with exact reasons."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    trade_date: str | None = None
    close: float | None = None
    change_rate: float | None = None
    return_20d: float | None = None
    first_exclusion_reason: str
    exclusion_reasons: list[str] = Field(default_factory=list)


class ETFRotationResponse(BaseModel):
    """Full bucket counts, with only the six leading ETFs in the overview."""

    model_config = _RESPONSE_CONFIG

    projection: Literal["full", "overview"]
    clock: QueryClockBoundaryResponse | None = None
    lake_generation_id: int | None = Field(default=None, ge=0)
    data_available: bool
    current_quote_count: int = Field(ge=0)
    trade_date: str | None = None
    target_date: str | None = None
    raw_candidate_count: int = Field(default=0, ge=0)
    category_eligible_count: int = Field(default=0, ge=0)
    target_date_eligible_count: int = Field(default=0, ge=0)
    ranked_count: int = Field(default=0, ge=0)
    metric_eligible_counts: dict[str, int] = Field(default_factory=dict)
    exclusion_counts: dict[str, int] = Field(default_factory=dict)
    excluded_items: list[ETFExcludedItemResponse] = Field(default_factory=list)
    groups: list[ETFRotationGroupResponse] = Field(default_factory=list)


# ----------------------------------------------------------------------
# Instrument Risk-Minefield Profile Responses
# ----------------------------------------------------------------------


class ShareFloatEventResponse(BaseModel):
    """PIT-visible restricted-share unlock event."""

    model_config = _RESPONSE_CONFIG

    ann_date: str
    float_date: str
    float_share: float | None = None
    float_ratio: float | None = None
    holder_name: str
    share_type: str


class HolderTradeEventResponse(BaseModel):
    """PIT-visible insider / major-shareholder trade event."""

    model_config = _RESPONSE_CONFIG

    ann_date: str
    holder_name: str
    holder_type: str | None = None
    in_de: str
    change_vol: float | None = None
    change_ratio: float | None = None
    after_share: float | None = None
    after_ratio: float | None = None
    avg_price: float | None = None
    begin_date: str | None = None
    close_date: str | None = None
    trade_stage: Literal["plan", "plan_summary", "actual"] = "actual"


class RepurchaseEventResponse(BaseModel):
    """PIT-visible share buyback disclosure."""

    model_config = _RESPONSE_CONFIG

    ann_date: str
    end_date: str | None = None
    exp_date: str | None = None
    proc: str
    vol: float | None = None
    amount: float | None = None
    event_key: str | None = None
    disclosure_status: str | None = None


class EarningsEventResponse(BaseModel):
    """PIT-visible earnings forecast / express disclosure."""

    model_config = _RESPONSE_CONFIG

    ann_date: str
    end_date: str | None = None
    event_type: str
    p_change_min: float | None = None
    p_change_max: float | None = None
    net_profit_min: float | None = None
    net_profit_max: float | None = None
    revenue: float | None = None
    n_income: float | None = None
    summary: str | None = None


class InstrumentDQAnomalyResponse(BaseModel):
    """Open or quarantined data-quality anomaly for this instrument."""

    model_config = _RESPONSE_CONFIG

    anomaly_id: int
    dataset_key: str
    trade_date: str | None = None
    severity: Literal["L1_REJECT_WRITE", "L2_QUARANTINE_ROW", "L3_DEGRADE_WITH_BADGE"]
    rule_code: str
    reason: str
    disposition: Literal["open", "quarantined", "resolved", "ignored"]
    detected_at: str


class InstrumentRiskProfileResponse(BaseModel):
    """Full response payload for instrument risk-minefield profile."""

    model_config = _RESPONSE_CONFIG

    clock: QueryClockBoundaryResponse | None = None
    data_available: bool
    window_days: int
    instrument_id: int
    ticker: str
    name: str
    asset_class: str
    exchange: str
    board: str | None = None
    etf_category: str | None = None
    settlement_cycle: int | None = None
    price_limit_rate: float | None = None
    nav_lag_days: int | None = None
    nav_as_of_date: str | None = None
    nav_premium_rate: float | None = None
    lagged_premium_rate: float | None = None
    latest_trade_date: str | None = None
    latest_close: float | None = None
    is_st: bool
    is_suspended: bool
    adj_status: str | None = None
    is_quarantined: bool
    quarantine_reasons: list[str] = Field(default_factory=list)
    risk_level: Literal["normal", "elevated", "high"]
    risk_flags: list[str] = Field(default_factory=list)
    share_float_events: list[ShareFloatEventResponse] = Field(default_factory=list)
    holder_trade_events: list[HolderTradeEventResponse] = Field(default_factory=list)
    repurchase_events: list[RepurchaseEventResponse] = Field(default_factory=list)
    earnings_events: list[EarningsEventResponse] = Field(default_factory=list)
    open_dq_anomalies: list[InstrumentDQAnomalyResponse] = Field(default_factory=list)


# ----------------------------------------------------------------------
# Tier 2 Live Global Market Overview Responses (local-224 G8C)
# ----------------------------------------------------------------------

type LiveMarketGroupKey = Literal[
    "crypto",
    "us_treasury_yield",
    "precious_metal",
    "fx_and_dxy",
    "global_index",
    "us_index_futures",
]

type LiveQuoteFreshnessState = Literal[
    "live",
    "delayed_10m",
    "stale",
    "market_closed",
]

type LivePairedSpreadUnit = Literal["bps", "points"]


class LiveMarketQuoteItemResponse(BaseModel):
    """Single symbol row inside the Tier 2 6-group global live overview."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int | None = None
    ticker: str
    name: str
    asset_class: str
    group_key: LiveMarketGroupKey
    last_price: float | None = None
    change_amount: float | None = None
    change_rate: float | None = None
    day_high: float | None = None
    day_low: float | None = None
    quote_time: str | None = None
    freshness_state: LiveQuoteFreshnessState
    source_badge: str
    currency: str
    is_yield_rate: bool = False
    paired_spread_bps_or_points: float | None = None
    paired_spread_unit: LivePairedSpreadUnit | None = None
    paired_spread_label: str | None = None


class LiveMarketGroupResponse(BaseModel):
    """One ordered group in the 6-group Tier 2 live market matrix."""

    model_config = _RESPONSE_CONFIG

    group_key: LiveMarketGroupKey
    title: str
    items: list[LiveMarketQuoteItemResponse] = Field(default_factory=list)


class LiveMarketOverviewResponse(BaseModel):
    """Response payload for ``GET /api/v1/markets/live-overview``."""

    model_config = _RESPONSE_CONFIG

    fetched_at: str
    degraded_sources: list[str] = Field(default_factory=list)
    groups: list[LiveMarketGroupResponse] = Field(default_factory=list)
