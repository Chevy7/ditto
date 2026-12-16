"""Strict HTTP DTOs for Review Cockpit and Portfolio Risk Overview v2."""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict

__all__ = [
    "BrinsonAttributionResponse",
    "BrinsonBucketResponse",
    "CalendarDayCellResponse",
    "CashIdentitySummaryResponse",
    "ContributionItemResponse",
    "ExecutionAlphaLegResponse",
    "ExecutionAlphaStepResponse",
    "ExecutionAlphaWaterfallResponse",
    "ExposureBarItemResponse",
    "FactorHealthLightResponse",
    "IctFvgZoneResponse",
    "OhlcBarResponse",
    "PlanDeviationItemResponse",
    "PortfolioRiskOverviewResponse",
    "RelativeVolumePointResponse",
    "ReviewCalendarResponse",
    "ReviewCockpitResponse",
    "ReviewComparabilityResponse",
    "ReviewTagStatsResponse",
    "ReviewTradesResponse",
    "SegmentReturnSummaryResponse",
    "SimulatedHoldingsRiskResponse",
    "SwingPointResponse",
    "TagExpectancyRowResponse",
    "TradeOverlayBundleResponse",
    "TradeReplayMetricsResponse",
]

_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)


class CashIdentitySummaryResponse(BaseModel):
    """Weekly Review B / Capital Bar A identity (opening + inflow + pnl = ending)."""

    model_config = _RESPONSE_CONFIG

    opening_equity: float
    net_external_inflow: float
    net_pnl_after_fees: float
    ending_equity: float
    total_change: float
    discrepancy: float
    reconciles: bool
    is_zero_change: bool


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
    benchmark_index_code: str
    benchmark_caliber: Literal["index_weights", "equal_weight_fallback"]
    benchmark_fallback_reason: str | None


class ContributionItemResponse(BaseModel):
    """Ranked Top-N holding PnL contribution row."""

    model_config = _RESPONSE_CONFIG

    instrument_id: int
    ts_code: str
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
    plan_text: str
    status: Literal["confirmed_deviation", "waiting_as_planned", "unlinked_record"]
    status_note: str
    matched_event_ids: tuple[str, ...]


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


class TradeReplayMetricsResponse(BaseModel):
    """Per-trade MAE/MFE & exact 1R replay statistics."""

    model_config = _RESPONSE_CONFIG

    trade_id: str
    instrument_id: int
    ts_code: str
    name: str
    entry_date: date
    exit_date: date | None
    is_closed: bool
    entry_price: float
    exit_price: float
    quantity: float
    net_pnl: float
    return_pct: float
    mae_price: float
    mfe_price: float
    mae_pct: float
    mfe_pct: float
    risk_1r: float | None
    mae_r: float | None
    mfe_r: float | None
    realized_r: float | None
    planned_stop: float | None
    planned_target: float | None
    tags: tuple[str, ...]
    signal_id: str | None
    attachment_refs: tuple[str, ...]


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
    weight_pct: float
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
    max_drawdown_pct: float | None
    annualized_volatility_pct: float | None
    var_95_daily_pct: float | None


class PortfolioRiskOverviewResponse(BaseModel):
    """Live portfolio concentration, exposures, honest tail risk & IC health."""

    model_config = _RESPONSE_CONFIG

    account_id: str
    account_state: Literal[
        "missing_account",
        "empty_positions",
        "insufficient_history",
        "ready",
    ]
    as_of_date: date
    total_equity: float
    cash_weight_pct: float | None
    position_count: int
    top1_weight_pct: float
    top3_weight_pct: float
    top5_weight_pct: float
    hhi: float
    max_drawdown_pct: float | None
    annualized_volatility_pct: float | None
    var_95_daily_pct: float | None
    realized_account_max_drawdown: float | None
    realized_account_observation_days: int
    current_holdings_simulated_120d_risk: SimulatedHoldingsRiskResponse
    industry_exposures: tuple[ExposureBarItemResponse, ...]
    market_cap_exposures: tuple[ExposureBarItemResponse, ...]
    factor_health: tuple[FactorHealthLightResponse, ...]
