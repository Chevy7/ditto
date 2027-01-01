"""Read-only query service for Quantitative x PA/ICT/Wyckoff Review Cockpit."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, Literal

from ditto_analysis.errors import AccountPeriodReviewIntegrityError
from ditto_analysis.review_cockpit.alpha_waterfall import (
    ExecutionAlphaWaterfall,
    OverrideTradeInput,
    TimingTradeInput,
    compute_execution_alpha_waterfall,
)
from ditto_analysis.review_cockpit.brinson import (
    BrinsonAttributionReport,
    ContributionInput,
    ContributionItem,
    SegmentReturnInput,
    SegmentReturnSummary,
    StyleAttributionReport,
    compute_brinson_attribution,
    compute_segment_returns,
    compute_style_attribution,
    compute_top_contributors,
)
from ditto_analysis.review_cockpit.calendar_heatmap import (
    CalendarDayCell,
    CalendarFillInput,
    CalendarPlanInput,
    CalendarReviewInput,
    compute_pnl_discipline_calendar,
)
from ditto_analysis.review_cockpit.tag_expectancy import (
    TagExpectancyRow,
    compute_tag_expectancy,
)
from ditto_analysis.review_cockpit.trade_replay import (
    IctFvgZone,
    OhlcBar,
    RelativeVolumePoint,
    SwingPoint,
    TradeReplayInput,
    TradeReplayMetrics,
    compute_relative_volume,
    compute_trade_replay_metrics,
    detect_ict_fvg,
    detect_swing_points,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import (
    load_industry_map,
    load_market_cap_cny_map,
)
from ditto_execution.signal_vetoes import SignalVetoStorePort
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_kernel.trade_tags import (
    is_discipline_violation_tag,
    is_early_exit_override_tag,
)
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
    AccountKind,
)
from ditto_portfolio.account_projection import (
    CONSOLIDATED_MANUAL_ACCOUNT_ID,
    CONSOLIDATED_MANUAL_ACCOUNT_NAME,
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    consolidate_portfolio_snapshots,
    dated_business_events,
    is_consolidated_manual_account_id,
)
from ditto_portfolio.account_returns import (
    SevenTermEquityConservation,
    reconcile_equity_snapshots,
)
from ditto_portfolio.ledger_capital import (
    CapitalChange,
    LedgerMovement,
    ledger_capital_changes,
    ledger_movements,
)
from ditto_risk.portfolio_risk import classify_market_cap_cny
from ditto_strategy.specs.store import EodSignalStorePort, StrategySpecStorePort

from ditto_application.contracts.account_review import AccountPeriodReviewReader
from ditto_application.contracts.next_day_plan import NextDayPlanReader
from ditto_application.exceptions import AppQueryError, AppValidationError
from ditto_application.queries._lake_frames import shift_date_clamped
from ditto_application.queries._review_brinson import build_multi_period_brinson_inputs
from ditto_application.queries._review_cockpit_attribution import (
    BrinsonAssemblyContext,
    ReviewStrategySpecLike,
    build_multi_period_style_attribution_inputs,
    build_veto_counterfactual_inputs,
    compute_rebalancing_model_return,
    instrument_performance,
    resolve_benchmark_index_code,
    resolve_veto_policy,
)
from ditto_application.queries.account_period_returns import (
    PeriodReturnInputs,
    PeriodReturnResult,
    period_returns_with_status,
)
from ditto_application.queries.portfolio_risk import (
    ExposureBarItem,
    PortfolioRiskOverviewQueryService,
    PortfolioRiskOverviewView,
)
from ditto_application.queries.published_valuation import (
    CalendarCloseSeries,
    ValuationResolution,
    load_calendar_close_series,
    resolve_instrument_valuations,
)

__all__ = [
    "CashIdentitySummary",
    "ExposureBarItem",
    "PlanDeviationItem",
    "PortfolioRiskOverviewQueryService",
    "PortfolioRiskOverviewView",
    "ReviewCockpitQueryService",
    "ReviewCockpitReaders",
    "ReviewCockpitView",
    "ReviewComparability",
    "ReviewTradesView",
    "ReviewVetoItem",
    "TradeOverlayBundle",
]

_EPS: Final[float] = 1e-6
_CASH_RECONCILE_TOL: Final[float] = 0.05


@dataclass(frozen=True, slots=True)
class CashIdentitySummary:
    """Weekly Review B / Capital Bar A identity (opening + inflow + pnl = ending)."""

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


@dataclass(frozen=True, slots=True)
class ReviewComparability:
    """Explicit 3-track (Model / Paper / Manual) comparability disclosure."""

    is_comparable: bool
    missing_comparators: tuple[str, ...]
    model_basis: str
    veto_counterfactual_rule: str
    veto_total_count: int = 0
    veto_evaluated_count: int = 0
    veto_coverage_ratio: float | None = None


@dataclass(frozen=True, slots=True)
class _WaterfallInputs:
    """Bundled period context for Execution Alpha Waterfall assembly."""

    account_id: str
    paper_account_id: str | None
    strategy_id: str | None
    strategy_spec: ReviewStrategySpecLike | None
    start_date: date
    end_date: date
    start_prices: dict[InstrumentId, Decimal]
    end_prices: dict[InstrumentId, Decimal]
    period_events: tuple[tuple[str, AccountEvent], ...]
    trades: tuple[TradeReplayMetrics, ...]
    manual_return: float | None
    nav_basis: float


@dataclass(frozen=True, slots=True)
class _BrinsonInputs:
    """Bundled period inputs for Brinson, Top-10, and segment returns."""

    account: AccountDefinition
    visible_events: tuple[AccountEvent, ...]
    movements: tuple[LedgerMovement, ...]
    opening_snap: PortfolioSnapshot
    ending_snap: PortfolioSnapshot
    nav_basis: float
    start_date: date
    end_date: date
    benchmark_index_code: str


@dataclass(slots=True)
class _OpenLot:
    """Mutable FIFO lot tracking remaining shares and original basis."""

    event: AccountEvent
    entry_day: date
    remaining_qty: Decimal
    original_qty: Decimal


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
    ticker: str | None = None
    instrument_name: str | None = None


@dataclass(frozen=True, slots=True)
class ReviewVetoItem:
    """Linked period signal veto surfaced in Review Cockpit with honest note."""

    veto_id: str
    signal_id: str
    instrument_id: int
    ticker: str
    instrument_name: str | None
    signal_date: date
    veto_reason_code: str
    note: str


@dataclass(frozen=True, slots=True)
class ReviewCockpitView:
    """Complete Review Cockpit payload for `/api/v1/portfolio/review/cockpit`."""

    account_id: str
    account_kind: str
    start_date: date
    end_date: date
    cash_identity: CashIdentitySummary
    comparability: ReviewComparability
    alpha_waterfall: ExecutionAlphaWaterfall | None
    brinson: BrinsonAttributionReport
    top_contributors: tuple[ContributionItem, ...]
    segment_returns: tuple[SegmentReturnSummary, ...]
    plan_deviations: tuple[PlanDeviationItem, ...]
    trade_count: int
    r_sample_count: int
    style_attribution: StyleAttributionReport | None = None
    twr_rate: float | None = None
    mwr_xirr_rate: float | None = None
    equity_conservation: SevenTermEquityConservation | None = None
    mae_mfe_sample_count: int = 0
    veto_records: tuple[ReviewVetoItem, ...] = ()
    opening_valuation_complete: bool = True
    ending_valuation_complete: bool = True
    daily_valuation_complete: bool = True
    opening_quote_date: date | None = None
    ending_quote_date: date | None = None
    required_position_count: int = 0
    valued_position_count: int = 0
    missing_quote_instruments: tuple[int, ...] = ()
    cash_reconciled: bool = True


@dataclass(frozen=True, slots=True)
class TradeOverlayBundle:
    """PIT-safe PA/ICT/Smart-Money overlays for one instrument during replay."""

    instrument_id: int
    bars: tuple[OhlcBar, ...]
    swing_points: tuple[SwingPoint, ...]
    fvg_zones: tuple[IctFvgZone, ...]
    relative_volume: tuple[RelativeVolumePoint, ...]


@dataclass(frozen=True, slots=True)
class ReviewTradesView:
    """Round-trip trades with MAE/MFE, exact 1R multiples, and PA/ICT overlays."""

    account_id: str
    start_date: date
    end_date: date
    trades: tuple[TradeReplayMetrics, ...]
    overlays_by_instrument: tuple[TradeOverlayBundle, ...]


@dataclass(frozen=True, slots=True)
class ReviewCockpitReaders:
    """Bundled research plan, period review, and workstation state readers."""

    plan_reader: NextDayPlanReader
    review_reader: AccountPeriodReviewReader | None = None
    veto_store: SignalVetoStorePort | None = None


class _ConsolidatedManualRebuilder(AccountLedgerRebuilder):
    """Replay events across multiple MANUAL accounts and merge snapshots."""

    def __init__(
        self,
        *,
        inner: AccountLedgerRebuilder,
        accounts: dict[str, AccountDefinition],
    ) -> None:
        super().__init__()
        self._inner = inner
        self._accounts = accounts

    def rebuild(
        self,
        *,
        account: AccountDefinition,
        events: Iterable[AccountEvent],
        as_of: str,
        valuation_prices: Mapping[InstrumentId, Decimal] | None = None,
    ) -> PortfolioSnapshot:
        """Replay each MANUAL account's events and consolidate under one snapshot."""
        del account
        by_acct: dict[str, list[AccountEvent]] = {
            acct_id: [] for acct_id in self._accounts
        }
        for ev in events:
            if ev.account_id in by_acct:
                by_acct[ev.account_id].append(ev)
        snaps = [
            self._inner.rebuild(
                account=acct,
                events=by_acct[acct_id],
                as_of=as_of,
                valuation_prices=valuation_prices,
            )
            for acct_id, acct in sorted(self._accounts.items())
        ]
        return consolidate_portfolio_snapshots(snaps, as_of=as_of)


class ReviewCockpitQueryService:
    """Read-only orchestrator for `/api/v1/portfolio/review/*` endpoints."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        signal_store: EodSignalStorePort,
        readers: ReviewCockpitReaders,
        strategy_store: StrategySpecStorePort | None = None,
    ) -> None:
        self._journal = journal
        self._lake_query = lake_query
        self._reference_store = reference_store
        self._veto_store: SignalVetoStorePort | None = readers.veto_store
        self._signal_store = signal_store
        self._plan_reader = readers.plan_reader
        self._review_reader = readers.review_reader
        self._strategy_store = strategy_store
        self._rebuilder = AccountLedgerRebuilder()

    def get_cockpit(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        paper_account_id: str | None = None,
        strategy_id: str | None = None,
        benchmark_index_code: str | None = None,
    ) -> ReviewCockpitView:
        """Assemble Weekly Review identity, 8-step Waterfall, Carino Brinson & plans."""
        try:
            return self._get_cockpit_impl(
                account_id=account_id,
                start_date=start_date,
                end_date=end_date,
                paper_account_id=paper_account_id,
                strategy_id=strategy_id,
                benchmark_index_code=benchmark_index_code,
            )
        except ValueError as exc:
            raise AppValidationError(
                str(exc),
                error_code="REVIEW_COCKPIT_INVALID",
            ) from exc

    def _get_cockpit_impl(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        paper_account_id: str | None = None,
        strategy_id: str | None = None,
        benchmark_index_code: str | None = None,
    ) -> ReviewCockpitView:
        self._validate_date_range(start_date, end_date)
        account, all_events, rebuilder = self._resolve_account_stream(account_id)
        prior_day = start_date - timedelta(days=1)

        # PIT invariant: strictly truncate control events at trade_date <= end_date!
        visible_events = _events_up_to(all_events, end_date)
        acct_iids = sorted(
            {
                int(ev.instrument_id)
                for ev in visible_events
                if ev.instrument_id is not None
            }
        )
        val_series = load_calendar_close_series(
            self._lake_query,
            self._reference_store,
            clock=QueryClock.post_close(end_date),
            start_date=prior_day,
            end_date=end_date,
            instrument_ids=acct_iids,
        )
        start_res = val_series.prices_on(
            prior_day, instrument_ids=acct_iids, include_reference=True
        )
        end_res = val_series.prices_on(
            end_date, instrument_ids=acct_iids, include_reference=True
        )
        start_prices = start_res.priced_map
        end_prices = end_res.priced_map

        opening_snap = rebuilder.rebuild(
            account=account,
            events=all_events,
            as_of=prior_day.isoformat(),
            valuation_prices=start_prices,
        )
        ending_snap = rebuilder.rebuild(
            account=account,
            events=all_events,
            as_of=end_date.isoformat(),
            valuation_prices=end_prices,
        )
        effective_visible = dated_business_events(
            visible_events, through=end_date.isoformat()
        )
        period_events = tuple(
            (day, event)
            for day, event in effective_visible
            if start_date.isoformat() <= day
        )

        movements = ledger_movements(
            visible_events, start=start_date.isoformat(), end=end_date.isoformat()
        )
        changes = tuple(m.capital for m in movements if m.capital is not None)
        equity_conservation = reconcile_equity_snapshots(
            events=visible_events, open_snap=opening_snap, end_snap=ending_snap
        )
        trades = self._extract_trade_metrics(
            effective_events=effective_visible,
            start_date=start_date,
            end_date=end_date,
            end_prices=end_prices,
            end_resolution=end_res,
        )
        strategy_spec = (
            self._strategy_store.get(strategy_id)
            if strategy_id and self._strategy_store is not None
            else None
        )
        resolved_benchmark = resolve_benchmark_index_code(
            benchmark_index_code, strategy_spec
        )
        period_res = self._period_returns(
            account=account,
            rebuilder=rebuilder,
            visible=visible_events,
            start_date=start_date,
            end_date=end_date,
            opening=opening_snap,
            ending=ending_snap,
            changes=changes,
            valuation_series=val_series,
        )
        missing_quote_iids = tuple(
            sorted(
                {
                    int(iid)
                    for iid in (
                        *opening_snap.missing_price_instruments,
                        *ending_snap.missing_price_instruments,
                    )
                }
            )
        )
        cash_identity, nav_basis = self._build_cash_identity(
            changes=changes,
            conservation=equity_conservation,
            daily_valuation_complete=period_res.daily_valuation_complete,
            missing_quote_instruments=missing_quote_iids,
        )
        opening_quote_date = (
            start_res.effective_quote_date if opening_snap.valuation_complete else None
        )
        ending_quote_date = (
            end_res.effective_quote_date if ending_snap.valuation_complete else None
        )
        required_pos_count = len(ending_snap.positions)
        valued_pos_count = sum(
            1
            for p in ending_snap.positions
            if p.instrument_id not in ending_snap.missing_price_instruments
        )
        comparability, waterfall = self._build_alpha_waterfall(
            _WaterfallInputs(
                account_id=account_id,
                paper_account_id=paper_account_id,
                strategy_id=strategy_id,
                strategy_spec=strategy_spec,
                start_date=start_date,
                end_date=end_date,
                start_prices=start_prices,
                end_prices=end_prices,
                period_events=period_events,
                trades=trades,
                manual_return=_comparison_return(
                    period_res.twr_rate, cash_identity, nav_basis
                ),
                nav_basis=nav_basis,
            ),
            opening_valuation_complete=opening_snap.valuation_complete,
            ending_valuation_complete=ending_snap.valuation_complete,
        )
        brinson, top_contributors, segment_returns, style_attribution = (
            self._build_brinson_contributors_and_segments(
                _BrinsonInputs(
                    account=account,
                    visible_events=visible_events,
                    movements=movements,
                    opening_snap=opening_snap,
                    ending_snap=ending_snap,
                    nav_basis=nav_basis,
                    start_date=start_date,
                    end_date=end_date,
                    benchmark_index_code=resolved_benchmark,
                ),
                rebuilder=rebuilder,
                valuation_series=val_series,
            )
        )
        plan_deviations = self._build_plan_deviations(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            period_events=period_events,
        )
        r_count = sum(1 for t in trades if t.realized_r is not None)
        mae_mfe_count = sum(1 for t in trades if t.mae_rate is not None)
        veto_records = self._list_period_veto_items(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            strategy_id=strategy_id,
        )
        return ReviewCockpitView(
            account_id=account_id,
            account_kind=account.kind.value,
            start_date=start_date,
            end_date=end_date,
            cash_identity=cash_identity,
            comparability=comparability,
            alpha_waterfall=waterfall,
            brinson=brinson,
            top_contributors=top_contributors,
            segment_returns=segment_returns,
            plan_deviations=plan_deviations,
            trade_count=len(trades),
            r_sample_count=r_count,
            style_attribution=style_attribution,
            twr_rate=period_res.twr_rate,
            mwr_xirr_rate=period_res.mwr_xirr_rate,
            equity_conservation=equity_conservation,
            mae_mfe_sample_count=mae_mfe_count,
            veto_records=veto_records,
            opening_valuation_complete=opening_snap.valuation_complete,
            ending_valuation_complete=ending_snap.valuation_complete,
            daily_valuation_complete=period_res.daily_valuation_complete,
            opening_quote_date=opening_quote_date,
            ending_quote_date=ending_quote_date,
            required_position_count=required_pos_count,
            valued_position_count=valued_pos_count,
            missing_quote_instruments=missing_quote_iids,
            cash_reconciled=equity_conservation.cash_reconciled,
        )

    def _list_period_veto_items(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        strategy_id: str | None,
    ) -> tuple[ReviewVetoItem, ...]:
        if self._veto_store is None:
            return ()
        if is_consolidated_manual_account_id(account_id):
            target_ids = self._resolve_target_account_ids(account_id)
            raw_rows = self._veto_store.list_signal_vetoes(
                start_date=start_date,
                end_date=end_date,
                strategy_id=strategy_id,
                account_id=None,
                include_unscoped=True,
                limit=500,
            )
            rows = [
                row
                for row in raw_rows
                if row.account_id is None or row.account_id in target_ids
            ]
        else:
            rows = self._veto_store.list_signal_vetoes(
                start_date=start_date,
                end_date=end_date,
                strategy_id=strategy_id,
                account_id=account_id,
                include_unscoped=True,
                limit=500,
            )
        inst_meta = {
            r.instrument_id: r for r in self._reference_store.list_instruments()
        }
        return tuple(
            ReviewVetoItem(
                veto_id=row.veto_id,
                signal_id=row.signal_id,
                instrument_id=row.instrument_id,
                ticker=(
                    row.ticker
                    or (
                        inst_meta[row.instrument_id].vendor_code
                        if row.instrument_id in inst_meta
                        else ""
                    )
                ),
                instrument_name=(
                    inst_meta[row.instrument_id].name
                    if row.instrument_id in inst_meta
                    else None
                ),
                signal_date=row.signal_date,
                veto_reason_code=row.veto_reason_code,
                note=row.note,
            )
            for row in rows
        )

    def _period_returns(
        self,
        *,
        account: AccountDefinition,
        rebuilder: AccountLedgerRebuilder,
        visible: tuple[AccountEvent, ...],
        start_date: date,
        end_date: date,
        opening: PortfolioSnapshot,
        ending: PortfolioSnapshot,
        changes: Sequence[CapitalChange],
        valuation_series: CalendarCloseSeries,
    ) -> PeriodReturnResult:
        return period_returns_with_status(
            self._reference_store,
            PeriodReturnInputs(
                account=account,
                rebuilder=rebuilder,
                visible=visible,
                changes=changes,
                raw_closes=valuation_series.raw_close_points(),
                start_date=start_date,
                end_date=end_date,
                opening_equity=opening.total_value,
                ending_equity=ending.total_value,
                valuation_series=valuation_series,
                opening_valuation_complete=opening.valuation_complete,
                ending_valuation_complete=ending.valuation_complete,
            ),
        )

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
        """Return round-trip trades with MAE/MFE, exact 1R, & PIT overlays."""
        try:
            return self._list_trades_impl(
                account_id=account_id,
                start_date=start_date,
                end_date=end_date,
                instrument_id=instrument_id,
                tag=tag,
                include_overlays=include_overlays,
            )
        except ValueError as exc:
            raise AppValidationError(
                str(exc),
                error_code="REVIEW_COCKPIT_INVALID",
            ) from exc

    def _list_trades_impl(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        instrument_id: int | None = None,
        tag: str | None = None,
        include_overlays: bool = True,
    ) -> ReviewTradesView:
        self._validate_date_range(start_date, end_date)
        _account, all_events, _rebuilder = self._resolve_account_stream(account_id)
        effective_visible = dated_business_events(
            all_events, through=end_date.isoformat()
        )
        acct_iids = sorted(
            {
                int(ev.instrument_id)
                for _d, ev in effective_visible
                if ev.instrument_id is not None
            }
        )
        end_res = resolve_instrument_valuations(
            self._lake_query,
            self._reference_store,
            clock=QueryClock.post_close(end_date),
            target_date=end_date,
            instrument_ids=acct_iids,
            include_reference=True,
        )
        trades = self._extract_trade_metrics(
            effective_events=effective_visible,
            start_date=start_date,
            end_date=end_date,
            end_prices=end_res.priced_map,
            end_resolution=end_res,
        )
        if instrument_id is not None:
            trades = tuple(t for t in trades if t.instrument_id == instrument_id)
        if tag is not None:
            trades = tuple(t for t in trades if tag in t.tags)
        overlays: list[TradeOverlayBundle] = []
        if include_overlays and trades:
            earliest_by_iid: dict[int, date] = {}
            for t in trades:
                prev = earliest_by_iid.get(t.instrument_id)
                earliest_by_iid[t.instrument_id] = (
                    min(prev, t.entry_date) if prev is not None else t.entry_date
                )
            for iid in sorted(earliest_by_iid):
                bar_start = shift_date_clamped(earliest_by_iid[iid], -35)
                bars = self._load_ohlc_bars(iid, bar_start, end_date)
                overlays.append(
                    TradeOverlayBundle(
                        instrument_id=iid,
                        bars=bars,
                        swing_points=detect_swing_points(bars, as_of_date=end_date),
                        fvg_zones=detect_ict_fvg(bars, as_of_date=end_date),
                        relative_volume=compute_relative_volume(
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
    ) -> tuple[TagExpectancyRow, ...]:
        """Compute PA/ICT/Wyckoff & discipline tag expectancy strictly over 1R>0."""
        view = self.list_trades(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            include_overlays=False,
        )
        try:
            return compute_tag_expectancy(view.trades)
        except ValueError as exc:
            raise AppValidationError(
                str(exc),
                error_code="REVIEW_COCKPIT_INVALID",
            ) from exc

    def get_calendar(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
    ) -> tuple[CalendarDayCell, ...]:
        """Build review calendar heatmap with realized PnL, discipline & notes."""
        try:
            return self._get_calendar_impl(
                account_id=account_id,
                start_date=start_date,
                end_date=end_date,
            )
        except AccountPeriodReviewIntegrityError as exc:
            raise AppValidationError(
                str(exc),
                error_code="ACCOUNT_REVIEW_INTEGRITY_INVALID",
                details={"reason": "account_review_integrity_invalid"},
            ) from exc
        except ValueError as exc:
            raise AppValidationError(
                str(exc),
                error_code="REVIEW_COCKPIT_INVALID",
            ) from exc

    def _get_calendar_impl(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
    ) -> tuple[CalendarDayCell, ...]:
        self._validate_date_range(start_date, end_date)
        _account, all_events, _rebuilder = self._resolve_account_stream(account_id)
        effective_visible = dated_business_events(
            all_events, through=end_date.isoformat()
        )
        acct_iids = sorted(
            {
                int(ev.instrument_id)
                for _d, ev in effective_visible
                if ev.instrument_id is not None
            }
        )
        end_res = resolve_instrument_valuations(
            self._lake_query,
            self._reference_store,
            clock=QueryClock.post_close(end_date),
            target_date=end_date,
            instrument_ids=acct_iids,
            include_reference=True,
        )
        trades = self._extract_trade_metrics(
            effective_events=effective_visible,
            start_date=start_date,
            end_date=end_date,
            end_prices=end_res.priced_map,
            end_resolution=end_res,
        )
        fills = [
            CalendarFillInput(
                trade_date=t.exit_date or t.entry_date,
                realized_pnl=t.net_pnl if t.is_closed else 0.0,
                total_pnl=t.net_pnl,
                tags=t.tags,
            )
            for t in trades
            if t.net_pnl is not None
        ]
        target_ids = self._resolve_target_account_ids(account_id)
        plans = [
            CalendarPlanInput(
                observation_date=p.observation_date,
                plan_id=p.plan_id,
            )
            for p in self._plan_reader.list_recent(limit=200)
            if p.account_id in target_ids
            and start_date <= p.observation_date <= end_date
        ]
        reviews: list[CalendarReviewInput] = []
        if self._review_reader is not None:
            for rev in self._review_reader.list_recent(limit=200):
                if rev.account_id not in target_ids:
                    continue
                if rev.end_date < start_date or rev.start_date > end_date:
                    continue
                reviews.append(
                    CalendarReviewInput(
                        review_date=min(rev.end_date, end_date),
                        has_note=True,
                    )
                )
        return compute_pnl_discipline_calendar(
            fills=fills,
            plans=plans,
            reviews=reviews,
            start_date=start_date,
            end_date=end_date,
        )

    @staticmethod
    def _validate_date_range(start_date: date, end_date: date) -> None:
        if start_date <= date.min:
            raise AppQueryError(
                "start_date must be after 0001-01-01",
                code="REVIEW_DATE_RANGE_INVALID",
            )
        if end_date < start_date:
            raise AppQueryError(
                "end_date cannot precede start_date",
                code="REVIEW_DATE_RANGE_INVALID",
            )

    def _resolve_target_account_ids(self, account_id: str) -> set[str]:
        if is_consolidated_manual_account_id(account_id):
            return {
                acct.account_id
                for acct in self._journal.list_accounts()
                if acct.kind is AccountKind.MANUAL
            }
        return {account_id}

    def _resolve_account_stream(
        self,
        account_id: str,
    ) -> tuple[AccountDefinition, tuple[AccountEvent, ...], AccountLedgerRebuilder]:
        if is_consolidated_manual_account_id(account_id):
            manual_accounts = sorted(
                (
                    acct
                    for acct in self._journal.list_accounts()
                    if acct.kind is AccountKind.MANUAL
                ),
                key=lambda a: a.account_id,
            )
            if not manual_accounts:
                raise AppQueryError(
                    "no MANUAL accounts available for ALL_MANUAL review",
                    code="ACCOUNT_NOT_FOUND",
                )
            accounts_map = {a.account_id: a for a in manual_accounts}
            # Preserve journal order within each account. The trading analyses
            # sort effective events only after the ledger has been projected.
            events = [
                ev
                for acct in manual_accounts
                for ev in self._journal.list_events(acct.account_id)
            ]
            virtual = AccountDefinition(
                account_id=CONSOLIDATED_MANUAL_ACCOUNT_ID,
                kind=AccountKind.MANUAL,
                name=CONSOLIDATED_MANUAL_ACCOUNT_NAME,
                opened_at=min(a.opened_at for a in manual_accounts),
                currency="CNY",
            )
            return (
                virtual,
                tuple(events),
                _ConsolidatedManualRebuilder(
                    inner=self._rebuilder, accounts=accounts_map
                ),
            )
        account = self._require_account(account_id)
        return account, tuple(self._journal.list_events(account_id)), self._rebuilder

    def _require_account(self, account_id: str) -> AccountDefinition:
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppQueryError(
                f"account not found: {account_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        return account

    @staticmethod
    def _build_cash_identity(
        *,
        changes: Sequence[CapitalChange],
        conservation: SevenTermEquityConservation,
        daily_valuation_complete: bool = True,
        missing_quote_instruments: tuple[int, ...] = (),
    ) -> tuple[CashIdentitySummary, float]:
        # Compare the independent daily movement stream to the difference
        # between the two cumulative cost replays. Corrections may remove
        # income, fees and taxes booked before the requested period.
        net_capital = sum((c.signed_value for c in changes), Decimal("0"))
        ledger_pnl = (
            conservation.expected_ending_equity
            - conservation.opening_equity
            - conservation.net_external_inflow
        )
        delta = conservation.ending_equity - conservation.opening_equity
        discrepancy = float(delta - net_capital - ledger_pnl)
        cash_reconciled = (
            abs(discrepancy) <= _CASH_RECONCILE_TOL and conservation.cash_reconciled
        )
        open_ok = conservation.opening_valuation_complete
        end_ok = conservation.ending_valuation_complete
        net_inflow = float(net_capital)
        opening_eq_val = float(conservation.opening_equity) if open_ok else None
        ending_eq_val = float(conservation.ending_equity) if end_ok else None
        if open_ok and end_ok:
            net_pnl_val: float | None = round(float(delta - net_capital), 2)
            total_change_val: float | None = round(float(delta), 2)
            disc_val: float | None = round(discrepancy, 4)
            is_zero = abs(float(delta)) < _EPS
            reconciles = cash_reconciled
            nav_basis = float(conservation.opening_equity) + max(net_inflow, 0.0)
        else:
            net_pnl_val = None
            total_change_val = None
            disc_val = None
            is_zero = False
            reconciles = False
            nav_basis = 0.0
        summary = CashIdentitySummary(
            opening_equity=(
                round(opening_eq_val, 2) if opening_eq_val is not None else None
            ),
            net_external_inflow=round(net_inflow, 2),
            net_pnl_after_fees=net_pnl_val,
            ending_equity=(
                round(ending_eq_val, 2) if ending_eq_val is not None else None
            ),
            total_change=total_change_val,
            discrepancy=disc_val,
            reconciles=reconciles,
            is_zero_change=is_zero,
            opening_valuation_complete=open_ok,
            ending_valuation_complete=end_ok,
            daily_valuation_complete=daily_valuation_complete,
            cash_reconciled=cash_reconciled,
            missing_quote_instruments=missing_quote_instruments,
        )
        return summary, nav_basis

    @staticmethod
    def _vwap_by_key(
        buckets: Mapping[tuple[str, int, str], list[tuple[float, float]]],
    ) -> dict[tuple[str, int, str], float]:
        out: dict[tuple[str, int, str], float] = {}
        for key, pairs in buckets.items():
            tot_q = sum(q for _, q in pairs)
            if tot_q > _EPS:
                out[key] = sum(n for n, _ in pairs) / tot_q
        return out

    def _load_paper_fill_reference_map(
        self,
        paper_account_id: str | None,
        start_date: date,
        end_date: date,
    ) -> tuple[dict[tuple[str, int, str], float], dict[tuple[str, int, str], float]]:
        """Map Paper fills by (signal_id, iid, dir) and (trade_date, iid, dir)."""
        if not paper_account_id:
            return {}, {}
        paper_acct = self._journal.get_account(paper_account_id)
        if paper_acct is None or paper_acct.kind is not AccountKind.PAPER:
            return {}, {}
        visible = _events_up_to(
            tuple(self._journal.list_events(paper_account_id)), end_date
        )
        s_iso = start_date.isoformat()
        e_iso = end_date.isoformat()
        sig_notional: dict[tuple[str, int, str], list[tuple[float, float]]] = {}
        day_notional: dict[tuple[str, int, str], list[tuple[float, float]]] = {}
        for day, ev in dated_business_events(visible, through=e_iso):
            et = ev.replacement_event_type or ev.event_type
            if (
                day < s_iso
                or ev.instrument_id is None
                or et not in {AccountEventType.BUY, AccountEventType.SELL}
            ):
                continue
            px, qty = float(ev.price), float(ev.quantity)
            if px <= _EPS or qty <= _EPS:
                continue
            direction = "buy" if et is AccountEventType.BUY else "sell"
            iid = int(ev.instrument_id)
            if ev.signal_id:
                sig_notional.setdefault((ev.signal_id, iid, direction), []).append(
                    (px * qty, qty)
                )
            day_notional.setdefault((day, iid, direction), []).append((px * qty, qty))
        return self._vwap_by_key(sig_notional), self._vwap_by_key(day_notional)

    @staticmethod
    def _build_override_inputs(ctx: _WaterfallInputs) -> list[OverrideTradeInput]:
        override_inputs: list[OverrideTradeInput] = []
        for trade in ctx.trades:
            if trade.signal_id is None:
                if trade.net_pnl is None:
                    continue
                override_inputs.append(
                    OverrideTradeInput(
                        trade_id=trade.trade_id,
                        kind="discretionary",
                        estimated_return_impact=trade.net_pnl / ctx.nav_basis,
                    )
                )
            elif (
                any(is_early_exit_override_tag(tag) for tag in trade.tags)
                and trade.is_closed
                and trade.exit_price is not None
            ):
                end_px_dec = ctx.end_prices.get(InstrumentId(trade.instrument_id))
                if end_px_dec is not None and float(end_px_dec) > _EPS:
                    cf_delta = (
                        (float(trade.exit_price) - float(end_px_dec))
                        * float(trade.quantity)
                        / ctx.nav_basis
                    )
                    override_inputs.append(
                        OverrideTradeInput(
                            trade_id=trade.trade_id,
                            kind="early_exit",
                            estimated_return_impact=cf_delta,
                        )
                    )
        return override_inputs

    def _collect_timing_and_overrides(
        self,
        ctx: _WaterfallInputs,
    ) -> tuple[list[TimingTradeInput], list[OverrideTradeInput]]:
        if ctx.nav_basis <= _EPS:
            return [], []
        paper_by_sig, paper_by_day = self._load_paper_fill_reference_map(
            ctx.paper_account_id, ctx.start_date, ctx.end_date
        )
        timing_inputs: list[TimingTradeInput] = []
        for day, ev in ctx.period_events:
            eff_type = ev.replacement_event_type or ev.event_type
            if (
                eff_type not in {AccountEventType.BUY, AccountEventType.SELL}
                or ev.instrument_id is None
                or ev.signal_id is None
            ):
                continue
            direction: Literal["buy", "sell"] = (
                "buy" if eff_type is AccountEventType.BUY else "sell"
            )
            iid = int(ev.instrument_id)
            paper_px = (
                paper_by_sig.get((ev.signal_id, iid, direction))
                or paper_by_day.get((day, iid, direction))
                or (float(ev.planned_entry) if ev.planned_entry is not None else None)
            )
            if paper_px is None or paper_px <= _EPS:
                continue
            timing_inputs.append(
                TimingTradeInput(
                    trade_id=ev.event_id,
                    instrument_id=iid,
                    direction=direction,
                    paper_reference_price=paper_px,
                    manual_fill_price=float(ev.price),
                    quantity=float(ev.quantity),
                    portfolio_nav_basis=ctx.nav_basis,
                )
            )
        return timing_inputs, self._build_override_inputs(ctx)

    def _resolve_paper_comparator(
        self,
        ctx: _WaterfallInputs,
    ) -> tuple[float | None, str | None]:
        if not ctx.paper_account_id:
            return None, "paper_account_missing"
        if ctx.paper_account_id == ctx.account_id:
            return None, "paper_account_not_independent"
        paper_acct = self._journal.get_account(ctx.paper_account_id)
        if paper_acct is None:
            return None, "paper_account_not_found"
        if paper_acct.kind is not AccountKind.PAPER:
            return None, "paper_account_wrong_kind"
        paper_ret = self._account_period_return(
            ctx.paper_account_id,
            ctx.start_date,
            ctx.end_date,
            ctx.start_prices,
            ctx.end_prices,
        )
        if paper_ret is None:
            return None, "paper_period_return_unavailable"
        return paper_ret, None

    def _resolve_model_comparator(
        self,
        ctx: _WaterfallInputs,
    ) -> tuple[float | None, str, str | None]:
        if not ctx.strategy_id:
            return None, "unavailable", "model_strategy_missing"
        if self._strategy_store is not None and ctx.strategy_spec is None:
            return None, "unavailable", "model_strategy_not_found"
        model_ret, model_basis = compute_rebalancing_model_return(
            signal_store=self._signal_store,
            lake_query=self._lake_query,
            strategy_id=ctx.strategy_id,
            start_date=ctx.start_date,
            end_date=ctx.end_date,
        )
        if model_ret is None:
            return None, model_basis, "model_period_return_unavailable"
        return model_ret, model_basis, None

    def _build_alpha_waterfall(
        self,
        ctx: _WaterfallInputs,
        *,
        opening_valuation_complete: bool = True,
        ending_valuation_complete: bool = True,
    ) -> tuple[ReviewComparability, ExecutionAlphaWaterfall | None]:
        missing: list[str] = []
        if not opening_valuation_complete:
            missing.append("opening_quote_missing")
        if not ending_valuation_complete:
            missing.append("ending_quote_missing")
        manual_ret = ctx.manual_return
        if manual_ret is None:
            missing.append("manual_period_return_unavailable")

        paper_ret, paper_err = self._resolve_paper_comparator(ctx)
        if paper_err is not None:
            missing.append(paper_err)

        model_ret, model_basis, model_err = self._resolve_model_comparator(ctx)
        if model_err is not None:
            missing.append(model_err)

        veto_policy = resolve_veto_policy(ctx.strategy_spec)
        if is_consolidated_manual_account_id(ctx.account_id):
            target_ids = self._resolve_target_account_ids(ctx.account_id)
            all_vetoes = (
                self._veto_store.list_signal_vetoes(
                    start_date=ctx.start_date,
                    end_date=ctx.end_date,
                    strategy_id=ctx.strategy_id,
                    account_id=None,
                    include_unscoped=True,
                    limit=500,
                )
                if self._veto_store is not None
                else []
            )
            veto_rows = [
                row
                for row in all_vetoes
                if row.account_id is None or row.account_id in target_ids
            ]
        else:
            veto_rows = (
                self._veto_store.list_signal_vetoes(
                    start_date=ctx.start_date,
                    end_date=ctx.end_date,
                    strategy_id=ctx.strategy_id,
                    account_id=ctx.account_id,
                    include_unscoped=True,
                )
                if self._veto_store is not None
                else []
            )
        inst_meta = {
            r.instrument_id: r for r in self._reference_store.list_instruments()
        }
        veto_eval = build_veto_counterfactual_inputs(
            veto_rows=veto_rows,
            reference_store=self._reference_store,
            lake_query=self._lake_query,
            end_date=ctx.end_date,
            inst_meta=inst_meta,
            policy=veto_policy,
        )

        if missing or manual_ret is None or paper_ret is None or model_ret is None:
            return (
                ReviewComparability(
                    is_comparable=False,
                    missing_comparators=tuple(missing),
                    model_basis=model_basis,
                    veto_counterfactual_rule=veto_policy.rule_text,
                    veto_total_count=veto_eval.total_count,
                    veto_evaluated_count=veto_eval.evaluated_count,
                    veto_coverage_ratio=veto_eval.coverage_ratio,
                ),
                None,
            )

        timing_inputs, override_inputs = self._collect_timing_and_overrides(ctx)
        waterfall = compute_execution_alpha_waterfall(
            model_return=model_ret,
            paper_return=paper_ret,
            manual_return=manual_ret,
            timing_trades=timing_inputs,
            vetoed_signals=veto_eval.inputs,
            override_trades=override_inputs,
        )
        comparability = ReviewComparability(
            is_comparable=True,
            missing_comparators=(),
            model_basis=model_basis,
            veto_counterfactual_rule=veto_policy.rule_text,
            veto_total_count=veto_eval.total_count,
            veto_evaluated_count=veto_eval.evaluated_count,
            veto_coverage_ratio=veto_eval.coverage_ratio,
        )
        return comparability, waterfall

    def _build_brinson_contributors_and_segments(
        self,
        ctx: _BrinsonInputs,
        *,
        rebuilder: AccountLedgerRebuilder | None = None,
        valuation_series: CalendarCloseSeries | None = None,
    ) -> tuple[
        BrinsonAttributionReport,
        tuple[ContributionItem, ...],
        tuple[SegmentReturnSummary, ...],
        StyleAttributionReport | None,
    ]:
        if (
            not ctx.opening_snap.valuation_complete
            or not ctx.ending_snap.valuation_complete
        ):
            empty_brinson = replace(
                compute_brinson_attribution(()),
                benchmark_index_code=ctx.benchmark_index_code,
                benchmark_caliber="equal_weight_fallback",
                benchmark_fallback_reason="missing_valuation_quotes",
            )
            return empty_brinson, (), (), None
        ind_map = load_industry_map(
            self._lake_query, QueryClock.post_close(ctx.end_date)
        )
        mv_map = load_market_cap_cny_map(
            self._lake_query, QueryClock.post_close(ctx.end_date)
        )
        inst_meta = {
            r.instrument_id: r for r in self._reference_store.list_instruments()
        }
        ending_eq = float(ctx.ending_snap.total_value)
        denom = (
            ctx.nav_basis
            if ctx.nav_basis > _EPS
            else (ending_eq if ending_eq > _EPS else 1.0)
        )
        contrib_inputs: list[ContributionInput] = []
        segment_obs: list[SegmentReturnInput] = []
        for item in instrument_performance(
            ctx.opening_snap, ctx.ending_snap, ctx.movements
        ):
            iid = item.instrument_id
            capital_basis = item.capital
            period_pnl = item.pnl

            ind = ind_map.get(iid, "Unclassified")
            meta = inst_meta.get(iid)
            contrib_inputs.append(
                ContributionInput(
                    instrument_id=iid,
                    ticker=meta.vendor_code if meta is not None else f"{iid:06d}",
                    name=meta.name if meta is not None else f"Instrument-{iid}",
                    industry=ind,
                    pnl_amount=period_pnl,
                    contribution_return=period_pnl / denom,
                )
            )
            if capital_basis <= _EPS:
                # Cash dividends may arrive after disposal. The cash amount
                # contributes, but there was no investment to divide it by.
                continue
            pos_ret = period_pnl / capital_basis
            cap_cny = mv_map.get(iid)
            cap_label = (
                classify_market_cap_cny(cap_cny)
                if cap_cny is not None
                else "未分类市值"
            )
            segment_obs.append(SegmentReturnInput(cap_label, "market_cap", pos_ret))
            segment_obs.append(SegmentReturnInput(ind, "industry", pos_ret))

        assembly_ctx = BrinsonAssemblyContext(
            account=ctx.account,
            visible_events=ctx.visible_events,
            movements=ctx.movements,
            rebuilder=rebuilder or self._rebuilder,
            lake_query=self._lake_query,
            reference_store=self._reference_store,
            start_date=ctx.start_date,
            end_date=ctx.end_date,
            benchmark_index_code=ctx.benchmark_index_code,
            valuation_series=valuation_series,
        )
        brinson_inputs = build_multi_period_brinson_inputs(assembly_ctx)
        raw_brinson = compute_brinson_attribution(brinson_inputs.periods)
        brinson = replace(
            raw_brinson,
            benchmark_index_code=brinson_inputs.benchmark_index_code,
            benchmark_caliber=brinson_inputs.benchmark_caliber,
            benchmark_fallback_reason=brinson_inputs.benchmark_fallback_reason,
        )
        style_periods = build_multi_period_style_attribution_inputs(assembly_ctx)
        style_attribution = (
            compute_style_attribution(style_periods) if style_periods else None
        )
        top_contributors = compute_top_contributors(contrib_inputs, top_n=10)
        segment_returns = compute_segment_returns(segment_obs) if segment_obs else ()
        return brinson, top_contributors, segment_returns, style_attribution

    def _build_plan_deviations(
        self,
        *,
        account_id: str,
        start_date: date,
        end_date: date,
        period_events: tuple[tuple[str, AccountEvent], ...],
    ) -> tuple[PlanDeviationItem, ...]:
        target_ids = self._resolve_target_account_ids(account_id)
        fills: dict[tuple[str, int], list[tuple[str, AccountEvent]]] = {}
        for day, ev in period_events:
            kind = ev.replacement_event_type or ev.event_type
            if ev.instrument_id is not None and kind in (
                AccountEventType.BUY,
                AccountEventType.SELL,
            ):
                fills.setdefault((ev.account_id, int(ev.instrument_id)), []).append(
                    (day, ev)
                )

        items: list[PlanDeviationItem] = []
        inst_meta = {
            r.instrument_id: r for r in self._reference_store.list_instruments()
        }
        for plan in self._plan_reader.list_recent(limit=200):
            if not (start_date <= plan.observation_date <= end_date):
                continue
            # Pure observation plans (account_id is None) are NEVER silently
            # mixed into Paper or Manual account deviation reviews!
            if plan.account_id is None or plan.account_id not in target_ids:
                continue
            # The screener plan has no execution key. Only later trades can
            # supply context, even if an earlier purchase settled after the plan.
            observed = plan.observation_date.isoformat()
            for note in plan.candidate_notes:
                iid = int(note.instrument_id)
                matched = [
                    ev
                    for day, ev in fills.get((plan.account_id, iid), ())
                    if day > observed
                ]
                if not matched:
                    status: Literal[
                        "confirmed_deviation", "waiting_as_planned", "unlinked_record"
                    ] = "unlinked_record"
                    note_txt = "本期计划日后未见该标的买卖。无法判断是否执行"
                else:
                    has_violation = any(
                        is_discipline_violation_tag(t)
                        for ev in matched
                        for t in ev.tags
                    )
                    status = (
                        "confirmed_deviation" if has_violation else "waiting_as_planned"
                    )
                    note_txt = (
                        "同标的成交带有违纪标签。请核实是否涉及本计划"
                        if has_violation
                        else "同标的成交未见违纪标签。执行关系待核"
                    )
                meta = inst_meta.get(iid)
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
                        ticker=meta.vendor_code if meta is not None else None,
                        instrument_name=meta.name if meta is not None else None,
                    )
                )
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
        trade_id: str,
        iid: int,
        lot: _OpenLot,
        exit_ev: AccountEvent,
        matched_qty: Decimal,
        exit_date: date,
        meta: InstrumentMasterRow | None,
    ) -> TradeReplayInput:
        entry_ev = lot.event
        entry_ratio = (
            float(matched_qty / lot.original_qty) if lot.original_qty > 0 else 1.0
        )
        exit_ratio = (
            float(matched_qty / exit_ev.quantity) if exit_ev.quantity > 0 else 1.0
        )
        raw_risk = (
            float(entry_ev.risk_1r) * entry_ratio
            if entry_ev.risk_1r is not None
            else (
                float(exit_ev.risk_1r) * exit_ratio
                if exit_ev.risk_1r is not None
                else None
            )
        )
        return TradeReplayInput(
            trade_id=trade_id,
            instrument_id=iid,
            ticker=meta.vendor_code if meta is not None else f"{iid:06d}",
            name=meta.name if meta is not None else f"Instrument-{iid}",
            entry_date=lot.entry_day,
            entry_price=float(entry_ev.price),
            exit_date=exit_date,
            exit_price=float(exit_ev.price),
            quantity=float(matched_qty),
            fees=float(entry_ev.fees) * entry_ratio + float(exit_ev.fees) * exit_ratio,
            tax=float(entry_ev.tax) * entry_ratio + float(exit_ev.tax) * exit_ratio,
            risk_1r=raw_risk,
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
            note=(exit_ev.note.strip() or entry_ev.note.strip()),
        )

    @staticmethod
    def _build_open_replay_input(
        *,
        iid: int,
        lot: _OpenLot,
        entry_date: date,
        mtm_price: float,
        meta: InstrumentMasterRow | None,
        mtm_valuation_complete: bool = True,
        mtm_quote_date: date | None = None,
        mtm_reference_price: float | None = None,
        mtm_reference_quote_date: date | None = None,
    ) -> TradeReplayInput:
        entry_ev = lot.event
        rem_ratio = (
            float(lot.remaining_qty / lot.original_qty) if lot.original_qty > 0 else 1.0
        )
        return TradeReplayInput(
            trade_id=entry_ev.event_id,
            instrument_id=iid,
            ticker=meta.vendor_code if meta is not None else f"{iid:06d}",
            name=meta.name if meta is not None else f"Instrument-{iid}",
            entry_date=entry_date,
            entry_price=float(entry_ev.price),
            exit_date=None,
            exit_price=mtm_price,
            quantity=float(lot.remaining_qty),
            fees=float(entry_ev.fees) * rem_ratio,
            tax=float(entry_ev.tax) * rem_ratio,
            risk_1r=(
                float(entry_ev.risk_1r) * rem_ratio
                if entry_ev.risk_1r is not None
                else None
            ),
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
            note=entry_ev.note.strip(),
            mtm_valuation_complete=mtm_valuation_complete,
            mtm_quote_date=mtm_quote_date,
            mtm_reference_price=mtm_reference_price,
            mtm_reference_quote_date=mtm_reference_quote_date,
        )

    @classmethod
    def _consume_sell_fifo(
        cls,
        *,
        iid: int,
        sell_ev: AccountEvent,
        sell_date: date,
        lots: list[_OpenLot],
        meta: InstrumentMasterRow | None,
        emit: bool,
    ) -> list[TradeReplayInput]:
        out: list[TradeReplayInput] = []
        sell_rem = sell_ev.quantity
        leg_idx = 0
        while sell_rem > Decimal("0") and lots:
            lot = lots[0]
            matched = min(sell_rem, lot.remaining_qty)
            lot.remaining_qty -= matched
            sell_rem -= matched
            if emit and matched > Decimal("0"):
                tid = (
                    sell_ev.event_id
                    if leg_idx == 0 and sell_rem == Decimal("0")
                    else f"{sell_ev.event_id}#lot{leg_idx}"
                )
                out.append(
                    cls._build_closed_replay_input(
                        trade_id=tid,
                        iid=iid,
                        lot=lot,
                        exit_ev=sell_ev,
                        matched_qty=matched,
                        exit_date=sell_date,
                        meta=meta,
                    )
                )
                leg_idx += 1
            if lot.remaining_qty <= Decimal("0"):
                lots.pop(0)
        return out

    @classmethod
    def _collect_open_replay_inputs(
        cls,
        *,
        open_lots: dict[tuple[str, int], list[_OpenLot]],
        inst_meta: dict[int, InstrumentMasterRow],
        start_date: date,
        end_date: date,
        end_prices: dict[InstrumentId, Decimal],
        end_resolution: ValuationResolution | None = None,
    ) -> list[TradeReplayInput]:
        out: list[TradeReplayInput] = []
        for (_acct_id, iid), lots in sorted(open_lots.items()):
            meta = inst_meta.get(iid)
            mark = end_resolution.marks.get(iid) if end_resolution is not None else None
            px_dec = (
                mark.valued_price
                if mark is not None
                else end_prices.get(InstrumentId(iid))
            )
            has_valid = px_dec is not None
            for lot in lots:
                if lot.remaining_qty <= Decimal("0"):
                    continue
                ent_d = lot.entry_day
                if not (start_date <= ent_d <= end_date):
                    continue
                out.append(
                    cls._build_open_replay_input(
                        iid=iid,
                        lot=lot,
                        entry_date=ent_d,
                        mtm_price=(
                            float(px_dec) if has_valid and px_dec is not None else 0.0
                        ),
                        meta=meta,
                        mtm_valuation_complete=has_valid,
                        mtm_quote_date=(
                            mark.quote_date
                            if (mark is not None and has_valid)
                            else None
                        ),
                        mtm_reference_price=(
                            float(mark.reference_price)
                            if (
                                mark is not None
                                and not has_valid
                                and mark.reference_price is not None
                            )
                            else None
                        ),
                        mtm_reference_quote_date=(
                            mark.reference_quote_date
                            if (mark is not None and not has_valid)
                            else None
                        ),
                    )
                )
        return out

    def _extract_trade_metrics(
        self,
        *,
        effective_events: tuple[tuple[str, AccountEvent], ...],
        start_date: date,
        end_date: date,
        end_prices: dict[InstrumentId, Decimal],
        end_resolution: ValuationResolution | None = None,
    ) -> tuple[TradeReplayMetrics, ...]:
        inst_meta = {
            r.instrument_id: r for r in self._reference_store.list_instruments()
        }
        # Key FIFO open lots by (account_id, instrument_id) so ALL_MANUAL never
        # cross-matches sells in Manual-B against opening lots in Manual-A.
        open_lots: dict[tuple[str, int], list[_OpenLot]] = {}
        replay_inputs: list[TradeReplayInput] = []

        for day, ev in effective_events:
            if ev.instrument_id is None:
                continue
            ev_date = date.fromisoformat(day)
            if ev_date > end_date:
                continue
            iid = int(ev.instrument_id)
            lot_key = (ev.account_id, iid)
            eff_type = ev.replacement_event_type or ev.event_type
            if eff_type in {
                AccountEventType.BUY,
                AccountEventType.OPENING_POSITION,
                AccountEventType.TRANSFER_IN,
            }:
                if ev.quantity > Decimal("0"):
                    open_lots.setdefault(lot_key, []).append(
                        _OpenLot(
                            event=ev,
                            entry_day=ev_date,
                            remaining_qty=ev.quantity,
                            original_qty=ev.quantity,
                        )
                    )
            elif eff_type is AccountEventType.SELL:
                replay_inputs.extend(
                    self._consume_sell_fifo(
                        iid=iid,
                        sell_ev=ev,
                        sell_date=ev_date,
                        lots=open_lots.get(lot_key, []),
                        meta=inst_meta.get(iid),
                        emit=(start_date <= ev_date <= end_date),
                    )
                )
            elif eff_type is AccountEventType.TRANSFER_OUT:
                # Security transfer-out removes FIFO lots without realizing trade PnL.
                self._consume_sell_fifo(
                    iid=iid,
                    sell_ev=ev,
                    sell_date=ev_date,
                    lots=open_lots.get(lot_key, []),
                    meta=inst_meta.get(iid),
                    emit=False,
                )

        replay_inputs.extend(
            self._collect_open_replay_inputs(
                open_lots=open_lots,
                inst_meta=inst_meta,
                start_date=start_date,
                end_date=end_date,
                end_prices=end_prices,
                end_resolution=end_resolution,
            )
        )

        # Precompute earliest entry_date per instrument so bars_cache never truncates.
        min_entry_by_iid: dict[int, date] = {}
        for inp in replay_inputs:
            prev = min_entry_by_iid.get(inp.instrument_id)
            min_entry_by_iid[inp.instrument_id] = (
                min(prev, inp.entry_date) if prev is not None else inp.entry_date
            )

        bars_cache: dict[int, tuple[OhlcBar, ...]] = {
            iid: self._load_ohlc_bars(iid, min_d, end_date)
            for iid, min_d in min_entry_by_iid.items()
        }
        return tuple(
            compute_trade_replay_metrics(
                inp,
                bars_cache[inp.instrument_id],
                as_of_date=end_date,
            )
            for inp in replay_inputs
        )

    def _account_period_return(
        self,
        account_id: str | None,
        start_date: date,
        end_date: date,
        start_prices: dict[InstrumentId, Decimal],
        end_prices: dict[InstrumentId, Decimal],
    ) -> float | None:
        account = self._journal.get_account(account_id) if account_id else None
        if account is None or not account_id:
            return None
        events = tuple(self._journal.list_events(account_id))
        visible = _events_up_to(events, end_date) if events else ()
        if not visible:
            return None
        prior_day = start_date - timedelta(days=1)
        acct_iids = sorted(
            {int(ev.instrument_id) for ev in visible if ev.instrument_id is not None}
        )
        val_series = load_calendar_close_series(
            self._lake_query,
            self._reference_store,
            clock=QueryClock.post_close(end_date),
            start_date=prior_day,
            end_date=end_date,
            instrument_ids=acct_iids,
        )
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
        changes = ledger_capital_changes(
            visible, start=start_date.isoformat(), end=end_date.isoformat()
        )
        period_res = self._period_returns(
            account=account,
            rebuilder=self._rebuilder,
            visible=visible,
            start_date=start_date,
            end_date=end_date,
            opening=open_snap,
            ending=end_snap,
            changes=changes,
            valuation_series=val_series,
        )
        summary, nav_basis = self._build_cash_identity(
            changes=changes,
            conservation=reconcile_equity_snapshots(
                events=visible, open_snap=open_snap, end_snap=end_snap
            ),
            daily_valuation_complete=period_res.daily_valuation_complete,
        )
        return _comparison_return(period_res.twr_rate, summary, nav_basis)

    def _load_ohlc_bars(
        self,
        instrument_id: int,
        start_date: date,
        end_date: date,
    ) -> tuple[OhlcBar, ...]:
        clock = QueryClock.post_close(end_date)
        for dataset in ("eq_bar_daily", "etf_bar_daily"):
            df = self._lake_query.query(
                dataset,
                clock=clock,
                start_date=start_date,
                end_date=end_date,
                instrument_ids=[instrument_id],
            )
            if df.is_empty():
                continue
            ordered = df.sort("trade_date")
            bars: list[OhlcBar] = []
            for r in ordered.iter_rows(named=True):
                td = r["trade_date"]
                parsed_d = td if isinstance(td, date) else date.fromisoformat(str(td))
                c = float(r.get("close") or 0.0)
                o = float(r.get("open") or c)
                bars.append(
                    OhlcBar(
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


def _events_up_to(
    events: tuple[AccountEvent, ...],
    end_date: date,
) -> tuple[AccountEvent, ...]:
    cutoff = end_date.isoformat()
    return tuple(e for e in events if e.trade_date <= cutoff)


def _comparison_return(
    twr: float | None,
    summary: CashIdentitySummary,
    basis: float,
) -> float | None:
    """
    Allow the existing NAV-based alpha comparison only on reconciled P&L.

    In-kind transfers cannot support a timed TWR. The separate headline TWR
    remains absent in that case, even if the waterfall can compare net P&L.
    """
    if twr is not None:
        return twr
    if basis <= _EPS or not summary.reconciles or summary.net_pnl_after_fees is None:
        return None
    return summary.net_pnl_after_fees / basis
