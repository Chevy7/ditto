"""Strict Pydantic DTOs for non-PIT intraday microstructure & TCA APIs."""

from __future__ import annotations

from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "BootstrapCi95Response",
    "DepthLevelResponse",
    "FairValueGapResponse",
    "IntradayBarItemResponse",
    "IntradayBarsRequest",
    "IntradayBarsResponseModel",
    "IntradayCacheHealthResponse",
    "IntradayCachePruneRequest",
    "IntradayCachePruneResponse",
    "IntradayFreshnessSemanticsLiteral",
    "IntradaySourceHealthResponse",
    "IntradayStructureEventsResponse",
    "IntradaySystemHealthResponse",
    "IntradayTcaResponse",
    "IntradayVolumeProfileRequest",
    "IntradayVolumeProfileResponse",
    "LiquiditySweepResponse",
    "LiveMicrostructureAuctionSummaryResponse",
    "LiveMicrostructureItemResponse",
    "LiveMicrostructureRequest",
    "LiveMicrostructureResponse",
    "LivePulseResponse",
    "LiveQuoteItemResponse",
    "LiveQuotesRequest",
    "LiveQuotesResponse",
    "MarketSessionLiteral",
    "OvernightCrossMarketAlertResponse",
    "OvernightMinefieldItemResponse",
    "PreOpenCheckItemRequest",
    "PreOpenCheckItemResponse",
    "PreOpenCheckRequest",
    "PreOpenCheckResponse",
    "SessionReferenceLevelsResponse",
    "SessionTimeBucketStatResponse",
    "SessionVolumeProfileResponse",
    "TradeIntradayTcaResponse",
    "VolumeComparisonPointResponse",
    "VolumeProfileBinResponse",
    "VwapBandPointResponse",
    "WyckoffVolumeEventResponse",
]

_REQ_CFG = ConfigDict(extra="forbid")
_RESP_CFG = ConfigDict(strict=True)
_MAX_LIVE_QUOTE_SYMBOLS = 120

type IntradayFreshnessSemanticsLiteral = Literal[
    "intraday_live_ephemeral",
    "intraday_live_overlay",
    "intraday_cached_non_pit",
    "degraded_tencent_fallback",
    "degraded_daily_fallback",
]
type MarketSessionLiteral = Literal[
    "PRE_OPEN",
    "LIVE",
    "LUNCH_BREAK",
    "CLOSED",
    "HISTORICAL",
]
type ClockModeLiteral = Literal["live", "historical"]
type IntradayPeriodLiteral = Literal["5m", "15m", "30m", "60m", "120m"]
type IntradayAdjustmentLiteral = Literal["none", "qfq"]
type IntradayOverlayLiteral = Literal["reference_lines", "vwap", "structure_events"]
type PrecheckVerdictLiteral = Literal[
    "executable",
    "chase_warning",
    "tight_liquidity",
    "halted_or_limit_blocked",
]


# --- Live Batch Quotes (POST /api/v1/market/live/quotes) ---


class LiveQuotesRequest(BaseModel):
    """Request body for lightweight multi-symbol live batch quotes (max 120 symbols)."""

    model_config = _REQ_CFG

    instrument_ids: list[int] = Field(default_factory=list, max_length=120)
    symbols: list[str] = Field(default_factory=list, max_length=120)
    clock_mode: ClockModeLiteral = "live"
    as_of_date: date | None = None

    @model_validator(mode="after")
    def validate_symbol_count(self) -> Self:
        """Enforce 1..120 combined symbol bound fail-closed."""
        total = len(self.instrument_ids) + len(self.symbols)
        if total < 1:
            raise ValueError("Provide at least one instrument_id or symbol")
        if total > _MAX_LIVE_QUOTE_SYMBOLS:
            msg = (
                "Combined instrument_ids and symbols must be "
                f"<= {_MAX_LIVE_QUOTE_SYMBOLS}"
            )
            raise ValueError(msg)
        if any(iid <= 0 for iid in self.instrument_ids):
            raise ValueError("All instrument_ids must be positive integers")
        return self


class LiveQuoteItemResponse(BaseModel):
    """One symbol's lightweight Tier-3 ephemeral live quote snapshot."""

    model_config = _RESP_CFG

    instrument_id: int | None = None
    ticker: str
    name: str
    last_price: float
    pre_close: float
    open_price: float
    high_price: float
    low_price: float
    change_rate: float | None = None
    volume_shares: float
    amount_cny: float
    inside_dish_shares: float
    outer_disc_shares: float
    inside_outer_ratio: float | None = None
    is_limit_up: bool
    is_limit_down: bool
    fetched_at: str


class LiveQuotesResponse(BaseModel):
    """Response payload for ``POST /api/v1/market/live/quotes``."""

    model_config = _RESP_CFG

    freshness_semantics: IntradayFreshnessSemanticsLiteral
    market_session: MarketSessionLiteral
    short_circuited: bool
    short_circuit_reason: str | None = None
    fetched_at: str
    degraded_reason: str | None = None
    items: list[LiveQuoteItemResponse] = Field(default_factory=list)


# --- Intraday Bars & Non-Repainting Overlays (POST /api/v1/market/intraday/bars) ---


class IntradayBarsRequest(BaseModel):
    """Request body for resampled intraday OHLCV bars and optional overlays."""

    model_config = _REQ_CFG

    instrument_id: int = Field(gt=0)
    period: IntradayPeriodLiteral = "15m"
    adjustment: IntradayAdjustmentLiteral = "none"
    as_of_date: date | None = None
    clock_mode: ClockModeLiteral = "live"
    lookback_days: int = Field(default=10, ge=1, le=250)
    overlays: list[IntradayOverlayLiteral] = Field(default_factory=list)
    refresh: bool = True


class IntradayBarItemResponse(BaseModel):
    """One intraday OHLCV bar in Asia/Shanghai timezone."""

    model_config = _RESP_CFG

    bar_end: str
    trade_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    amount: float
    is_complete: bool


class SessionReferenceLevelsResponse(BaseModel):
    """Non-repainting per-session PDH/PDL/PDC and ORB-15/ORB-30 levels."""

    model_config = _RESP_CFG

    trade_date: str
    pdh: float | None = None
    pdl: float | None = None
    pdc: float | None = None
    orb15_high: float | None = None
    orb15_low: float | None = None
    orb15_confirmed_at: str | None = None
    orb30_high: float | None = None
    orb30_low: float | None = None
    orb30_confirmed_at: str | None = None


class VwapBandPointResponse(BaseModel):
    """Causal daily-reset VWAP ±1σ/2σ observation aligned to one bar."""

    model_config = _RESP_CFG

    bar_end: str
    trade_date: str
    vwap: float
    std: float
    upper_1s: float
    lower_1s: float
    upper_2s: float
    lower_2s: float
    cumulative_volume: float
    caliber: Literal["tick_exact", "bar_5m_typical"]


class LiquiditySweepResponse(BaseModel):
    """Non-repainting confirmed swing liquidity sweep event."""

    model_config = _RESP_CFG

    event_time: str
    confirmed_time: str
    direction: Literal["bullish", "bearish"]
    swept_level: float
    extreme_price: float
    close_price: float
    reference_time: str


class FairValueGapResponse(BaseModel):
    """Non-repainting 3-bar ICT FVG with causal fill/mitigation status."""

    model_config = _RESP_CFG

    start_time: str
    confirmed_time: str
    direction: Literal["bullish", "bearish"]
    low_price: float
    high_price: float
    midpoint: float
    mitigation_status: Literal["unmitigated", "partial", "mitigated"]
    mitigated_at: str | None = None


class WyckoffVolumeEventResponse(BaseModel):
    """Causal Wyckoff relative-volume climax expansion vs narrow absorption."""

    model_config = _RESP_CFG

    bar_end: str
    confirmed_time: str
    kind: Literal["climax_expansion", "absorption_narrow"]
    direction: Literal["up", "down", "neutral"]
    relative_volume: float
    spread_ratio: float
    close_position: float


class IntradayStructureEventsResponse(BaseModel):
    """Bundled non-repainting structure events for intraday chart overlays."""

    model_config = _RESP_CFG

    sweeps: list[LiquiditySweepResponse] = Field(default_factory=list)
    fvgs: list[FairValueGapResponse] = Field(default_factory=list)
    wyckoff_events: list[WyckoffVolumeEventResponse] = Field(default_factory=list)


class IntradayBarsResponseModel(BaseModel):
    """Response payload for ``POST /api/v1/market/intraday/bars``."""

    model_config = _RESP_CFG

    instrument_id: int
    ticker: str
    name: str
    period: IntradayPeriodLiteral
    adjustment: IntradayAdjustmentLiteral
    as_of_date: str | None = None
    freshness_semantics: IntradayFreshnessSemanticsLiteral
    source: str
    fetched_at: str
    cache_hit: bool
    degraded_source: str | None = None
    degraded_reason: str | None = None
    fallback_to_daily: bool
    is_partial_depth: bool
    bars: list[IntradayBarItemResponse] = Field(default_factory=list)
    session_reference_levels: list[SessionReferenceLevelsResponse] = Field(
        default_factory=list
    )
    vwap_bands: list[VwapBandPointResponse] = Field(default_factory=list)
    structure_events: IntradayStructureEventsResponse | None = None


# --- Single-Day Tick Volume Profile (POST /api/v1/market/intraday/volume-profile) ---


class IntradayVolumeProfileRequest(BaseModel):
    """Request body for single-day real-tick 32-bin VPOC/VAH/VAL & exact VWAP."""

    model_config = _REQ_CFG

    instrument_id: int = Field(gt=0)
    trade_date: date
    num_bins: int = Field(default=32, ge=8, le=128)
    as_of_date: date | None = None


class VolumeProfileBinResponse(BaseModel):
    """One equal-width price bin of a single-day tick volume profile."""

    model_config = _RESP_CFG

    bin_index: int
    price_low: float
    price_high: float
    price_mid: float
    total_volume: float
    buy_volume_est: float
    sell_volume_est: float
    volume_share: float


class SessionVolumeProfileResponse(BaseModel):
    """Real-tick 70% Value Area (VPOC/VAH/VAL) and exact tick VWAP."""

    model_config = _RESP_CFG

    trade_date: str
    num_bins: int
    total_volume: float
    total_amount: float
    tick_vwap: float | None = None
    vpoc_price: float | None = None
    vah_price: float | None = None
    val_price: float | None = None
    value_area_ratio: float
    tick_count: int
    bins: list[VolumeProfileBinResponse] = Field(default_factory=list)


class IntradayVolumeProfileResponse(BaseModel):
    """Response payload for ``POST /api/v1/market/intraday/volume-profile``."""

    model_config = _RESP_CFG

    instrument_id: int
    ticker: str
    name: str
    trade_date: str
    freshness_semantics: IntradayFreshnessSemanticsLiteral
    fetched_at: str
    degraded_reason: str | None = None
    profile: SessionVolumeProfileResponse


# --- Live Microstructure (POST /api/v1/market/live/microstructure) ---


class LiveMicrostructureRequest(BaseModel):
    """Request for <=30 symbols' 5-level depth, spread, OBI_5, vol ratio & auction."""

    model_config = _REQ_CFG

    instrument_ids: list[int] = Field(min_length=1, max_length=30)
    planned_order_cny_by_id: dict[str, float] = Field(default_factory=dict)
    side_by_id: dict[str, Literal["buy", "sell"]] = Field(default_factory=dict)
    clock_mode: ClockModeLiteral = "live"
    as_of_date: date | None = None

    @model_validator(mode="after")
    def validate_ids_and_maps(self) -> Self:
        """Validate positive instrument IDs and numeric map keys."""
        if any(iid <= 0 for iid in self.instrument_ids):
            raise ValueError("All instrument_ids must be positive integers")
        for key, val in self.planned_order_cny_by_id.items():
            if not key.isdigit() or int(key) <= 0:
                raise ValueError(f"Invalid instrument_id map key: {key!r}")
            if val <= 0.0:
                raise ValueError("planned_order_cny values must be positive")
        for key in self.side_by_id:
            if not key.isdigit() or int(key) <= 0:
                raise ValueError(f"Invalid side_by_id map key: {key!r}")
        return self


class DepthLevelResponse(BaseModel):
    """One level of a 5-level bid/ask depth ladder."""

    model_config = _RESP_CFG

    price: float
    volume_shares: float
    amount_cny: float


class VolumeComparisonPointResponse(BaseModel):
    """Current-vs-previous-day cumulative volume pacing sample."""

    model_config = _RESP_CFG

    time_label: str
    prev_cum_volume_shares: float
    curr_cum_volume_shares: float


class LiveMicrostructureAuctionSummaryResponse(BaseModel):
    """Compact call-auction summary attached to live microstructure response."""

    model_config = _RESP_CFG

    trade_date: str
    pre_close: float | None = None
    open_price: float | None = None
    open_volume_shares: float | None = None
    open_amount_cny: float | None = None
    open_change_rate: float | None = None
    scale_normalized: float
    frozen: bool


class LiveMicrostructureItemResponse(BaseModel):
    """One symbol's live 5-level depth, spread bps, OBI_5, volume ratio & auction."""

    model_config = _RESP_CFG

    instrument_id: int
    ticker: str
    name: str
    last_price: float
    pre_close: float
    change_rate: float | None = None
    buy_levels: list[DepthLevelResponse] = Field(default_factory=list)
    sell_levels: list[DepthLevelResponse] = Field(default_factory=list)
    spread_bps: float | None = None
    obi_5: float | None = None
    bid_depth_5_cny: float
    ask_depth_5_cny: float
    same_side_depth_5_cny: float
    order_to_depth_ratio: float | None = None
    liquidity_warning: bool
    warning_reasons: list[str] = Field(default_factory=list)
    volume_ratio: float | None = None
    volume_comparison_points: list[VolumeComparisonPointResponse] = Field(
        default_factory=list
    )
    auction_summary: LiveMicrostructureAuctionSummaryResponse | None = None
    fetched_at: str


class LiveMicrostructureResponse(BaseModel):
    """Response payload for ``POST /api/v1/market/live/microstructure``."""

    model_config = _RESP_CFG

    freshness_semantics: IntradayFreshnessSemanticsLiteral
    market_session: MarketSessionLiteral
    short_circuited: bool
    short_circuit_reason: str | None = None
    fetched_at: str
    degraded_reason: str | None = None
    items: list[LiveMicrostructureItemResponse] = Field(default_factory=list)


# --- A-Share T+1 Intraday TCA (GET /api/v1/portfolio/review/intraday-tca) ---


class BootstrapCi95Response(BaseModel):
    """Deterministic non-parametric bootstrap 95% confidence interval."""

    model_config = _RESP_CFG

    lower: float
    upper: float
    point_estimate: float
    sample_size: int
    bootstrap_iters: int
    seed: int


class SessionTimeBucketStatResponse(BaseModel):
    """Attribution metrics for one of the 5 A-share session time buckets."""

    model_config = _RESP_CFG

    bucket_key: str
    label: str
    trade_count: int
    win_rate: float | None = None
    equal_weighted_vs_vwap_bps: float | None = None
    value_weighted_vs_vwap_bps: float | None = None
    vs_vwap_ci95: BootstrapCi95Response | None = None
    avg_t0_lockin_mae_r: float | None = None
    expectancy_r: float | None = None
    insufficient_sample_warning: bool


class TradeIntradayTcaResponse(BaseModel):
    """Per-trade orthogonal intraday TCA & 3-part breakdown (price_diff - fees)."""

    model_config = _RESP_CFG

    trade_id: str
    instrument_id: int
    ticker: str
    name: str
    trade_date: str
    side: Literal["buy", "sell"]
    quantity: float
    fill_price: float
    notional_cny: float
    executed_at: str | None = None
    has_exact_timestamp: bool
    session_bucket: str
    vwap_caliber: Literal["tick_exact", "bar_5m_typical", "unavailable"]
    prev_close: float | None = None
    open_price: float | None = None
    day_vwap: float | None = None
    overnight_gap_bps: float | None = None
    timing_vs_open_bps: float | None = None
    timing_vs_vwap_bps: float | None = None
    price_diff_cny: float | None = None
    fees_cny: float
    net_excess_cny: float | None = None
    price_diff_bps: float | None = None
    fees_bps: float | None = None
    net_excess_bps: float | None = None
    fill_day_range_ratio: float | None = None
    fill_va_position: Literal["below_val", "inside_va", "above_vah", "unavailable"]
    t0_lockin_mae_rate: float | None = None
    t0_lockin_mfe_rate: float | None = None
    t0_lockin_mae_r: float | None = None
    t0_lockin_mfe_r: float | None = None


class IntradayTcaResponse(BaseModel):
    """Response payload for ``GET /api/v1/portfolio/review/intraday-tca``."""

    model_config = _RESP_CFG

    account_id: str
    start_date: str
    end_date: str
    as_of_date: str | None = None
    freshness_semantics: IntradayFreshnessSemanticsLiteral
    generated_at: str
    degraded_trade_count: int
    total_trades: int
    with_executed_at_count: int
    missing_executed_at_count: int
    executed_at_coverage_ratio: float
    vwap_sample_count: int
    insufficient_sample_warning: bool
    insufficient_sample_message: str | None = None
    equal_weighted_vs_vwap_bps: float | None = None
    equal_weighted_net_excess_bps: float | None = None
    equal_weighted_vs_vwap_ci95: BootstrapCi95Response | None = None
    value_weighted_vs_vwap_bps: float | None = None
    value_weighted_net_excess_bps: float | None = None
    value_weighted_vs_vwap_ci95: BootstrapCi95Response | None = None
    median_timing_vs_vwap_bps: float | None = None
    avg_overnight_gap_bps: float | None = None
    avg_timing_vs_open_bps: float | None = None
    total_price_diff_cny: float
    total_fees_cny: float
    total_net_excess_cny: float
    avg_t0_lockin_mae_rate: float | None = None
    avg_t0_lockin_mfe_rate: float | None = None
    avg_t0_lockin_mae_r: float | None = None
    avg_t0_lockin_mfe_r: float | None = None
    t0_lockin_sample_count: int
    orthogonality_note: str
    time_buckets: list[SessionTimeBucketStatResponse] = Field(default_factory=list)
    trades: list[TradeIntradayTcaResponse] = Field(default_factory=list)


# --- Pre-Open Check (POST /api/v1/portfolio/signals/pre-open-check) ---


class OvernightMinefieldItemResponse(BaseModel):
    """One newly visible overnight disclosure risk item at PRE_OPEN(D)."""

    model_config = _RESP_CFG

    instrument_id: int
    dataset_key: str
    category: Literal["earnings_warning", "insider_reduction", "share_unlock"]
    available_date: str
    summary: str


class OvernightCrossMarketAlertResponse(BaseModel):
    """One significant overnight overseas/FX/commodity/US-yield alert."""

    model_config = _RESP_CFG

    dataset_key: str
    instrument_id: int
    ticker: str
    name: str
    trade_date: str
    available_date: str
    change_rate: float
    summary: str


class PreOpenCheckItemRequest(BaseModel):
    """One signal/plan item submitted to pre-open auction & depth check."""

    model_config = _REQ_CFG

    instrument_id: int = Field(gt=0)
    side: Literal["buy", "sell"] = "buy"
    planned_order_cny: float | None = Field(default=None, gt=0)
    stop_loss_price: float | None = Field(default=None, gt=0)


class PreOpenCheckRequest(BaseModel):
    """Request body for <=50 symbols pre-open auction + Wave 4 overnight diff."""

    model_config = _REQ_CFG

    as_of_date: date
    account_id: str | None = Field(default=None, min_length=1)
    strategy_id: str | None = Field(default=None, min_length=1)
    items: list[PreOpenCheckItemRequest] = Field(min_length=1, max_length=50)
    clock_mode: ClockModeLiteral = "live"


class PreOpenCheckItemResponse(BaseModel):
    """Evaluated 4-level traffic-light row for one pre-open signal item."""

    model_config = _RESP_CFG

    instrument_id: int
    ticker: str
    name: str
    side: Literal["buy", "sell"]
    planned_order_cny: float | None = None
    pre_close: float | None = None
    open_price: float | None = None
    last_price: float | None = None
    atr_20: float | None = None
    adv_20_shares: float | None = None
    verdict: PrecheckVerdictLiteral
    gap_rate: float | None = None
    gap_atr: float | None = None
    auction_vol_ratio: float | None = None
    auction_trend_0920_0925: Literal["rising", "falling", "flat", "unavailable"]
    auction_price_change_0920_0925_rate: float | None = None
    auction_unmatched_bias: Literal[
        "buy_imbalance", "sell_imbalance", "balanced", "unavailable"
    ]
    spread_bps: float | None = None
    obi_5: float | None = None
    bid_depth_5_cny: float
    ask_depth_5_cny: float
    same_side_depth_5_cny: float
    order_to_depth_ratio: float | None = None
    is_suspended: bool
    is_st: bool
    is_limit_up_blocked: bool
    is_limit_down_blocked: bool
    is_one_word_limit: bool
    has_near_up_limit_warning: bool = False
    etf_nav_premium_rate: float | None = None
    has_etf_nav_premium_warning: bool = False
    has_gap_below_stop_loss_warning: bool = False
    overnight_minefields: list[OvernightMinefieldItemResponse] = Field(
        default_factory=list
    )
    reasons: list[str] = Field(default_factory=list)


class PreOpenCheckResponse(BaseModel):
    """Response payload for ``POST /api/v1/portfolio/signals/pre-open-check``."""

    model_config = _RESP_CFG

    as_of_date: str
    account_id: str | None = None
    freshness_semantics: IntradayFreshnessSemanticsLiteral
    market_session: MarketSessionLiteral
    short_circuited: bool
    short_circuit_reason: str | None = None
    fetched_at: str
    degraded_reason: str | None = None
    wave4_status: Literal["ready", "pending", "unavailable"] = "unavailable"
    wave4_ready_datasets: list[str] = Field(default_factory=list)
    wave4_pending_datasets: list[str] = Field(default_factory=list)
    signal_package_date: str | None = None
    signal_package_lake_generation_id: int | None = None
    current_lake_generation_id: int | None = None
    cross_market_overnight_alerts: list[OvernightCrossMarketAlertResponse] = Field(
        default_factory=list
    )
    executable_count: int
    chase_warning_count: int
    tight_liquidity_count: int
    blocked_count: int
    items: list[PreOpenCheckItemResponse] = Field(default_factory=list)


# --- Today Live Pulse (GET /api/v1/today/live-pulse) ---


class LivePulseResponse(BaseModel):
    """Response payload for ``GET /api/v1/today/live-pulse``."""

    model_config = _RESP_CFG

    freshness_semantics: IntradayFreshnessSemanticsLiteral
    market_session: MarketSessionLiteral
    short_circuited: bool
    short_circuit_reason: str | None = None
    fetched_at: str
    degraded_reason: str | None = None
    up_count: int | None = None
    down_count: int | None = None
    neutral_count: int | None = None
    suspended_count: int | None = None
    total_count: int | None = None
    up_ratio: float | None = None
    limit_up_count: int | None = None
    limit_down_count: int | None = None
    total_amount_cny: float | None = None
    total_volume_shares: float | None = None
    total_market_cap_cny: float | None = None


# --- System Intraday Cache Prune & Health Diagnostics ---


class IntradaySourceHealthResponse(BaseModel):
    """Latency and circuit-breaker telemetry for one intraday upstream source."""

    model_config = _RESP_CFG

    provider: str
    enabled: bool
    status: Literal["ready", "degraded", "circuit_open", "standby", "disabled"]
    circuit_open: bool
    consecutive_failures: int
    cooldown_remaining_seconds: float
    connected_clients: int
    last_latency_ms: float | None = None
    last_error: str | None = None


class IntradayCacheHealthResponse(BaseModel):
    """Quota, file counts, and hit/miss counters for ``cache_root/intraday``."""

    model_config = _RESP_CFG

    total_bytes: int
    max_total_bytes: int
    usage_ratio: float
    bars_file_count: int
    ticks_file_count: int
    cache_hits: int
    cache_misses: int
    hit_rate: float | None = None


class IntradaySystemHealthResponse(BaseModel):
    """Additive optional intraday telemetry for ``/api/v1/system/data-health``."""

    model_config = _RESP_CFG

    freshness_semantics: IntradayFreshnessSemanticsLiteral = "intraday_cached_non_pit"
    primary_source: IntradaySourceHealthResponse
    fallback_source: IntradaySourceHealthResponse
    cache: IntradayCacheHealthResponse


class IntradayCachePruneRequest(BaseModel):
    """Optional request body for ``POST /api/v1/system/intraday-cache/prune``."""

    model_config = _REQ_CFG

    blocking: bool = True


class IntradayCachePruneResponse(BaseModel):
    """Receipt payload for ``POST /api/v1/system/intraday-cache/prune``."""

    model_config = _RESP_CFG

    freshness_semantics: IntradayFreshnessSemanticsLiteral
    pruned_at: str
    scanned_files: int
    total_bytes_before: int
    total_bytes_after: int
    bytes_reclaimed: int
    evicted_count: int
    evicted_files: list[str] = Field(default_factory=list)
    skipped_due_to_lock: bool
    cache_after: IntradayCacheHealthResponse
