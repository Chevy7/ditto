"""Read saved research dataset identities and reports without writes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict

from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.backtest_divergence import (
    DailyHoldingImpactInput,
    NavPointInput,
    TradeCostInput,
    analyze_backtest_divergence,
)
from ditto_analysis.research.blind_replay import (
    BlindReplayBar,
    BlindReplayLockedDecision,
    BlindReplayOutcome,
    advance_or_rewind_step,
    lock_blind_replay_decision,
    prepare_retry_state,
)
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_analysis.research.concentration_ablation import (
    MonthlyReturnPoint,
    StudyMonthObservationInput,
    compute_top_k_concentration_ablation,
    detect_q4_q5_inversions,
    evaluate_study_validation_scope,
)
from ditto_analysis.research.specs import DatasetSnapshot, KnownAtPolicy
from ditto_data.services.lake_market import LakeMarketReader
from ditto_features.errors import DerivedNotFoundError

from ditto_application.contracts.dataset_inputs import validate_research_input_versions
from ditto_application.contracts.research_workspace import (
    AppBacktestCostBreakdown,
    AppBacktestCostComparison,
    AppBacktestDivergenceAnalysis,
    AppBlindReplayBar,
    AppBlindReplayDecisionAction,
    AppBlindReplayLockedDecision,
    AppBlindReplayOutcome,
    AppBlindReplayStepView,
    AppConcentrationAblationCurvePoint,
    AppConcentrationAblationResult,
    AppDailyHoldingImpactInput,
    AppDivergencePointSeriesItem,
    AppJudgmentCaliber,
    AppMonthlyReturnPoint,
    AppNavPointInput,
    AppPost5dImpactContributor,
    AppQ4Q5InversionPair,
    AppStudyMonthObservationInput,
    AppStudyValidationScope,
    AppStudyValidationScopeEvaluation,
    AppStudyValidationScopeRow,
    AppTradeCostInput,
)

__all__ = ["AnalysisResearchMathAdapter", "ResearchDatasetQuery"]


class ResearchDatasetQuery:
    """Only completed catalog snapshots are visible to readers."""

    def __init__(
        self,
        *,
        research_catalog_service: ResearchCatalogService,
        research_artifact_service: ResearchArtifactService,
        lake_market: LakeMarketReader,
    ) -> None:
        self._catalog = research_catalog_service
        self._artifacts = research_artifact_service
        self._lake_market = lake_market

    def get_snapshot(self, snapshot_id: str) -> DatasetSnapshot:
        """Read one exact completed snapshot; never rebuild or choose latest."""
        record = self._catalog.get_dataset_snapshot(snapshot_id)
        if record is None:
            raise DerivedNotFoundError(derived_id=snapshot_id)
        validate_research_input_versions(record.resolved_inputs, self._lake_market)
        fields = asdict(record)
        fields["start"] = fields.pop("snapshot_start")
        fields["end"] = fields.pop("snapshot_end")
        fields["known_at_policy"] = KnownAtPolicy(record.known_at_policy)
        return DatasetSnapshot(**fields)

    def load_build_report(self, snapshot: DatasetSnapshot) -> dict[str, object]:
        """Load the report via its catalog-owned path."""
        saved = self.get_snapshot(snapshot.snapshot_id)
        report = self._artifacts.read_verified_report(saved)
        validate_research_input_versions(saved.resolved_inputs, self._lake_market)
        return report


class AnalysisResearchMathAdapter:
    """Concrete ResearchMathPort backed by pure zero-I/O ditto_analysis.research."""

    def compute_top_k_concentration_ablation(
        self,
        points: Sequence[AppMonthlyReturnPoint],
        *,
        top_k: int = 2,
        explicit_ablated_months: Sequence[str] | None = None,
    ) -> AppConcentrationAblationResult:
        """Compute Top-K monthly concentration ablation via ditto_analysis."""
        res = compute_top_k_concentration_ablation(
            [
                MonthlyReturnPoint(
                    month=p.month,
                    q5_return=p.q5_return,
                    q4_return=p.q4_return,
                    benchmark_return=p.benchmark_return,
                    rank_ic=p.rank_ic,
                    regime=p.regime,
                )
                for p in points
            ],
            top_k=top_k,
            explicit_ablated_months=explicit_ablated_months,
        )
        return AppConcentrationAblationResult(
            top_k=res.top_k,
            ablated_months=res.ablated_months,
            full_total_return_pct=res.full_total_return_pct,
            ablated_total_return_pct=res.ablated_total_return_pct,
            return_reduction_pp=res.return_reduction_pp,
            concentration_share_pct=res.concentration_share_pct,
            curve_points=tuple(
                AppConcentrationAblationCurvePoint(
                    month=c.month,
                    full_q5_nav=c.full_q5_nav,
                    ablated_q5_nav=c.ablated_q5_nav,
                    q5_return_pct=c.q5_return_pct,
                    is_ablated=c.is_ablated,
                )
                for c in res.curve_points
            ),
        )

    def detect_q4_q5_inversions(
        self,
        points: Sequence[AppMonthlyReturnPoint],
        *,
        min_inversion_gap: float = 0.0,
    ) -> tuple[AppQ4Q5InversionPair, ...]:
        """Detect Q4/Q5 inversion months via ditto_analysis."""
        pairs = detect_q4_q5_inversions(
            [
                MonthlyReturnPoint(
                    month=p.month,
                    q5_return=p.q5_return,
                    q4_return=p.q4_return,
                    benchmark_return=p.benchmark_return,
                    rank_ic=p.rank_ic,
                    regime=p.regime,
                )
                for p in points
            ],
            min_inversion_gap=min_inversion_gap,
        )
        return tuple(
            AppQ4Q5InversionPair(
                month=p.month,
                q4_return_pct=p.q4_return_pct,
                q5_return_pct=p.q5_return_pct,
                inversion_gap_pp=p.inversion_gap_pp,
                rank_ic=p.rank_ic,
                regime=p.regime,
            )
            for p in pairs
        )

    def evaluate_study_validation_scope(
        self,
        observations: Sequence[AppStudyMonthObservationInput],
        *,
        validation_scope: AppStudyValidationScope,
        ablated_months: Sequence[str] = (),
    ) -> AppStudyValidationScopeEvaluation:
        """Evaluate 3/3 vs 2/3 validation scope via ditto_analysis."""
        res = evaluate_study_validation_scope(
            [
                StudyMonthObservationInput(
                    month=o.month,
                    raw_ic=o.raw_ic,
                    post_filter_ic=o.post_filter_ic,
                    regime=o.regime,
                    q4_return=o.q4_return,
                    q5_return=o.q5_return,
                )
                for o in observations
            ],
            validation_scope=validation_scope,
            ablated_months=ablated_months,
        )
        return AppStudyValidationScopeEvaluation(
            validation_scope=res.validation_scope,
            total_count=res.total_count,
            included_count=res.included_count,
            scope_ratio_label=res.scope_ratio_label,
            mean_included_ic=res.mean_included_ic,
            mean_post_filter_ic=res.mean_post_filter_ic,
            rows=tuple(
                AppStudyValidationScopeRow(
                    month=r.month,
                    raw_ic=r.raw_ic,
                    post_filter_ic=r.post_filter_ic,
                    regime=r.regime,
                    included=r.included,
                    exclusion_reason=r.exclusion_reason,
                )
                for r in res.rows
            ),
        )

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
        res = analyze_backtest_divergence(
            baseline_nav=[NavPointInput(p.trade_date, p.nav) for p in baseline_nav],
            variant_nav=[NavPointInput(p.trade_date, p.nav) for p in variant_nav],
            baseline_trades=[
                TradeCostInput(
                    t.trade_date,
                    t.instrument_id,
                    t.symbol,
                    t.direction,
                    t.quantity,
                    t.price,
                    t.pnl,
                    t.commission,
                    t.stamp_duty,
                    t.transfer_fee,
                    t.slippage,
                )
                for t in baseline_trades
            ],
            variant_trades=[
                TradeCostInput(
                    t.trade_date,
                    t.instrument_id,
                    t.symbol,
                    t.direction,
                    t.quantity,
                    t.price,
                    t.pnl,
                    t.commission,
                    t.stamp_duty,
                    t.transfer_fee,
                    t.slippage,
                )
                for t in variant_trades
            ],
            holding_impacts=[
                DailyHoldingImpactInput(
                    h.trade_date,
                    h.instrument_id,
                    h.symbol,
                    h.name,
                    h.return_impact_pp,
                    h.weight_diff_pct,
                )
                for h in holding_impacts
            ],
            significance_threshold_pp=significance_threshold_pp,
            post_window_days=post_window_days,
        )
        cb = res.cost_breakdown
        return AppBacktestDivergenceAnalysis(
            is_coincident=res.is_coincident,
            summary_sentence=res.summary_sentence,
            first_divergence_date=res.first_divergence_date,
            same_day_return_diff_pp=res.same_day_return_diff_pp,
            post_5d_window_dates=res.post_5d_window_dates,
            post_5d_cumulative_diff_pp=res.post_5d_cumulative_diff_pp,
            post_5d_impact_contributors=tuple(
                AppPost5dImpactContributor(
                    instrument_id=c.instrument_id,
                    symbol=c.symbol,
                    name=c.name,
                    impact_pp=c.impact_pp,
                    weight_diff_pct=c.weight_diff_pct,
                    window_start_date=c.window_start_date,
                    window_end_date=c.window_end_date,
                    includes_divergence_day=c.includes_divergence_day,
                )
                for c in res.post_5d_impact_contributors
            ),
            cost_breakdown=AppBacktestCostComparison(
                baseline=AppBacktestCostBreakdown(
                    cb.baseline.commission,
                    cb.baseline.stamp_duty,
                    cb.baseline.transfer_fee,
                    cb.baseline.slippage,
                    cb.baseline.total_cost,
                ),
                variant=AppBacktestCostBreakdown(
                    cb.variant.commission,
                    cb.variant.stamp_duty,
                    cb.variant.transfer_fee,
                    cb.variant.slippage,
                    cb.variant.total_cost,
                ),
                delta=AppBacktestCostBreakdown(
                    cb.delta.commission,
                    cb.delta.stamp_duty,
                    cb.delta.transfer_fee,
                    cb.delta.slippage,
                    cb.delta.total_cost,
                ),
            ),
            aligned_series=tuple(
                AppDivergencePointSeriesItem(
                    trade_date=s.trade_date,
                    baseline_nav=s.baseline_nav,
                    variant_nav=s.variant_nav,
                    baseline_daily_return_pct=s.baseline_daily_return_pct,
                    variant_daily_return_pct=s.variant_daily_return_pct,
                    daily_return_diff_pp=s.daily_return_diff_pp,
                    cumulative_gap_pp=s.cumulative_gap_pp,
                )
                for s in res.aligned_series
            ),
        )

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
        res = advance_or_rewind_step(
            [
                BlindReplayBar(
                    b.bar_index, b.timestamp, b.open, b.high, b.low, b.close, b.volume
                )
                for b in bars
            ],
            requested_step=requested_step,
            current_watermark=current_watermark,
            attempt_number=attempt_number,
            locked_decision=(
                BlindReplayLockedDecision(
                    locked_decision.decision_step,
                    locked_decision.action,
                    locked_decision.rationale,
                    locked_decision.locked_at,
                )
                if locked_decision is not None
                else None
            ),
            revealed_outcome=(
                BlindReplayOutcome(
                    revealed_outcome.decision_step,
                    revealed_outcome.decision_price,
                    revealed_outcome.final_price,
                    revealed_outcome.max_favorable_price,
                    revealed_outcome.max_adverse_price,
                    revealed_outcome.subsequent_return_pct,
                    revealed_outcome.action_return_pct,
                    tuple(
                        BlindReplayBar(
                            fb.bar_index,
                            fb.timestamp,
                            fb.open,
                            fb.high,
                            fb.low,
                            fb.close,
                            fb.volume,
                        )
                        for fb in revealed_outcome.future_bars
                    ),
                )
                if revealed_outcome is not None
                else None
            ),
        )
        return AppBlindReplayStepView(
            current_step=res.current_step,
            total_bars=res.total_bars,
            replay_seen_watermark=res.replay_seen_watermark,
            attempt_number=res.attempt_number,
            preview_caliber=res.preview_caliber,
            visible_bars=tuple(
                AppBlindReplayBar(
                    b.bar_index, b.timestamp, b.open, b.high, b.low, b.close, b.volume
                )
                for b in res.visible_bars
            ),
            is_locked=res.is_locked,
            locked_decision=(
                AppBlindReplayLockedDecision(
                    res.locked_decision.decision_step,
                    res.locked_decision.action,
                    res.locked_decision.rationale,
                    res.locked_decision.locked_at,
                )
                if res.locked_decision is not None
                else None
            ),
            revealed_outcome=(
                AppBlindReplayOutcome(
                    res.revealed_outcome.decision_step,
                    res.revealed_outcome.decision_price,
                    res.revealed_outcome.final_price,
                    res.revealed_outcome.max_favorable_price,
                    res.revealed_outcome.max_adverse_price,
                    res.revealed_outcome.subsequent_return_pct,
                    res.revealed_outcome.action_return_pct,
                    tuple(
                        AppBlindReplayBar(
                            fb.bar_index,
                            fb.timestamp,
                            fb.open,
                            fb.high,
                            fb.low,
                            fb.close,
                            fb.volume,
                        )
                        for fb in res.revealed_outcome.future_bars
                    ),
                )
                if res.revealed_outcome is not None
                else None
            ),
        )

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
        dec, caliber, out, wm = lock_blind_replay_decision(
            [
                BlindReplayBar(
                    b.bar_index, b.timestamp, b.open, b.high, b.low, b.close, b.volume
                )
                for b in bars
            ],
            decision_step=decision_step,
            current_watermark=current_watermark,
            action=action,
            rationale=rationale,
            attempt_number=attempt_number,
            locked_at=locked_at,
        )
        return (
            AppBlindReplayLockedDecision(
                dec.decision_step, dec.action, dec.rationale, dec.locked_at
            ),
            caliber,
            AppBlindReplayOutcome(
                out.decision_step,
                out.decision_price,
                out.final_price,
                out.max_favorable_price,
                out.max_adverse_price,
                out.subsequent_return_pct,
                out.action_return_pct,
                tuple(
                    AppBlindReplayBar(
                        fb.bar_index,
                        fb.timestamp,
                        fb.open,
                        fb.high,
                        fb.low,
                        fb.close,
                        fb.volume,
                    )
                    for fb in out.future_bars
                ),
            ),
            wm,
        )

    def prepare_retry_state(
        self,
        *,
        total_bars: int,
        previous_watermark: int,
        previous_attempt: int,
    ) -> tuple[int, int]:
        """Preset watermark to end of deck & increment attempt for retry_practice."""
        return prepare_retry_state(
            total_bars=total_bars,
            previous_watermark=previous_watermark,
            previous_attempt=previous_attempt,
        )
