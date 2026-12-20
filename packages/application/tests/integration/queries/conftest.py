"""Shared fixtures for Review Cockpit and Portfolio Risk integration tests."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import pytest
from ditto_analysis.review_cockpit.alpha_waterfall import (
    OverrideTradeInput,
    TimingTradeInput,
    VetoSignalInput,
    compute_execution_alpha_waterfall,
)
from ditto_analysis.review_cockpit.brinson import (
    BrinsonBucketInput,
    BrinsonPeriodInput,
    ContributionInput,
    SegmentReturnInput,
    StyleAttributionPeriodInput,
    compute_brinson_attribution,
    compute_segment_returns,
    compute_style_attribution,
    compute_top_contributors,
)
from ditto_analysis.review_cockpit.calendar_heatmap import (
    CalendarFillInput,
    CalendarPlanInput,
    CalendarReviewInput,
    compute_pnl_discipline_calendar,
)
from ditto_analysis.review_cockpit.factor_health import (
    FactorDailyIcPoint,
    compute_factor_ic_health,
)
from ditto_analysis.review_cockpit.tag_expectancy import compute_tag_expectancy
from ditto_analysis.review_cockpit.trade_replay import (
    OhlcBar,
    TradeReplayInput,
    TradeReplayMetrics,
    compute_relative_volume,
    compute_trade_replay_metrics,
    detect_ict_fvg,
    detect_swing_points,
)
from ditto_application.contracts.review_cockpit import (
    AppBrinsonBucketAttribution,
    AppBrinsonPeriodInput,
    AppBrinsonReport,
    AppCalendarDayCell,
    AppCalendarFillInput,
    AppCalendarPlanInput,
    AppCalendarReviewInput,
    AppContributionInput,
    AppContributionItem,
    AppExecutionAlphaWaterfall,
    AppFactorDailyIcPoint,
    AppFactorHealthLight,
    AppIctFvgZone,
    AppOhlcBar,
    AppOverrideTradeInput,
    AppRelativeVolumePoint,
    AppSegmentReturnInput,
    AppSegmentReturnSummary,
    AppStyleAttributionPeriodInput,
    AppStyleAttributionReport,
    AppStyleContributionItem,
    AppSwingPoint,
    AppTagExpectancyRow,
    AppTimingTradeInput,
    AppTradeReplayInput,
    AppTradeReplayMetrics,
    AppVetoSignalInput,
    AppWaterfallLeg,
    AppWaterfallStep,
    ReviewCockpitMathPort,
)


class DirectReviewMathAdapter:
    """Minimal ReviewCockpitMathPort for application integration tests."""

    def compute_brinson(
        self, periods: Sequence[AppBrinsonPeriodInput]
    ) -> AppBrinsonReport:
        raw = [
            BrinsonPeriodInput(
                period_label=p.period_label,
                portfolio=tuple(
                    BrinsonBucketInput(b.bucket, b.weight, b.period_return)
                    for b in p.portfolio
                ),
                benchmark=tuple(
                    BrinsonBucketInput(b.bucket, b.weight, b.period_return)
                    for b in p.benchmark
                ),
            )
            for p in periods
        ]
        res = compute_brinson_attribution(raw)
        return AppBrinsonReport(
            portfolio_return=res.portfolio_return,
            benchmark_return=res.benchmark_return,
            excess_return=res.excess_return,
            total_allocation=res.total_allocation,
            total_selection=res.total_selection,
            total_interaction=res.total_interaction,
            residual_error=res.residual_error,
            periods_count=res.periods_count,
            buckets=tuple(
                AppBrinsonBucketAttribution(
                    bucket=b.bucket,
                    avg_portfolio_weight=b.avg_portfolio_weight,
                    avg_benchmark_weight=b.avg_benchmark_weight,
                    portfolio_return=b.portfolio_return,
                    benchmark_return=b.benchmark_return,
                    allocation_effect=b.allocation_effect,
                    selection_effect=b.selection_effect,
                    interaction_effect=b.interaction_effect,
                    total_effect=b.total_effect,
                )
                for b in res.buckets
            ),
        )

    def compute_style_attribution(
        self, periods: Sequence[AppStyleAttributionPeriodInput]
    ) -> AppStyleAttributionReport:
        raw = [
            StyleAttributionPeriodInput(
                period_label=p.period_label,
                portfolio_return=p.portfolio_return,
                benchmark_return=p.benchmark_return,
                industry_contribution=p.industry_contribution,
                style_contributions=dict(p.style_contributions),
                style_active_exposures=dict(p.style_active_exposures),
            )
            for p in periods
        ]
        res = compute_style_attribution(raw)
        return AppStyleAttributionReport(
            portfolio_return=res.portfolio_return,
            benchmark_return=res.benchmark_return,
            excess_return=res.excess_return,
            industry_contribution=res.industry_contribution,
            style_total_contribution=res.style_total_contribution,
            specific_contribution=res.specific_contribution,
            residual_error=res.residual_error,
            periods_count=res.periods_count,
            styles=tuple(
                AppStyleContributionItem(
                    style=s.style,
                    avg_active_exposure=s.avg_active_exposure,
                    contribution=s.contribution,
                )
                for s in res.styles
            ),
        )

    def compute_top_contributors(
        self, items: Sequence[AppContributionInput], *, top_n: int = 10
    ) -> tuple[AppContributionItem, ...]:
        raw = [
            ContributionInput(
                i.instrument_id,
                i.ts_code,
                i.name,
                i.industry,
                i.pnl_amount,
                i.contribution_return,
            )
            for i in items
        ]
        return tuple(
            AppContributionItem(
                r.instrument_id,
                r.ts_code,
                r.name,
                r.industry,
                r.pnl_amount,
                r.contribution_return,
                r.contribution_bps,
            )
            for r in compute_top_contributors(raw, top_n=top_n)
        )

    def compute_segment_returns(
        self, observations: Sequence[AppSegmentReturnInput]
    ) -> tuple[AppSegmentReturnSummary, ...]:
        raw = [
            SegmentReturnInput(o.segment_key, o.segment_type, o.period_return)
            for o in observations
        ]
        return tuple(
            AppSegmentReturnSummary(
                segment_key=r.segment_key,
                segment_type=r.segment_type,
                observation_count=r.observation_count,
                compounded_return=r.compounded_return,
                benchmark_compounded_return=r.benchmark_compounded_return,
                excess_return=r.excess_return,
                win_rate=r.win_rate,
            )
            for r in compute_segment_returns(raw)
        )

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
        res = compute_execution_alpha_waterfall(
            model_return=model_return,
            paper_return=paper_return,
            manual_return=manual_return,
            timing_trades=[
                TimingTradeInput(
                    t.trade_id,
                    t.instrument_id,
                    t.direction,
                    t.paper_reference_price,
                    t.manual_fill_price,
                    t.quantity,
                    t.portfolio_nav_basis,
                )
                for t in timing_trades
            ],
            vetoed_signals=[
                VetoSignalInput(
                    veto_id=v.veto_id,
                    signal_id=v.signal_id,
                    instrument_id=v.instrument_id,
                    direction=v.direction,
                    signal_weight=v.signal_weight,
                    reference_price=v.reference_price,
                    period_end_price=v.period_end_price,
                    cash_return=v.cash_return,
                    slippage_bps=v.slippage_bps,
                    commission_rate=v.commission_rate,
                    stamp_duty_rate=v.stamp_duty_rate,
                    transfer_fee_rate=v.transfer_fee_rate,
                )
                for v in vetoed_signals
            ],
            override_trades=[
                OverrideTradeInput(o.trade_id, o.kind, o.estimated_return_impact)
                for o in override_trades
            ],
        )
        return AppExecutionAlphaWaterfall(
            model_return=res.model_return,
            paper_return=res.paper_return,
            manual_return=res.manual_return,
            total_gap_return=res.total_gap_return,
            delta_friction=res.delta_friction,
            delta_timing=res.delta_timing,
            delta_veto=res.delta_veto,
            delta_override_exit=res.delta_override_exit,
            discretionary_return=res.discretionary_return,
            early_exit_return=res.early_exit_return,
            residual_override_return=res.residual_override_return,
            delta_unexplained_residual=res.delta_unexplained_residual,
            identity_error=res.identity_error,
            legs=tuple(
                AppWaterfallLeg(
                    leg_id=leg.leg_id,
                    label=leg.label,
                    delta_return=leg.delta_return,
                    linked_trade_ids=leg.linked_trade_ids,
                    linked_veto_ids=leg.linked_veto_ids,
                    detail_note=leg.detail_note,
                )
                for leg in res.legs
            ),
            steps=tuple(
                AppWaterfallStep(
                    step_index=step.step_index,
                    step_id=step.step_id,
                    step_kind=step.step_kind,
                    label=step.label,
                    start_value=step.start_value,
                    end_value=step.end_value,
                    delta_return=step.delta_return,
                    linked_trade_ids=step.linked_trade_ids,
                    linked_veto_ids=step.linked_veto_ids,
                    detail_note=step.detail_note,
                )
                for step in res.steps
            ),
        )

    def compute_trade_replay(
        self,
        trade: AppTradeReplayInput,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
    ) -> AppTradeReplayMetrics:
        res = compute_trade_replay_metrics(
            TradeReplayInput(
                trade_id=trade.trade_id,
                instrument_id=trade.instrument_id,
                ts_code=trade.ts_code,
                name=trade.name,
                entry_date=trade.entry_date,
                entry_price=trade.entry_price,
                exit_date=trade.exit_date,
                exit_price=trade.exit_price,
                quantity=trade.quantity,
                fees=trade.fees,
                tax=trade.tax,
                risk_1r=trade.risk_1r,
                planned_entry=trade.planned_entry,
                planned_stop=trade.planned_stop,
                planned_target=trade.planned_target,
                tags=trade.tags,
                signal_id=trade.signal_id,
                attachment_refs=trade.attachment_refs,
            ),
            [
                OhlcBar(b.trade_date, b.open, b.high, b.low, b.close, b.volume)
                for b in bars
            ],
            as_of_date=as_of_date,
        )
        return AppTradeReplayMetrics(
            trade_id=res.trade_id,
            instrument_id=res.instrument_id,
            ts_code=res.ts_code,
            name=res.name,
            entry_date=res.entry_date,
            exit_date=res.exit_date,
            is_closed=res.is_closed,
            entry_price=res.entry_price,
            exit_price=res.exit_price,
            quantity=res.quantity,
            net_pnl=res.net_pnl,
            return_pct=res.return_pct,
            mae_price=res.mae_price,
            mfe_price=res.mfe_price,
            mae_pct=res.mae_pct,
            mfe_pct=res.mfe_pct,
            risk_1r=res.risk_1r,
            mae_r=res.mae_r,
            mfe_r=res.mfe_r,
            realized_r=res.realized_r,
            planned_stop=res.planned_stop,
            planned_target=res.planned_target,
            tags=res.tags,
            signal_id=res.signal_id,
            attachment_refs=res.attachment_refs,
        )

    def detect_swings(
        self,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
        left: int = 2,
        right: int = 2,
    ) -> tuple[AppSwingPoint, ...]:
        raw = [
            OhlcBar(b.trade_date, b.open, b.high, b.low, b.close, b.volume)
            for b in bars
        ]
        swings = detect_swing_points(raw, as_of_date=as_of_date, left=left, right=right)
        return tuple(
            AppSwingPoint(s.trade_date, s.confirmed_date, s.kind, s.price)
            for s in swings
        )

    def detect_fvg(
        self, bars: Sequence[AppOhlcBar], *, as_of_date: date
    ) -> tuple[AppIctFvgZone, ...]:
        raw = [
            OhlcBar(b.trade_date, b.open, b.high, b.low, b.close, b.volume)
            for b in bars
        ]
        return tuple(
            AppIctFvgZone(
                f.start_date,
                f.confirmed_date,
                f.kind,
                f.low_price,
                f.high_price,
            )
            for f in detect_ict_fvg(raw, as_of_date=as_of_date)
        )

    def compute_relative_volume(
        self, bars: Sequence[AppOhlcBar], *, as_of_date: date, window: int = 20
    ) -> tuple[AppRelativeVolumePoint, ...]:
        raw = [
            OhlcBar(b.trade_date, b.open, b.high, b.low, b.close, b.volume)
            for b in bars
        ]
        return tuple(
            AppRelativeVolumePoint(
                p.trade_date, p.volume, p.baseline_avg_volume, p.relative_volume
            )
            for p in compute_relative_volume(raw, as_of_date=as_of_date, window=window)
        )

    def compute_tag_expectancy(
        self, trades: Sequence[AppTradeReplayMetrics]
    ) -> tuple[AppTagExpectancyRow, ...]:
        raw = [
            TradeReplayMetrics(
                trade_id=t.trade_id,
                instrument_id=t.instrument_id,
                ts_code=t.ts_code,
                name=t.name,
                entry_date=t.entry_date,
                exit_date=t.exit_date,
                is_closed=t.is_closed,
                entry_price=t.entry_price,
                exit_price=t.exit_price,
                quantity=t.quantity,
                net_pnl=t.net_pnl,
                return_pct=t.return_pct,
                mae_price=t.mae_price,
                mfe_price=t.mfe_price,
                mae_pct=t.mae_pct,
                mfe_pct=t.mfe_pct,
                risk_1r=t.risk_1r,
                mae_r=t.mae_r,
                mfe_r=t.mfe_r,
                realized_r=t.realized_r,
                planned_stop=t.planned_stop,
                planned_target=t.planned_target,
                tags=t.tags,
                signal_id=t.signal_id,
                attachment_refs=t.attachment_refs,
            )
            for t in trades
        ]
        return tuple(
            AppTagExpectancyRow(
                r.tag,
                r.is_preset,
                r.is_discipline_violation,
                r.trade_count,
                r.win_count,
                r.loss_count,
                r.win_rate,
                r.avg_win_pnl,
                r.avg_loss_pnl,
                r.payoff_ratio,
                r.total_net_pnl,
                r.r_sample_count,
                r.expectancy_r,
                r.avg_mae_r,
                r.avg_mfe_r,
            )
            for r in compute_tag_expectancy(raw)
        )

    def compute_calendar(
        self,
        *,
        fills: Sequence[AppCalendarFillInput],
        plans: Sequence[AppCalendarPlanInput] = (),
        reviews: Sequence[AppCalendarReviewInput] = (),
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> tuple[AppCalendarDayCell, ...]:
        res = compute_pnl_discipline_calendar(
            fills=[
                CalendarFillInput(f.trade_date, f.realized_pnl, f.total_pnl, f.tags)
                for f in fills
            ],
            plans=[CalendarPlanInput(p.observation_date, p.plan_id) for p in plans],
            reviews=[CalendarReviewInput(r.review_date, r.has_note) for r in reviews],
            start_date=start_date,
            end_date=end_date,
        )
        return tuple(
            AppCalendarDayCell(
                c.trade_date,
                c.realized_pnl,
                c.total_pnl,
                c.fill_count,
                c.structure_tag_count,
                c.discipline_violation_count,
                c.plan_count,
                c.has_review_note,
                c.tags,
            )
            for c in res
        )

    def compute_factor_health(
        self,
        *,
        strategy_id: str,
        factor_name: str,
        daily_ic: Sequence[AppFactorDailyIcPoint],
        as_of_date: date,
    ) -> AppFactorHealthLight:
        res = compute_factor_ic_health(
            strategy_id=strategy_id,
            factor_name=factor_name,
            daily_ic=[FactorDailyIcPoint(p.trade_date, p.rank_ic) for p in daily_ic],
            as_of_date=as_of_date,
        )
        return AppFactorHealthLight(
            strategy_id=res.strategy_id,
            factor_name=res.factor_name,
            as_of_date=res.as_of_date,
            sample_count=res.sample_count,
            valid_days=res.valid_days,
            target_window_days=res.target_window_days,
            rolling_ic_20d=res.rolling_ic_20d,
            rolling_ic_60d=res.rolling_ic_60d,
            rolling_ic_252d=res.rolling_ic_252d,
            icir_60d=res.icir_60d,
            decay_ratio_60d_vs_252d=res.decay_ratio_60d_vs_252d,
            status=res.status,
            evaluation_status=res.evaluation_status,
        )


@pytest.fixture
def review_math_port() -> ReviewCockpitMathPort:
    """Return an isolated ReviewCockpitMathPort backed by ditto_analysis."""
    return DirectReviewMathAdapter()
