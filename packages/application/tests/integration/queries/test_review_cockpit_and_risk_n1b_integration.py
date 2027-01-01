"""Integration & PIT regressions for Stage N1B Part 2 Review Cockpit & Risk."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from ditto_analysis.research.plans import NextDayPlan, PlanCandidateNote
from ditto_application.queries.portfolio_risk import (
    PortfolioRiskOverviewQueryService,
)
from ditto_application.queries.review_cockpit import (
    ReviewCockpitQueryService,
    ReviewCockpitReaders,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.signal_vetoes import SignalVetoInput
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore
from ditto_features.panel.pipeline import FactorEvaluationRequest
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow
from ditto_platform.foundation import SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RebalanceFreqV3,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)

_NOW = datetime(2026, 3, 20, 16, 0, tzinfo=UTC)


@dataclass(frozen=True)
class _FakeIcPoint:
    trade_date: str
    ic: float


@dataclass(frozen=True)
class _FakeDiag:
    ic_series: tuple[_FakeIcPoint, ...]


@dataclass(frozen=True)
class _FakeEvalOut:
    diagnostics: _FakeDiag


class _MemPlanReader:
    def __init__(self, plans: tuple[NextDayPlan, ...] = ()) -> None:
        self._plans = plans

    def get(self, plan_id: str) -> NextDayPlan | None:
        return next((p for p in self._plans if p.plan_id == plan_id), None)

    def list_recent(self, *, limit: int = 20) -> tuple[NextDayPlan, ...]:
        return self._plans[:limit]

    def list_by_observation(
        self, observation_date: str, *, limit: int = 20
    ) -> tuple[NextDayPlan, ...]:
        return tuple(
            p for p in self._plans if p.observation_date.isoformat() == observation_date
        )[:limit]


class _FixedDaysFactorLab:
    def __init__(self, n_days: int, ic_val: float = 0.08) -> None:
        self._n_days = n_days
        self._ic_val = ic_val

    def evaluate(self, request: FactorEvaluationRequest) -> _FakeEvalOut:
        base = request.end_date - timedelta(days=self._n_days - 1)
        pts = tuple(
            _FakeIcPoint((base + timedelta(days=i)).isoformat(), self._ic_val)
            for i in range(self._n_days)
        )
        return _FakeEvalOut(diagnostics=_FakeDiag(ic_series=pts))


def _make_ev(
    acc: AccountDefinition,
    eid: str,
    etype: AccountEventType,
    tday: str,
    sday: str,
    *,
    iid: int | None = None,
    qty: str = "0",
    px: str = "0",
    gross: str = "0",
    fees: str = "0",
    tax: str = "0",
    net: str | None = None,
    signal_id: str | None = None,
    planned_entry: str | None = None,
    tags: tuple[str, ...] = (),
    rev: str | None = None,
):
    src = (
        AccountEventSource.PAPER_ENGINE
        if acc.kind is AccountKind.PAPER
        else AccountEventSource.MANUAL_ENTRY
    )
    return create_account_event(
        account=acc,
        draft=AccountEventDraft(
            event_id=eid,
            event_type=etype,
            trade_date=tday,
            settlement_date=sday,
            recorded_at=_NOW,
            idempotency_key=f"k-{eid}",
            actor="tester",
            source=src,
            instrument_id=InstrumentId(iid) if iid is not None else None,
            quantity=Decimal(qty),
            price=Decimal(px),
            gross_amount=Decimal(gross),
            fees=Decimal(fees),
            tax=Decimal(tax),
            net_cash=Decimal(net) if net is not None else None,
            signal_id=signal_id,
            planned_entry=Decimal(planned_entry) if planned_entry is not None else None,
            tags=tags,
            reverses_event_id=rev,
        ),
    )


def _eq_row(iid: int, _ts_code: str, d: date, close: float) -> dict[str, object]:
    return {
        "instrument_id": iid,
        "trade_date": d,
        "open": close,
        "high": close * 1.02,
        "low": close * 0.98,
        "close": close,
        "pre_close": close,
        "volume": 100_000.0,
        "amount": close * 100_000.0,
        "adj_factor": 1.0,
        "up_limit": round(close * 1.1, 2),
        "down_limit": round(close * 0.9, 2),
        "limit_rule": "10pct",
        "is_suspended": False,
        "adj_status": "OK",
    }


def _make_strategy(
    strategy_id: str,
    *,
    universe_id: str | None = "csi300",
    rebalance_freq: RebalanceFreqV3 = "weekly",
    rebalance_interval_days: int | None = None,
) -> StrategySpec:
    return StrategySpec(
        strategy_id=strategy_id,
        version=1,
        name=f"Strategy {strategy_id}",
        universe=UniverseMaskBlock(asset_class="stock", universe_id=universe_id),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="mom", expression="eq.close"),),
            top_k=5,
        ),
        regime=RegimeExitBlock(),
        allocation=AllocationRebalanceBlock(
            rebalance_freq=rebalance_freq,
            rebalance_interval_days=rebalance_interval_days,
            enter_rank=5,
            exit_rank=10,
        ),
        execution=ExecutionAssumptionsBlock(
            commission_rate=0.0003,
            stamp_duty_rate=0.0005,
            transfer_fee_rate=0.00001,
            base_slippage_bps=2.0,
        ),
        state="active",
        created_at=_NOW,
        updated_at=_NOW,
    )


def _make_signal_pkg(
    strategy_id: str,
    signal_date: date,
    intended_trade_date: date,
    weights: list[tuple[int, str, float, float]],
) -> EodSignalPackage:
    return EodSignalPackage(
        package_id=f"pkg-{strategy_id}-{signal_date.isoformat()}",
        strategy_id=strategy_id,
        strategy_version=1,
        strategy_name=strategy_id,
        signal_date=signal_date,
        intended_trade_date=intended_trade_date,
        spec_hash="strategy-spec-v3:sha256:" + "b" * 64,
        created_at=_NOW,
        items=tuple(
            EodSignalItem(
                signal_id=f"sig-{strategy_id}-{signal_date.isoformat()}-{iid}",
                instrument_id=iid,
                ticker=ts_code,
                name=f"Stock{iid}",
                direction="buy",
                target_weight=w,
                score=1.0,
                rank=idx + 1,
                reference_price=ref_px,
            )
            for idx, (iid, ts_code, w, ref_px) in enumerate(weights)
        ),
    )


def _setup_stores(
    tmp_path: Path,
    trading_days: list[date],
    eq_rows_by_year: Mapping[str, Sequence[Mapping[str, object]]],
    ind_rows: Sequence[Mapping[str, object]],
    index_weight_rows_by_year: Mapping[str, Sequence[Mapping[str, object]]]
    | None = None,
) -> tuple[
    ReferenceStore,
    LakeQueryService,
    LakePartitionWriter,
    SqliteAccountEventJournal,
    SQLitePool,
    SQLiteStrategySpecStore,
    SQLiteEodSignalStore,
]:
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    control = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    trading_day_set = set(trading_days)
    cal_rows: list[tuple[date, bool]] = []
    if trading_days:
        cur = min(trading_days) - timedelta(days=7)
        end = max(trading_days)
        while cur <= end:
            cal_rows.append((cur, cur in trading_day_set))
            cur += timedelta(days=1)
    control.upsert_trading_calendar("SSE", cal_rows)
    control.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="BankA",
                exchange="SZSE",
                asset_class="stock",
                board="MAIN",
                list_date=date(2010, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="600519.SH",
                ticker="600519",
                name="TechB",
                exchange="SSE",
                asset_class="stock",
                board="MAIN",
                list_date=date(2010, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                exchange="SSE",
                asset_class="index",
            ),
            InstrumentMasterRow(
                instrument_id=300002,
                vendor_code="000905.SH",
                ticker="000905",
                name="中证500",
                exchange="SSE",
                asset_class="index",
            ),
            InstrumentMasterRow(
                instrument_id=300003,
                vendor_code="000852.SH",
                ticker="000852",
                name="中证1000",
                exchange="SSE",
                asset_class="index",
            ),
        ]
    )
    control.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow("sw_pit", "SW_BANK", "银行", 1),
            TaxonomySectorRow("sw_pit", "SW_ELEC", "电子", 1),
            TaxonomySectorRow("sw_pit", "SW_FOOD", "食品饮料", 1),
            TaxonomySectorRow("sw_pit", "SW_FUTURE", "未来行业哨兵", 1),
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    for yr, rows in eq_rows_by_year.items():
        writer.write_partition("eq_bar_daily", pl.DataFrame(rows), partition_key=yr)
    writer.write_partition("ref_industry_intervals", pl.DataFrame(ind_rows))
    if index_weight_rows_by_year:
        for yr, rows in index_weight_rows_by_year.items():
            writer.write_partition(
                "idx_constituent_weight_monthly", pl.DataFrame(rows), partition_key=yr
            )
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=control)
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    pool = SQLitePool(str(tmp_path / "strat.sqlite"))
    strat_store = SQLiteStrategySpecStore(pool)
    strat_store.init_schema()
    sig_store = SQLiteEodSignalStore(pool)
    sig_store.init_schema()
    return control, lake_query, writer, journal, pool, strat_store, sig_store


def test_review_comparability_guard_blocks_all_silent_fallbacks(
    tmp_path: Path,
) -> None:
    """Missing/invalid Paper or Model comparator sets alpha_waterfall=None cleanly."""
    days = [date(2026, 3, 2) + timedelta(days=i) for i in range(6)]
    eq_rows = [_eq_row(1, "000001.SZ", d, 10.0 + idx) for idx, d in enumerate(days)] + [
        _eq_row(2, "600519.SH", d, 20.0) for d in days
    ]
    ind_rows = [
        {
            "taxonomy": "sw_pit",
            "instrument_id": 1,
            "l1_code": "SW_BANK",
            "raw_effective_from": date(2015, 1, 1),
            "effective_from": date(2015, 1, 1),
            "effective_to": date(9999, 12, 31),
            "available_date": date(2015, 1, 1),
        },
        {
            "taxonomy": "sw_pit",
            "instrument_id": 2,
            "l1_code": "SW_ELEC",
            "raw_effective_from": date(2015, 1, 1),
            "effective_from": date(2015, 1, 1),
            "effective_to": date(9999, 12, 31),
            "available_date": date(2015, 1, 1),
        },
    ]
    control, lake_query, _w, journal, pool, strat_store, sig_store = _setup_stores(
        tmp_path, days, {"2026": eq_rows}, ind_rows
    )
    try:
        m1 = AccountDefinition(
            account_id="manual-1", kind=AccountKind.MANUAL, name="M1", opened_at=_NOW
        )
        m2 = AccountDefinition(
            account_id="manual-2", kind=AccountKind.MANUAL, name="M2", opened_at=_NOW
        )
        p_empty = AccountDefinition(
            account_id="paper-empty", kind=AccountKind.PAPER, name="PE", opened_at=_NOW
        )
        p_ok = AccountDefinition(
            account_id="paper-ok", kind=AccountKind.PAPER, name="PO", opened_at=_NOW
        )
        for a in (m1, m2, p_empty, p_ok):
            journal.create_account(a)
        journal.append_many(
            (
                _make_ev(
                    m1,
                    "m1-open",
                    AccountEventType.OPENING_CASH,
                    "2026-03-02",
                    "2026-03-02",
                    gross="100000",
                    net="100000",
                ),
                _make_ev(
                    m1,
                    "m1-buy",
                    AccountEventType.BUY,
                    "2026-03-02",
                    "2026-03-03",
                    iid=1,
                    qty="1000",
                    px="10",
                    gross="10000",
                    fees="5",
                    net="-10005",
                ),
                _make_ev(
                    p_ok,
                    "p1-open",
                    AccountEventType.OPENING_CASH,
                    "2026-03-02",
                    "2026-03-02",
                    gross="100000",
                    net="100000",
                ),
            )
        )
        strat_store.save(_make_strategy("s1"))
        sig_store.save_package(
            _make_signal_pkg("s1", days[0], days[1], [(1, "000001.SZ", 0.5, 10.0)])
        )
        plan = NextDayPlan(
            observation_date=days[0],
            candidate_notes=(PlanCandidateNote(InstrumentId(1), "plan"),),
            next_day_plan="buy",
            created_at=_NOW,
            account_id="manual-1",
        )
        svc = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            strategy_store=strat_store,
            readers=ReviewCockpitReaders(plan_reader=_MemPlanReader((plan,))),
        )

        # 1. Both comparators omitted
        v_none = svc.get_cockpit(
            account_id="manual-1", start_date=days[0], end_date=days[-1]
        )
        assert v_none.comparability.is_comparable is False
        assert "paper_account_missing" in v_none.comparability.missing_comparators
        assert "model_strategy_missing" in v_none.comparability.missing_comparators
        assert v_none.alpha_waterfall is None
        # Other non-waterfall review sections remain intact!
        assert v_none.cash_identity.reconciles is True
        assert len(v_none.top_contributors) == 1
        assert len(v_none.segment_returns) > 0
        assert len(v_none.plan_deviations) == 1

        # 2. Paper supplied, Model missing -> still NOT comparable
        v_no_model = svc.get_cockpit(
            account_id="manual-1",
            start_date=days[0],
            end_date=days[-1],
            paper_account_id="paper-ok",
        )
        assert v_no_model.comparability.is_comparable is False
        assert v_no_model.comparability.missing_comparators == (
            "model_strategy_missing",
        )
        assert v_no_model.alpha_waterfall is None

        # 3. Same account passed as paper_account_id -> rejected as non-independent
        v_self = svc.get_cockpit(
            account_id="manual-1",
            start_date=days[0],
            end_date=days[-1],
            paper_account_id="manual-1",
            strategy_id="s1",
        )
        assert v_self.comparability.is_comparable is False
        assert (
            "paper_account_not_independent" in v_self.comparability.missing_comparators
        )
        assert v_self.alpha_waterfall is None

        # 4. Another MANUAL account passed as paper_account_id -> wrong kind
        v_wrong_kind = svc.get_cockpit(
            account_id="manual-1",
            start_date=days[0],
            end_date=days[-1],
            paper_account_id="manual-2",
            strategy_id="s1",
        )
        assert v_wrong_kind.comparability.is_comparable is False
        assert (
            "paper_account_wrong_kind" in v_wrong_kind.comparability.missing_comparators
        )
        assert v_wrong_kind.alpha_waterfall is None

        # 5. Unfunded Paper account -> unavailable period return
        v_empty_paper = svc.get_cockpit(
            account_id="manual-1",
            start_date=days[0],
            end_date=days[-1],
            paper_account_id="paper-empty",
            strategy_id="s1",
        )
        assert v_empty_paper.comparability.is_comparable is False
        assert (
            "paper_period_return_unavailable"
            in v_empty_paper.comparability.missing_comparators
        )
        assert v_empty_paper.alpha_waterfall is None
    finally:
        journal.close()
        pool.close_all()


@pytest.mark.pit
@pytest.mark.parametrize("missing_exit", [True, False])
def test_review_rebalancing_model_8_step_waterfall_and_veto_counterfactual_pit(
    tmp_path: Path,
    missing_exit: bool,
) -> None:
    """Chained multi-rebalance Model + T+5 Paper-parity veto + 8-step closure + PIT."""
    # 9 trading days: Mar 2 .. Mar 10 + 1 future day Mar 11
    days = [date(2026, 3, 2) + timedelta(days=i) for i in range(10)]
    # Stock 1: 10, 11, 12, 13, 14, 15, 16, 17, 18, [FUTURE: 180!]
    # Stock 2: 20, 20, 20, 20, 22, 24, 26, 28, 30, [FUTURE: 300!]
    s1_px = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 180.0]
    s2_px = [20.0, 20.0, 20.0, 20.0, 22.0, 24.0, 26.0, 28.0, 30.0, 300.0]
    eq_rows = [
        _eq_row(1, "000001.SZ", d, s1_px[i])
        for i, d in enumerate(days)
        if not (missing_exit and i == 6)
    ] + [_eq_row(2, "600519.SH", d, s2_px[i]) for i, d in enumerate(days)]
    ind_rows = [
        {
            "taxonomy": "sw_pit",
            "instrument_id": 1,
            "l1_code": "SW_BANK",
            "raw_effective_from": date(2015, 1, 1),
            "effective_from": date(2015, 1, 1),
            "effective_to": date(9999, 12, 31),
            "available_date": date(2015, 1, 1),
        },
        {
            "taxonomy": "sw_pit",
            "instrument_id": 2,
            "l1_code": "SW_ELEC",
            "raw_effective_from": date(2015, 1, 1),
            "effective_from": date(2015, 1, 1),
            "effective_to": date(9999, 12, 31),
            "available_date": date(2015, 1, 1),
        },
    ]
    control, lake_query, _w, journal, pool, strat_store, sig_store = _setup_stores(
        tmp_path, days, {"2026": eq_rows}, ind_rows
    )
    try:
        m = AccountDefinition(
            account_id="manual-r", kind=AccountKind.MANUAL, name="MR", opened_at=_NOW
        )
        p = AccountDefinition(
            account_id="paper-r", kind=AccountKind.PAPER, name="PR", opened_at=_NOW
        )
        journal.create_account(m)
        journal.create_account(p)
        # Opening funded accounts on Mar 2; window [Mar 3, Mar 10] (prior=Mar 2)
        journal.append_many(
            (
                _make_ev(
                    m,
                    "m-open",
                    AccountEventType.OPENING_CASH,
                    "2026-03-02",
                    "2026-03-02",
                    gross="100000",
                    net="100000",
                ),
                _make_ev(
                    m,
                    "m-buy",
                    AccountEventType.BUY,
                    "2026-03-03",
                    "2026-03-04",
                    iid=1,
                    qty="2000",
                    px="10.8",
                    gross="21600",
                    fees="10",
                    net="-21610",
                    signal_id="sig-1",
                    planned_entry="11.0",
                ),
                _make_ev(
                    p,
                    "p-open",
                    AccountEventType.OPENING_CASH,
                    "2026-03-02",
                    "2026-03-02",
                    gross="100000",
                    net="100000",
                ),
                _make_ev(
                    p,
                    "p-buy",
                    AccountEventType.BUY,
                    "2026-03-03",
                    "2026-03-04",
                    iid=1,
                    qty="2000",
                    px="11.0",
                    gross="22000",
                    fees="10",
                    net="-22010",
                ),
            )
        )
        # Strategy with weekly rebalance (horizon = T+5 trading days)
        strat_store.save(_make_strategy("s-rebal", rebalance_freq="weekly"))
        # Rebalance 1 (signal_date=Mar 2): 50% Stock 1 + 50% Cash
        # close(Mar 2)=10 -> close(Mar 5)=13 => Stock 1 +30%, seg1 = +0.15
        sig_store.save_package(
            _make_signal_pkg(
                "s-rebal", days[0], days[1], [(1, "000001.SZ", 0.50, 10.0)]
            )
        )
        # Rebalance 2 (signal_date=Mar 5): switches to 80% Stock 2 + 20% Cash
        # close(Mar 5)=20 -> close(Mar 10)=30 => Stock 2 +50%, seg2 = +0.40
        # Chained Model return = (1 + 0.15) * (1 + 0.40) - 1 = 0.61!
        # (Whereas static buy-and-hold of pkg1 would be 0.50 * (18-10)/10 = 0.40!)
        sig_store.save_package(
            _make_signal_pkg(
                "s-rebal", days[3], days[4], [(2, "600519.SH", 0.80, 20.0)]
            )
        )

        # Veto 1 on Mar 3 (days[1]): T+5 = days[6] (Mar 8 close=16.0, not Mar 10=18.0)
        veto_store = SQLiteSignalVetoStore(control.state_root / "vetoes.sqlite")
        veto_store.record_signal_veto(
            SignalVetoInput(
                signal_id="sig-veto-1",
                strategy_id="s-rebal",
                signal_date=days[1],
                instrument_id=1,
                ticker="000001.SZ",
                direction="buy",
                signal_weight=0.10,
                reference_price=11.0,
                veto_reason_code="ICT_BEARISH_OB",
                account_id="manual-r",
            )
        )
        # Veto 2 on Mar 10 (end_date, days[8]): no post-signal day yet -> unevaluable!
        veto_store.record_signal_veto(
            SignalVetoInput(
                signal_id="sig-veto-2",
                strategy_id="s-rebal",
                signal_date=days[8],
                instrument_id=2,
                ticker="600519.SH",
                direction="buy",
                signal_weight=0.10,
                reference_price=30.0,
                veto_reason_code="PA_EXHAUSTION",
                account_id="manual-r",
            )
        )

        svc = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            strategy_store=strat_store,
            readers=ReviewCockpitReaders(
                plan_reader=_MemPlanReader(), veto_store=veto_store
            ),
        )
        cockpit_before = svc.get_cockpit(
            account_id="manual-r",
            start_date=days[1],  # 2026-03-03
            end_date=days[8],  # 2026-03-10
            paper_account_id="paper-r",
            strategy_id="s-rebal",
        )
        assert cockpit_before.comparability.is_comparable is True
        assert cockpit_before.comparability.missing_comparators == ()
        assert "rebalanced_signal_packages" in cockpit_before.comparability.model_basis
        assert "T+5" in cockpit_before.comparability.veto_counterfactual_rule
        assert cockpit_before.comparability.veto_total_count == 2
        if missing_exit:
            # No borrowing Mar 7 or Mar 9 when the Mar 8 close is absent.
            assert cockpit_before.comparability.veto_evaluated_count == 0
            unavailable = cockpit_before.alpha_waterfall
            assert unavailable is not None
            assert unavailable.delta_veto == 0
            assert unavailable.steps[4].linked_veto_ids == ()
            assert unavailable.delta_unexplained_residual == pytest.approx(
                unavailable.manual_return
                - unavailable.paper_return
                - unavailable.delta_timing
                - unavailable.delta_override_exit
            )
            return
        assert cockpit_before.comparability.veto_evaluated_count == 1
        assert cockpit_before.comparability.veto_coverage_ratio == pytest.approx(0.5)

        wf = cockpit_before.alpha_waterfall
        assert wf is not None
        # Chained Model return = 1.15 * 1.40 - 1 = 0.61 (NOT static 0.40!)
        assert wf.model_return == pytest.approx(0.61, abs=1e-9)

        # Verify T+5 (days[6] close=16.0) + Paper-parity costs on Veto 1!
        s = 2.0 / 10_000.0
        c_buy = 0.0003 + 0.00001
        c_sell = 0.0003 + 0.0005 + 0.00001
        net_asset = ((16.0 / 11.0) * (1.0 - s) * (1.0 - c_sell)) / (
            (1.0 + s) * (1.0 + c_buy)
        ) - 1.0
        expected_veto = 0.10 * (0.0 - net_asset)
        assert wf.delta_veto == pytest.approx(expected_veto, abs=1e-9)
        evidence = wf.steps[4].detail_note
        assert "sig-veto-1" in evidence
        assert "2026-03-03" in evidence
        assert "2026-03-08" in evidence
        assert "否决买入" in evidence
        assert "权重 10%" in evidence
        assert "参考价 11" in evidence
        assert "退出价 16" in evidence
        assert "滑点 2 bp" in evidence
        assert "佣金 0.03%" in evidence
        assert "印花税 0.05%" in evidence
        assert "过户费 0.001%" in evidence
        assert f"{expected_veto * 100:+.4f} 个百分点" in evidence
        assert "sig-veto-2" not in evidence
        assert "缺少逐笔映射" in wf.steps[1].detail_note

        # 8-step closed waterfall assertions
        assert len(wf.steps) == 8
        assert [leg.leg_id for leg in wf.legs] == [
            "friction",
            "timing",
            "veto",
            "override_exit",
            "unexplained_residual",
        ]
        assert wf.delta_override_exit == pytest.approx(
            wf.discretionary_return + wf.early_exit_return, abs=1e-12
        )
        assert wf.model_return + wf.delta_friction == pytest.approx(
            wf.paper_return, abs=1e-10
        )
        assert (
            wf.paper_return
            + wf.delta_timing
            + wf.delta_veto
            + wf.delta_override_exit
            + wf.delta_unexplained_residual
        ) == pytest.approx(wf.manual_return, abs=1e-10)
        assert wf.identity_error < 1e-9

        # PIT future-sentinel: signal package dated Mar 11 (> end_date) -> ZERO change!
        sig_store.save_package(
            _make_signal_pkg(
                "s-rebal", days[9], days[9], [(1, "000001.SZ", 1.0, 180.0)]
            )
        )
        cockpit_after = svc.get_cockpit(
            account_id="manual-r",
            start_date=days[1],
            end_date=days[8],
            paper_account_id="paper-r",
            strategy_id="s-rebal",
        )
        assert cockpit_after == cockpit_before
    finally:
        journal.close()
        pool.close_all()


def _seed_cross_year_brinson_data(
    tmp_path: Path,
) -> tuple[
    list[date],
    list[dict[str, object]],
    ReferenceStore,
    LakeQueryService,
    LakePartitionWriter,
    SqliteAccountEventJournal,
    SQLitePool,
    SQLiteStrategySpecStore,
    SQLiteEodSignalStore,
]:
    days = [
        date(2025, 12, 30),
        date(2025, 12, 31),
        date(2026, 1, 5),
        date(2026, 1, 6),
        date(2026, 1, 7),
        date(2026, 1, 8),
        date(2026, 1, 9),
        date(2026, 1, 12),
    ]
    d_25_31, d_26_06, d_26_08, d_26_12 = days[1], days[3], days[5], days[7]
    s1_px = [10.0, 10.0, 10.5, 11.0, 11.2, 11.5, 12.0, 50.0]
    s2_px = [20.0, 20.0, 20.0, 21.0, 23.0, 25.0, 26.0, 1.0]
    eq_2025 = [_eq_row(1, "000001.SZ", days[i], s1_px[i]) for i in (0, 1)] + [
        _eq_row(2, "600519.SH", days[i], s2_px[i]) for i in (0, 1)
    ]
    eq_2026 = [_eq_row(1, "000001.SZ", days[i], s1_px[i]) for i in range(2, 8)] + [
        _eq_row(2, "600519.SH", days[i], s2_px[i]) for i in range(2, 8)
    ]
    ind_rows = [
        {
            "taxonomy": "sw_pit",
            "instrument_id": 1,
            "l1_code": "SW_BANK",
            "raw_effective_from": date(2015, 1, 1),
            "effective_from": date(2015, 1, 1),
            "effective_to": date(9999, 12, 31),
            "available_date": date(2015, 1, 1),
        },
        {
            "taxonomy": "sw_pit",
            "instrument_id": 2,
            "l1_code": "SW_ELEC",
            "raw_effective_from": date(2015, 1, 1),
            "effective_from": date(2015, 1, 1),
            "effective_to": d_26_08,
            "available_date": date(2015, 1, 1),
        },
        {
            "taxonomy": "sw_pit",
            "instrument_id": 2,
            "l1_code": "SW_FOOD",
            "raw_effective_from": d_26_08,
            "effective_from": d_26_08,
            "effective_to": d_26_12,
            "available_date": d_26_08,
        },
        {
            "taxonomy": "sw_pit",
            "instrument_id": 2,
            "l1_code": "SW_FUTURE",
            "raw_effective_from": d_26_12,
            "effective_from": d_26_12,
            "effective_to": date(9999, 12, 31),
            "available_date": d_26_12,
        },
    ]
    iw_2025 = [
        {
            "index_instrument_id": 300001,
            "instrument_id": 1,
            "obs_date": d_25_31,
            "available_date": date(2026, 1, 5),
            "weight": 0.70,
        },
        {
            "index_instrument_id": 300001,
            "instrument_id": 2,
            "obs_date": d_25_31,
            "available_date": date(2026, 1, 5),
            "weight": 0.30,
        },
        {
            "index_instrument_id": 300002,
            "instrument_id": 1,
            "obs_date": d_25_31,
            "available_date": date(2026, 1, 5),
            "weight": 0.20,
        },
        {
            "index_instrument_id": 300002,
            "instrument_id": 2,
            "obs_date": d_25_31,
            "available_date": date(2026, 1, 5),
            "weight": 0.80,
        },
    ]
    iw_2026: list[dict[str, object]] = [
        {
            "index_instrument_id": 300001,
            "instrument_id": 1,
            "obs_date": d_26_06,
            "available_date": date(2026, 1, 7),
            "weight": 0.60,
        },
        {
            "index_instrument_id": 300001,
            "instrument_id": 2,
            "obs_date": d_26_06,
            "available_date": date(2026, 1, 7),
            "weight": 0.40,
        },
    ]
    stores = _setup_stores(
        tmp_path,
        days,
        {"2025": eq_2025, "2026": eq_2026},
        ind_rows,
        {"2025": iw_2025, "2026": iw_2026},
    )
    return days, iw_2026, *stores


@pytest.mark.pit
def test_review_brinson_pit_index_weights_cross_year_carino_and_fallback(
    tmp_path: Path,
) -> None:
    """PIT index_weights (cross-year) + multi-period Carino + fallback disclosure."""
    (
        days,
        iw_2026,
        control,
        lake_query,
        writer,
        journal,
        pool,
        strat_store,
        sig_store,
    ) = _seed_cross_year_brinson_data(tmp_path)
    d_26_05, d_26_09 = days[2], days[6]
    try:
        m = AccountDefinition(
            account_id="manual-b", kind=AccountKind.MANUAL, name="MB", opened_at=_NOW
        )
        journal.create_account(m)
        journal.append_many(
            (
                _make_ev(
                    m,
                    "b-open",
                    AccountEventType.OPENING_CASH,
                    "2025-12-31",
                    "2025-12-31",
                    gross="100000",
                    net="100000",
                ),
                _make_ev(
                    m,
                    "b-buy1",
                    AccountEventType.BUY,
                    "2025-12-31",
                    "2026-01-05",
                    iid=1,
                    qty="6000",
                    px="10",
                    gross="60000",
                    fees="0",
                    net="-60000",
                ),
                _make_ev(
                    m,
                    "b-buy2",
                    AccountEventType.BUY,
                    "2025-12-31",
                    "2026-01-05",
                    iid=2,
                    qty="1500",
                    px="20",
                    gross="30000",
                    fees="0",
                    net="-30000",
                ),
            )
        )
        strat_store.save(_make_strategy("s-500", universe_id="csi500"))
        svc = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            strategy_store=strat_store,
            readers=ReviewCockpitReaders(plan_reader=_MemPlanReader()),
        )

        # 1. Strategy universe -> 000905.SH using prior-year 2025-12-31 weights!
        v_500 = svc.get_cockpit(
            account_id="manual-b",
            start_date=d_26_05,
            end_date=d_26_09,
            strategy_id="s-500",
        )
        b500 = v_500.brinson
        assert b500.benchmark_index_code == "000905.SH"
        assert b500.benchmark_caliber == "index_weights"
        assert b500.benchmark_fallback_reason is None
        assert b500.periods_count == 5
        assert b500.residual_error <= 1e-10
        assert (
            b500.total_allocation + b500.total_selection + b500.total_interaction
            == pytest.approx(b500.portfolio_return - b500.benchmark_return, abs=1e-10)
        )
        bucket_names = {b.bucket for b in b500.buckets}
        assert "电子" in bucket_names
        assert "食品饮料" in bucket_names
        assert "未来行业哨兵" not in bucket_names

        # 2. Explicit benchmark_index_code="000300.SH" override gives distinct return
        v_300_before = svc.get_cockpit(
            account_id="manual-b",
            start_date=d_26_05,
            end_date=d_26_09,
            strategy_id="s-500",
            benchmark_index_code="000300.SH",
        )
        b300 = v_300_before.brinson
        assert b300.benchmark_index_code == "000300.SH"
        assert b300.benchmark_caliber == "index_weights"
        assert b300.benchmark_fallback_reason is None
        assert b300.periods_count == 5
        assert b300.benchmark_return != pytest.approx(b500.benchmark_return, abs=1e-4)
        assert b300.residual_error <= 1e-10

        # 3. PIT future-sentinel: obs_date=Jan 9 (visible on Jan 12 > Jan 9)
        writer.write_partition(
            "idx_constituent_weight_monthly",
            pl.DataFrame(
                [
                    *iw_2026,
                    {
                        "index_instrument_id": 300001,
                        "instrument_id": 1,
                        "obs_date": d_26_09,
                        "available_date": days[7],
                        "weight": 0.01,
                    },
                    {
                        "index_instrument_id": 300001,
                        "instrument_id": 2,
                        "obs_date": d_26_09,
                        "available_date": days[7],
                        "weight": 0.99,
                    },
                ]
            ),
            partition_key="2026",
        )
        v_300_after = svc.get_cockpit(
            account_id="manual-b",
            start_date=d_26_05,
            end_date=d_26_09,
            strategy_id="s-500",
            benchmark_index_code="000300.SH",
        )
        assert v_300_after.brinson == b300

        # 4. Missing index weights (000852.SH) -> explicit equal_weight_fallback!
        v_fb = svc.get_cockpit(
            account_id="manual-b",
            start_date=d_26_05,
            end_date=d_26_09,
            benchmark_index_code="000852.SH",
        )
        assert v_fb.brinson.benchmark_index_code == "000852.SH"
        assert v_fb.brinson.benchmark_caliber == "equal_weight_fallback"
        assert v_fb.brinson.benchmark_fallback_reason is not None
        assert v_fb.brinson.residual_error <= 1e-10
    finally:
        journal.close()
        pool.close_all()


def _seed_risk_accounts(
    journal: SqliteAccountEventJournal, days: list[date]
) -> AccountDefinition:
    a_cash = AccountDefinition(
        account_id="cash-only", kind=AccountKind.MANUAL, name="Cash", opened_at=_NOW
    )
    a_short = AccountDefinition(
        account_id="short-hist", kind=AccountKind.MANUAL, name="Short", opened_at=_NOW
    )
    a_live = AccountDefinition(
        account_id="live-acct", kind=AccountKind.MANUAL, name="Live", opened_at=_NOW
    )
    for acc in (a_cash, a_short, a_live):
        journal.create_account(acc)
    journal.append_many(
        (
            _make_ev(
                a_cash,
                "c-open",
                AccountEventType.OPENING_CASH,
                days[0].isoformat(),
                days[0].isoformat(),
                gross="50000",
                net="50000",
            ),
            _make_ev(
                a_short,
                "sh-open",
                AccountEventType.OPENING_CASH,
                days[0].isoformat(),
                days[0].isoformat(),
                gross="20000",
                net="20000",
            ),
            _make_ev(
                a_short,
                "sh-buy",
                AccountEventType.BUY,
                days[0].isoformat(),
                days[1].isoformat(),
                iid=1,
                qty="1000",
                px="20",
                gross="20000",
                net="-20000",
            ),
            _make_ev(
                a_live,
                "lv-open",
                AccountEventType.OPENING_CASH,
                days[5].isoformat(),
                days[5].isoformat(),
                gross="20000",
                net="20000",
            ),
            _make_ev(
                a_live,
                "lv-buy",
                AccountEventType.BUY,
                days[5].isoformat(),
                days[6].isoformat(),
                iid=1,
                qty="1000",
                px="20",
                gross="20000",
                net="-20000",
            ),
        )
    )
    return a_live


@pytest.mark.pit
def test_portfolio_risk_4_states_realized_vs_simulated_and_factor_sample(
    tmp_path: Path,
) -> None:
    """Cover all 4 account_state modes, realized vs 120d simulated DD & 105/252 IC."""
    days = [date(2026, 3, 2) + timedelta(days=i) for i in range(9)]
    prices = [20.0, 17.0, 15.0, 17.0, 19.0, 20.0, 20.0, 19.0, 5.0]
    eq_rows = [_eq_row(1, "000001.SZ", d, prices[i]) for i, d in enumerate(days)]
    ind_rows = [
        {
            "taxonomy": "sw_pit",
            "instrument_id": 1,
            "l1_code": "SW_BANK",
            "raw_effective_from": date(2015, 1, 1),
            "effective_from": date(2015, 1, 1),
            "effective_to": date(9999, 12, 31),
            "available_date": date(2015, 1, 1),
        }
    ]
    control, lake_query, _w, journal, pool, strat_store, _sig = _setup_stores(
        tmp_path, days, {"2026": eq_rows}, ind_rows
    )
    try:
        strat_store.save(_make_strategy("s-ic"))
        risk_svc = PortfolioRiskOverviewQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            strategy_store=strat_store,
            factor_lab=_FixedDaysFactorLab(n_days=105),
        )

        # State 1: missing_account (zero accounts) -> honest None metrics & 105/252 IC
        ov_missing = risk_svc.get_overview(account_id=None, as_of_date=days[7])
        assert ov_missing.account_state == "missing_account"
        assert ov_missing.cash_weight is None
        assert ov_missing.max_drawdown_rate is None
        assert ov_missing.annualized_volatility_rate is None
        assert ov_missing.var_95_daily_rate is None
        assert ov_missing.realized_account_max_drawdown_rate is None
        assert ov_missing.current_holdings_simulated_120d_risk.max_drawdown_rate is None
        fh = ov_missing.factor_health[0]
        assert fh.valid_days == 105
        assert fh.target_window_days == 252
        assert fh.evaluation_status == "insufficient_sample"
        assert fh.status == "insufficient_history"

        a_live = _seed_risk_accounts(journal, days)

        # State 2: empty_positions (funded cash-only account)
        ov_empty = risk_svc.get_overview(account_id="cash-only", as_of_date=days[7])
        assert ov_empty.account_state == "empty_positions"
        assert ov_empty.cash_weight == pytest.approx(1.0)
        assert ov_empty.max_drawdown_rate is None
        assert ov_empty.realized_account_max_drawdown_rate is None
        assert ov_empty.realized_drawdown_min_days == 20

        # State 3: insufficient_history (only 2 price bars -> 1 return day)
        ov_short = risk_svc.get_overview(account_id="short-hist", as_of_date=days[1])
        assert ov_short.account_state == "insufficient_history"
        assert ov_short.cash_weight == pytest.approx(0.0)
        assert ov_short.max_drawdown_rate is None
        assert ov_short.annualized_volatility_rate is None
        assert ov_short.var_95_daily_rate is None

        # State 4: ready — realized (-5%) separated from 120d simulated (-25%)
        ov_ready_before = risk_svc.get_overview(
            account_id="live-acct", as_of_date=days[7]
        )
        assert ov_ready_before.account_state == "ready"
        assert ov_ready_before.realized_account_max_drawdown_rate is None
        assert ov_ready_before.realized_account_observation_days < 20
        assert ov_ready_before.realized_drawdown_min_days == 20
        simulated = ov_ready_before.current_holdings_simulated_120d_risk
        assert (
            simulated.min_days,
            simulated.moments_min_days,
            simulated.adjustment_min_days,
        ) == (2, 4, 20)
        assert (
            ov_ready_before.current_holdings_simulated_120d_risk.max_drawdown_rate
            == pytest.approx(-0.25, abs=0.0005)
        )
        assert ov_ready_before.max_drawdown_rate == pytest.approx(-0.25, abs=0.0005)

        # PIT future-sentinel: reversal on day 8 (> as_of_date day 7) -> ZERO change
        journal.append(
            _make_ev(
                a_live,
                "lv-fut-rev",
                AccountEventType.REVERSAL,
                days[8].isoformat(),
                days[8].isoformat(),
                rev="lv-buy",
            )
        )
        ov_ready_after = risk_svc.get_overview(
            account_id="live-acct", as_of_date=days[7]
        )
        assert ov_ready_after == ov_ready_before
    finally:
        journal.close()
        pool.close_all()
