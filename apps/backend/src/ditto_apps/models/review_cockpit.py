"""Strict HTTP DTOs for Review Cockpit and Portfolio Risk Overview v2."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models.account_ledger import SevenTermEquityConservationResponse

__all__ = [
    "BrinsonAttributionResponse",
    "BrinsonBucketResponse",
    "CalendarDayCellResponse",
    "CashIdentitySummaryResponse",
    "ContributionItemResponse",
    "CorrelatedPairResponse",
    "DataRevisionLogResponse",
    "DriftDailyPointResponse",
    "DriftTradeMismatchResponse",
    "ExecutionAlphaLegResponse",
    "ExecutionAlphaStepResponse",
    "ExecutionAlphaWaterfallResponse",
    "ExposureBarItemResponse",
    "FactorHealthLightResponse",
    "HoldingLiquidityItemResponse",
    "HoldingsCorrelationMatrixResponse",
    "IctFvgZoneResponse",
    "IndustryLiquidityItemResponse",
    "LiveBacktestDriftReportResponse",
    "LiveBacktestDriftResponse",
    "MacroStressShockTierResponse",
    "OhlcBarResponse",
    "PlanDeviationItemResponse",
    "PortfolioLiquiditySummaryResponse",
    "PortfolioRiskOverviewResponse",
    "PortfolioRiskScenarioRecomputeRequest",
    "PortfolioRiskScenarioRecomputeResponse",
    "RelativeVolumePointResponse",
    "ReviewCalendarResponse",
    "ReviewCockpitResponse",
    "ReviewComparabilityResponse",
    "ReviewMarkdownExportQueryParams",
    "ReviewMarkdownExportResponse",
    "ReviewTagStatsResponse",
    "ReviewTradesResponse",
    "ReviewVetoItemResponse",
    "ScenarioCovarianceRiskResponse",
    "ScenarioTradeDraftRequest",
    "SegmentReturnSummaryResponse",
    "SimulatedHoldingsRiskResponse",
    "StyleAttributionResponse",
    "StyleContributionItemResponse",
    "SwingPointResponse",
    "TagExpectancyRowResponse",
    "TradeOverlayBundleResponse",
    "TradeReplayMetricsResponse",
]

_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)


class CashIdentitySummaryResponse(BaseModel):
    """Weekly Review B / Capital Bar A identity (opening + inflow + pnl = ending)."""

    model_config = _RESPONSE_CONFIG

    opening_equity: float | None
    net_external_inflow: float
    net_pnl_after_fees: float | None
    ending_equity: float | None
    total_change: float | None
    discrepancy: float | None
    reconciles: bool
    is_zero_change: bool
    opening_valuation_complete: bool = True
    ending_valuation_complete: bool = True
    daily_valuation_complete: bool = True
    cash_reconciled: bool = True
    missing_quote_instruments: tuple[int, ...] = ()


class ReviewComparabilityResponse(BaseModel):
    """Explicit 3-track (Model / Paper / Manual) comparability contract."""

    model_config = _RESPONSE_CONFIG

    is_comparable: bool
    missing_comparators: tuple[str, ...]
    model_basis: str
    veto_counterfactual_rule: str
    veto_total_count: int
    veto_evaluated_count: int
    veto_coverage_ratio: float | None


class ExecutionAlphaLegResponse(BaseModel):
    """One delta leg of the 8-step closed Execution Alpha Waterfall."""

    model_config = _RESPONSE_CONFIG

    leg_id: Literal[
        "friction",
        "timing",
        "veto",
        "override_exit",
        "unexplained_residual",
    ]
    label: str
    delta_return: float
    linked_trade_ids: tuple[str, ...]
    linked_veto_ids: tuple[str, ...]
    detail_note: str


class ExecutionAlphaStepResponse(BaseModel):
    """One explicit step in the 8-step closed Execution Alpha Waterfall."""

    model_config = _RESPONSE_CONFIG

    step_index: int
    step_id: Literal[
        "model",
        "friction",
        "paper",
        "timing",
        "veto",
        "override_exit",
        "unexplained_residual",
        "manual",
    ]
    step_kind: Literal["anchor", "delta"]
    label: str
    start_value: float
    end_value: float
    delta_return: float
    linked_trade_ids: tuple[str, ...]
    linked_veto_ids: tuple[str, ...]
    detail_note: str


class ExecutionAlphaWaterfallResponse(BaseModel):
    """8-step closed execution alpha decomposition with independent residual leg."""

    model_config = _RESPONSE_CONFIG

    model_return: float
    paper_return: float
    manual_return: float
    total_gap_return: float
    delta_friction: float
    delta_timing: float
    delta_veto: float
    delta_override_exit: float
    discretionary_return: float
    early_exit_return: float
    residual_override_return: float
    delta_unexplained_residual: float
    identity_error: float
    legs: tuple[ExecutionAlphaLegResponse, ...]
    steps: tuple[ExecutionAlphaStepResponse, ...]


class BrinsonBucketResponse(BaseModel):
    """One SW L1 industry (or Cash/Unclassified) Brinson-Fachler bucket."""

    model_config = _RESPONSE_CONFIG

    bucket: str
    avg_portfolio_weight: float
    avg_benchmark_weight: float
    portfolio_return: float
    benchmark_return: float
    allocation_effect: float
    selection_effect: float
    interaction_effect: float
    total_effect: float


class BrinsonAttributionResponse(BaseModel):
    """Complete Carino-linked Brinson-Fachler attribution report."""

    model_config = _RESPONSE_CONFIG

    portfolio_return: float
    benchmark_return: float
    excess_return: float
    total_allocation: float
    total_selection: float
    total_interaction: float
    residual_error: float
    periods_count: int
    buckets: tuple[BrinsonBucketResponse, ...]
    benchmark_code: str
    benchmark_caliber: Literal["index_weights", "equal_weight_fallback"]
    benchmark_fallback_reason: str | None

    @model_validator(mode="before")
    @classmethod
    def _from_domain(cls, data: object) -> object:
        if isinstance(data, Mapping):
            payload = dict(data)
            if "benchmark_code" not in payload and "benchmark_index_code" in payload:
                payload["benchmark_code"] = payload.pop("benchmark_index_code")
            return payload
        if hasattr(data, "benchmark_index_code") and not hasattr(
            data, "benchmark_code"
        ):
            return {
                "portfolio_return": getattr(data, "portfolio_return", None),
                "benchmark_return": getattr(data, "benchmark_return", None),
                "excess_return": getattr(data, "excess_return", None),
                "total_allocation": getattr(data, "total_allocation", None),
                "total_selection": getattr(data, "total_selection", None),
                "total_interaction": getattr(data, "total_interaction", None),
                "residual_error": getattr(data, "residual_error", None),
                "periods_count": getattr(data, "periods_count", None),
                "buckets": getattr(data, "buckets", None),
                "benchmark_code": data.benchmark_index_code,
                "benchmark_caliber": getattr(data, "benchmark_caliber", None),
                "benchmark_fallback_reason": getattr(
                    data, "benchmark_fallback_reason", None
                ),
            }
        return data


class ContributionItemResponse(BaseModel):
    """Ranked Top-N holding PnL contribution row."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ticker: str
    name: str
    industry: str
    pnl_amount: float
    contribution_return: float
    contribution_bps: float


class SegmentReturnSummaryResponse(BaseModel):
    """Compounded return statistics within one market-cap/style/macro segment."""

    model_config = _RESPONSE_CONFIG

    segment_key: str
    segment_type: str
    observation_count: int
    compounded_return: float
    benchmark_compounded_return: float
    excess_return: float
    win_rate: float


class PlanDeviationItemResponse(BaseModel):
    """Deviation-first comparison row between NextDayPlan and actual executions."""

    model_config = _RESPONSE_CONFIG

    plan_id: str
    observation_date: date
    account_id: str | None
    instrument_id: int
    ticker: str | None = None
    instrument_name: str | None = None
    plan_text: str
    status: Literal["confirmed_deviation", "waiting_as_planned", "unlinked_record"]
    status_note: str
    matched_event_ids: tuple[str, ...]


class StyleContributionItemResponse(BaseModel):
    """Carino-linked contribution and mean active exposure for one CNE6-Lite style."""

    model_config = _RESPONSE_CONFIG

    style: str
    avg_active_exposure: float
    contribution: float


class StyleAttributionResponse(BaseModel):
    """Multi-period Carino-linked industry + 6-style + specific residual attribution."""

    model_config = _RESPONSE_CONFIG

    portfolio_return: float
    benchmark_return: float
    excess_return: float
    industry_contribution: float
    style_total_contribution: float
    specific_contribution: float
    residual_error: float
    periods_count: int
    styles: tuple[StyleContributionItemResponse, ...]


class ReviewVetoItemResponse(BaseModel):
    """Linked period signal veto surfaced in Review Cockpit."""

    model_config = _RESPONSE_CONFIG

    veto_id: str
    signal_id: str
    instrument_id: int
    ticker: str
    instrument_name: str | None
    signal_date: date
    veto_reason_code: str
    note: str


class ReviewCockpitResponse(BaseModel):
    """Complete Review Cockpit payload for `/api/v1/portfolio/review/cockpit`."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_kind: str
    start_date: date
    end_date: date
    cash_identity: CashIdentitySummaryResponse
    comparability: ReviewComparabilityResponse
    alpha_waterfall: ExecutionAlphaWaterfallResponse | None
    brinson: BrinsonAttributionResponse
    top_contributors: tuple[ContributionItemResponse, ...]
    segment_returns: tuple[SegmentReturnSummaryResponse, ...]
    plan_deviations: tuple[PlanDeviationItemResponse, ...]
    trade_count: int
    r_sample_count: int
    style_attribution: StyleAttributionResponse | None = None
    twr_rate: float | None = None
    mwr_xirr_rate: float | None = None
    equity_conservation: SevenTermEquityConservationResponse | None = None
    mae_mfe_sample_count: int = 0
    veto_records: tuple[ReviewVetoItemResponse, ...] = ()
    opening_valuation_complete: bool = True
    ending_valuation_complete: bool = True
    daily_valuation_complete: bool = True
    opening_quote_date: date | None = None
    ending_quote_date: date | None = None
    required_position_count: int = 0
    valued_position_count: int = 0
    missing_quote_instruments: tuple[int, ...] = ()
    cash_reconciled: bool = True


class TradeReplayMetricsResponse(BaseModel):
    """Per-trade MAE/MFE & exact 1R replay statistics."""

    model_config = _RESPONSE_CONFIG

    trade_id: str
    instrument_id: int
    ticker: str
    name: str
    entry_date: date
    exit_date: date | None
    is_closed: bool
    entry_price: float
    exit_price: float | None
    quantity: float
    net_pnl: float | None
    return_rate: float | None
    mae_price: float | None
    mfe_price: float | None
    mae_rate: float | None
    mfe_rate: float | None
    risk_1r: float | None
    mae_r: float | None
    mfe_r: float | None
    realized_r: float | None
    planned_stop: float | None
    planned_target: float | None
    tags: tuple[str, ...]
    signal_id: str | None
    attachment_refs: tuple[str, ...]
    note: str = ""
    mtm_valuation_complete: bool = True
    mtm_quote_date: date | None = None
    mtm_reference_price: float | None = None
    mtm_reference_quote_date: date | None = None


class OhlcBarResponse(BaseModel):
    """Daily OHLCV bar for K-line trade replay."""

    model_config = _RESPONSE_CONFIG

    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float


class SwingPointResponse(BaseModel):
    """PIT-safe Swing High / Swing Low structural pivot."""

    model_config = _RESPONSE_CONFIG

    trade_date: date
    confirmed_date: date
    kind: Literal["swing_high", "swing_low"]
    price: float


class IctFvgZoneResponse(BaseModel):
    """PIT-safe 3-candle ICT Fair Value Gap zone."""

    model_config = _RESPONSE_CONFIG

    start_date: date
    confirmed_date: date
    kind: Literal["bullish", "bearish"]
    low_price: float
    high_price: float


class RelativeVolumePointResponse(BaseModel):
    """Volume relative to strictly preceding sessions' average."""

    model_config = _RESPONSE_CONFIG

    trade_date: date
    volume: float
    baseline_avg_volume: float | None
    relative_volume: float | None


class TradeOverlayBundleResponse(BaseModel):
    """PIT-safe PA/ICT/Smart-Money overlays for one traded instrument."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    bars: tuple[OhlcBarResponse, ...]
    swing_points: tuple[SwingPointResponse, ...]
    fvg_zones: tuple[IctFvgZoneResponse, ...]
    relative_volume: tuple[RelativeVolumePointResponse, ...]


class ReviewTradesResponse(BaseModel):
    """Round-trip trades with MAE/MFE, exact 1R multiples & PA/ICT overlays."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    start_date: date
    end_date: date
    trades: tuple[TradeReplayMetricsResponse, ...]
    overlays_by_instrument: tuple[TradeOverlayBundleResponse, ...]


class TagExpectancyRowResponse(BaseModel):
    """Expectancy matrix row aggregated by PA/ICT/Wyckoff/discipline tag."""

    model_config = _RESPONSE_CONFIG

    tag: str
    is_preset: bool
    is_discipline_violation: bool
    trade_count: int
    win_count: int
    loss_count: int
    win_rate: float
    avg_win_pnl: float
    avg_loss_pnl: float
    payoff_ratio: float | None
    total_net_pnl: float
    r_sample_count: int
    expectancy_r: float | None
    avg_mae_r: float | None
    avg_mfe_r: float | None


class ReviewTagStatsResponse(BaseModel):
    """PA/ICT/Wyckoff & discipline tag expectancy matrix."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    start_date: date
    end_date: date
    rows: tuple[TagExpectancyRowResponse, ...]


class CalendarDayCellResponse(BaseModel):
    """One natural day cell on the monthly PnL & discipline calendar heatmap."""

    model_config = _RESPONSE_CONFIG

    trade_date: date
    realized_pnl: float
    total_pnl: float
    fill_count: int
    structure_tag_count: int
    discipline_violation_count: int
    plan_count: int
    has_review_note: bool
    tags: tuple[str, ...]


class ReviewCalendarResponse(BaseModel):
    """Monthly PnL and discipline calendar heatmap."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    year: int
    month: int
    days: tuple[CalendarDayCellResponse, ...]


class ExposureBarItemResponse(BaseModel):
    """SW L1 industry or market-cap exposure bar."""

    model_config = _RESPONSE_CONFIG

    label: str
    market_value: float
    weight: float
    position_count: int


class FactorHealthLightResponse(BaseModel):
    """Rolling 20d/60d/252d Rank IC health light with explicit sample denominator."""

    model_config = _RESPONSE_CONFIG

    strategy_id: str
    factor_name: str
    as_of_date: date
    sample_count: int
    valid_days: int
    target_window_days: int
    rolling_ic_20d: float | None
    rolling_ic_60d: float | None
    rolling_ic_252d: float | None
    icir_60d: float | None
    decay_ratio_60d_vs_252d: float | None
    status: Literal["healthy", "degrading", "broken", "insufficient_history"]
    evaluation_status: Literal["healthy", "warning", "decay", "insufficient_sample"]


class SimulatedHoldingsRiskResponse(BaseModel):
    """Explicitly labeled 120d current-holdings back-projected risk simulation."""

    model_config = _RESPONSE_CONFIG

    label: str
    window_days: int
    sample_days: int
    max_drawdown_rate: float | None
    annualized_volatility_rate: float | None
    var_95_daily_rate: float | None
    cvar_95_daily_rate: float | None = None
    var_99_daily_rate: float | None = None
    cvar_99_daily_rate: float | None = None
    cornish_fisher_var_95_rate: float | None = None
    return_skewness: float | None = None
    return_excess_kurtosis: float | None = None
    daily_return_rates: tuple[float, ...] = ()
    min_days: int
    moments_min_days: int
    adjustment_min_days: int


class FactorCrowdingAlertResponse(BaseModel):
    """Structured fat-tail kurtosis, holdings correlation, or IC-decay risk alert."""

    model_config = _RESPONSE_CONFIG

    code: str
    severity: Literal["info", "warning", "critical"]
    title: str
    detail: str
    metric_value: float
    threshold: float


class CorrelatedPairResponse(BaseModel):
    """One top correlated pair of current holdings."""

    model_config = _RESPONSE_CONFIG

    instrument_id_a: int
    symbol_a: str
    name_a: str
    instrument_id_b: int
    symbol_b: str
    name_b: str
    correlation: float
    overlap_days: int


class HoldingsCorrelationMatrixResponse(BaseModel):
    """120-day pairwise return correlation matrix and Top-3 correlated pairs."""

    model_config = _RESPONSE_CONFIG

    window_days: int
    sample_days: int
    instrument_ids: tuple[int, ...]
    symbols: tuple[str, ...]
    names: tuple[str, ...]
    matrix: tuple[tuple[float | None, ...], ...]
    top_pairs: tuple[CorrelatedPairResponse, ...]
    min_overlap_days: int
    overlap_days: tuple[tuple[int, ...], ...]


class HoldingLiquidityItemResponse(BaseModel):
    """Single holding exit days at 10% of 20d ADV."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    symbol: str
    name: str
    industry: str
    position_value: float
    adv_20_cny: float | None
    adv_sample_days: int | None
    days_to_liquidate: float | None
    status: Literal["ok", "elevated", "critical", "missing_adv"]


class IndustryLiquidityItemResponse(BaseModel):
    """Shenwan L1 industry aggregate 10% ADV liquidation horizon."""

    model_config = _RESPONSE_CONFIG

    industry: str
    position_count: int
    total_position_value: float
    weighted_avg_days: float | None
    max_days: float | None


class PortfolioLiquiditySummaryResponse(BaseModel):
    """Portfolio and SW L1 industry 10% ADV days-to-liquidate summary."""

    model_config = _RESPONSE_CONFIG

    participation_rate: float
    adv_window_days: int
    portfolio_weighted_avg_days: float | None
    portfolio_max_days: float | None
    holdings: tuple[HoldingLiquidityItemResponse, ...]
    by_industry: tuple[IndustryLiquidityItemResponse, ...]


class MacroStressShockTierResponse(BaseModel):
    """Estimated return & PnL under one macro shock tier."""

    model_config = _RESPONSE_CONFIG

    tier_id: str
    label: str
    market_shock_rate: float
    estimated_return_rate: float
    estimated_pnl_cny: float


class ScenarioCovarianceRiskResponse(BaseModel):
    """Covariance-implied parametric 95% daily VaR and 3-tier macro stress shocks."""

    model_config = _RESPONSE_CONFIG

    gross_exposure_ratio: float
    cash_weight: float
    daily_volatility_rate: float
    annualized_volatility_rate: float
    var_95_daily_rate: float
    portfolio_beta: float | None
    stress_shocks: tuple[MacroStressShockTierResponse, ...]


class ScenarioTradeDraftRequest(BaseModel):
    """Single proposed buy/sell trade delta for custom scenario VaR recomputation."""

    model_config = ConfigDict(extra="forbid")

    instrument_id: int = Field(gt=0)
    side: Literal["buy", "sell"]
    amount_cny: float | None = Field(default=None, ge=0.0)
    weight_delta: float | None = Field(default=None, ge=0.0, le=1.0)


class PortfolioRiskScenarioRecomputeRequest(BaseModel):
    """On-demand custom scenario covariance VaR & 3-tier macro stress request."""

    model_config = ConfigDict(extra="forbid")

    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    lake_generation_id: int | None = Field(default=None, ge=0, strict=True)
    as_of_date: date
    account_id: str | None = Field(default=None, min_length=1)
    expected_ledger_hash: str | None = Field(default=None, min_length=1)
    trades: tuple[ScenarioTradeDraftRequest, ...] = ()
    target_weights: dict[int, float] | None = None
    window_days: int = Field(default=120, ge=20, le=504)
    covariance_method: Literal["cne6_lite", "ledoit_wolf"] = "cne6_lite"


class BenchmarkBetaResponse(BaseModel):
    model_config = _RESPONSE_CONFIG

    instrument_id: int
    overlap_days: int
    ticker: str | None
    value: float | None
    reason: (
        Literal["missing_benchmark", "insufficient_overlap", "flat_benchmark"] | None
    )
    min_days: int


class PortfolioRiskScenarioRecomputeResponse(BaseModel):
    """On-demand custom scenario 95% covariance VaR & 3-tier macro stress output."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    phase: Literal["PRE_OPEN", "POST_CLOSE"]
    lake_generation_id: int = Field(ge=0)
    ledger_hash: str
    as_of_date: date
    status: Literal["computed", "insufficient_history"]
    covariance_method_requested: Literal["cne6_lite", "ledoit_wolf"]
    covariance_method_used: Literal["cne6_lite", "ledoit_wolf", "insufficient_history"]
    window_days: int
    sample_days: int
    total_equity: float
    baseline_weights: dict[str, float]
    scenario_weights: dict[str, float]
    baseline: ScenarioCovarianceRiskResponse | None
    scenario: ScenarioCovarianceRiskResponse | None
    beta_samples: tuple[BenchmarkBetaResponse, ...]
    covariance_min_days: int
    delta_var_95_daily_rate: float | None
    delta_annualized_volatility_rate: float | None
    scenario_liquidity: PortfolioLiquiditySummaryResponse | None
    min_covariance_eigenvalue: float | None
    shrinkage: float | None
    note: str | None = None


class PortfolioRiskOverviewResponse(BaseModel):
    """Live portfolio concentration, exposures, honest tail risk & IC health."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    is_valuation_complete: bool
    account_state: Literal[
        "missing_account",
        "empty_positions",
        "missing_valuation",
        "insufficient_history",
        "ready",
    ]
    phase: Literal["PRE_OPEN", "POST_CLOSE"]
    lake_generation_id: int = Field(ge=0)
    as_of_date: date
    total_equity: float | None
    cash_weight: float | None
    position_count: int
    top1_weight: float | None
    top3_weight: float | None
    top5_weight: float | None
    hhi: float | None
    max_drawdown_rate: float | None
    annualized_volatility_rate: float | None
    var_95_daily_rate: float | None
    realized_account_max_drawdown_rate: float | None
    realized_account_observation_days: int
    current_holdings_simulated_120d_risk: SimulatedHoldingsRiskResponse
    industry_exposures: tuple[ExposureBarItemResponse, ...]
    market_cap_exposures: tuple[ExposureBarItemResponse, ...]
    factor_health: tuple[FactorHealthLightResponse, ...]
    correlation_matrix_120d: HoldingsCorrelationMatrixResponse | None = None
    liquidity_days_to_liquidate: PortfolioLiquiditySummaryResponse | None = None
    scenario_var_status: Literal["uncomputed"] = "uncomputed"
    crowding_alerts: tuple[FactorCrowdingAlertResponse, ...] = ()
    funding_state: Literal[
        "missing_account",
        "funded_zero_cash",
        "funded_positive_cash",
    ] = "missing_account"
    available_cash_cny: float | None = None
    ledger_event_count: int = 0
    ledger_hash: str = ""
    realized_drawdown_min_days: int = 20
    missing_price_instruments: tuple[int, ...] = ()
    unclassified_industry_count: int = 0
    unclassified_industry_weight: float | None = None


class DataRevisionLogResponse(BaseModel):
    """Historical lake revision entry overlapping the reconciliation window."""

    model_config = _RESPONSE_CONFIG

    drift_id: int
    dataset_key: str
    partition_key: str
    business_date_min: date | None
    business_date_max: date | None
    rows_added: int
    rows_removed: int
    rows_modified: int
    sample_keys: tuple[str, ...]
    recorded_at: str


class DriftDailyPointResponse(BaseModel):
    """Daily Paper vs Backtest NAV alignment and 3-cause drift decomposition."""

    model_config = _RESPONSE_CONFIG

    trade_date: date
    paper_nav: float
    backtest_nav: float
    paper_daily_return: float
    backtest_daily_return: float
    daily_drift: float
    paper_cumulative_return: float
    backtest_cumulative_return: float
    cumulative_drift: float
    data_revision_drift: float
    fill_price_spread_drift: float
    missed_fill_drift: float
    unexplained_residual: float
    has_data_revision: bool
    has_fill_spread: bool
    has_missed_fill: bool


class DriftTradeMismatchResponse(BaseModel):
    """Trade-level fill price spread or halt/limit missed-fill attribution item."""

    model_config = _RESPONSE_CONFIG

    trade_date: date
    instrument_id: int
    ticker: str
    side: Literal["buy", "sell"]
    cause: Literal["fill_price_spread", "missed_fill_halt_limit", "unmatched_fill"]
    paper_quantity: float
    backtest_quantity: float
    paper_price: float | None
    backtest_price: float | None
    spread_bps: float | None
    estimated_drift_impact: float
    detail_note: str


class LiveBacktestDriftReportResponse(BaseModel):
    """Carino-linked cumulative & daily drift decomposition report."""

    model_config = _RESPONSE_CONFIG

    aligned_days: int
    paper_cumulative_return: float
    backtest_cumulative_return: float
    total_cumulative_drift: float
    data_revision_drift: float
    fill_price_spread_drift: float
    missed_fill_drift: float
    unexplained_residual: float
    identity_error: float
    dominant_cause: Literal[
        "aligned",
        "data_revision",
        "fill_price_spread",
        "missed_fill_halt_limit",
        "unexplained_residual",
    ]
    daily_points: tuple[DriftDailyPointResponse, ...]
    trade_mismatches: tuple[DriftTradeMismatchResponse, ...]
    revision_events: tuple[DataRevisionLogResponse, ...]


class LiveBacktestDriftResponse(BaseModel):
    """Complete Live/Paper vs Backtest daily drift reconciliation response."""

    model_config = _RESPONSE_CONFIG

    paper_account_id: str
    strategy_id: str
    strategy_version: int
    spec_hash: str
    start_date: date
    end_date: date
    backtest_source: Literal["isolated_track2", "persisted_run"]
    backtest_run_id: str
    initial_nav: float
    report: LiveBacktestDriftReportResponse


class ReviewMarkdownExportQueryParams(BaseModel):
    """Query parameters for structured Markdown periodic review export."""

    model_config = ConfigDict(extra="forbid")

    account_id: str = Field(min_length=1)
    start_date: date
    end_date: date
    paper_account_id: str | None = Field(default=None, min_length=1)
    strategy_id: str | None = Field(default=None, min_length=1)
    benchmark_code: str | None = Field(default=None, min_length=1)


class ReviewMarkdownExportResponse(BaseModel):
    """Structured Markdown periodic review report export payload."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    start_date: date
    end_date: date
    filename: str
    markdown: str
    sections_included: tuple[str, ...]
    opening_valuation_complete: bool = True
    ending_valuation_complete: bool = True
    daily_valuation_complete: bool = True
    missing_quote_instruments: tuple[int, ...] = ()
    cash_reconciled: bool = True
