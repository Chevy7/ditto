"""Integration regressions for Review Cockpit, Risk Overview v2, and Signals v2."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from ditto_analysis.research.plans import NextDayPlan, PlanCandidateNote
from ditto_analysis.research.reviews import AccountPeriodReview
from ditto_application.queries.portfolio_risk import (
    PortfolioRiskOverviewQueryService,
)
from ditto_application.queries.review_cockpit import (
    ReviewCockpitQueryService,
    ReviewCockpitReaders,
    ReviewCockpitView,
)
from ditto_application.queries.signals import (
    SignalsQueryFacade,
    Size1RQueryRequest,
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
from ditto_kernel.query_clock import QueryClock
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


class _MemPlanReader:
    def __init__(self, plans: tuple[NextDayPlan, ...]) -> None:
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


class _MemReviewReader:
    def __init__(self, reviews: tuple[AccountPeriodReview, ...]) -> None:
        self._reviews = reviews

    def get(self, review_id: str) -> AccountPeriodReview | None:
        return next((r for r in self._reviews if r.review_id == review_id), None)

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReview, ...]:
        return self._reviews[:limit]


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


class _StubFactorLab:
    """Returns +0.08 IC when expression is negated ('-('), else -0.08."""

    def __init__(self) -> None:
        self.seen_expressions: list[str] = []

    def evaluate(self, request: FactorEvaluationRequest) -> _FakeEvalOut:
        self.seen_expressions.append(request.expression)
        is_negated = request.expression.strip().startswith("-(")
        ic_val = 0.08 if is_negated else -0.08
        base = request.end_date - timedelta(days=260)
        pts = tuple(
            _FakeIcPoint((base + timedelta(days=i)).isoformat(), ic_val)
            for i in range(260)
        )
        return _FakeEvalOut(diagnostics=_FakeDiag(ic_series=pts))


def _seed_lake(
    tmp_path: Path, *, market: str = "normal"
) -> tuple[ReferenceStore, LakeQueryService]:
    state_root = tmp_path / "state"
    lake_root = tmp_path / "lake"
    control = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days = [date(2026, 3, 2) + timedelta(days=i) for i in range(15)]
    control.upsert_trading_calendar("SSE", [(d, True) for d in days])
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
        ]
    )
    control.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow("sw_pit", "SW_BANK", "银行", 1),
            TaxonomySectorRow("sw_pit", "SW_ELEC", "电子", 1),
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    for idx, d in enumerate(days):
        # Stock 1 dips to low=8.0 on day 0 (Mar 2), then rises 10 -> 30!
        px1 = 10.0 if market in {"flat", "index_flat"} else 10.0 + idx * 1.5
        pre1 = max(1.0, px1 - 1.0)
        low1 = 8.0 if idx == 0 else px1 - 0.5
        eq_rows.append(
            {
                "instrument_id": 1,
                "trade_date": d,
                "open": px1,
                "high": px1 + 1.0,
                "low": low1,
                "close": px1,
                "pre_close": pre1,
                "volume": 100_000.0,
                "amount": px1 * 100_000.0,
                "adj_factor": 1.0,
                "up_limit": round(pre1 * 1.1, 2),
                "down_limit": round(pre1 * 0.9, 2),
                "limit_rule": "10pct",
                "is_suspended": False,
                "adj_status": "OK",
            }
        )
        eq_rows.append(
            {
                "instrument_id": 2,
                "trade_date": d,
                "open": 10.0,
                "high": 10.5,
                "low": 9.5,
                "close": 10.0,
                "pre_close": 10.0,
                "volume": 100_000.0,
                "amount": 1_000_000.0,
                "adj_factor": 1.0,
                "up_limit": 11.0,
                "down_limit": 9.0,
                "limit_rule": "10pct",
                "is_suspended": False,
                "adj_status": "OK",
            }
        )
        basic_rows.append(
            {
                "instrument_id": 1,
                "trade_date": d,
                "pe": 10.0,
                "pe_ttm": 10.0,
                "pb": 1.2,
                "ps": 2.0,
                "ps_ttm": 2.0,
                "dividend_yield": 0.03,
                "dividend_yield_ttm": 0.03,
                "total_market_cap": 60_000_000_000.0,  # 600亿 -> 大盘
                "float_market_cap": 50_000_000_000.0,
                "free_float_shares": 5_000_000_000.0,
                "free_float_turnover_rate": 0.01,
                "volume_ratio": 1.0,
            }
        )
        basic_rows.append(
            {
                "instrument_id": 2,
                "trade_date": d,
                "pe": 20.0,
                "pe_ttm": 20.0,
                "pb": 3.0,
                "ps": 4.0,
                "ps_ttm": 4.0,
                "dividend_yield": 0.01,
                "dividend_yield_ttm": 0.01,
                "total_market_cap": 5_000_000_000.0,  # 50亿 -> 小盘
                "float_market_cap": 4_000_000_000.0,
                "free_float_shares": 400_000_000.0,
                "free_float_turnover_rate": 0.02,
                "volume_ratio": 1.0,
            }
        )
    if market == "mixed_reasons":
        eq_rows = [
            r
            for r in eq_rows
            if r["instrument_id"] != 1 or r["trade_date"] not in days[:2]
        ]
    if market == "unpriced_basket":
        eq_rows = [r for r in eq_rows if r["instrument_id"] != 1]
    if market in {"stale", "index_stale", "unpriced_basket"}:
        eq_rows = [row for row in eq_rows if row["trade_date"] != days[1]]
    if market in {
        "mixed_index",
        "index_stale",
        "index_flat",
        "unpriced_basket",
        "mixed_fresh",
        "mixed_reasons",
    }:
        observation = 1 if market in {"mixed_fresh", "mixed_reasons"} else 0
        control.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=300001,
                    vendor_code="000300.SH",
                    ticker="000300",
                    name="CSI 300",
                    exchange="SSE",
                    asset_class="index",
                )
            ]
        )
        writer.write_partition(
            "idx_constituent_weight_monthly",
            pl.DataFrame(
                [
                    {
                        "index_instrument_id": 300001,
                        "instrument_id": 1,
                        "obs_date": days[observation],
                        "available_date": days[observation + 1],
                        "weight": 1.0,
                    }
                ]
            ),
            partition_key="2026",
        )
    if market in {"mixed", "mixed_index"}:
        # The first period has no price pair. The following two have fresh quotes.
        eq_rows = [row for row in eq_rows if row["trade_date"] != days[0]]
    if market == "partial":
        eq_rows = [
            row
            for row in eq_rows
            if row["trade_date"] != days[1] or row["instrument_id"] == 1
        ]
    if market != "missing":
        writer.write_partition(
            "eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2026"
        )
    writer.write_partition(
        "eq_valuation_daily", pl.DataFrame(basic_rows), partition_key="2026"
    )
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            [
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
        ),
    )
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=control)
    return control, lake_query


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
    risk_1r: str | None = None,
    signal_id: str | None = None,
    tags: tuple[str, ...] = (),
    rev: str | None = None,
    correct_buy: str | None = None,
    corrected_type: AccountEventType = AccountEventType.BUY,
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
            recorded_at=_NOW + timedelta(seconds=1) if correct_buy else _NOW,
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
            risk_1r=Decimal(risk_1r) if risk_1r is not None else None,
            tags=tags,
            signal_id=signal_id,
            reverses_event_id=rev,
            corrects_event_id=correct_buy,
            replacement_event_type=corrected_type if correct_buy else None,
        ),
    )


def _seed_cockpit_ledger_and_metadata(
    journal: SqliteAccountEventJournal,
    control: ReferenceStore,
) -> tuple[AccountDefinition, NextDayPlan, NextDayPlan, AccountPeriodReview]:
    acct = AccountDefinition(
        account_id="manual-reg",
        kind=AccountKind.MANUAL,
        name="Regression Manual",
        opened_at=_NOW,
    )
    paper_acct = AccountDefinition(
        account_id="paper-reg",
        kind=AccountKind.PAPER,
        name="Regression Paper",
        opened_at=_NOW,
    )
    journal.create_account(acct)
    journal.create_account(paper_acct)
    journal.append_many(
        (
            _make_ev(
                acct,
                "e1",
                AccountEventType.OPENING_CASH,
                "2026-03-02",
                "2026-03-02",
                gross="100000",
                net="100000",
            ),
            _make_ev(
                acct,
                "e2",
                AccountEventType.BUY,
                "2026-03-02",
                "2026-03-03",
                iid=1,
                qty="1000",
                px="10",
                gross="10000",
                fees="10",
                net="-10010",
                risk_1r="1000",
                tags=("ICT_FVG",),
            ),
            _make_ev(
                acct,
                "e3",
                AccountEventType.SELL,
                "2026-03-03",
                "2026-03-03",
                iid=1,
                qty="400",
                px="11",
                gross="4400",
                fees="4",
                tax="4",
                net="4392",
            ),
            _make_ev(
                acct,
                "e4",
                AccountEventType.SELL,
                "2026-03-04",
                "2026-03-04",
                iid=1,
                qty="600",
                px="12",
                gross="7200",
                fees="6",
                tax="6",
                net="7188",
            ),
            _make_ev(
                acct,
                "e5",
                AccountEventType.DEPOSIT,
                "2026-03-05",
                "2026-03-05",
                gross="10000",
                net="10000",
            ),
            _make_ev(
                acct,
                "e6",
                AccountEventType.BUY,
                "2026-03-05",
                "2026-03-06",
                iid=2,
                qty="500",
                px="10",
                gross="5000",
                fees="5",
                net="-5005",
            ),
            _make_ev(
                acct,
                "e7",
                AccountEventType.BUY,
                "2026-03-05",
                "2026-03-06",
                iid=2,
                qty="500",
                px="12",
                gross="6000",
                fees="5",
                net="-6005",
            ),
            _make_ev(
                acct,
                "e8",
                AccountEventType.SELL,
                "2026-03-06",
                "2026-03-06",
                iid=2,
                qty="1000",
                px="11",
                gross="11000",
                fees="5",
                tax="5",
                net="10990",
            ),
            _make_ev(
                acct,
                "e9",
                AccountEventType.TRANSFER_IN,
                "2026-03-07",
                "2026-03-07",
                iid=2,
                qty="100",
                px="10",
                gross="1000",
                net="0",
            ),
        )
    )
    journal.append_many(
        (
            _make_ev(
                paper_acct,
                "p1",
                AccountEventType.OPENING_CASH,
                "2026-03-02",
                "2026-03-02",
                gross="100000",
                net="100000",
            ),
            _make_ev(
                paper_acct,
                "p2",
                AccountEventType.BUY,
                "2026-03-02",
                "2026-03-03",
                iid=1,
                qty="1000",
                px="10",
                gross="10000",
                fees="0",
                net="-10000",
            ),
        )
    )
    SQLiteSignalVetoStore(control.state_root / "vetoes.sqlite").record_signal_veto(
        SignalVetoInput(
            signal_id="sig-unscoped",
            strategy_id="s1",
            signal_date=date(2026, 3, 2),
            instrument_id=1,
            ticker="000001.SZ",
            direction="buy",
            signal_weight=0.10,
            reference_price=10.0,
            veto_reason_code="ICT_BEARISH_OB",
            account_id=None,
        )
    )
    pure_obs_plan = NextDayPlan(
        observation_date=date(2026, 3, 2),
        candidate_notes=(PlanCandidateNote(InstrumentId(1), "纯观察"),),
        next_day_plan="只观察不交易",
        created_at=_NOW,
        account_id=None,
    )
    manual_plan = NextDayPlan(
        observation_date=date(2026, 3, 2),
        candidate_notes=(PlanCandidateNote(InstrumentId(1), "回踩建仓"),),
        next_day_plan="按计划执行",
        created_at=_NOW,
        account_id="manual-reg",
    )
    saved_review = AccountPeriodReview(
        account_kind="manual",
        account_id="manual-reg",
        start_date=date(2026, 3, 2),
        end_date=date(2026, 3, 10),
        judgment="纪律良好",
        deviation="无",
        improvement="保持",
        created_at=_NOW,
        evidence_ids=(f"manual-history:sha256:{'a' * 64}",),
    )
    return acct, pure_obs_plan, manual_plan, saved_review


def _seed_regression_model_strategy(
    strat_store: SQLiteStrategySpecStore,
    sig_store: SQLiteEodSignalStore,
) -> None:
    strat_store.save(
        StrategySpec(
            strategy_id="s1",
            version=1,
            name="Regression Model",
            universe=UniverseMaskBlock(asset_class="stock"),
            alpha=AlphaRankingBlock(
                factors=(AlphaFactorTerm(name="mom", expression="eq.close"),),
                top_k=5,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(enter_rank=5, exit_rank=10),
            execution=ExecutionAssumptionsBlock(),
            state="active",
            created_at=_NOW,
            updated_at=_NOW,
        )
    )
    sig_store.save_package(
        EodSignalPackage(
            package_id="pkg-s1-2026-03-02",
            strategy_id="s1",
            strategy_version=1,
            strategy_name="Regression Model",
            signal_date=date(2026, 3, 2),
            intended_trade_date=date(2026, 3, 3),
            spec_hash="strategy-spec-v3:sha256:" + "a" * 64,
            created_at=_NOW,
            items=(
                EodSignalItem(
                    signal_id="sig-unscoped",
                    instrument_id=1,
                    ticker="000001.SZ",
                    name="BankA",
                    direction="buy",
                    target_weight=0.20,
                    score=1.0,
                    rank=1,
                    reference_price=10.0,
                ),
            ),
        )
    )


def _assert_cockpit_comparability_and_waterfall(
    svc: ReviewCockpitQueryService,
    start_d: date,
    end_d: date,
    cockpit_before: ReviewCockpitView,
) -> None:
    incomp = svc.get_cockpit(
        account_id="manual-reg",
        start_date=start_d,
        end_date=end_d,
        paper_account_id="paper-reg",
    )
    assert incomp.comparability.is_comparable is False
    assert incomp.alpha_waterfall is None
    assert cockpit_before.comparability.is_comparable is True
    wf = cockpit_before.alpha_waterfall
    assert wf is not None
    assert wf.paper_return > 0.0
    assert wf.delta_veto != 0.0


@pytest.mark.pit
def test_review_cockpit_fifo_pit_reversals_transfers_brinson_and_plans(
    tmp_path: Path,
) -> None:
    """Cover FIFO partial/scale-in, PIT reversal cutoff, transfers, plans & Brinson."""
    control, lake_query = _seed_lake(tmp_path)
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    pool = SQLitePool(str(tmp_path / "strat.sqlite"))
    try:
        strat_store = SQLiteStrategySpecStore(pool)
        strat_store.init_schema()
        sig_store = SQLiteEodSignalStore(pool)
        sig_store.init_schema()
        _seed_regression_model_strategy(strat_store, sig_store)
        acct, pure_obs_plan, manual_plan, saved_review = (
            _seed_cockpit_ledger_and_metadata(journal, control)
        )
        svc = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            strategy_store=strat_store,
            readers=ReviewCockpitReaders(
                plan_reader=_MemPlanReader((pure_obs_plan, manual_plan)),
                review_reader=_MemReviewReader((saved_review,)),
                veto_store=SQLiteSignalVetoStore(control.state_root / "vetoes.sqlite"),
            ),
        )

        start_d, end_d = date(2026, 3, 2), date(2026, 3, 10)
        cockpit_before = svc.get_cockpit(
            account_id="manual-reg",
            start_date=start_d,
            end_date=end_d,
            paper_account_id="paper-reg",
            strategy_id="s1",
        )
        trades_before = svc.list_trades(
            account_id="manual-reg", start_date=start_d, end_date=end_d
        )
        cal_before = svc.get_calendar(
            account_id="manual-reg", start_date=start_d, end_date=end_d
        )

        # 1. Partial sells (400 + 600) BOTH present with pro-rated risk_1r (400, 600).
        s1_trades = [t for t in trades_before.trades if t.instrument_id == 1]
        assert len(s1_trades) == 2
        assert [t.quantity for t in s1_trades] == [400.0, 600.0]
        assert [t.risk_1r for t in s1_trades] == [
            pytest.approx(400.0),
            pytest.approx(600.0),
        ]
        # Scale-in (500@10 + 500@12 -> SELL 1000@11): only TRANSFER_IN (100) open.
        s2_open = [
            t for t in trades_before.trades if t.instrument_id == 2 and not t.is_closed
        ]
        assert [t.quantity for t in s2_open] == [100.0]

        # 2. TRANSFER_IN (1000 CNY) counted in external inflow, NOT fabricated PnL.
        assert cockpit_before.cash_identity.net_external_inflow == pytest.approx(
            111_000.0
        )
        assert cockpit_before.cash_identity.reconciles is True

        # 3. Closed Stock 1 appears in Top-10 & segment_returns is populated.
        top_ids = [c.instrument_id for c in cockpit_before.top_contributors]
        assert 1 in top_ids
        assert len(cockpit_before.segment_returns) > 0

        # 4. Paper start-day funded account yields positive return & unscoped veto!
        _assert_cockpit_comparability_and_waterfall(svc, start_d, end_d, cockpit_before)

        # 5. Pure observation plan excluded; clean manual fill = waiting_as_planned.
        assert len(cockpit_before.plan_deviations) == 1
        assert cockpit_before.plan_deviations[0].plan_id == manual_plan.plan_id
        assert cockpit_before.plan_deviations[0].status == "waiting_as_planned"
        # e2 was bought on the observation day and settled the next day.
        assert cockpit_before.plan_deviations[0].matched_event_ids == ("e3", "e4")
        paper_cockpit = svc.get_cockpit(
            account_id="paper-reg", start_date=start_d, end_date=end_d
        )
        assert paper_cockpit.plan_deviations == ()

        # 6. Calendar reflects real saved review note on end_date!
        cal_by_d = {c.trade_date: c for c in cal_before}
        assert cal_by_d[end_d].has_review_note is True

        # 7. PIT future sentinel: REVERSAL dated Mar 15 (> end_date) -> ZERO change.
        journal.append(
            _make_ev(
                acct,
                "e10-fut-rev",
                AccountEventType.REVERSAL,
                "2026-03-15",
                "2026-03-15",
                rev="e5",
            )
        )
        cockpit_after = svc.get_cockpit(
            account_id="manual-reg",
            start_date=start_d,
            end_date=end_d,
            paper_account_id="paper-reg",
            strategy_id="s1",
        )
        trades_after = svc.list_trades(
            account_id="manual-reg", start_date=start_d, end_date=end_d
        )
        cal_after = svc.get_calendar(
            account_id="manual-reg", start_date=start_d, end_date=end_d
        )
        assert cockpit_after == cockpit_before
        assert trades_after == trades_before
        assert cal_after == cal_before
    finally:
        journal.close()
        pool.close_all()


def test_risk_overview_and_signals_use_market_valuation_and_asc_ic_sign(
    tmp_path: Path,
) -> None:
    """Risk overview & Signals v2 use market close prices and orient 'asc' factor IC."""
    control, lake_query = _seed_lake(tmp_path)
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    pool = SQLitePool(str(tmp_path / "strat.sqlite"))
    try:
        strat_store = SQLiteStrategySpecStore(pool)
        strat_store.init_schema()
        sig_store = SQLiteEodSignalStore(pool)
        sig_store.init_schema()

        # Active strategy with direction="asc" small-cap factor
        strat_store.save(
            StrategySpec(
                strategy_id="strat-asc",
                version=1,
                name="Asc Size",
                universe=UniverseMaskBlock(asset_class="stock"),
                alpha=AlphaRankingBlock(
                    factors=(
                        AlphaFactorTerm(
                            name="size", expression="eq.total_mv", direction="asc"
                        ),
                    ),
                    top_k=5,
                ),
                regime=RegimeExitBlock(),
                allocation=AllocationRebalanceBlock(enter_rank=5, exit_rank=10),
                execution=ExecutionAssumptionsBlock(),
                state="active",
                created_at=_NOW,
                updated_at=_NOW,
            )
        )

        acct = AccountDefinition(
            account_id="manual-val",
            kind=AccountKind.MANUAL,
            name="Valuation Account",
            opened_at=_NOW,
        )
        journal.create_account(acct)
        # Buy 1000 shares each @ 10.00 (equal 10k cost, 0 cash).
        # On 2026-03-15 (idx=13), Stock 1 is 29.50 (29.5k) vs Stock 2 10.00 (10k).
        journal.append_many(
            (
                create_account_event(
                    account=acct,
                    draft=AccountEventDraft(
                        event_id="v1",
                        event_type=AccountEventType.OPENING_CASH,
                        trade_date="2026-03-02",
                        settlement_date="2026-03-02",
                        recorded_at=_NOW,
                        idempotency_key="v1",
                        actor="t",
                        source=AccountEventSource.MANUAL_ENTRY,
                        gross_amount=Decimal("20000"),
                        net_cash=Decimal("20000"),
                    ),
                ),
                create_account_event(
                    account=acct,
                    draft=AccountEventDraft(
                        event_id="v2",
                        event_type=AccountEventType.BUY,
                        trade_date="2026-03-02",
                        settlement_date="2026-03-03",
                        recorded_at=_NOW,
                        idempotency_key="v2",
                        actor="t",
                        source=AccountEventSource.MANUAL_ENTRY,
                        instrument_id=InstrumentId(1),
                        quantity=Decimal("1000"),
                        price=Decimal("10"),
                        gross_amount=Decimal("10000"),
                        net_cash=Decimal("-10000"),
                    ),
                ),
                create_account_event(
                    account=acct,
                    draft=AccountEventDraft(
                        event_id="v3",
                        event_type=AccountEventType.BUY,
                        trade_date="2026-03-02",
                        settlement_date="2026-03-03",
                        recorded_at=_NOW,
                        idempotency_key="v3",
                        actor="t",
                        source=AccountEventSource.MANUAL_ENTRY,
                        instrument_id=InstrumentId(2),
                        quantity=Decimal("1000"),
                        price=Decimal("10"),
                        gross_amount=Decimal("10000"),
                        net_cash=Decimal("-10000"),
                    ),
                ),
            )
        )

        stub_lab = _StubFactorLab()
        risk_svc = PortfolioRiskOverviewQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            strategy_store=strat_store,
            factor_lab=stub_lab,
        )
        as_of = date(2026, 3, 15)
        overview = risk_svc.get_overview(account_id="manual-val", as_of_date=as_of)

        # Market value = 29,500 + 10,000 = 39,500 (NOT stale 20,000 cost basis!).
        assert overview.total_equity == pytest.approx(39_500.0)
        assert overview.top1_weight == pytest.approx(29_500.0 / 39_500.0, abs=0.0005)
        # Regression (Spec A3): KillSwitchPolicy + ContinuousRiskGate wired in overview!
        # Top1 weight (~74.7%) > default 35% halt_concentration -> decision triggered!
        assert overview.kill_switch_decision is not None
        assert "concentration" in overview.kill_switch_decision.reason
        cap_by_label = {c.label: c for c in overview.market_cap_exposures}
        assert "大盘 (>=500亿)" in cap_by_label
        assert "小盘 (<100亿)" in cap_by_label

        # Asc factor was negated before FactorLab evaluation -> healthy +0.08 IC!
        assert stub_lab.seen_expressions == ["-(eq.total_mv)"]
        assert overview.factor_health[0].status == "healthy"
        assert overview.factor_health[0].rolling_ic_60d == pytest.approx(0.08)

        # Signals v2 1R sizing uses live market value (29,500) for SW L1 concentration!
        sig_svc = SignalsQueryFacade(
            strategy_store=strat_store,
            signal_store=sig_store,
            reference_store=control,
            account_journal=journal,
            lake_query=lake_query,
        )
        sized = sig_svc.size_pre_trade_1r(
            Size1RQueryRequest(
                total_capital=Decimal("39500"),
                risk_pct=Decimal("0.01"),
                entry_price=Decimal("10"),
                stop_price=Decimal("9"),
                instrument_id=1,
                account_id="manual-val",
                as_of_date=as_of,
            )
        )
        assert float(sized.pre_buy_industry_weight) == pytest.approx(
            29_500.0 / 39_500.0, abs=0.001
        )
        # C1.2: account_id without as_of_date must be rejected (no client base trust)
        from ditto_application.exceptions import AppQueryError

        with pytest.raises(AppQueryError, match="total_capital"):
            sig_svc.size_pre_trade_1r(
                Size1RQueryRequest(
                    total_capital=Decimal("1000000"),
                    risk_pct=Decimal("0.01"),
                    entry_price=Decimal("10"),
                    stop_price=Decimal("9"),
                    instrument_id=1,
                    account_id="manual-val",
                    as_of_date=as_of,
                )
            )
        with pytest.raises(AppQueryError, match="as_of_date is required"):
            sig_svc.size_pre_trade_1r(
                Size1RQueryRequest(
                    total_capital=Decimal("999999"),
                    risk_pct=Decimal("0.01"),
                    entry_price=Decimal("10"),
                    stop_price=Decimal("9"),
                    instrument_id=1,
                    account_id="manual-val",
                    as_of_date=None,
                )
            )
    finally:
        journal.close()
        pool.close_all()


def _seed_two_manual_accounts_with_transfer_out(
    journal: SqliteAccountEventJournal,
    *,
    appreciated: bool,
) -> None:
    acct_a = AccountDefinition(
        account_id="manual-a",
        kind=AccountKind.MANUAL,
        name="Manual A",
        opened_at=_NOW,
    )
    acct_b = AccountDefinition(
        account_id="manual-b",
        kind=AccountKind.MANUAL,
        name="Manual B",
        opened_at=_NOW,
    )
    journal.create_account(acct_a)
    journal.create_account(acct_b)

    # Manual-A buys 1000 @ 10.00 on 2026-03-02, then TRANSFER_OUT 200 on 2026-03-04.
    journal.append_many(
        (
            create_account_event(
                account=acct_a,
                draft=AccountEventDraft(
                    event_id="ma-open",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-03-02",
                    settlement_date="2026-03-02",
                    recorded_at=_NOW,
                    idempotency_key="ma-open",
                    actor="u",
                    source=AccountEventSource.MANUAL_ENTRY,
                    gross_amount=Decimal("20000"),
                    net_cash=Decimal("20000"),
                ),
            ),
            create_account_event(
                account=acct_a,
                draft=AccountEventDraft(
                    event_id="ma-buy",
                    event_type=AccountEventType.BUY,
                    trade_date="2026-03-02",
                    settlement_date="2026-03-03",
                    recorded_at=_NOW,
                    idempotency_key="ma-buy",
                    actor="u",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(1),
                    quantity=Decimal("1000"),
                    price=Decimal("10"),
                    gross_amount=Decimal("10000"),
                    net_cash=Decimal("-10000"),
                ),
            ),
            create_account_event(
                account=acct_a,
                draft=AccountEventDraft(
                    event_id="ma-xfer-out",
                    event_type=AccountEventType.TRANSFER_OUT,
                    trade_date="2026-03-04",
                    settlement_date="2026-03-04",
                    recorded_at=_NOW,
                    idempotency_key="ma-xfer-out",
                    actor="u",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(1),
                    quantity=Decimal("200"),
                    price=Decimal("13" if appreciated else "10"),
                    gross_amount=Decimal("0" if appreciated else "2000"),
                ),
            ),
        )
    )
    # Manual-B buys 1000 @ 15.00 on 2026-03-03 and sells 1000 @ 14.00 on 2026-03-05
    # => true realized PnL is -1000 (NOT +4000 from cross-matching Manual-A @ 10!).
    journal.append_many(
        (
            create_account_event(
                account=acct_b,
                draft=AccountEventDraft(
                    event_id="mb-open",
                    event_type=AccountEventType.OPENING_CASH,
                    trade_date="2026-03-03",
                    settlement_date="2026-03-03",
                    recorded_at=_NOW,
                    idempotency_key="mb-open",
                    actor="u",
                    source=AccountEventSource.MANUAL_ENTRY,
                    gross_amount=Decimal("20000"),
                    net_cash=Decimal("20000"),
                ),
            ),
            create_account_event(
                account=acct_b,
                draft=AccountEventDraft(
                    event_id="mb-buy",
                    event_type=AccountEventType.BUY,
                    trade_date="2026-03-03",
                    settlement_date="2026-03-04",
                    recorded_at=_NOW,
                    idempotency_key="mb-buy",
                    actor="u",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(1),
                    quantity=Decimal("1000"),
                    price=Decimal("15"),
                    gross_amount=Decimal("15000"),
                    net_cash=Decimal("-15000"),
                ),
            ),
            create_account_event(
                account=acct_b,
                draft=AccountEventDraft(
                    event_id="mb-sell",
                    event_type=AccountEventType.SELL,
                    trade_date="2026-03-05",
                    settlement_date="2026-03-05",
                    recorded_at=_NOW,
                    idempotency_key="mb-sell",
                    actor="u",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(1),
                    quantity=Decimal("1000"),
                    price=Decimal("14"),
                    gross_amount=Decimal("14000"),
                    net_cash=Decimal("14000"),
                ),
            ),
        )
    )


@pytest.mark.parametrize("appreciated", [False, True])
def test_all_manual_isolates_fifo_handles_transfer_out_and_expands_metadata(
    tmp_path: Path,
    appreciated: bool,
) -> None:
    """ALL_MANUAL isolates FIFO per account, handles TRANSFER_OUT, & expands filters."""
    from ditto_application.processes.markets.calendar_workspace import (
        MarketsCalendarService,
    )
    from ditto_execution.contracts import SignalExecutionPlanRecord
    from ditto_execution.storage.sqlite.market_workspace import (
        SqliteMarketWorkspaceStore,
    )
    from ditto_execution.storage.sqlite.signal_plans import (
        SqliteSignalExecutionPlanStore,
    )
    from ditto_platform.foundation import SQLiteClient

    control, lake_query = _seed_lake(tmp_path)
    pool = SQLitePool(str(tmp_path / "trading.sqlite"))
    client = SQLiteClient(pool)
    journal = SqliteAccountEventJournal(client)
    plan_store = SqliteSignalExecutionPlanStore(client, ensure_schema=True)
    market_store = SqliteMarketWorkspaceStore(client, ensure_schema=True)
    meta_pool = SQLitePool(str(tmp_path / "meta.sqlite"))
    sig_store = SQLiteEodSignalStore(meta_pool)
    sig_store.init_schema()
    try:
        _seed_two_manual_accounts_with_transfer_out(journal, appreciated=appreciated)

        # Seed plan, review, veto, and sell execution plan on concrete Manual-A.
        plan = NextDayPlan(
            observation_date=date(2026, 3, 5),
            candidate_notes=(
                PlanCandidateNote(InstrumentId(1), "Watch BankA breakout"),
            ),
            next_day_plan="Keep above 10",
            created_at=_NOW,
            account_id="manual-a",
        )
        review = AccountPeriodReview(
            account_kind="manual",
            account_id="manual-a",
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 6),
            judgment="Good discipline",
            deviation="None",
            improvement="Respect stop",
            created_at=_NOW,
            evidence_ids=(f"manual-history:sha256:{'a' * 64}",),
        )
        veto_store = SQLiteSignalVetoStore(control.state_root / "vetoes.sqlite")
        veto_store.record_signal_veto(
            SignalVetoInput(
                signal_id="sig-ma-1",
                strategy_id="strat-1",
                signal_date=date(2026, 3, 4),
                instrument_id=1,
                ticker="000001.SZ",
                direction="buy",
                signal_weight=0.2,
                reference_price=12.0,
                veto_reason_code="WYCKOFF_UTAD",
                account_id="manual-a",
            )
        )
        plan_store.save_plan(
            SignalExecutionPlanRecord(
                plan_id="sp-ma-sell-1",
                account_id="manual-a",
                signal_date="2026-03-05",
                basis_close_date="2026-03-05",
                earliest_executable_date="2026-03-06",
                instrument_id=1,
                side="sell",
                planned_shares=400,
                plan_price=Decimal("14.00"),
                stop_price=None,
                target_price=None,
                risk_1r=None,
                status="pending",
                plan_version=1,
                confirmed_pending=None,
                legs=(),
                created_at=_NOW,
                updated_at=_NOW,
            )
        )

        cockpit_svc = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            readers=ReviewCockpitReaders(
                plan_reader=_MemPlanReader((plan,)),
                review_reader=_MemReviewReader((review,)),
                veto_store=veto_store,
            ),
        )
        for scope in ("manual-a", "ALL_MANUAL"):
            day_view = cockpit_svc.get_cockpit(
                account_id=scope, start_date=date(2026, 3, 4), end_date=date(2026, 3, 4)
            )
            identity = day_view.cash_identity
            terms = day_view.equity_conservation
            assert terms is not None
            assert terms.is_reconciled
            assert (
                terms.net_external_inflow
                == identity.net_external_inflow
                == (-2600 if appreciated else -2000)
            )
            assert identity.reconciles
            assert identity.discrepancy == 0
            if scope == "manual-a":
                earned = 1500 if appreciated else 900
                assert identity.net_pnl_after_fees == earned
                assert [c.pnl_amount for c in day_view.top_contributors] == [earned]
                assert {s.segment_type for s in day_view.segment_returns} == {
                    "market_cap",
                    "industry",
                }
                for group in day_view.segment_returns:
                    assert group.compounded_return == pytest.approx(earned / 11500)
                assert terms.realized_price_pnl == 0
        trades_view = cockpit_svc.list_trades(
            account_id="ALL_MANUAL",
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 10),
            include_overlays=False,
        )
        closed_trades = [t for t in trades_view.trades if t.is_closed]
        open_trades = [t for t in trades_view.trades if not t.is_closed]
        assert len(closed_trades) == 1
        assert closed_trades[0].entry_price == pytest.approx(15.0)
        assert closed_trades[0].exit_price == pytest.approx(14.0)
        assert closed_trades[0].net_pnl == pytest.approx(-1000.0)
        assert len(open_trades) == 1
        assert open_trades[0].quantity == pytest.approx(800.0)

        cockpit = cockpit_svc.get_cockpit(
            account_id="ALL_MANUAL",
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 10),
            strategy_id="strat-1",
        )
        assert len(cockpit.plan_deviations) == 1
        assert cockpit.plan_deviations[0].plan_id == plan.plan_id
        # Earlier fills and transfers cannot execute this plan.
        assert cockpit.plan_deviations[0].matched_event_ids == ()
        assert cockpit.plan_deviations[0].status == "unlinked_record"
        assert cockpit.comparability.veto_total_count == 1

        cal_cells = cockpit_svc.get_calendar(
            account_id="ALL_MANUAL",
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 10),
        )
        assert sum(c.plan_count for c in cal_cells) == 1
        assert any(c.has_review_note for c in cal_cells)

        # MarketsCalendarService under ALL_MANUAL aggregates holdings & sell plans.
        mkt_cal = MarketsCalendarService(
            lake_query=lake_query,
            reference_store=control,
            account_journal=journal,
            plan_store=plan_store,
            market_store=market_store,
            clock_fn=lambda: _NOW,
        )
        shares_by_iid, ever_held, plan_by_iid = mkt_cal._collect_holding_and_plan_state(
            clock=QueryClock.post_close(date(2026, 3, 6)),
            account_id="ALL_MANUAL",
        )
        assert shares_by_iid.get(1) == 800
        assert 1 in ever_held
        assert 1 in plan_by_iid
        assert plan_by_iid[1].plan_id == "sp-ma-sell-1"
    finally:
        journal.close()
        pool.close_all()
        meta_pool.close_all()


def test_get_calendar_fails_closed_when_persisted_review_row_is_tampered(
    tmp_path: Path,
) -> None:
    """Tampered SQLite account_period_review fails closed as AppValidationError."""
    from ditto_analysis.research.reviews import AccountPeriodReview
    from ditto_analysis.storage.sqlite.research import (
        SQLiteAccountPeriodReviewStore,
        SQLiteNextDayPlanStore,
    )
    from ditto_application.exceptions import AppValidationError
    from ditto_platform.foundation import SQLiteClient

    control, lake_query = _seed_lake(tmp_path)
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    try:
        journal.create_account(
            AccountDefinition(
                account_id="manual-tamper",
                kind=AccountKind.MANUAL,
                name="Manual Tamper",
                opened_at=_NOW,
            )
        )
        strat_store = SQLiteStrategySpecStore(pool)
        strat_store.init_schema()
        sig_store = SQLiteEodSignalStore(pool)
        sig_store.init_schema()
        veto_store = SQLiteSignalVetoStore(control.state_root / "vetoes.sqlite")
        client = SQLiteClient(pool)
        plan_store = SQLiteNextDayPlanStore(client)
        plan_store.init_schema()
        rev_store = SQLiteAccountPeriodReviewStore(client)
        rev_store.init_schema()
        rev_store.save(
            AccountPeriodReview(
                account_kind="manual",
                account_id="manual-tamper",
                start_date=date(2026, 3, 2),
                end_date=date(2026, 3, 6),
                judgment="正常复盘",
                deviation="无偏差",
                improvement="保持纪律",
                created_at=_NOW,
                evidence_ids=(f"manual-history:sha256:{'a' * 64}",),
            )
        )
        with pool.get_connection() as conn:
            conn.execute(
                "UPDATE account_period_review SET payload_json = '{\"bad\":1}'"
            )
            conn.commit()
        cockpit_svc = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            strategy_store=strat_store,
            readers=ReviewCockpitReaders(
                plan_reader=plan_store,
                review_reader=rev_store,
                veto_store=veto_store,
            ),
        )
        with pytest.raises(AppValidationError) as exc_info:
            cockpit_svc.get_calendar(
                account_id="manual-tamper",
                start_date=date(2026, 3, 2),
                end_date=date(2026, 3, 10),
            )
        assert exc_info.value.error_code == "ACCOUNT_REVIEW_INTEGRITY_INVALID"
    finally:
        journal.close()
        pool.close_all()


@pytest.mark.integration
@pytest.mark.parametrize("gross", ["0", "1000"])
def test_transfer_review_keeps_cost_and_reversed_prior_day_fee(
    tmp_path: Path, gross: str
) -> None:
    control, lake_query = _seed_lake(tmp_path)
    journal = SqliteAccountEventJournal(str(tmp_path / "review.sqlite"))
    meta_pool = SQLitePool(str(tmp_path / "review_meta.sqlite"))
    sig_store = SQLiteEodSignalStore(meta_pool)
    sig_store.init_schema()
    try:
        a = AccountDefinition(
            account_id="manual-1",
            kind=AccountKind.MANUAL,
            name="Manual 1",
            opened_at=_NOW,
        )
        journal.create_account(a)
        d0, d1, d2 = "2026-03-02", "2026-03-03", "2026-03-04"
        position = _make_ev(
            a,
            "stock",
            AccountEventType.TRANSFER_IN,
            d0,
            d0,
            iid=1,
            qty="100",
            px="10",
            gross=gross,
        )
        journal.append_many(
            (
                _make_ev(
                    a, "open", AccountEventType.OPENING_CASH, d0, d0, gross="1000"
                ),
                position,
                _make_ev(a, "fee", AccountEventType.FEE, d1, d1, gross="20"),
                _make_ev(a, "reverse", AccountEventType.REVERSAL, d2, d2, rev="fee"),
            )
        )
        service = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            readers=ReviewCockpitReaders(plan_reader=_MemPlanReader(())),
        )
        for scope in ("manual-1", "ALL_MANUAL"):
            day = service.get_cockpit(
                account_id=scope, start_date=date(2026, 3, 4), end_date=date(2026, 3, 4)
            )
            assert day.cash_identity.reconciles
            assert day.cash_identity.discrepancy == 0
            assert day.equity_conservation is not None
            assert day.equity_conservation.trading_fees_and_charges == Decimal("-20")
            assert day.cash_identity.net_pnl_after_fees == 170
        inception = service.get_cockpit(
            account_id="manual-1",
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 2),
        )
        assert [item.pnl_amount for item in inception.top_contributors] == [
            inception.cash_identity.net_pnl_after_fees
        ]
        d3 = "2026-03-05"
        journal.append(
            _make_ev(
                a, "cancel-transfer", AccountEventType.REVERSAL, d3, d3, rev="stock"
            )
        )
        for scope in ("manual-1", "ALL_MANUAL"):
            reverted = service.get_cockpit(
                account_id=scope, start_date=date(2026, 3, 5), end_date=date(2026, 3, 5)
            )
            assert reverted.cash_identity.net_pnl_after_fees == -300
            assert [item.pnl_amount for item in reverted.top_contributors] == [-300]
    finally:
        journal.close()
        meta_pool.close_all()


@pytest.mark.parametrize("same_day_correction", [True, False])
def test_review_fifo_follows_trade_days_for_late_entries(
    tmp_path: Path, same_day_correction: bool
) -> None:
    control, lake_query = _seed_lake(tmp_path)
    journal = SqliteAccountEventJournal(str(tmp_path / "review.sqlite"))
    meta_pool = SQLitePool(str(tmp_path / "review_meta.sqlite"))
    sig_store = SQLiteEodSignalStore(meta_pool)
    sig_store.init_schema()
    try:
        acc = AccountDefinition(
            account_id="late",
            kind=AccountKind.MANUAL,
            name="Late entry",
            opened_at=_NOW,
        )
        journal.create_account(acc)
        d0, d1, d2 = "2026-03-02", "2026-03-03", "2026-03-04"
        journal.append_many(
            (
                _make_ev(
                    acc, "open", AccountEventType.OPENING_CASH, d0, d0, gross="10000"
                ),
                _make_ev(
                    acc,
                    "first",
                    AccountEventType.BUY,
                    d1,
                    d1,
                    iid=1,
                    qty="100",
                    px="10",
                    gross="1000",
                ),
                _make_ev(
                    acc,
                    "late",
                    AccountEventType.BUY,
                    d1 if same_day_correction else d0,
                    d1 if same_day_correction else d0,
                    iid=1,
                    qty="100",
                    px="12",
                    gross="1200",
                ),
                _make_ev(
                    acc,
                    "sell",
                    AccountEventType.SELL,
                    d2,
                    d2,
                    iid=1,
                    qty="100",
                    px="13",
                    gross="1300",
                ),
            )
        )
        if same_day_correction:
            journal.append(
                _make_ev(
                    acc,
                    "repriced",
                    AccountEventType.CORRECTION,
                    d1,
                    d1,
                    iid=1,
                    qty="100",
                    px="11",
                    gross="1100",
                    correct_buy="first",
                )
            )
        service = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            readers=ReviewCockpitReaders(plan_reader=_MemPlanReader(())),
        )
        for scope in ("late", "ALL_MANUAL"):
            view = service.list_trades(
                account_id=scope,
                start_date=date(2026, 3, 2),
                end_date=date(2026, 3, 4),
                include_overlays=False,
            )
            assert [item.net_pnl for item in view.trades if item.is_closed] == [
                200 if same_day_correction else 100
            ]
    finally:
        journal.close()
        meta_pool.close_all()


@pytest.mark.parametrize(
    "case", ["control", "down", "net", "dividend", "transfer", "flat"]
)
def test_review_movement_controls_keep_capital_and_trade_identity(
    tmp_path: Path, case: str
) -> None:
    control, lake_query = _seed_lake(tmp_path)
    journal = SqliteAccountEventJournal(str(tmp_path / "review.sqlite"))
    meta_pool = SQLitePool(str(tmp_path / "review_meta.sqlite"))
    sig_store = SQLiteEodSignalStore(meta_pool)
    sig_store.init_schema()
    try:
        acct = AccountDefinition(
            account_id="flows", kind=AccountKind.MANUAL, name="Flows", opened_at=_NOW
        )
        journal.create_account(acct)
        d0, d1, d2 = "2026-03-02", "2026-03-03", "2026-03-04"
        journal.append(
            _make_ev(acct, "open", AccountEventType.OPENING_CASH, d0, d0, gross="10000")
        )
        day = 2
        if case == "dividend":
            day = 3
            journal.append(
                _make_ev(
                    acct, "div", AccountEventType.DIVIDEND, d1, d1, iid=1, gross="10"
                )
            )
        else:
            buy = (
                AccountEventType.TRANSFER_IN
                if case == "transfer"
                else AccountEventType.BUY
            )
            journal.append(
                _make_ev(
                    acct,
                    "lot",
                    buy,
                    d0,
                    d0,
                    iid=1,
                    qty="100",
                    px="10",
                    gross="1000",
                    net="-1005" if case == "net" else None,
                )
            )
            if case in ("down", "control"):
                journal.append(
                    _make_ev(
                        acct,
                        "sale",
                        AccountEventType.SELL,
                        d1,
                        d1,
                        iid=1,
                        qty="100",
                        px="13",
                        gross="1300",
                    )
                )
                journal.append(
                    _make_ev(
                        acct,
                        "repriced",
                        AccountEventType.CORRECTION,
                        d2,
                        d2,
                        iid=1,
                        qty="100",
                        px="9" if case == "down" else "11",
                        gross="900" if case == "down" else "1100",
                        correct_buy="lot",
                    )
                )
                day = 4
            elif case == "transfer":
                journal.append(
                    _make_ev(
                        acct,
                        "amend",
                        AccountEventType.CORRECTION,
                        d1,
                        d1,
                        iid=1,
                        qty="100",
                        px="10",
                        gross="1000",
                        correct_buy="lot",
                        corrected_type=buy,
                    )
                )
                day = 3
        service = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            readers=ReviewCockpitReaders(plan_reader=_MemPlanReader(())),
        )
        expected = {
            "dividend": 10,
            "control": 200,
            "down": 400,
            "transfer": 150,
            "net": -5,
            "flat": 0,
        }[case]
        start, end = date(2026, 3, 2), date(2026, 3, day)
        for scope in ("flows", "ALL_MANUAL"):
            actual = service.get_cockpit(
                account_id=scope, start_date=start, end_date=end
            )
            assert actual.cash_identity.net_pnl_after_fees == expected
            if case in ("control", "down", "dividend", "flat"):
                assert actual.brinson.portfolio_return == pytest.approx(
                    expected / 10000
                )
                if actual.style_attribution is not None:
                    assert actual.style_attribution.portfolio_return == pytest.approx(
                        expected / 10000
                    )
            if case in ("control", "down"):
                on_change = service.get_cockpit(
                    account_id=scope, start_date=end, end_date=end
                )
                assert on_change.brinson.portfolio_return == pytest.approx(
                    (expected - 300) / 10300
                )
                trades = service.list_trades(
                    account_id=scope,
                    start_date=start,
                    end_date=end,
                    include_overlays=False,
                )
                assert [
                    (t.entry_date, t.exit_date, t.net_pnl, t.is_closed)
                    for t in trades.trades
                ] == [(start, date(2026, 3, 3), expected, True)]
            assert [item.pnl_amount for item in actual.top_contributors] == [expected]
            if case == "dividend":
                assert actual.segment_returns == ()
            elif case == "flat":
                assert [s.compounded_return for s in actual.segment_returns] == [0, 0]
            elif case == "transfer":
                assert [
                    s.compounded_return for s in actual.segment_returns
                ] == pytest.approx([0.15, 0.15])
    finally:
        journal.close()
        meta_pool.close_all()


@pytest.mark.pit
@pytest.mark.parametrize("correct", ["manual", "paper"])
def test_review_uses_original_slot_for_paper_timing(
    tmp_path: Path, correct: str
) -> None:
    control, lake_query = _seed_lake(tmp_path)
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    pool = SQLitePool(str(tmp_path / "strat.sqlite"))
    try:
        strat_store = SQLiteStrategySpecStore(pool)
        strat_store.init_schema()
        sig_store = SQLiteEodSignalStore(pool)
        sig_store.init_schema()
        _seed_regression_model_strategy(strat_store, sig_store)
        d0, d2 = "2026-03-02", "2026-03-04"
        for kind, name, px in [
            (AccountKind.MANUAL, "manual", 11),
            (AccountKind.PAPER, "paper", 10),
        ]:
            acc = AccountDefinition(
                account_id=name, kind=kind, name=name, opened_at=_NOW
            )
            journal.create_account(acc)
            journal.append(
                _make_ev(
                    acc,
                    name + "-cash",
                    AccountEventType.OPENING_CASH,
                    d0,
                    d0,
                    gross="10000",
                )
            )
            original = 9 if correct == name else px
            journal.append(
                _make_ev(
                    acc,
                    name + "-lot",
                    AccountEventType.BUY,
                    d0,
                    d0,
                    iid=1,
                    qty="100",
                    px=str(original),
                    gross=str(original * 100),
                    signal_id="sig-" + name,
                )
            )
            if name == "paper":
                journal.append(
                    _make_ev(
                        acc,
                        "other",
                        AccountEventType.BUY,
                        d2,
                        d2,
                        iid=1,
                        qty="100",
                        px="13",
                        gross="1300",
                    )
                )
            if correct == name:
                journal.append(
                    _make_ev(
                        acc,
                        name + "-amend",
                        AccountEventType.CORRECTION,
                        d2,
                        d2,
                        iid=1,
                        qty="100",
                        px=str(px),
                        gross=str(px * 100),
                        signal_id="sig-" + name,
                        correct_buy=name + "-lot",
                    )
                )
        svc = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=control,
            signal_store=sig_store,
            strategy_store=strat_store,
            readers=ReviewCockpitReaders(plan_reader=_MemPlanReader(())),
        )
        before = svc.get_cockpit(
            account_id="manual",
            paper_account_id="paper",
            strategy_id="s1",
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 3),
        )
        assert before.alpha_waterfall is not None
        assert before.alpha_waterfall.delta_timing == pytest.approx(
            0.01 if correct == "manual" else -0.02
        )
        actual = svc.get_cockpit(
            account_id="manual",
            paper_account_id="paper",
            strategy_id="s1",
            start_date=date(2026, 3, 2),
            end_date=date(2026, 3, 10),
        )
        assert actual.alpha_waterfall is not None
        assert actual.alpha_waterfall.delta_timing == pytest.approx(-100 / 10000)
    finally:
        journal.close()
        pool.close_all()


@pytest.mark.pit
@pytest.mark.parametrize(
    ("invested", "market"),
    [
        (False, "normal"),
        (True, "normal"),
        (False, "missing"),
        (False, "flat"),
        (False, "mixed_index"),
        (False, "index_stale"),
        (False, "mixed_fresh"),
        (False, "mixed_reasons"),
        (False, "index_flat"),
        (False, "unpriced_basket"),
        (False, "stale"),
        (False, "mixed"),
        (False, "partial"),
    ],
)
def test_brinson_fallback_market_is_independent_of_unallocated_income(
    tmp_path: Path, invested: bool, market: str
) -> None:
    control, lake = _seed_lake(tmp_path, market=market)
    journal = SqliteAccountEventJournal(str(tmp_path / "review.sqlite"))
    pool = SQLitePool(str(tmp_path / "meta.sqlite"))
    try:
        store = SQLiteEodSignalStore(pool)
        store.init_schema()
        account = AccountDefinition(
            account_id="manual", kind=AccountKind.MANUAL, name="Income", opened_at=_NOW
        )
        journal.create_account(account)
        d0, d1 = "2026-03-02", "2026-03-03"
        journal.append(
            _make_ev(
                account, "open", AccountEventType.OPENING_CASH, d0, d0, gross="10000"
            )
        )
        if invested:
            journal.append(
                _make_ev(
                    account,
                    "all",
                    AccountEventType.BUY,
                    d0,
                    d0,
                    iid=2,
                    qty="1000",
                    px="10",
                    gross="10000",
                )
            )
        service = ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake,
            reference_store=control,
            signal_store=store,
            readers=ReviewCockpitReaders(plan_reader=_MemPlanReader(())),
        )

        def report():
            return service.get_cockpit(
                account_id="manual",
                start_date=date(2026, 3, 2),
                end_date=date(2026, 3, 5 if market.startswith("mixed") else 3),
                benchmark_index_code="000300.SH",
            ).brinson

        if invested:
            first_day = service.get_cockpit(
                account_id="manual",
                start_date=date(2026, 3, 2),
                end_date=date(2026, 3, 2),
                benchmark_index_code="000300.SH",
            ).brinson
            assert first_day.periods_count == 0
            assert first_day.benchmark_fallback_reason == "no_active_portfolio_periods"
        before = report()
        journal.append(
            _make_ev(
                account, "income", AccountEventType.DIVIDEND, d1, d1, iid=1, gross="10"
            )
        )
        after = report()
        if market == "mixed_reasons":
            assert after.periods_count == 3
            assert after.benchmark_fallback_reason == (
                "equal_weight_fallback(2/3 periods)+index_weights(1/3 periods)"
                "+index_constituent_prices_missing(1/3 periods)"
                "+no_pit_visible_index_weights(1/3 periods)"
            )
            return
        if market == "mixed_fresh":
            assert after.benchmark_fallback_reason == (
                "equal_weight_fallback(1/3 periods)+index_weights(2/3 periods)"
                "+no_pit_visible_index_weights(1/3 periods)"
            )
            assert after.benchmark_return == pytest.approx(1.075 * 14.5 / 11.5 - 1)
            return
        if market == "index_flat":
            assert after.periods_count == 1
            assert after.benchmark_return == 0.0
            assert after.benchmark_caliber == "index_weights"
            assert after.benchmark_fallback_reason is None
            return
        if market == "mixed_index":
            assert (
                after.benchmark_fallback_reason
                == "cash_proxy_missing_prices(1/3 periods)+index_weights(2/3 periods)"
                "+index_constituent_prices_missing(1/3 periods)"
            )
            assert after.benchmark_return == pytest.approx(14.5 / 11.5 - 1)
            return
        if market == "mixed":
            assert (
                after.benchmark_fallback_reason
                == "cash_proxy_missing_prices(1/3 periods)"
                "+equal_weight_fallback(2/3 periods)"
                "+no_pit_visible_index_weights(3/3 periods)"
            )
            assert after.benchmark_return == pytest.approx(
                (1 + 1.5 / 11.5 / 2) * (1 + 1.5 / 13 / 2) - 1
            )
            return
        if market == "partial":
            # One of two stocks has an updated price. The other keeps its mark.
            assert after.benchmark_return == pytest.approx(0.075)
            assert (
                after.benchmark_fallback_reason
                == "no_pit_visible_index_weights(1/1 periods)"
            )
            return
        if market != "normal":
            assert after.benchmark_return == 0
            assert after.portfolio_return == pytest.approx(0.001)
            reasons = {
                "stale": (
                    "equal_weight_fallback(1/1 periods)"
                    "+previous_prices_only(1/1 periods)"
                    "+no_pit_visible_index_weights(1/1 periods)"
                ),
                "unpriced_basket": (
                    "equal_weight_fallback(1/1 periods)"
                    "+previous_prices_only(1/1 periods)"
                    "+index_constituent_prices_missing(1/1 periods)"
                ),
                "index_stale": (
                    "index_weights(1/1 periods)+previous_prices_only(1/1 periods)"
                ),
                "missing": (
                    "cash_proxy_missing_prices(1/1 periods)"
                    "+no_pit_visible_index_weights(1/1 periods)"
                ),
                "flat": "no_pit_visible_index_weights(1/1 periods)",
            }
            assert after.benchmark_fallback_reason == reasons[market]
            expected_method = (
                "index_weights" if market == "index_stale" else "equal_weight_fallback"
            )
            assert after.benchmark_caliber == expected_method
            return
        # The two eligible industries rose 15% and 0% respectively.
        assert before.benchmark_return == pytest.approx(0.075)
        assert after.portfolio_return == pytest.approx(0.001)
        assert after.benchmark_return == pytest.approx(before.benchmark_return)
        assert after.excess_return == pytest.approx(0.001 - 0.075)
        if invested:
            assert any("当日行业拆分不可用" in b.bucket for b in after.buckets)
    finally:
        journal.close()
        pool.close_all()
