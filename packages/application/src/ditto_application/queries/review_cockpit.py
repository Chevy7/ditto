"""Read-only queries for Review Cockpit and Portfolio Risk Overview v2."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, Literal

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import InstrumentMasterRow, StateControlStore
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_portfolio.account_ledger import (
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    resolve_effective_events,
)
from ditto_strategy.spec_v3 import SQLiteEodSignalV3Store, SQLiteStrategySpecV3Store

from ditto_application.exceptions import AppQueryError
from ditto_application.factor_engine.pipeline import (
    FactorEvaluationRequest,
    FactorLabService,
    PreprocessConfig,
)
from ditto_application.factor_engine.tradable_mask import TradableMaskConfig
from ditto_application.next_day_plan_contracts import NextDayPlanReader
from ditto_application.review_cockpit_contracts import (
    AppBrinsonBucketInput,
    AppBrinsonPeriodInput,
    AppBrinsonReport,
    AppCalendarDayCell,
    AppCalendarFillInput,
    AppCalendarPlanInput,
    AppContributionInput,
    AppContributionItem,
    AppExecutionAlphaWaterfall,
    AppFactorDailyIcPoint,
    AppFactorHealthLight,
    AppIctFvgZone,
    AppOhlcBar,
    AppOverrideTradeInput,
    AppRelativeVolumePoint,
    AppSegmentReturnSummary,
    AppSwingPoint,
    AppTagExpectancyRow,
    AppTimingTradeInput,
    AppTradeReplayInput,
    AppTradeReplayMetrics,
    AppVetoSignalInput,
    ReviewCockpitMathPort,
)

__all__ = [
    "CashIdentitySummary",
    "ExposureBarItem",
    "PlanDeviationItem",
    "PortfolioRiskOverviewQueryService",
    "PortfolioRiskOverviewView",
    "ReviewCockpitQueryService",
    "ReviewCockpitView",
    "ReviewTradesView",
    "TradeOverlayBundle",
]

_LOGGER: Final = logging.getLogger(__name__)
_EPS: Final[float] = 1e-6
_CASH_RECONCILE_TOL: Final[float] = 0.01
_MIN_VOL_DAYS: Final[int] = 2
_LARGE_CAP_YI: Final[float] = 500.0
_MID_CAP_YI: Final[float] = 100.0


@dataclass(frozen=True, slots=True)
class CashIdentitySummary:
    """Weekly Review B / Capital Bar A identity (opening + inflow + pnl = ending)."""

    opening_equity: float
    net_external_inflow: float
    net_pnl_after_fees: float
    ending_equity: float
    total_change: float
    discrepancy: float
    reconciles: bool
    is_zero_change: bool


@dataclass(frozen=True, slots=True)
class _WaterfallInputs:
    """Bundled period context for Execution Alpha Waterfall assembly."""

    account_id: str
    paper_account_id: str | None
    strategy_id: str | None
    start_date: date
    end_date: date
    start_prices: dict[InstrumentId, Decimal]
    end_prices: dict[InstrumentId, Decimal]
    period_events: tuple[AccountEvent, ...]
    cash_identity: CashIdentitySummary
    nav_basis: float


@dataclass(frozen=True, slots=True)
class PlanDeviationItem:
    """Deviation-first plan vs actual comparison row (local-058 / §1.2)."""

    plan_id: str
    observation_date: date
    account_id: str | None
    instrument_id: int
    plan_text: str
    status: Literal["confirmed_deviation", "waiting_as_planned", "unlinked_record"]
    status_note: str
    matched_event_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReviewCockpitView:
    """Complete Review Cockpit payload for `/api/v1/portfolio/review/cockpit`."""

    account_id: str
    account_kind: str
    start_date: date
    end_date: date
    cash_identity: CashIdentitySummary
    alpha_waterfall: AppExecutionAlphaWaterfall
    brinson: AppBrinsonReport
    top_contributors: tuple[AppContributionItem, ...]
    segment_returns: tuple[AppSegmentReturnSummary, ...]
    plan_deviations: tuple[PlanDeviationItem, ...]
    trade_count: int
    r_sample_count: int


@dataclass(frozen=True, slots=True)
class TradeOverlayBundle:
    """PIT-safe PA/ICT/Smart-Money overlays for one instrument during replay."""

    instrument_id: int
    bars: tuple[AppOhlcBar, ...]
    swing_points: tuple[AppSwingPoint, ...]
    fvg_zones: tuple[AppIctFvgZone, ...]
    relative_volume: tuple[AppRelativeVolumePoint, ...]


@dataclass(frozen=True, slots=True)
class ReviewTradesView:
    """Round-trip trades with MAE/MFE, exact 1R multiples, and PA/ICT overlays."""

    account_id: str
    start_date: date
    end_date: date
    trades: tuple[AppTradeReplayMetrics, ...]
    overlays_by_instrument: tuple[TradeOverlayBundle, ...]


@dataclass(frozen=True, slots=True)
class ExposureBarItem:
    """Industry or market-cap exposure bar."""

    label: str
    market_value: float
    weight_pct: float
    position_count: int


@dataclass(frozen=True, slots=True)
class PortfolioRiskOverviewView:
    """Live portfolio concentration, exposures, tail metrics & factor IC health."""

    account_id: str
    as_of_date: date
    total_equity: float
    cash_weight_pct: float
    position_count: int
    top1_weight_pct: float
    top3_weight_pct: float
    top5_weight_pct: float
    hhi: float
    max_drawdown_pct: float
    annualized_volatility_pct: float
    var_95_daily_pct: float
    industry_exposures: tuple[ExposureBarItem, ...]
    market_cap_exposures: tuple[ExposureBarItem, ...]
    factor_health: tuple[AppFactorHealthLight, ...]


class ReviewCockpitQueryService:
    """Read-only orchestrator for `/api/v1/portfolio/review/*` endpoints."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        control_store: StateControlStore,
        signal_store: SQLiteEodSignalV3Store,
        plan_reader: NextDayPlanReader,
        math_port: ReviewCockpitMathPort,
    ) -> None:
        self._journal = journal
        self._lake_query = lake_query
        self._control_store = control_store
        self._signal_store = signal_store
        self._plan_reader = plan_reader
        self._math = math_port
        self._rebuilder = AccountLedgerRebuilder()

    def get_cockpit(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        paper_account_id: str | None = None,
        strategy_id: str | None = None,
    ) -> ReviewCockpitView:
        """Assemble Weekly Review B identity, Alpha Waterfall, Brinson & plans."""
        if end_date < start_date:
            raise AppQueryError(
                "end_date cannot precede start_date",
                code="REVIEW_DATE_RANGE_INVALID",
            )
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppQueryError(
                f"account not found: {account_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        all_events = tuple(self._journal.list_events(account_id))
        prior_day = start_date - timedelta(days=1)

        start_prices = self._close_prices_on(prior_day)
        end_prices = self._close_prices_on(end_date)

        opening_snap = self._rebuilder.rebuild(
            account=account,
            events=all_events,
            as_of=prior_day.isoformat(),
            valuation_prices=start_prices,
        )
        ending_snap = self._rebuilder.rebuild(
            account=account,
            events=all_events,
            as_of=end_date.isoformat(),
            valuation_prices=end_prices,
        )
        effective_all = resolve_effective_events(all_events)
        period_events = tuple(
            e
            for e in effective_all
            if start_date.isoformat() <= e.trade_date <= end_date.isoformat()
        )

        cash_identity, nav_basis = self._build_cash_identity(
            opening_eq=float(opening_snap.total_value),
            ending_eq=float(ending_snap.total_value),
            period_events=period_events,
        )
        waterfall = self._build_alpha_waterfall(
            _WaterfallInputs(
                account_id=account_id,
                paper_account_id=paper_account_id,
                strategy_id=strategy_id,
                start_date=start_date,
                end_date=end_date,
                start_prices=start_prices,
                end_prices=end_prices,
                period_events=period_events,
                cash_identity=cash_identity,
                nav_basis=nav_basis,
            )
        )
        brinson, top_contributors = self._build_brinson_and_contributors(
            ending_snap=ending_snap,
            nav_basis=nav_basis,
            start_date=start_date,
            end_date=end_date,
        )
        plan_deviations = self._build_plan_deviations(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            period_events=period_events,
        )
        trades = self._extract_trade_metrics(
            account_id=account_id,
            effective_events=effective_all,
            start_date=start_date,
            end_date=end_date,
            end_prices=end_prices,
        )
        r_count = sum(1 for t in trades if t.realized_r is not None)
        return ReviewCockpitView(
            account_id=account_id,
            account_kind=account.kind.value,
            start_date=start_date,
            end_date=end_date,
            cash_identity=cash_identity,
            alpha_waterfall=waterfall,
            brinson=brinson,
            top_contributors=top_contributors,
            segment_returns=(),
            plan_deviations=plan_deviations,
            trade_count=len(trades),
            r_sample_count=r_count,
        )

    @staticmethod
    def _build_cash_identity(
        *,
        opening_eq: float,
        ending_eq: float,
        period_events: tuple[AccountEvent, ...],
    ) -> tuple[CashIdentitySummary, float]:
        net_inflow = 0.0
        for ev in period_events:
            eff_type = ev.replacement_event_type or ev.event_type
            if eff_type in {
                AccountEventType.OPENING_CASH,
                AccountEventType.DEPOSIT,
                AccountEventType.WITHDRAWAL,
            }:
                net_inflow += float(ev.net_cash)
        total_change = ending_eq - opening_eq
        net_pnl = total_change - net_inflow
        reconstructed = opening_eq + net_inflow + net_pnl
        discrepancy = ending_eq - reconstructed
        summary = CashIdentitySummary(
            opening_equity=round(opening_eq, 2),
            net_external_inflow=round(net_inflow, 2),
            net_pnl_after_fees=round(net_pnl, 2),
            ending_equity=round(ending_eq, 2),
            total_change=round(total_change, 2),
            discrepancy=round(discrepancy, 4),
            reconciles=abs(discrepancy) <= _CASH_RECONCILE_TOL,
            is_zero_change=abs(total_change) < _EPS,
        )
        nav_basis = opening_eq + max(net_inflow, 0.0)
        return summary, nav_basis

    def _build_alpha_waterfall(
        self,
        ctx: _WaterfallInputs,
    ) -> AppExecutionAlphaWaterfall:
        manual_ret = (
            (ctx.cash_identity.net_pnl_after_fees / ctx.nav_basis)
            if ctx.nav_basis > _EPS
            else 0.0
        )
        paper_ret = self._account_period_return(
            ctx.paper_account_id,
            ctx.start_date,
            ctx.end_date,
            ctx.start_prices,
            ctx.end_prices,
        )
        if paper_ret is None:
            paper_ret = manual_ret
        model_ret = paper_ret

        timing_inputs: list[AppTimingTradeInput] = []
        override_inputs: list[AppOverrideTradeInput] = []
        if ctx.nav_basis > _EPS:
            for ev in ctx.period_events:
                eff_type = ev.replacement_event_type or ev.event_type
                if (
                    eff_type not in {AccountEventType.BUY, AccountEventType.SELL}
                    or ev.instrument_id is None
                ):
                    continue
                if ev.signal_id is not None and ev.planned_entry is not None:
                    timing_inputs.append(
                        AppTimingTradeInput(
                            trade_id=ev.event_id,
                            instrument_id=int(ev.instrument_id),
                            direction="buy"
                            if eff_type is AccountEventType.BUY
                            else "sell",
                            paper_reference_price=float(ev.planned_entry),
                            manual_fill_price=float(ev.price),
                            quantity=float(ev.quantity),
                            portfolio_nav_basis=ctx.nav_basis,
                        )
                    )
                elif ev.signal_id is None:
                    override_inputs.append(
                        AppOverrideTradeInput(
                            trade_id=ev.event_id,
                            kind="discretionary",
                            estimated_return_impact=0.0,
                        )
                    )

        veto_rows = self._control_store.list_signal_vetoes(
            start_date=ctx.start_date,
            end_date=ctx.end_date,
            strategy_id=ctx.strategy_id,
            account_id=ctx.account_id,
        )
        veto_inputs: list[AppVetoSignalInput] = []
        for v in veto_rows:
            end_px = float(
                ctx.end_prices.get(InstrumentId(v.instrument_id), Decimal("0"))
            )
            if end_px <= 0.0:
                end_px = v.reference_price
            veto_inputs.append(
                AppVetoSignalInput(
                    veto_id=v.veto_id,
                    signal_id=v.signal_id,
                    instrument_id=v.instrument_id,
                    direction=v.direction,
                    signal_weight=v.signal_weight,
                    reference_price=v.reference_price,
                    period_end_price=end_px,
                    cash_return=0.0,
                )
            )

        return self._math.compute_waterfall(
            model_return=model_ret,
            paper_return=paper_ret,
            manual_return=manual_ret,
            timing_trades=timing_inputs,
            vetoed_signals=veto_inputs,
            override_trades=override_inputs,
        )

    def _build_brinson_and_contributors(
        self,
        *,
        ending_snap: PortfolioSnapshot,
        nav_basis: float,
        start_date: date,
        end_date: date,
    ) -> tuple[AppBrinsonReport, tuple[AppContributionItem, ...]]:
        ind_map = self._industry_map(end_date)
        inst_meta = {r.instrument_id: r for r in self._control_store.list_instruments()}
        ending_eq = float(ending_snap.total_value)
        denom = (
            ending_eq if ending_eq > _EPS else (nav_basis if nav_basis > _EPS else 1.0)
        )
        p_buckets: list[AppBrinsonBucketInput] = []
        contrib_inputs: list[AppContributionInput] = []
        for pos in ending_snap.positions:
            iid = int(pos.instrument_id)
            ind = ind_map.get(iid, "Unclassified")
            w = float(pos.market_value) / denom
            cost_basis = float(pos.average_cost * pos.quantity)
            pos_ret = (
                (float(pos.unrealized_pnl) + float(pos.realized_pnl)) / cost_basis
                if cost_basis > _EPS
                else 0.0
            )
            p_buckets.append(AppBrinsonBucketInput(ind, max(0.0, min(1.0, w)), pos_ret))
            meta = inst_meta.get(iid)
            pnl_amt = float(pos.unrealized_pnl + pos.realized_pnl)
            contrib_inputs.append(
                AppContributionInput(
                    instrument_id=iid,
                    ts_code=meta.ts_code if meta is not None else f"{iid:06d}",
                    name=meta.name if meta is not None else f"Instrument-{iid}",
                    industry=ind,
                    pnl_amount=pnl_amt,
                    contribution_return=pnl_amt / denom,
                )
            )
        cash_w = max(0.0, 1.0 - sum(b.weight for b in p_buckets))
        if cash_w > _EPS:
            p_buckets.append(AppBrinsonBucketInput("Cash", cash_w, 0.0))

        # Benchmark defaults to equal-weight held industries (or 100% Cash if empty).
        if p_buckets:
            non_cash = [b for b in p_buckets if b.bucket != "Cash"]
            if non_cash:
                bw = 1.0 / len(non_cash)
                b_buckets = tuple(
                    AppBrinsonBucketInput(b.bucket, bw, b.period_return)
                    for b in non_cash
                )
            else:
                b_buckets = (AppBrinsonBucketInput("Cash", 1.0, 0.0),)
            brinson = self._math.compute_brinson(
                [
                    AppBrinsonPeriodInput(
                        period_label=f"{start_date.isoformat()}..{end_date.isoformat()}",
                        portfolio=tuple(p_buckets),
                        benchmark=b_buckets,
                    )
                ]
            )
        else:
            brinson = self._math.compute_brinson(())

        top_contributors = self._math.compute_top_contributors(contrib_inputs, top_n=10)
        return brinson, top_contributors

    def list_trades(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        instrument_id: int | None = None,
        tag: str | None = None,
        include_overlays: bool = True,
    ) -> ReviewTradesView:
        """Return trade-level MAE/MFE, exact 1R multiples & PIT-safe PA/ICT overlays."""
        if end_date < start_date:
            raise AppQueryError(
                "end_date cannot precede start_date",
                code="REVIEW_DATE_RANGE_INVALID",
            )
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppQueryError(
                f"account not found: {account_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        effective = resolve_effective_events(self._journal.list_events(account_id))
        end_prices = self._close_prices_on(end_date)
        trades = self._extract_trade_metrics(
            account_id=account_id,
            effective_events=effective,
            start_date=start_date,
            end_date=end_date,
            end_prices=end_prices,
        )
        if instrument_id is not None:
            trades = tuple(t for t in trades if t.instrument_id == instrument_id)
        if tag is not None:
            trades = tuple(t for t in trades if tag in t.tags)

        overlays: list[TradeOverlayBundle] = []
        if include_overlays:
            unique_iids = sorted({t.instrument_id for t in trades})
            for iid in unique_iids:
                bars = self._load_ohlc_bars(
                    iid, start_date - timedelta(days=45), end_date
                )
                overlays.append(
                    TradeOverlayBundle(
                        instrument_id=iid,
                        bars=bars,
                        swing_points=self._math.detect_swings(
                            bars, as_of_date=end_date
                        ),
                        fvg_zones=self._math.detect_fvg(bars, as_of_date=end_date),
                        relative_volume=self._math.compute_relative_volume(
                            bars, as_of_date=end_date
                        ),
                    )
                )
        return ReviewTradesView(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            trades=trades,
            overlays_by_instrument=tuple(overlays),
        )

    def get_tag_stats(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
    ) -> tuple[AppTagExpectancyRow, ...]:
        """Compute PA/ICT/Wyckoff/custom tag expectancy matrix over exact 1R samples."""
        trades_view = self.list_trades(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            include_overlays=False,
        )
        return self._math.compute_tag_expectancy(trades_view.trades)

    def get_calendar(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
    ) -> tuple[AppCalendarDayCell, ...]:
        """Aggregate monthly PnL & discipline calendar cells."""
        if end_date < start_date:
            raise AppQueryError(
                "end_date cannot precede start_date",
                code="REVIEW_DATE_RANGE_INVALID",
            )
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppQueryError(
                f"account not found: {account_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        effective = resolve_effective_events(self._journal.list_events(account_id))
        end_prices = self._close_prices_on(end_date)
        trades = self._extract_trade_metrics(
            account_id=account_id,
            effective_events=effective,
            start_date=start_date,
            end_date=end_date,
            end_prices=end_prices,
        )
        fills = [
            AppCalendarFillInput(
                trade_date=t.exit_date or t.entry_date,
                realized_pnl=t.net_pnl if t.is_closed else 0.0,
                total_pnl=t.net_pnl,
                tags=t.tags,
            )
            for t in trades
        ]
        recent_plans = self._plan_reader.list_recent(limit=100)
        plans = [
            AppCalendarPlanInput(
                observation_date=p.observation_date,
                plan_id=p.plan_id,
            )
            for p in recent_plans
            if start_date <= p.observation_date <= end_date
            and (p.account_id is None or p.account_id == account_id)
        ]
        return self._math.compute_calendar(
            fills=fills,
            plans=plans,
            start_date=start_date,
            end_date=end_date,
        )

    def _build_plan_deviations(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        period_events: tuple[AccountEvent, ...],
    ) -> tuple[PlanDeviationItem, ...]:
        recent_plans = self._plan_reader.list_recent(limit=100)
        events_by_iid: dict[int, list[AccountEvent]] = {}
        for ev in period_events:
            if ev.instrument_id is not None:
                events_by_iid.setdefault(int(ev.instrument_id), []).append(ev)

        items: list[PlanDeviationItem] = []
        for plan in recent_plans:
            if not (start_date <= plan.observation_date <= end_date):
                continue
            # Pure observation plans (account_id is None) are never silently
            # attributed as Paper/Manual deviations unless explicitly linked!
            if plan.account_id is not None and plan.account_id != account_id:
                continue
            for note in plan.candidate_notes:
                iid = int(note.instrument_id)
                matched = events_by_iid.get(iid, [])
                if plan.account_id is None:
                    status: Literal[
                        "confirmed_deviation", "waiting_as_planned", "unlinked_record"
                    ] = "waiting_as_planned" if not matched else "confirmed_deviation"
                    note_txt = (
                        "纯观察计划 · 未行动理由保留"
                        if not matched
                        else "已触发实盘关联记录"
                    )
                elif not matched:
                    status = "unlinked_record"
                    note_txt = "周期内未关联该标的成交流水(不臆断为偏差)"
                else:
                    has_violation = any(
                        t.startswith("违纪_") for ev in matched for t in ev.tags
                    )
                    status = (
                        "confirmed_deviation" if has_violation else "waiting_as_planned"
                    )
                    note_txt = (
                        "触发违纪标签偏差" if has_violation else "按计划执行或观察"
                    )
                items.append(
                    PlanDeviationItem(
                        plan_id=plan.plan_id,
                        observation_date=plan.observation_date,
                        account_id=plan.account_id,
                        instrument_id=iid,
                        plan_text=plan.next_day_plan,
                        status=status,
                        status_note=note_txt,
                        matched_event_ids=tuple(e.event_id for e in matched),
                    )
                )
        # Priority order: confirmed_deviation first (local-134 / §1.3)!
        priority = {
            "confirmed_deviation": 0,
            "waiting_as_planned": 1,
            "unlinked_record": 2,
        }
        items.sort(
            key=lambda x: (priority[x.status], x.observation_date, x.instrument_id)
        )
        return tuple(items)

    @staticmethod
    def _build_closed_replay_input(
        *,
        iid: int,
        entry_ev: AccountEvent,
        exit_ev: AccountEvent,
        exit_date: date,
        meta: InstrumentMasterRow | None,
    ) -> AppTradeReplayInput:
        risk_1r_val = (
            float(entry_ev.risk_1r)
            if entry_ev.risk_1r is not None
            else (float(exit_ev.risk_1r) if exit_ev.risk_1r is not None else None)
        )
        return AppTradeReplayInput(
            trade_id=exit_ev.event_id,
            instrument_id=iid,
            ts_code=meta.ts_code if meta is not None else f"{iid:06d}",
            name=meta.name if meta is not None else f"Instrument-{iid}",
            entry_date=date.fromisoformat(entry_ev.trade_date),
            entry_price=float(entry_ev.price),
            exit_date=exit_date,
            exit_price=float(exit_ev.price),
            quantity=float(exit_ev.quantity),
            fees=float(entry_ev.fees + exit_ev.fees),
            tax=float(entry_ev.tax + exit_ev.tax),
            risk_1r=risk_1r_val,
            planned_entry=(
                float(entry_ev.planned_entry)
                if entry_ev.planned_entry is not None
                else None
            ),
            planned_stop=(
                float(entry_ev.planned_stop)
                if entry_ev.planned_stop is not None
                else None
            ),
            planned_target=(
                float(entry_ev.planned_target)
                if entry_ev.planned_target is not None
                else None
            ),
            tags=tuple(dict.fromkeys((*entry_ev.tags, *exit_ev.tags))),
            signal_id=entry_ev.signal_id or exit_ev.signal_id,
            attachment_refs=tuple(
                dict.fromkeys((*entry_ev.attachment_refs, *exit_ev.attachment_refs))
            ),
        )

    @staticmethod
    def _build_open_replay_input(
        *,
        iid: int,
        entry_ev: AccountEvent,
        entry_date: date,
        mtm_price: float,
        meta: InstrumentMasterRow | None,
    ) -> AppTradeReplayInput:
        return AppTradeReplayInput(
            trade_id=entry_ev.event_id,
            instrument_id=iid,
            ts_code=meta.ts_code if meta is not None else f"{iid:06d}",
            name=meta.name if meta is not None else f"Instrument-{iid}",
            entry_date=entry_date,
            entry_price=float(entry_ev.price),
            exit_date=None,
            exit_price=mtm_price,
            quantity=float(entry_ev.quantity),
            fees=float(entry_ev.fees),
            tax=float(entry_ev.tax),
            risk_1r=(float(entry_ev.risk_1r) if entry_ev.risk_1r is not None else None),
            planned_entry=(
                float(entry_ev.planned_entry)
                if entry_ev.planned_entry is not None
                else None
            ),
            planned_stop=(
                float(entry_ev.planned_stop)
                if entry_ev.planned_stop is not None
                else None
            ),
            planned_target=(
                float(entry_ev.planned_target)
                if entry_ev.planned_target is not None
                else None
            ),
            tags=entry_ev.tags,
            signal_id=entry_ev.signal_id,
            attachment_refs=entry_ev.attachment_refs,
        )

    @classmethod
    def _collect_open_replay_inputs(
        cls,
        *,
        open_lots: dict[int, list[AccountEvent]],
        inst_meta: dict[int, InstrumentMasterRow],
        start_date: date,
        end_date: date,
        end_prices: dict[InstrumentId, Decimal],
    ) -> list[AppTradeReplayInput]:
        out: list[AppTradeReplayInput] = []
        for iid, lots in sorted(open_lots.items()):
            meta = inst_meta.get(iid)
            for entry_ev in lots:
                ent_d = date.fromisoformat(entry_ev.trade_date)
                if not (start_date <= ent_d <= end_date):
                    continue
                mtm = float(end_prices.get(InstrumentId(iid), entry_ev.price))
                out.append(
                    cls._build_open_replay_input(
                        iid=iid,
                        entry_ev=entry_ev,
                        entry_date=ent_d,
                        mtm_price=mtm,
                        meta=meta,
                    )
                )
        return out

    def _extract_trade_metrics(
        self,
        *,
        account_id: str,
        effective_events: tuple[AccountEvent, ...],
        start_date: date,
        end_date: date,
        end_prices: dict[InstrumentId, Decimal],
    ) -> tuple[AppTradeReplayMetrics, ...]:
        del account_id
        inst_meta = {r.instrument_id: r for r in self._control_store.list_instruments()}
        open_lots: dict[int, list[AccountEvent]] = {}
        replay_inputs: list[AppTradeReplayInput] = []

        for ev in effective_events:
            if ev.instrument_id is None:
                continue
            ev_date = date.fromisoformat(ev.trade_date)
            if ev_date > end_date:
                continue
            iid = int(ev.instrument_id)
            eff_type = ev.replacement_event_type or ev.event_type
            if eff_type in {AccountEventType.BUY, AccountEventType.OPENING_POSITION}:
                open_lots.setdefault(iid, []).append(ev)
            elif eff_type is AccountEventType.SELL:
                lots = open_lots.get(iid, [])
                entry_ev = lots.pop(0) if lots else None
                if start_date <= ev_date <= end_date and entry_ev is not None:
                    replay_inputs.append(
                        self._build_closed_replay_input(
                            iid=iid,
                            entry_ev=entry_ev,
                            exit_ev=ev,
                            exit_date=ev_date,
                            meta=inst_meta.get(iid),
                        )
                    )

        replay_inputs.extend(
            self._collect_open_replay_inputs(
                open_lots=open_lots,
                inst_meta=inst_meta,
                start_date=start_date,
                end_date=end_date,
                end_prices=end_prices,
            )
        )

        bars_cache: dict[int, tuple[AppOhlcBar, ...]] = {}
        metrics: list[AppTradeReplayMetrics] = []
        for inp in replay_inputs:
            if inp.instrument_id not in bars_cache:
                bars_cache[inp.instrument_id] = self._load_ohlc_bars(
                    inp.instrument_id, inp.entry_date, end_date
                )
            metrics.append(
                self._math.compute_trade_replay(
                    inp,
                    bars_cache[inp.instrument_id],
                    as_of_date=end_date,
                )
            )
        return tuple(metrics)

    def _account_period_return(
        self,
        account_id: str | None,
        start_date: date,
        end_date: date,
        start_prices: dict[InstrumentId, Decimal],
        end_prices: dict[InstrumentId, Decimal],
    ) -> float | None:
        if not account_id:
            return None
        account = self._journal.get_account(account_id)
        if account is None:
            return None
        events = tuple(self._journal.list_events(account_id))
        if not events:
            return None
        prior_day = start_date - timedelta(days=1)
        try:
            open_snap = self._rebuilder.rebuild(
                account=account,
                events=events,
                as_of=prior_day.isoformat(),
                valuation_prices=start_prices,
            )
            end_snap = self._rebuilder.rebuild(
                account=account,
                events=events,
                as_of=end_date.isoformat(),
                valuation_prices=end_prices,
            )
        except Exception:
            return None
        base = float(open_snap.total_value)
        if base <= _EPS:
            return 0.0
        return (float(end_snap.total_value) - base) / base

    def _close_prices_on(self, as_of_date: date) -> dict[InstrumentId, Decimal]:
        clock = QueryClock.post_close(as_of_date)
        prices: dict[InstrumentId, Decimal] = {}
        start = as_of_date - timedelta(days=10)
        for dataset in ("equity_daily", "etf_daily"):
            try:
                df = self._lake_query.query(
                    dataset, clock=clock, start_date=start, end_date=as_of_date
                )
            except Exception as exc:
                _LOGGER.debug(
                    "Skipping %s close query on %s: %s", dataset, as_of_date, exc
                )
                continue
            if df.is_empty() or "close" not in df.columns:
                continue
            latest = (
                df.sort(["instrument_id", "trade_date"])
                .group_by("instrument_id", maintain_order=True)
                .tail(1)
            )
            for row in latest.select("instrument_id", "close").iter_rows(named=True):
                if row["close"] is not None:
                    prices[InstrumentId(int(row["instrument_id"]))] = Decimal(
                        f"{float(row['close']):.4f}"
                    )
        return prices

    def _load_ohlc_bars(
        self,
        instrument_id: int,
        start_date: date,
        end_date: date,
    ) -> tuple[AppOhlcBar, ...]:
        clock = QueryClock.post_close(end_date)
        for dataset in ("equity_daily", "etf_daily"):
            try:
                df = self._lake_query.query(
                    dataset,
                    clock=clock,
                    start_date=start_date,
                    end_date=end_date,
                    instrument_ids=[instrument_id],
                )
            except Exception as exc:
                _LOGGER.debug(
                    "Skipping %s OHLC bars for %s: %s", dataset, instrument_id, exc
                )
                continue
            if df.is_empty():
                continue
            ordered = df.sort("trade_date")
            bars: list[AppOhlcBar] = []
            for r in ordered.iter_rows(named=True):
                td = r["trade_date"]
                parsed_d = td if isinstance(td, date) else date.fromisoformat(str(td))
                c = float(r.get("close") or 0.0)
                o = float(r.get("open") or c)
                bars.append(
                    AppOhlcBar(
                        trade_date=parsed_d,
                        open=o,
                        high=float(r.get("high") or max(o, c)),
                        low=float(r.get("low") or min(o, c)),
                        close=c,
                        volume=float(r.get("volume") or 0.0),
                    )
                )
            return tuple(bars)
        return ()

    def _industry_map(self, as_of_date: date) -> dict[int, str]:
        try:
            df = self._lake_query.query(
                "ref_industry_member",
                clock=QueryClock.post_close(as_of_date),
            )
        except Exception:
            return {}
        if df.is_empty() or "instrument_id" not in df.columns:
            return {}
        col = "l1_name" if "l1_name" in df.columns else "industry_name"
        if col not in df.columns:
            return {}
        return {
            int(r["instrument_id"]): str(r[col] or "Unclassified")
            for r in df.select("instrument_id", col).iter_rows(named=True)
            if r["instrument_id"] is not None
        }


class PortfolioRiskOverviewQueryService:
    """Read-only service for `/api/v1/portfolio/risk/overview`."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        control_store: StateControlStore,
        strategy_store: SQLiteStrategySpecV3Store,
        math_port: ReviewCockpitMathPort,
        factor_lab: FactorLabService | None = None,
    ) -> None:
        self._journal = journal
        self._lake_query = lake_query
        self._control_store = control_store
        self._strategy_store = strategy_store
        self._math = math_port
        self._factor_lab = factor_lab
        self._rebuilder = AccountLedgerRebuilder()

    def get_overview(
        self,
        *,
        account_id: str | None,
        as_of_date: date,
    ) -> PortfolioRiskOverviewView:
        """Compute concentration, industry/cap exposures, tail risk & IC health."""
        resolved_id = account_id
        if resolved_id is None:
            accounts = self._journal.list_accounts()
            resolved_id = accounts[0].account_id if accounts else ""

        total_equity = 0.0
        cash_weight_pct = 100.0
        pos_weights: list[tuple[int, float, float]] = []

        if resolved_id:
            account = self._journal.get_account(resolved_id)
            if account is None:
                raise AppQueryError(
                    f"account not found: {resolved_id}",
                    code="ACCOUNT_NOT_FOUND",
                )
            events = tuple(self._journal.list_events(resolved_id))
            snap = self._rebuilder.rebuild(
                account=account,
                events=events,
                as_of=as_of_date.isoformat(),
            )
            total_equity = float(snap.total_value)
            if total_equity > _EPS:
                cash_weight_pct = round(
                    (float(snap.cash.available) / total_equity) * 100.0, 2
                )
                for p in snap.positions:
                    mv = float(p.market_value)
                    pos_weights.append((int(p.instrument_id), mv, mv / total_equity))

        pos_weights.sort(key=lambda x: -x[2])
        weights_only = [w for _, _, w in pos_weights]
        top1 = round((weights_only[0] * 100.0) if weights_only else 0.0, 2)
        top3 = round(sum(weights_only[:3]) * 100.0, 2)
        top5 = round(sum(weights_only[:5]) * 100.0, 2)
        hhi = round(sum(w * w for w in weights_only), 6)

        industry_bars, cap_bars = self._build_exposure_bars(
            pos_weights=pos_weights,
            total_equity=total_equity,
            as_of_date=as_of_date,
        )
        factor_health = self._compute_active_factor_health(as_of_date)
        max_dd, ann_vol, var_95 = self._portfolio_tail_risk(pos_weights, as_of_date)
        return PortfolioRiskOverviewView(
            account_id=resolved_id,
            as_of_date=as_of_date,
            total_equity=round(total_equity, 2),
            cash_weight_pct=cash_weight_pct,
            position_count=len(pos_weights),
            top1_weight_pct=top1,
            top3_weight_pct=top3,
            top5_weight_pct=top5,
            hhi=hhi,
            max_drawdown_pct=max_dd,
            annualized_volatility_pct=ann_vol,
            var_95_daily_pct=var_95,
            industry_exposures=industry_bars,
            market_cap_exposures=cap_bars,
            factor_health=factor_health,
        )

    def _build_exposure_bars(
        self,
        *,
        pos_weights: list[tuple[int, float, float]],
        total_equity: float,
        as_of_date: date,
    ) -> tuple[tuple[ExposureBarItem, ...], tuple[ExposureBarItem, ...]]:
        ind_map = self._industry_map(as_of_date)
        cap_map = self._market_cap_bucket_map(as_of_date)
        ind_agg: dict[str, tuple[float, int]] = {}
        cap_agg: dict[str, tuple[float, int]] = {}
        for iid, mv, _ in pos_weights:
            ind = ind_map.get(iid, "Unclassified")
            prev_mv, prev_c = ind_agg.get(ind, (0.0, 0))
            ind_agg[ind] = (prev_mv + mv, prev_c + 1)

            cap_label = cap_map.get(iid, "未分类市值")
            c_mv, c_cnt = cap_agg.get(cap_label, (0.0, 0))
            cap_agg[cap_label] = (c_mv + mv, c_cnt + 1)

        denom = total_equity if total_equity > _EPS else 1.0
        industry_bars = tuple(
            ExposureBarItem(
                label=k,
                market_value=round(mv, 2),
                weight_pct=round((mv / denom) * 100.0, 2),
                position_count=cnt,
            )
            for k, (mv, cnt) in sorted(
                ind_agg.items(), key=lambda kv: (-kv[1][0], kv[0])
            )
        )
        cap_bars = tuple(
            ExposureBarItem(
                label=k,
                market_value=round(mv, 2),
                weight_pct=round((mv / denom) * 100.0, 2),
                position_count=cnt,
            )
            for k, (mv, cnt) in sorted(
                cap_agg.items(), key=lambda kv: (-kv[1][0], kv[0])
            )
        )
        return industry_bars, cap_bars

    def _compute_active_factor_health(
        self, as_of_date: date
    ) -> tuple[AppFactorHealthLight, ...]:
        factor_health: list[AppFactorHealthLight] = []
        for spec in self._strategy_store.list_active():
            u = spec.universe
            mask_cfg = TradableMaskConfig(
                exclude_st=u.exclude_st,
                exclude_suspended=u.exclude_suspended,
                min_listing_days=u.min_listing_days,
                exclude_one_word_limit=u.exclude_one_word_limit,
                allowed_boards=u.allowed_boards,
                min_adv_20d=u.min_adv_20d,
                exclude_recent_unlock_30d=u.exclude_recent_unlock_30d,
                exclude_recent_holder_reduce_30d=u.exclude_recent_holder_reduce_30d,
                exclude_recent_earnings_loss_30d=u.exclude_recent_earnings_loss_30d,
            )
            a = spec.alpha
            pre_cfg = PreprocessConfig(
                winsorize_mad=a.winsorize_mad is not None,
                mad_multiplier=a.winsorize_mad if a.winsorize_mad is not None else 3.0,
                neutralize_industry_size=a.neutralize_industry or a.neutralize_size,
                standardize=a.standardize != "none",
            )
            factor_pairs: list[tuple[str, str]] = (
                [(f.name, f.expression) for f in spec.alpha.factors]
                if spec.alpha.factors
                else [("composite_alpha", spec.alpha.composite_expression)]
            )
            for fname, expr in factor_pairs:
                ic_series: list[AppFactorDailyIcPoint] = []
                if self._factor_lab is not None and expr.strip():
                    try:
                        eval_out = self._factor_lab.evaluate(
                            FactorEvaluationRequest(
                                expression=expr,
                                clock=QueryClock.post_close(as_of_date),
                                start_date=as_of_date - timedelta(days=380),
                                end_date=as_of_date,
                                asset_class=u.asset_class,
                                instrument_ids=u.instrument_ids,
                                mask=mask_cfg,
                                preprocess=pre_cfg,
                                holding_period=1,
                            )
                        )
                        ic_series = [
                            AppFactorDailyIcPoint(
                                trade_date=date.fromisoformat(pt.trade_date),
                                rank_ic=float(pt.ic),
                            )
                            for pt in eval_out.diagnostics.ic_series
                            if pt.ic is not None and math.isfinite(pt.ic)
                        ]
                    except Exception:
                        ic_series = []
                factor_health.append(
                    self._math.compute_factor_health(
                        strategy_id=spec.strategy_id,
                        factor_name=fname,
                        daily_ic=ic_series,
                        as_of_date=as_of_date,
                    )
                )
        return tuple(factor_health)

    def _portfolio_tail_risk(
        self,
        pos_weights: list[tuple[int, float, float]],
        as_of_date: date,
    ) -> tuple[float, float, float]:
        if not pos_weights:
            return 0.0, 0.0, 0.0
        iids = [iid for iid, _, _ in pos_weights]
        w_map = {iid: w for iid, _, w in pos_weights}
        start = as_of_date - timedelta(days=120)
        clock = QueryClock.post_close(as_of_date)
        frames: list[pl.DataFrame] = []
        for ds in ("equity_daily", "etf_daily"):
            try:
                df = self._lake_query.query(
                    ds,
                    clock=clock,
                    start_date=start,
                    end_date=as_of_date,
                    instrument_ids=iids,
                )
            except Exception as exc:
                _LOGGER.debug(
                    "Skipping %s tail-risk query on %s: %s", ds, as_of_date, exc
                )
                continue
            if not df.is_empty() and "close" in df.columns:
                frames.append(df.select("trade_date", "instrument_id", "close"))
        if not frames:
            return 0.0, 0.0, 0.0
        combined = pl.concat(frames).sort(["instrument_id", "trade_date"])
        rets = combined.with_columns(
            (
                pl.col("close") / pl.col("close").shift(1).over("instrument_id") - 1.0
            ).alias("ret")
        ).drop_nulls("ret")
        if rets.is_empty():
            return 0.0, 0.0, 0.0
        daily_port: dict[date, float] = {}
        for r in rets.iter_rows(named=True):
            raw_d = r["trade_date"]
            d = raw_d if isinstance(raw_d, date) else date.fromisoformat(str(raw_d))
            w = w_map.get(int(r["instrument_id"]), 0.0)
            daily_port[d] = daily_port.get(d, 0.0) + w * float(r["ret"])
        series = [daily_port[k] for k in sorted(daily_port)]
        if len(series) < _MIN_VOL_DAYS:
            return 0.0, 0.0, 0.0
        mean_r = sum(series) / len(series)
        var_r = sum((x - mean_r) ** 2 for x in series) / (len(series) - 1)
        ann_vol = math.sqrt(max(var_r, 0.0) * 244.0) * 100.0
        nav = 1.0
        peak = 1.0
        max_dd = 0.0
        for r in series:
            nav *= 1.0 + r
            peak = max(peak, nav)
            dd = (nav - peak) / peak
            max_dd = min(max_dd, dd)
        sorted_r = sorted(series)
        idx_5 = max(0, math.floor(0.05 * len(sorted_r)) - 1)
        var_95 = sorted_r[idx_5] * 100.0
        return round(max_dd * 100.0, 2), round(ann_vol, 2), round(var_95, 2)

    def _industry_map(self, as_of_date: date) -> dict[int, str]:
        try:
            df = self._lake_query.query(
                "ref_industry_member", clock=QueryClock.post_close(as_of_date)
            )
        except Exception:
            return {}
        if df.is_empty() or "instrument_id" not in df.columns:
            return {}
        col = "l1_name" if "l1_name" in df.columns else "industry_name"
        if col not in df.columns:
            return {}
        return {
            int(r["instrument_id"]): str(r[col] or "Unclassified")
            for r in df.select("instrument_id", col).iter_rows(named=True)
            if r["instrument_id"] is not None
        }

    def _market_cap_bucket_map(self, as_of_date: date) -> dict[int, str]:
        try:
            df = self._lake_query.query(
                "equity_daily_basic",
                clock=QueryClock.post_close(as_of_date),
                start_date=as_of_date - timedelta(days=10),
                end_date=as_of_date,
            )
        except Exception:
            return {}
        if df.is_empty() or "total_mv" not in df.columns:
            return {}
        latest = (
            df.sort(["instrument_id", "trade_date"])
            .group_by("instrument_id", maintain_order=True)
            .tail(1)
        )
        out: dict[int, str] = {}
        for r in latest.select("instrument_id", "total_mv").iter_rows(named=True):
            raw = r.get("total_mv")
            if raw is None:
                continue
            mv_yi = (
                float(raw) / 10_000.0
            )  # Tushare total_mv is in 10k CNY -> 100M CNY (亿元)
            if mv_yi >= _LARGE_CAP_YI:
                bucket = "大盘 (>=500亿)"
            elif mv_yi >= _MID_CAP_YI:
                bucket = "中盘 (100-500亿)"
            else:
                bucket = "小盘 (<100亿)"
            out[int(r["instrument_id"])] = bucket
        return out
