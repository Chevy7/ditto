"""Application-owned hexagonal contracts for Review Cockpit math."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Literal, Protocol

__all__ = [
    "AppBrinsonBucketAttribution",
    "AppBrinsonBucketInput",
    "AppBrinsonPeriodInput",
    "AppBrinsonReport",
    "AppCalendarDayCell",
    "AppCalendarFillInput",
    "AppCalendarPlanInput",
    "AppCalendarReviewInput",
    "AppContributionInput",
    "AppContributionItem",
    "AppDataRevisionLogInput",
    "AppDriftBlockedOrder",
    "AppDriftCause",
    "AppDriftDailyNavInput",
    "AppDriftDailyPoint",
    "AppDriftTradeFill",
    "AppDriftTradeMismatch",
    "AppExecutionAlphaWaterfall",
    "AppFactorDailyIcPoint",
    "AppFactorEvaluationStatus",
    "AppFactorHealthLight",
    "AppIctFvgZone",
    "AppLiveBacktestDriftInput",
    "AppLiveBacktestDriftReport",
    "AppOhlcBar",
    "AppOverrideTradeInput",
    "AppRelativeVolumePoint",
    "AppSegmentReturnInput",
    "AppSegmentReturnSummary",
    "AppStyleAttributionPeriodInput",
    "AppStyleAttributionReport",
    "AppStyleContributionItem",
    "AppSwingPoint",
    "AppTagExpectancyRow",
    "AppTimingTradeInput",
    "AppTradeReplayInput",
    "AppTradeReplayMetrics",
    "AppVetoSignalInput",
    "AppWaterfallLeg",
    "AppWaterfallLegId",
    "AppWaterfallStep",
    "AppWaterfallStepId",
    "AppWaterfallStepKind",
    "IntradayTcaBucketLike",
    "IntradayTcaLoaderPort",
    "IntradayTcaReportLike",
    "IsolatedTrack2Snapshot",
    "LiveBacktestDriftMathPort",
    "ReviewCockpitMathPort",
]

type AppWaterfallLegId = Literal[
    "friction",
    "timing",
    "veto",
    "override_exit",
    "unexplained_residual",
]
type AppWaterfallStepId = Literal[
    "model",
    "friction",
    "paper",
    "timing",
    "veto",
    "override_exit",
    "unexplained_residual",
    "manual",
]
type AppWaterfallStepKind = Literal["anchor", "delta"]
type AppFactorEvaluationStatus = Literal[
    "healthy",
    "warning",
    "decay",
    "insufficient_sample",
]


@dataclass(frozen=True, slots=True)
class AppBrinsonBucketInput:
    """One industry/cash bucket weight and return input."""

    bucket: str
    weight: float
    period_return: float


@dataclass(frozen=True, slots=True)
class AppBrinsonPeriodInput:
    """Single-period portfolio and benchmark bucket weights and returns."""

    period_label: str
    portfolio: tuple[AppBrinsonBucketInput, ...]
    benchmark: tuple[AppBrinsonBucketInput, ...]


@dataclass(frozen=True, slots=True)
class AppBrinsonBucketAttribution:
    """Per-bucket Brinson-Fachler allocation, selection, and interaction."""

    bucket: str
    avg_portfolio_weight: float
    avg_benchmark_weight: float
    portfolio_return: float
    benchmark_return: float
    allocation_effect: float
    selection_effect: float
    interaction_effect: float
    total_effect: float


@dataclass(frozen=True, slots=True)
class AppBrinsonReport:
    """Multi-period Carino-linked Brinson-Fachler attribution report."""

    portfolio_return: float
    benchmark_return: float
    excess_return: float
    total_allocation: float
    total_selection: float
    total_interaction: float
    residual_error: float
    periods_count: int
    buckets: tuple[AppBrinsonBucketAttribution, ...]
    benchmark_index_code: str = "000300.SH"
    benchmark_caliber: Literal["index_weights", "equal_weight_fallback"] = (
        "equal_weight_fallback"
    )
    benchmark_fallback_reason: str | None = None


def _empty_float_dict() -> dict[str, float]:
    return {}


@dataclass(frozen=True, slots=True)
class AppStyleAttributionPeriodInput:
    """Single-period active industry + 6-style contribution input for Carino linking."""

    period_label: str
    portfolio_return: float
    benchmark_return: float
    industry_contribution: float
    style_contributions: Mapping[str, float]
    style_active_exposures: Mapping[str, float] = field(
        default_factory=_empty_float_dict
    )


@dataclass(frozen=True, slots=True)
class AppStyleContributionItem:
    """Multi-period Carino-linked contribution for one CNE6-Lite style."""

    style: str
    avg_active_exposure: float
    contribution: float


@dataclass(frozen=True, slots=True)
class AppStyleAttributionReport:
    """Multi-period Carino-linked industry + 6-style + specific residual report."""

    portfolio_return: float
    benchmark_return: float
    excess_return: float
    industry_contribution: float
    style_total_contribution: float
    specific_contribution: float
    residual_error: float
    periods_count: int
    styles: tuple[AppStyleContributionItem, ...]


@dataclass(frozen=True, slots=True)
class AppContributionInput:
    """Holding PnL and return contribution input."""

    instrument_id: int
    ts_code: str
    name: str
    industry: str
    pnl_amount: float
    contribution_return: float


@dataclass(frozen=True, slots=True)
class AppContributionItem:
    """Ranked Top-N holding contribution row."""

    instrument_id: int
    ts_code: str
    name: str
    industry: str
    pnl_amount: float
    contribution_return: float
    contribution_bps: float


@dataclass(frozen=True, slots=True)
class AppSegmentReturnInput:
    """Period observation tagged with style, cap, or macro regime."""

    segment_key: str
    segment_type: str
    period_return: float
    benchmark_return: float = 0.0


@dataclass(frozen=True, slots=True)
class AppSegmentReturnSummary:
    """Compounded return statistics within one segment."""

    segment_key: str
    segment_type: str
    observation_count: int
    compounded_return: float
    benchmark_compounded_return: float
    excess_return: float
    win_rate: float


@dataclass(frozen=True, slots=True)
class AppTimingTradeInput:
    """Matched-signal manual vs paper fill input for timing alpha."""

    trade_id: str
    instrument_id: int
    direction: Literal["buy", "sell"]
    paper_reference_price: float
    manual_fill_price: float
    quantity: float
    portfolio_nav_basis: float


@dataclass(frozen=True, slots=True)
class AppVetoSignalInput:
    """Vetoed signal input for ex-post veto alpha calculation."""

    veto_id: str
    signal_id: str
    instrument_id: int
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    period_end_price: float
    cash_return: float = 0.0
    slippage_bps: float = 0.0
    commission_rate: float = 0.0
    stamp_duty_rate: float = 0.0
    transfer_fee_rate: float = 0.0


@dataclass(frozen=True, slots=True)
class AppOverrideTradeInput:
    """Discretionary or early-exit trade impact input."""

    trade_id: str
    kind: Literal["discretionary", "early_exit", "sizing_override"]
    estimated_return_impact: float


@dataclass(frozen=True, slots=True)
class AppWaterfallLeg:
    """One delta bridge leg in the 8-step closed Execution Alpha Waterfall."""

    leg_id: AppWaterfallLegId
    label: str
    delta_return: float
    linked_trade_ids: tuple[str, ...] = ()
    linked_veto_ids: tuple[str, ...] = ()
    detail_note: str = ""


@dataclass(frozen=True, slots=True)
class AppWaterfallStep:
    """One explicit step in the 8-step closed Execution Alpha Waterfall."""

    step_index: int
    step_id: AppWaterfallStepId
    step_kind: AppWaterfallStepKind
    label: str
    start_value: float
    end_value: float
    delta_return: float
    linked_trade_ids: tuple[str, ...] = ()
    linked_veto_ids: tuple[str, ...] = ()
    detail_note: str = ""


@dataclass(frozen=True, slots=True)
class AppExecutionAlphaWaterfall:
    """Exact 8-step closed Model -> Paper -> Manual Execution Alpha Waterfall."""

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
    legs: tuple[AppWaterfallLeg, ...]
    steps: tuple[AppWaterfallStep, ...]


@dataclass(frozen=True, slots=True)
class AppOhlcBar:
    """Single daily OHLCV bar."""

    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class AppTradeReplayInput:
    """Round-trip or open trade input for MAE/MFE & 1R evaluation."""

    trade_id: str
    instrument_id: int
    ts_code: str
    name: str
    entry_date: date
    entry_price: float
    exit_date: date | None
    exit_price: float
    quantity: float
    fees: float = 0.0
    tax: float = 0.0
    risk_1r: float | None = None
    planned_entry: float | None = None
    planned_stop: float | None = None
    planned_target: float | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    attachment_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AppTradeReplayMetrics:
    """Per-trade MAE/MFE & exact 1R replay metrics."""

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


@dataclass(frozen=True, slots=True)
class AppSwingPoint:
    """PIT-safe Swing High / Swing Low pivot."""

    trade_date: date
    confirmed_date: date
    kind: Literal["swing_high", "swing_low"]
    price: float


@dataclass(frozen=True, slots=True)
class AppIctFvgZone:
    """PIT-safe 3-candle ICT Fair Value Gap zone."""

    start_date: date
    confirmed_date: date
    kind: Literal["bullish", "bearish"]
    low_price: float
    high_price: float


@dataclass(frozen=True, slots=True)
class AppRelativeVolumePoint:
    """Volume relative to strictly preceding sessions' average."""

    trade_date: date
    volume: float
    baseline_avg_volume: float | None
    relative_volume: float | None


@dataclass(frozen=True, slots=True)
class AppTagExpectancyRow:
    """PA/ICT/Wyckoff or discipline tag expectancy row."""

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


@dataclass(frozen=True, slots=True)
class AppCalendarFillInput:
    """Fill PnL and tags input for calendar heatmap."""

    trade_date: date
    realized_pnl: float
    total_pnl: float
    tags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class AppCalendarPlanInput:
    """Next-day plan date input for calendar heatmap."""

    observation_date: date
    plan_id: str


@dataclass(frozen=True, slots=True)
class AppCalendarReviewInput:
    """Review note date input for calendar heatmap."""

    review_date: date
    has_note: bool = True


@dataclass(frozen=True, slots=True)
class AppCalendarDayCell:
    """One natural day cell on the monthly PnL & discipline calendar."""

    trade_date: date
    realized_pnl: float
    total_pnl: float
    fill_count: int
    structure_tag_count: int
    discipline_violation_count: int
    plan_count: int
    has_review_note: bool
    tags: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AppFactorDailyIcPoint:
    """Single dated cross-sectional Rank IC observation."""

    trade_date: date
    rank_ic: float


@dataclass(frozen=True, slots=True)
class AppFactorHealthLight:
    """Rolling 20d/60d/252d Rank IC decay health light with sample denominator."""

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
    evaluation_status: AppFactorEvaluationStatus


class ReviewCockpitMathPort(Protocol):
    """Port implemented at apps composition boundary for cockpit math."""

    def compute_brinson(
        self, periods: Sequence[AppBrinsonPeriodInput]
    ) -> AppBrinsonReport:
        """Compute Carino-linked Brinson-Fachler attribution."""
        ...

    def compute_style_attribution(
        self, periods: Sequence[AppStyleAttributionPeriodInput]
    ) -> AppStyleAttributionReport:
        """Compute Carino-linked industry + 6-style + specific attribution."""
        ...

    def compute_top_contributors(
        self, items: Sequence[AppContributionInput], *, top_n: int = 10
    ) -> tuple[AppContributionItem, ...]:
        """Rank top-N holding PnL contributors."""
        ...

    def compute_segment_returns(
        self, observations: Sequence[AppSegmentReturnInput]
    ) -> tuple[AppSegmentReturnSummary, ...]:
        """Aggregate compounded returns by market-cap/style/regime segment."""
        ...

    def compute_waterfall(
        self,
        *,
        model_return: float,
        paper_return: float,
        manual_return: float,
        timing_trades: Sequence[AppTimingTradeInput] = (),
        vetoed_signals: Sequence[AppVetoSignalInput] = (),
        override_trades: Sequence[AppOverrideTradeInput] = (),
    ) -> AppExecutionAlphaWaterfall:
        """Compute exact 4-leg Model -> Paper -> Manual Execution Alpha Waterfall."""
        ...

    def compute_trade_replay(
        self,
        trade: AppTradeReplayInput,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
    ) -> AppTradeReplayMetrics:
        """Compute per-trade MAE/MFE and exact 1R multiples."""
        ...

    def detect_swings(
        self,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
        left: int = 2,
        right: int = 2,
    ) -> tuple[AppSwingPoint, ...]:
        """Detect PIT-safe Swing High/Low pivots."""
        ...

    def detect_fvg(
        self,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
    ) -> tuple[AppIctFvgZone, ...]:
        """Detect PIT-safe 3-candle ICT Fair Value Gaps."""
        ...

    def compute_relative_volume(
        self,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
        window: int = 20,
    ) -> tuple[AppRelativeVolumePoint, ...]:
        """Compute volume relative to strictly preceding sessions."""
        ...

    def compute_tag_expectancy(
        self, trades: Sequence[AppTradeReplayMetrics]
    ) -> tuple[AppTagExpectancyRow, ...]:
        """Aggregate tag expectancy strictly over risk_1r > 0 samples."""
        ...

    def compute_calendar(
        self,
        *,
        fills: Sequence[AppCalendarFillInput],
        plans: Sequence[AppCalendarPlanInput] = (),
        reviews: Sequence[AppCalendarReviewInput] = (),
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[AppCalendarDayCell, ...]:
        """Build natural-day PnL and discipline calendar heatmap cells."""
        ...

    def compute_factor_health(
        self,
        *,
        strategy_id: str,
        factor_name: str,
        daily_ic: Sequence[AppFactorDailyIcPoint],
        as_of_date: date,
    ) -> AppFactorHealthLight:
        """Compute rolling 20d/60d/252d Rank IC health light."""
        ...


type AppDriftCause = Literal[
    "aligned",
    "data_revision",
    "fill_price_spread",
    "missed_fill_halt_limit",
    "unexplained_residual",
]


@dataclass(frozen=True, slots=True)
class AppDriftDailyNavInput:
    """One aligned trading day comparing Paper vs Backtest NAV and daily returns."""

    trade_date: date
    paper_nav: float
    backtest_nav: float
    paper_daily_return: float
    backtest_daily_return: float


@dataclass(frozen=True, slots=True)
class AppDriftTradeFill:
    """One executed fill on either Paper or Backtest side."""

    trade_date: date
    instrument_id: int
    ts_code: str
    side: Literal["buy", "sell"]
    quantity: float
    price: float
    fees: float = 0.0
    tax: float = 0.0


@dataclass(frozen=True, slots=True)
class AppDriftBlockedOrder:
    """One blocked/deferred order due to suspension or limit-up/down."""

    trade_date: date
    instrument_id: int
    ts_code: str
    side: Literal["buy", "sell"]
    target_quantity: float
    reason: str
    is_halt_or_limit: bool = True


@dataclass(frozen=True, slots=True)
class AppDataRevisionLogInput:
    """Historical drift log row overlapping the live/backtest window."""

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


@dataclass(frozen=True, slots=True)
class AppDriftDailyPoint:
    """One daily point of the 3-cause Live/Paper vs Backtest drift series."""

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


@dataclass(frozen=True, slots=True)
class AppDriftTradeMismatch:
    """Trade-level attribution item for fill spread or halt/limit missed fill."""

    trade_date: date
    instrument_id: int
    ts_code: str
    side: Literal["buy", "sell"]
    cause: Literal["fill_price_spread", "missed_fill_halt_limit", "unmatched_fill"]
    paper_quantity: float
    backtest_quantity: float
    paper_price: float | None
    backtest_price: float | None
    spread_bps: float | None
    estimated_drift_impact: float
    detail_note: str


@dataclass(frozen=True, slots=True)
class AppLiveBacktestDriftReport:
    """Complete Carino-linked Live/Paper vs Backtest drift reconciliation report."""

    aligned_days: int
    paper_cumulative_return: float
    backtest_cumulative_return: float
    total_cumulative_drift: float
    data_revision_drift: float
    fill_price_spread_drift: float
    missed_fill_drift: float
    unexplained_residual: float
    identity_error: float
    dominant_cause: AppDriftCause
    daily_points: tuple[AppDriftDailyPoint, ...]
    trade_mismatches: tuple[AppDriftTradeMismatch, ...]
    revision_events: tuple[AppDataRevisionLogInput, ...]


@dataclass(frozen=True, slots=True)
class IsolatedTrack2Snapshot:
    """Zero-side-effect Track 2 backtest output used for drift reconciliation."""

    run_id: str
    nav_series: tuple[tuple[str, float], ...]
    fills: tuple[AppDriftTradeFill, ...]
    blocked_orders: tuple[AppDriftBlockedOrder, ...]


@dataclass(frozen=True, slots=True)
class AppLiveBacktestDriftInput:
    """Bundled application inputs for 3-cause Live/Paper vs Backtest drift."""

    daily_navs: Sequence[AppDriftDailyNavInput]
    paper_fills: Sequence[AppDriftTradeFill] = ()
    backtest_fills: Sequence[AppDriftTradeFill] = ()
    blocked_orders: Sequence[AppDriftBlockedOrder] = ()
    halt_or_limit_days: frozenset[tuple[date, int]] = frozenset()
    close_prices: Mapping[tuple[date, int], float] | None = None
    revision_events: Sequence[AppDataRevisionLogInput] = ()
    initial_nav: float | None = None


class LiveBacktestDriftMathPort(Protocol):
    """Narrow port for Live/Paper vs Backtest drift decomposition math."""

    def compute_live_backtest_drift(
        self,
        inputs: AppLiveBacktestDriftInput,
    ) -> AppLiveBacktestDriftReport:
        """Decompose daily & cumulative Paper vs Backtest drift."""
        ...


class IntradayTcaBucketLike(Protocol):
    """Structural view of one intraday TCA session time bucket."""

    @property
    def label(self) -> str:
        """Return display label of the intraday time bucket."""
        ...

    @property
    def trade_count(self) -> int:
        """Return trade count inside this intraday time bucket."""
        ...

    @property
    def win_rate(self) -> float | None:
        """Return fraction of trades outperforming session VWAP."""
        ...

    @property
    def equal_weighted_vs_vwap_bps(self) -> float | None:
        """Return equal-weighted execution edge vs VWAP in bps."""
        ...

    @property
    def value_weighted_vs_vwap_bps(self) -> float | None:
        """Return value-weighted execution edge vs VWAP in bps."""
        ...


class IntradayTcaReportLike(Protocol):
    """Structural view of an Intraday TCA report (avoids queries->intraday edge)."""

    @property
    def total_trades(self) -> int:
        """Return total evaluated trades in the window."""
        ...

    @property
    def with_executed_at_count(self) -> int:
        """Return count of trades carrying exact executed_at timestamps."""
        ...

    @property
    def executed_at_coverage_ratio(self) -> float:
        """Return share of trades with exact intraday timestamps."""
        ...

    @property
    def equal_weighted_vs_vwap_bps(self) -> float | None:
        """Return overall equal-weighted execution edge vs VWAP in bps."""
        ...

    @property
    def value_weighted_vs_vwap_bps(self) -> float | None:
        """Return overall value-weighted execution edge vs VWAP in bps."""
        ...

    @property
    def total_net_excess_cny(self) -> float:
        """Return cumulative net execution excess in CNY."""
        ...

    @property
    def time_buckets(self) -> Sequence[IntradayTcaBucketLike]:
        """Return per-session intraday TCA bucket summaries."""
        ...


class IntradayTcaLoaderPort(Protocol):
    """Read-only callback loading period intraday TCA for Markdown review export."""

    def __call__(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        as_of_date: date,
    ) -> IntradayTcaReportLike | None:
        """Return period intraday TCA report or None when unavailable."""
        ...
