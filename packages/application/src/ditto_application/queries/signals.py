"""Read-only queries for today's active strategy signals, 1R sizing, and vetoes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Literal

from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    LakeCatalogStore,
)
from ditto_data.lake.lineage import (
    DataLineageSummary,
    build_dataset_lineage_summary,
    expand_dataset_hard_dependencies,
    merge_data_lineage_summaries,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import load_industry_map
from ditto_execution.signal_vetoes import SignalVetoRow, SignalVetoStorePort
from ditto_features.panel.strategy_dependencies import (
    extract_strategy_ast_datasets,
)
from ditto_kernel.microstructure import (
    InstrumentMicrostructure,
    resolve_instrument_microstructure,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_portfolio.account_projection import AccountLedgerRebuilder
from ditto_portfolio.position_sizing import (
    HoldingIndustryExposure,
    PositionSizingError,
    PreTrade1RRequest,
    PreTrade1RResult,
    calculate_pre_trade_1r,
)
from ditto_strategy.specs.models import StrategySpec
from ditto_strategy.specs.store import (
    EodDataLineageSummary,
    EodSignalPackage,
    EodSignalStorePort,
    StrategySpecStorePort,
)

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.published_valuation import (
    resolve_calendar_valuation_date,
    resolve_instrument_valuations,
)

__all__ = [
    "SignalsQueryFacade",
    "Size1RQueryRequest",
    "StrategyDataLineageView",
    "TodaySignalRow",
    "TodaySignalsView",
]


@dataclass(frozen=True, slots=True)
class TodaySignalRow:
    """One active target signal enriched with holding diff, minefields, & veto."""

    signal_id: str
    strategy_id: str
    strategy_name: str
    signal_date: date
    intended_trade_date: date
    instrument_id: int
    ticker: str
    name: str
    direction: Literal["buy", "sell", "hold"]
    target_weight: float
    manual_current_weight: float
    paper_current_weight: float
    weight_delta_vs_manual: float
    score: float
    rank: int
    reference_price: float
    industry: str
    is_one_word_limit: bool
    is_suspended: bool
    has_recent_unlock_30d: bool
    is_vetoed: bool
    price_increment: float | None = None
    manual_industry_weight: float | None = None
    asset_class: str | None = None
    min_buy_qty: int | None = None
    buy_step_qty: int | None = None
    basis_close_date: date | None = None
    veto_reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class StrategyDataLineageView:
    """Per-strategy AST-scoped data credibility summary for `/portfolio/signals`."""

    strategy_id: str
    strategy_name: str
    summary: DataLineageSummary


@dataclass(frozen=True, slots=True)
class TodaySignalsView:
    """Active strategy targets vs Paper/Manual holdings on ``signal_date``."""

    signal_date: date
    active_strategy_count: int
    signals: tuple[TodaySignalRow, ...]
    veto_count: int
    has_package: bool = False
    lake_generation_id: int | None = None
    data_lineage_summary: DataLineageSummary | None = None
    strategy_lineage_summaries: tuple[StrategyDataLineageView, ...] = ()


@dataclass(frozen=True, slots=True)
class Size1RQueryRequest:
    """Request to compute pre-trade 1R position size enriched with live holdings."""

    total_capital: Decimal
    risk_pct: Decimal
    entry_price: Decimal
    stop_price: Decimal
    instrument_id: int | None = None
    instrument_code: str = ""
    board: str | None = None
    target_price: Decimal | None = None
    available_cash: Decimal | None = None
    max_position_weight: Decimal = Decimal("1.0")
    account_id: str | None = None
    as_of_date: date | None = None
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"


class SignalsQueryFacade:
    """Read-only service for `/api/v1/portfolio/signals/*` queries."""

    def __init__(
        self,
        *,
        strategy_store: StrategySpecStorePort,
        signal_store: EodSignalStorePort,
        reference_store: ReferenceReaderPort,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        veto_store: SignalVetoStorePort | None = None,
        catalog_store: LakeCatalogStore | None = None,
    ) -> None:
        self._strategy_store = strategy_store
        self._signal_store = signal_store
        self._reference_store = reference_store
        self._veto_store: SignalVetoStorePort | None = veto_store
        self._journal = account_journal
        self._lake_query = lake_query
        self._catalog_store = catalog_store
        self._rebuilder = AccountLedgerRebuilder()

    def get_today_signals(
        self,
        *,
        signal_date: date,
        valuation_clock: QueryClock | None = None,
        is_latest_visible: bool = False,
        manual_account_id: str | None = None,
        paper_account_id: str | None = None,
        strategy_id: str | None = None,
    ) -> TodaySignalsView:
        """Return active targets vs Paper/Manual holdings with minefield flags."""
        generation = self._lake_query.latest_generation_id()
        clock = valuation_clock or QueryClock.post_close(signal_date)
        if signal_date > clock.as_of_date:
            return TodaySignalsView(
                signal_date=signal_date,
                active_strategy_count=0,
                signals=(),
                veto_count=0,
                lake_generation_id=generation,
            )
        active_specs = self._strategy_store.list_active()
        packages = self._signal_store.list_by_date(
            signal_date,
            strategy_id=strategy_id,
        )
        pre_open = clock.phase == "PRE_OPEN" and signal_date == clock.as_of_date
        if pre_open:
            # Same-day packages must prove their inputs predate the open.
            packages = tuple(
                p
                for p in packages
                if p.intended_trade_date <= signal_date
                and p.data_lineage_summary is not None
                and p.data_lineage_summary.aligned_business_date is not None
                and p.data_lineage_summary.aligned_business_date < signal_date
            )
        # Only the Today queue opts in. A package with zero items closes the day.
        if is_latest_visible and not packages:
            prior = self._signal_store.previous_package_date(
                signal_date, strategy_id=strategy_id
            )
            if prior is not None:
                signal_date = prior
                packages = self._signal_store.list_by_date(
                    prior, strategy_id=strategy_id
                )
                pre_open = False
        vetoes = (
            self._veto_store.list_signal_vetoes(
                start_date=signal_date,
                end_date=signal_date,
                strategy_id=strategy_id,
                account_id=manual_account_id,
                include_unscoped=(manual_account_id is None),
            )
            if self._veto_store is not None and not pre_open
            else []
        )
        veto_by_key = {(v.signal_id, v.instrument_id): v for v in vetoes}

        manual_weights, marked = self._account_weights(manual_account_id, clock)
        paper_weights, _ = self._account_weights(paper_account_id, clock)
        industries = (
            load_industry_map(self._lake_query, clock) if marked and packages else {}
        )
        # Count the actual positions once, including names that have no signal.
        exposure: dict[str, float] = {}
        for iid, weight in manual_weights.items():
            held = self._reference_store.get_instrument(iid)
            if held is not None and held.asset_class != "stock":
                continue
            sector = industries.get(iid)
            if not sector or sector == "Unclassified":
                marked = False
                break
            exposure[sector] = exposure.get(sector, 0.0) + weight
        terms: dict[int, InstrumentMicrostructure | None] = {}
        rows: list[TodaySignalRow] = []
        for pkg in packages:
            for item in pkg.items:
                if item.instrument_id not in terms:
                    master = self._reference_store.get_instrument(item.instrument_id)
                    terms[item.instrument_id] = (
                        resolve_instrument_microstructure(
                            asset_class=master.asset_class,
                            board=master.board,
                            ticker=master.ticker,
                            exchange=master.exchange,
                            etf_category=master.etf_category,
                            settlement_days=master.settlement_cycle,
                        )
                        if master
                        else None
                    )
                micro = terms[item.instrument_id]
                industry = industries.get(item.instrument_id)
                if industry == "Unclassified":
                    industry = None
                weight = (
                    exposure.get(industry, 0.0)
                    if marked and industry and micro and micro.asset_class == "stock"
                    else None
                )
                veto = veto_by_key.get((item.signal_id, item.instrument_id))
                m_w = manual_weights.get(item.instrument_id, 0.0)
                p_w = paper_weights.get(item.instrument_id, 0.0)
                rows.append(
                    TodaySignalRow(
                        signal_id=item.signal_id,
                        strategy_id=pkg.strategy_id,
                        strategy_name=pkg.strategy_name,
                        signal_date=pkg.signal_date,
                        basis_close_date=(
                            pkg.data_lineage_summary.aligned_business_date
                            if pkg.data_lineage_summary
                            and pkg.data_lineage_summary.aligned_business_date
                            else pkg.signal_date
                            if pkg.intended_trade_date > pkg.signal_date
                            else None
                        ),
                        intended_trade_date=pkg.intended_trade_date,
                        instrument_id=item.instrument_id,
                        ticker=item.ticker,
                        name=item.name,
                        direction=item.direction,
                        target_weight=item.target_weight,
                        manual_current_weight=m_w,
                        paper_current_weight=p_w,
                        weight_delta_vs_manual=round(item.target_weight - m_w, 6),
                        score=item.score,
                        rank=item.rank,
                        reference_price=item.reference_price,
                        price_increment=float(micro.price_increment) if micro else None,
                        min_buy_qty=micro.min_buy_qty if micro else None,
                        buy_step_qty=micro.buy_step_qty if micro else None,
                        asset_class=micro.asset_class if micro else None,
                        manual_industry_weight=weight,
                        industry=industry or item.industry,
                        is_one_word_limit=item.is_one_word_limit,
                        is_suspended=item.is_suspended,
                        has_recent_unlock_30d=item.has_recent_unlock_30d,
                        is_vetoed=veto is not None,
                        veto_reason_code=(
                            veto.veto_reason_code if veto is not None else None
                        ),
                    )
                )

        lineage_summary, per_strategy_lineages = (
            (None, ())
            if pre_open and not packages
            else self._build_lineage_summaries(
                signal_date=signal_date,
                active_specs=active_specs,
                packages=packages,
                strategy_id=strategy_id,
            )
        )
        return TodaySignalsView(
            lake_generation_id=require_lake_generation(
                self._lake_query.latest_generation_id(), generation
            ),
            signal_date=signal_date,
            active_strategy_count=len(active_specs),
            signals=tuple(rows),
            veto_count=len(vetoes),
            has_package=bool(packages),
            data_lineage_summary=lineage_summary,
            strategy_lineage_summaries=per_strategy_lineages,
        )

    @staticmethod
    def _eod_lineage_to_summary(
        snap: EodDataLineageSummary,
    ) -> DataLineageSummary:
        return DataLineageSummary(
            aligned_business_date=snap.aligned_business_date,
            max_lake_generation_id=snap.max_lake_generation_id,
            referenced_dataset_count=snap.referenced_dataset_count,
            authority_tiers=snap.authority_tiers,
            emergency_provenance_datasets=snap.emergency_provenance_datasets,
            emergency_provenance_sources=snap.emergency_provenance_sources,
            degraded_datasets=snap.degraded_datasets,
            has_core_degradation=snap.has_core_degradation,
            macro_carry_forward_days=snap.macro_carry_forward_days,
        )

    def _resolve_spec_for_package(self, pkg: EodSignalPackage) -> StrategySpec | None:
        return (
            self._strategy_store.get_by_spec_hash(pkg.strategy_id, pkg.spec_hash)
            or self._strategy_store.get_version(pkg.strategy_id, pkg.strategy_version)
            or self._strategy_store.get(pkg.strategy_id)
        )

    def _collect_lineage_entries(
        self,
        *,
        active_specs: tuple[StrategySpec, ...],
        packages: tuple[EodSignalPackage, ...],
        strategy_id: str | None,
    ) -> list[tuple[str, str, StrategySpec | None, EodSignalPackage | None]]:
        # list_by_date orders by strategy_version DESC; keep first (latest) per sid.
        pkg_by_sid: dict[str, EodSignalPackage] = {}
        for pkg in packages:
            pkg_by_sid.setdefault(pkg.strategy_id, pkg)

        entries: list[
            tuple[str, str, StrategySpec | None, EodSignalPackage | None]
        ] = []
        seen_sids: set[str] = set()
        for sid, pkg in pkg_by_sid.items():
            if strategy_id is not None and sid != strategy_id:
                continue
            seen_sids.add(sid)
            entries.append(
                (sid, pkg.strategy_name, self._resolve_spec_for_package(pkg), pkg)
            )
        for spec in active_specs:
            if (strategy_id is not None and spec.strategy_id != strategy_id) or (
                spec.strategy_id in seen_sids
            ):
                continue
            seen_sids.add(spec.strategy_id)
            entries.append((spec.strategy_id, spec.name, spec, None))
        if not entries and strategy_id is not None:
            fallback_spec = self._strategy_store.get(strategy_id)
            if fallback_spec is not None:
                entries.append(
                    (fallback_spec.strategy_id, fallback_spec.name, fallback_spec, None)
                )
        return entries

    def _compute_entry_lineage(
        self,
        *,
        signal_date: date,
        req: tuple[str, ...],
        pkg: EodSignalPackage | None,
        watermarks: dict[str, DatasetWatermarkRow],
    ) -> DataLineageSummary | None:
        if pkg is not None and pkg.data_lineage_summary is not None:
            snap = self._eod_lineage_to_summary(pkg.data_lineage_summary)
            same_day_live = (
                bool(req)
                and all(
                    (wm := watermarks.get(ds)) is not None
                    and wm.latest_business_date is not None
                    and wm.latest_business_date <= signal_date
                    for ds in req
                )
                and any(
                    (wm := watermarks.get(ds)) is not None
                    and wm.lake_generation_id > snap.max_lake_generation_id
                    for ds in req
                )
            )
            if not same_day_live:
                return snap
        if not req:
            return None
        return build_dataset_lineage_summary(
            req,
            watermarks,
            as_of_date=signal_date,
            extra_degraded_datasets=pkg.degraded_datasets if pkg is not None else (),
            extra_provenance=pkg.data_provenance if pkg is not None else (),
            clamp_future_watermarks=True,
        )

    def _build_lineage_summaries(
        self,
        *,
        signal_date: date,
        active_specs: tuple[StrategySpec, ...],
        packages: tuple[EodSignalPackage, ...],
        strategy_id: str | None,
    ) -> tuple[DataLineageSummary | None, tuple[StrategyDataLineageView, ...]]:
        if self._catalog_store is None:
            return None, ()
        entries = self._collect_lineage_entries(
            active_specs=active_specs,
            packages=packages,
            strategy_id=strategy_id,
        )
        if not entries:
            return None, ()

        watermarks = {
            wm.dataset_key: wm for wm in self._catalog_store.list_watermarks()
        }
        per_strategy: list[StrategyDataLineageView] = []
        all_req_datasets: set[str] = set()
        for sid, sname, spec, pkg in entries:
            req = (
                expand_dataset_hard_dependencies(
                    tuple(sorted(extract_strategy_ast_datasets(spec)))
                )
                if spec is not None
                else ()
            )
            all_req_datasets.update(req)
            summary = self._compute_entry_lineage(
                signal_date=signal_date,
                req=req,
                pkg=pkg,
                watermarks=watermarks,
            )
            if summary is not None:
                per_strategy.append(
                    StrategyDataLineageView(
                        strategy_id=sid,
                        strategy_name=sname,
                        summary=summary,
                    )
                )

        aggregate = merge_data_lineage_summaries(
            [entry.summary for entry in per_strategy],
            referenced_dataset_count=(
                len(all_req_datasets) if all_req_datasets else None
            ),
        )
        return aggregate, tuple(per_strategy)

    def _resolve_sizing_instrument(
        self,
        request: Size1RQueryRequest,
        ind_map: dict[int, str],
    ) -> tuple[str, str | None, str, str]:
        code = request.instrument_code
        board = request.board
        industry = "Unclassified"
        asset_class = "stock"
        if request.instrument_id is None:
            return code, board, industry, asset_class
        meta = next(
            (
                r
                for r in self._reference_store.list_instruments()
                if r.instrument_id == request.instrument_id
            ),
            None,
        )
        if meta is not None:
            if not code:
                code = meta.vendor_code
            if board is None:
                board = meta.board
            asset_class = meta.asset_class
        industry = ind_map.get(request.instrument_id, "Unclassified")
        return code, board, industry, asset_class

    def size_pre_trade_1r(self, request: Size1RQueryRequest) -> PreTrade1RResult:
        """Compute pre-trade 1R sizing enriched with holdings & SW L1 industry."""
        ind_map = (
            load_industry_map(
                self._lake_query,
                QueryClock(as_of_date=request.as_of_date, phase=request.phase),
            )
            if request.as_of_date is not None
            else {}
        )
        code, board, industry, asset_class = self._resolve_sizing_instrument(
            request, ind_map
        )

        holdings: list[HoldingIndustryExposure] = []
        avail_cash = request.available_cash
        total_capital = request.total_capital
        if request.account_id is not None and request.account_id.strip():
            if request.as_of_date is None:
                raise AppQueryError(
                    "as_of_date is required when account_id is specified",
                    code="SIZE_1R_INVALID",
                )
            acct_id = request.account_id.strip()
            account = self._journal.get_account(acct_id)
            if account is None:
                raise AppQueryError(
                    f"account not found: {acct_id}",
                    code="ACCOUNT_NOT_FOUND",
                )
            cutoff_iso = request.as_of_date.isoformat()
            events = tuple(
                ev
                for ev in self._journal.list_events(account.account_id)
                if (
                    ev.trade_date < cutoff_iso
                    if request.phase == "PRE_OPEN"
                    else ev.trade_date <= cutoff_iso
                )
            )
            clock = QueryClock(as_of_date=request.as_of_date, phase=request.phase)
            base_snap = self._rebuilder.rebuild(
                account=account,
                events=events,
                as_of=cutoff_iso,
                valuation_prices={},
            )
            held_iids = sorted({int(p.instrument_id) for p in base_snap.positions})
            val_date = resolve_calendar_valuation_date(self._reference_store, clock)
            val_prices = (
                resolve_instrument_valuations(
                    self._lake_query,
                    self._reference_store,
                    clock=clock,
                    target_date=val_date,
                    instrument_ids=held_iids,
                    include_reference=False,
                ).priced_map
                if (held_iids and val_date is not None)
                else {}
            )
            snap = self._rebuilder.rebuild(
                account=account,
                events=events,
                as_of=cutoff_iso,
                valuation_prices=val_prices,
            )
            ledger_cash = snap.cash.available.quantize(Decimal("0.01"))
            ledger_equity = snap.total_value.quantize(Decimal("0.01"))
            if (
                avail_cash is not None
                and avail_cash.quantize(Decimal("0.01")) != ledger_cash
            ):
                raise AppQueryError(
                    "client available_cash conflicts with server ledger cash",
                    code="ACCOUNT_BASE_OVERRIDE_FORBIDDEN",
                )
            if ledger_equity <= Decimal("0.00"):
                raise AppQueryError(
                    "account equity must be positive for 1R sizing",
                    code="ACCOUNT_UNFUNDED",
                )
            if request.total_capital.quantize(Decimal("0.01")) != ledger_equity:
                raise AppQueryError(
                    "total_capital conflicts with server ledger equity",
                    code="ACCOUNT_BASE_OVERRIDE_FORBIDDEN",
                )
            total_capital = ledger_equity
            avail_cash = ledger_cash
            for pos in snap.positions:
                holdings.append(
                    HoldingIndustryExposure(
                        instrument_id=int(pos.instrument_id),
                        market_value=pos.market_value,
                        industry=ind_map.get(int(pos.instrument_id), "Unclassified"),
                    )
                )

        try:
            return calculate_pre_trade_1r(
                PreTrade1RRequest(
                    total_capital=total_capital,
                    risk_pct=request.risk_pct,
                    entry_price=request.entry_price,
                    stop_price=request.stop_price,
                    instrument_code=code,
                    board=board,
                    asset_class=asset_class,
                    target_price=request.target_price,
                    available_cash=avail_cash,
                    max_position_weight=request.max_position_weight,
                    instrument_industry=industry,
                    current_holdings=tuple(holdings),
                )
            )
        except PositionSizingError as exc:
            raise AppQueryError(str(exc), code="SIZE_1R_INVALID") from exc

    def list_vetoes(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        strategy_id: str | None = None,
        account_id: str | None = None,
        limit: int = 200,
    ) -> tuple[SignalVetoRow, ...]:
        """List persisted PA/ICT/Wyckoff signal vetoes."""
        if self._veto_store is None:
            return ()
        return tuple(
            self._veto_store.list_signal_vetoes(
                start_date=start_date,
                end_date=end_date,
                strategy_id=strategy_id,
                account_id=account_id,
                limit=limit,
            )
        )

    def _account_weights(
        self,
        account_id: str | None,
        clock: QueryClock,
    ) -> tuple[dict[int, float], bool]:
        if not account_id:
            return {}, False
        account = self._journal.get_account(account_id)
        if account is None:
            return {}, False
        events = self._journal.list_events(account_id)
        if not events:
            return {}, False
        as_of = (
            clock.as_of_date - timedelta(days=1)
            if clock.phase == "PRE_OPEN"
            else clock.as_of_date
        )
        base_snap = self._rebuilder.rebuild(
            account=account,
            events=events,
            as_of=as_of.isoformat(),
            valuation_prices={},
        )
        held_iids = sorted({int(p.instrument_id) for p in base_snap.positions})
        val_date = resolve_calendar_valuation_date(self._reference_store, clock)
        val_prices = (
            resolve_instrument_valuations(
                self._lake_query,
                self._reference_store,
                clock=clock,
                target_date=val_date,
                instrument_ids=held_iids,
                include_reference=False,
            ).priced_map
            if (held_iids and val_date is not None)
            else {}
        )
        snap = self._rebuilder.rebuild(
            account=account,
            events=events,
            as_of=as_of.isoformat(),
            valuation_prices=val_prices,
        )
        total = float(snap.total_value)
        if total <= 0.0:
            return {}, False
        return {
            int(p.instrument_id): round(float(p.market_value) / total, 6)
            for p in snap.positions
        }, snap.valuation_complete
