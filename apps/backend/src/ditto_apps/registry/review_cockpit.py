"""Composition adapter wiring isolated ditto_analysis.review_cockpit to Application."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from dishka import Provider, Scope, provide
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
from ditto_application.account_review_contracts import AccountPeriodReviewReader
from ditto_application.next_day_plan_contracts import NextDayPlanReader
from ditto_application.providers_lake_v2 import ReviewCockpitRuntimeDeps
from ditto_application.queries.portfolio_risk_v2 import (
    PortfolioRiskOverviewQueryService,
)
from ditto_application.queries.review_cockpit import (
    ReviewCockpitQueryService,
    ReviewCockpitReaders,
)
from ditto_application.review_cockpit_contracts import (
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

__all__ = [
    "AnalysisReviewCockpitAdapter",
    "ReviewCockpitCompositionProvider",
]


class AnalysisReviewCockpitAdapter:
    """Concrete ReviewCockpitMathPort backed by ditto_analysis.review_cockpit."""

    def compute_brinson(
        self, periods: Sequence[AppBrinsonPeriodInput]
    ) -> AppBrinsonReport:
        """Compute Brinson-Fachler attribution with Carino multi-period linking."""
        raw_periods = [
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
        rep = compute_brinson_attribution(raw_periods)
        return AppBrinsonReport(
            portfolio_return=rep.portfolio_return,
            benchmark_return=rep.benchmark_return,
            excess_return=rep.excess_return,
            total_allocation=rep.total_allocation,
            total_selection=rep.total_selection,
            total_interaction=rep.total_interaction,
            residual_error=rep.residual_error,
            periods_count=rep.periods_count,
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
                for b in rep.buckets
            ),
        )

    def compute_style_attribution(
        self, periods: Sequence[AppStyleAttributionPeriodInput]
    ) -> AppStyleAttributionReport:
        """Compute Carino-linked industry + 6-style + specific attribution."""
        raw_periods = [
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
        rep = compute_style_attribution(raw_periods)
        return AppStyleAttributionReport(
            portfolio_return=rep.portfolio_return,
            benchmark_return=rep.benchmark_return,
            excess_return=rep.excess_return,
            industry_contribution=rep.industry_contribution,
            style_total_contribution=rep.style_total_contribution,
            specific_contribution=rep.specific_contribution,
            residual_error=rep.residual_error,
            periods_count=rep.periods_count,
            styles=tuple(
                AppStyleContributionItem(
                    style=s.style,
                    avg_active_exposure=s.avg_active_exposure,
                    contribution=s.contribution,
                )
                for s in rep.styles
            ),
        )

    def compute_top_contributors(
        self, items: Sequence[AppContributionInput], *, top_n: int = 10
    ) -> tuple[AppContributionItem, ...]:
        """Compute Top-N holding contributors."""
        raw = [
            ContributionInput(
                instrument_id=i.instrument_id,
                ts_code=i.ts_code,
                name=i.name,
                industry=i.industry,
                pnl_amount=i.pnl_amount,
                contribution_return=i.contribution_return,
            )
            for i in items
        ]
        return tuple(
            AppContributionItem(
                instrument_id=c.instrument_id,
                ts_code=c.ts_code,
                name=c.name,
                industry=c.industry,
                pnl_amount=c.pnl_amount,
                contribution_return=c.contribution_return,
                contribution_bps=c.contribution_bps,
            )
            for c in compute_top_contributors(raw, top_n=top_n)
        )

    def compute_segment_returns(
        self, observations: Sequence[AppSegmentReturnInput]
    ) -> tuple[AppSegmentReturnSummary, ...]:
        """Compute market-cap / style / macro-regime segmented returns."""
        raw = [
            SegmentReturnInput(
                segment_key=o.segment_key,
                segment_type=o.segment_type,
                period_return=o.period_return,
                benchmark_return=o.benchmark_return,
            )
            for o in observations
        ]
        return tuple(
            AppSegmentReturnSummary(
                segment_key=s.segment_key,
                segment_type=s.segment_type,
                observation_count=s.observation_count,
                compounded_return=s.compounded_return,
                benchmark_compounded_return=s.benchmark_compounded_return,
                excess_return=s.excess_return,
                win_rate=s.win_rate,
            )
            for s in compute_segment_returns(raw)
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
        """Compute exact 4-leg Model -> Paper -> Manual Execution Alpha Waterfall."""
        wf = compute_execution_alpha_waterfall(
            model_return=model_return,
            paper_return=paper_return,
            manual_return=manual_return,
            timing_trades=[
                TimingTradeInput(
                    trade_id=t.trade_id,
                    instrument_id=t.instrument_id,
                    direction=t.direction,
                    paper_reference_price=t.paper_reference_price,
                    manual_fill_price=t.manual_fill_price,
                    quantity=t.quantity,
                    portfolio_nav_basis=t.portfolio_nav_basis,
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
                OverrideTradeInput(
                    trade_id=o.trade_id,
                    kind=o.kind,
                    estimated_return_impact=o.estimated_return_impact,
                )
                for o in override_trades
            ],
        )
        return AppExecutionAlphaWaterfall(
            model_return=wf.model_return,
            paper_return=wf.paper_return,
            manual_return=wf.manual_return,
            total_gap_return=wf.total_gap_return,
            delta_friction=wf.delta_friction,
            delta_timing=wf.delta_timing,
            delta_veto=wf.delta_veto,
            delta_override_exit=wf.delta_override_exit,
            discretionary_return=wf.discretionary_return,
            early_exit_return=wf.early_exit_return,
            residual_override_return=wf.residual_override_return,
            delta_unexplained_residual=wf.delta_unexplained_residual,
            identity_error=wf.identity_error,
            legs=tuple(
                AppWaterfallLeg(
                    leg_id=leg.leg_id,
                    label=leg.label,
                    delta_return=leg.delta_return,
                    linked_trade_ids=leg.linked_trade_ids,
                    linked_veto_ids=leg.linked_veto_ids,
                    detail_note=leg.detail_note,
                )
                for leg in wf.legs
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
                for step in wf.steps
            ),
        )

    def compute_trade_replay(
        self,
        trade: AppTradeReplayInput,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
    ) -> AppTradeReplayMetrics:
        """Compute MAE/MFE & exact 1R metrics for one trade."""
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
        """Detect PIT-safe confirmed Swing H/L points."""
        raw = [
            OhlcBar(b.trade_date, b.open, b.high, b.low, b.close, b.volume)
            for b in bars
        ]
        return tuple(
            AppSwingPoint(p.trade_date, p.confirmed_date, p.kind, p.price)
            for p in detect_swing_points(
                raw, as_of_date=as_of_date, left=left, right=right
            )
        )

    def detect_fvg(
        self,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
    ) -> tuple[AppIctFvgZone, ...]:
        """Detect PIT-safe 3-bar confirmed ICT FVG zones."""
        raw = [
            OhlcBar(b.trade_date, b.open, b.high, b.low, b.close, b.volume)
            for b in bars
        ]
        return tuple(
            AppIctFvgZone(
                z.start_date, z.confirmed_date, z.kind, z.low_price, z.high_price
            )
            for z in detect_ict_fvg(raw, as_of_date=as_of_date)
        )

    def compute_relative_volume(
        self,
        bars: Sequence[AppOhlcBar],
        *,
        as_of_date: date,
        window: int = 20,
    ) -> tuple[AppRelativeVolumePoint, ...]:
        """Compute PIT-safe relative volume strictly over prior trading days."""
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
        """Aggregate tag expectancy strictly over risk_1r > 0 denominator."""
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
                tag=r.tag,
                is_preset=r.is_preset,
                is_discipline_violation=r.is_discipline_violation,
                trade_count=r.trade_count,
                win_count=r.win_count,
                loss_count=r.loss_count,
                win_rate=r.win_rate,
                avg_win_pnl=r.avg_win_pnl,
                avg_loss_pnl=r.avg_loss_pnl,
                payoff_ratio=r.payoff_ratio,
                total_net_pnl=r.total_net_pnl,
                r_sample_count=r.r_sample_count,
                expectancy_r=r.expectancy_r,
                avg_mae_r=r.avg_mae_r,
                avg_mfe_r=r.avg_mfe_r,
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
        """Compute daily PnL & discipline calendar cells."""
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
                trade_date=c.trade_date,
                realized_pnl=c.realized_pnl,
                total_pnl=c.total_pnl,
                fill_count=c.fill_count,
                structure_tag_count=c.structure_tag_count,
                discipline_violation_count=c.discipline_violation_count,
                plan_count=c.plan_count,
                has_review_note=c.has_review_note,
                tags=c.tags,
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
        """Compute PIT-safe rolling 20d/60d/252d Rank IC decay health light."""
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


class ReviewCockpitCompositionProvider(Provider):
    """Bind Analysis review_cockpit math and query services at composition root."""

    scope = Scope.APP

    @provide
    def review_cockpit_math_port(self) -> ReviewCockpitMathPort:
        """Provide the isolated review cockpit math adapter."""
        return AnalysisReviewCockpitAdapter()

    @provide
    def review_cockpit_query_service(
        self,
        deps: ReviewCockpitRuntimeDeps,
        plan_reader: NextDayPlanReader,
        review_reader: AccountPeriodReviewReader,
        math_port: ReviewCockpitMathPort,
    ) -> ReviewCockpitQueryService:
        """Provide quantitative x PA/ICT/Wyckoff Review Cockpit query service."""
        return ReviewCockpitQueryService(
            journal=deps.journal,
            lake_query=deps.lake_query,
            control_store=deps.control_store,
            signal_store=deps.signal_store,
            strategy_store=deps.strategy_store,
            readers=ReviewCockpitReaders(
                plan_reader=plan_reader,
                review_reader=review_reader,
            ),
            math_port=math_port,
        )

    @provide
    def portfolio_risk_overview_query_service(
        self,
        deps: ReviewCockpitRuntimeDeps,
        math_port: ReviewCockpitMathPort,
    ) -> PortfolioRiskOverviewQueryService:
        """Provide live portfolio concentration & active factor IC health service."""
        return PortfolioRiskOverviewQueryService(
            journal=deps.journal,
            lake_query=deps.lake_query,
            control_store=deps.control_store,
            strategy_store=deps.strategy_store,
            math_port=math_port,
            factor_lab=deps.factor_lab,
        )
