"""Application-owned math contracts decoupled from ditto_analysis."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

__all__ = [
    "AppBacktestCostBreakdown",
    "AppBacktestCostComparison",
    "AppBacktestDivergenceAnalysis",
    "AppBlindReplayBar",
    "AppBlindReplayDecisionAction",
    "AppBlindReplayLockedDecision",
    "AppBlindReplayOutcome",
    "AppBlindReplayStepView",
    "AppConcentrationAblationCurvePoint",
    "AppConcentrationAblationResult",
    "AppDailyHoldingImpactInput",
    "AppDivergencePointSeriesItem",
    "AppJudgmentCaliber",
    "AppMonthlyReturnPoint",
    "AppNavPointInput",
    "AppPost5dImpactContributor",
    "AppQ4Q5InversionPair",
    "AppStudyMonthObservationInput",
    "AppStudyValidationScope",
    "AppStudyValidationScopeEvaluation",
    "AppStudyValidationScopeRow",
    "AppTradeCostInput",
    "ResearchMathPort",
]

type AppStudyValidationScope = Literal[
    "all_crash_3of3",
    "failed_only_2of3",
    "inversion_pair",
    "full",
]
type AppBlindReplayDecisionAction = Literal["hold", "trim_half", "exit_all"]
type AppJudgmentCaliber = Literal[
    "first_observation",
    "rewind_review",
    "retry_practice",
]


@dataclass(frozen=True, slots=True)
class AppMonthlyReturnPoint:
    """Monthly quantile return & IC observation."""

    month: str
    q5_return: float
    q4_return: float | None = None
    benchmark_return: float | None = None
    rank_ic: float | None = None
    regime: str | None = None


@dataclass(frozen=True, slots=True)
class AppConcentrationAblationCurvePoint:
    """Aligned full-sample vs ablated Q5 NAV point."""

    month: str
    full_q5_nav: float
    ablated_q5_nav: float
    q5_return_pct: float
    is_ablated: bool


@dataclass(frozen=True, slots=True)
class AppConcentrationAblationResult:
    """Top-K monthly concentration ablation result."""

    top_k: int
    ablated_months: tuple[str, ...]
    full_total_return_pct: float
    ablated_total_return_pct: float
    return_reduction_pp: float
    concentration_share_pct: float | None
    curve_points: tuple[AppConcentrationAblationCurvePoint, ...]


@dataclass(frozen=True, slots=True)
class AppQ4Q5InversionPair:
    """Month where Q4 outperformed Q5."""

    month: str
    q4_return_pct: float
    q5_return_pct: float
    inversion_gap_pp: float
    rank_ic: float | None = None
    regime: str | None = None


@dataclass(frozen=True, slots=True)
class AppStudyMonthObservationInput:
    """Monthly IC observation for study scope evaluation."""

    month: str
    raw_ic: float
    post_filter_ic: float | None = None
    regime: str | None = None
    q4_return: float | None = None
    q5_return: float | None = None


@dataclass(frozen=True, slots=True)
class AppStudyValidationScopeRow:
    """Evaluated scope row preserving excluded rows in-place."""

    month: str
    raw_ic: float
    post_filter_ic: float | None
    regime: str | None
    included: bool
    exclusion_reason: str | None


@dataclass(frozen=True, slots=True)
class AppStudyValidationScopeEvaluation:
    """Evaluated 3/3 vs 2/3 validation scope summary."""

    validation_scope: AppStudyValidationScope
    total_count: int
    included_count: int
    scope_ratio_label: str
    mean_included_ic: float | None
    mean_post_filter_ic: float | None
    rows: tuple[AppStudyValidationScopeRow, ...]


@dataclass(frozen=True, slots=True)
class AppNavPointInput:
    """Single trading-day NAV observation."""

    trade_date: str
    nav: float


@dataclass(frozen=True, slots=True)
class AppTradeCostInput:
    """Single trade/fill cost entry."""

    trade_date: str
    instrument_id: int
    symbol: str | None
    direction: str
    quantity: int
    price: float
    pnl: float
    commission: float = 0.0
    stamp_duty: float = 0.0
    transfer_fee: float = 0.0
    slippage: float = 0.0


@dataclass(frozen=True, slots=True)
class AppDailyHoldingImpactInput:
    """Per-instrument daily return-impact difference."""

    trade_date: str
    instrument_id: int
    symbol: str | None
    name: str | None
    return_impact_pp: float
    weight_diff_pct: float = 0.0


@dataclass(frozen=True, slots=True)
class AppBacktestCostBreakdown:
    """4-item execution cost breakdown."""

    commission: float
    stamp_duty: float
    transfer_fee: float
    slippage: float
    total_cost: float


@dataclass(frozen=True, slots=True)
class AppBacktestCostComparison:
    """Baseline vs variant 4-item cost breakdown."""

    baseline: AppBacktestCostBreakdown
    variant: AppBacktestCostBreakdown
    delta: AppBacktestCostBreakdown


@dataclass(frozen=True, slots=True)
class AppPost5dImpactContributor:
    """Per-instrument post-5d impact strictly excluding divergence day."""

    instrument_id: int
    symbol: str | None
    name: str | None
    impact_pp: float
    weight_diff_pct: float
    window_start_date: str
    window_end_date: str
    includes_divergence_day: bool = False


@dataclass(frozen=True, slots=True)
class AppDivergencePointSeriesItem:
    """Aligned daily comparison point."""

    trade_date: str
    baseline_nav: float
    variant_nav: float
    baseline_daily_return_pct: float
    variant_daily_return_pct: float
    daily_return_diff_pp: float
    cumulative_gap_pp: float


@dataclass(frozen=True, slots=True)
class AppBacktestDivergenceAnalysis:
    """Complete multi-run divergence analysis."""

    is_coincident: bool
    summary_sentence: str
    first_divergence_date: str | None
    same_day_return_diff_pp: float
    post_5d_window_dates: tuple[str, ...]
    post_5d_cumulative_diff_pp: float
    post_5d_impact_contributors: tuple[AppPost5dImpactContributor, ...]
    cost_breakdown: AppBacktestCostComparison
    aligned_series: tuple[AppDivergencePointSeriesItem, ...]


@dataclass(frozen=True, slots=True)
class AppBlindReplayBar:
    """Single OHLCV bar inside blind replay bar deck."""

    bar_index: int
    timestamp: str
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class AppBlindReplayLockedDecision:
    """Immutable trader decision locked at ``decision_step``."""

    decision_step: int
    action: AppBlindReplayDecisionAction
    rationale: str
    locked_at: str


@dataclass(frozen=True, slots=True)
class AppBlindReplayOutcome:
    """Post-decision outcome revealed strictly after lock."""

    decision_step: int
    decision_price: float
    final_price: float
    max_favorable_price: float
    max_adverse_price: float
    subsequent_return_pct: float
    action_return_pct: float
    future_bars: tuple[AppBlindReplayBar, ...]


@dataclass(frozen=True, slots=True)
class AppBlindReplayStepView:
    """Anti-peeking step view strictly capped at ``bar_index <= current_step``."""

    current_step: int
    total_bars: int
    replay_seen_watermark: int
    attempt_number: int
    preview_caliber: AppJudgmentCaliber
    visible_bars: tuple[AppBlindReplayBar, ...]
    is_locked: bool
    locked_decision: AppBlindReplayLockedDecision | None
    revealed_outcome: AppBlindReplayOutcome | None


class ResearchMathPort(Protocol):
    """Port binding pure zero-I/O N3C analysis algorithms."""

    def compute_top_k_concentration_ablation(
        self,
        points: Sequence[AppMonthlyReturnPoint],
        *,
        top_k: int = 2,
        explicit_ablated_months: Sequence[str] | None = None,
    ) -> AppConcentrationAblationResult:
        """Compute Top-K monthly concentration ablation."""
        ...

    def detect_q4_q5_inversions(
        self,
        points: Sequence[AppMonthlyReturnPoint],
        *,
        min_inversion_gap: float = 0.0,
    ) -> tuple[AppQ4Q5InversionPair, ...]:
        """Detect Q4/Q5 inversion months."""
        ...

    def evaluate_study_validation_scope(
        self,
        observations: Sequence[AppStudyMonthObservationInput],
        *,
        validation_scope: AppStudyValidationScope,
        ablated_months: Sequence[str] = (),
    ) -> AppStudyValidationScopeEvaluation:
        """Evaluate 3/3 vs 2/3 validation scope preserving excluded rows in-place."""
        ...

    def analyze_backtest_divergence(
        self,
        *,
        baseline_nav: Sequence[AppNavPointInput],
        variant_nav: Sequence[AppNavPointInput],
        baseline_trades: Sequence[AppTradeCostInput] = (),
        variant_trades: Sequence[AppTradeCostInput] = (),
        holding_impacts: Sequence[AppDailyHoldingImpactInput] = (),
        significance_threshold_pp: float = 0.15,
        post_window_days: int = 5,
    ) -> AppBacktestDivergenceAnalysis:
        """Analyze first divergence day, separated post-5d impact, & 4-item costs."""
        ...

    def advance_or_rewind_step(
        self,
        bars: Sequence[AppBlindReplayBar],
        *,
        requested_step: int,
        current_watermark: int,
        attempt_number: int,
        locked_decision: AppBlindReplayLockedDecision | None,
        revealed_outcome: AppBlindReplayOutcome | None,
    ) -> AppBlindReplayStepView:
        """Advance or rewind blind replay cursor with strict anti-peeking slicing."""
        ...

    def lock_blind_replay_decision(
        self,
        bars: Sequence[AppBlindReplayBar],
        *,
        decision_step: int,
        current_watermark: int,
        action: AppBlindReplayDecisionAction,
        rationale: str,
        attempt_number: int = 1,
        locked_at: str = "",
    ) -> tuple[
        AppBlindReplayLockedDecision,
        AppJudgmentCaliber,
        AppBlindReplayOutcome,
        int,
    ]:
        """Lock blind replay decision, determine caliber, and reveal outcome."""
        ...

    def prepare_retry_state(
        self,
        *,
        total_bars: int,
        previous_watermark: int,
        previous_attempt: int,
    ) -> tuple[int, int]:
        """Preset watermark to end of deck & increment attempt for retry_practice."""
        ...
