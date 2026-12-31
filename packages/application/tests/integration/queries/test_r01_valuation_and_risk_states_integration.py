"""local-240 R01, D01, D02, and 评15 calendar-aware valuation & risk matrix tests."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from ditto_analysis.research.plans import NextDayPlan
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.dividend_actions import AccountTrustQueryService
from ditto_application.queries.portfolio_risk import PortfolioRiskOverviewQueryService
from ditto_application.queries.review_cockpit import (
    ReviewCockpitQueryService,
    ReviewCockpitReaders,
)
from ditto_application.queries.review_markdown_export import (
    render_periodic_review_markdown,
)
from ditto_application.queries.today_summary import TodaySummaryQueryService
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    FlowPosition,
    create_account_event,
)
from ditto_strategy.specs.store import SQLiteEodSignalStore, SQLiteStrategySpecStore

_OPENED_AT = datetime(2026, 5, 29, 1, 0, tzinfo=UTC)
_IID_A = 688981
_IID_B = 600519


class _EmptyPlanReader:
    def get(self, plan_id: str) -> NextDayPlan | None:
        del plan_id
        return None

    def list_recent(self, *, limit: int = 20) -> tuple[NextDayPlan, ...]:
        del limit
        return ()

    def list_by_observation(
        self, observation_date: str, *, limit: int = 20
    ) -> tuple[NextDayPlan, ...]:
        del observation_date, limit
        return ()


@dataclass(frozen=True)
class _Env:
    ref: ReferenceStore
    cat: LakeCatalogStore
    writer: LakePartitionWriter
    lake: LakeQueryService
    journal: SqliteAccountEventJournal
    pool: SQLitePool
    strat_store: SQLiteStrategySpecStore
    sig_store: SQLiteEodSignalStore

    def close(self) -> None:
        self.journal.close()
        self.pool.close_all()


def _eq_row(
    iid: int,
    td: date,
    close: float,
    *,
    is_suspended: bool = False,
    adj_status: str = "OK",
) -> dict[str, object]:
    return {
        "instrument_id": iid,
        "trade_date": td,
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "pre_close": close,
        "volume": 0.0 if is_suspended else 100_000.0,
        "amount": 0.0 if is_suspended else close * 100_000.0,
        "adj_factor": 1.0,
        "up_limit": round(close * 1.1, 2),
        "down_limit": round(close * 0.9, 2),
        "limit_rule": "10pct",
        "adj_status": adj_status,
        "is_suspended": is_suspended,
    }


def _build_env(
    tmp_path: Path,
    *,
    cal_start: date = date(2026, 5, 25),
    cal_end: date = date(2026, 6, 30),
    closed_weekdays: set[date] | None = None,
) -> _Env:
    ref = ReferenceStore(tmp_path / "reference.sqlite")
    cat = LakeCatalogStore(tmp_path / "catalog.sqlite")
    closed_set = closed_weekdays or set()
    cal_rows: list[tuple[date, bool]] = []
    cur = cal_start
    while cur <= cal_end:
        is_open = cur.weekday() < 5 and cur not in closed_set
        cal_rows.append((cur, is_open))
        cur += timedelta(days=1)
    ref.upsert_trading_calendar("SSE", cal_rows)
    ref.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=_IID_A,
                vendor_code="688981.SH",
                ticker="688981",
                name="中芯国际",
                exchange="SSE",
                asset_class="stock",
                board="STAR",
                list_date=date(2020, 7, 16),
            ),
            InstrumentMasterRow(
                instrument_id=_IID_B,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                exchange="SSE",
                asset_class="stock",
                board="MAIN",
                list_date=date(2001, 8, 27),
            ),
        ]
    )
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat)
    reader = LakePartitionReader(lake_root=lake_root)
    lake = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat),
        reference_store=ref,
    )
    journal = SqliteAccountEventJournal(str(tmp_path / "workstation.sqlite"))
    pool = SQLitePool(str(tmp_path / "strategies.sqlite"))
    strat_store = SQLiteStrategySpecStore(pool)
    strat_store.init_schema()
    sig_store = SQLiteEodSignalStore(pool)
    sig_store.init_schema()
    return _Env(
        ref=ref,
        cat=cat,
        writer=writer,
        lake=lake,
        journal=journal,
        pool=pool,
        strat_store=strat_store,
        sig_store=sig_store,
    )


def _ev(
    acct: AccountDefinition,
    eid: str,
    etype: AccountEventType,
    td: str,
    *,
    iid: int | None = None,
    qty: str = "0",
    px: str = "0",
    gross: str = "0",
    net: str | None = None,
    flow_position: FlowPosition | None = None,
) -> AccountEvent:
    net_val = Decimal(net) if net is not None else Decimal(gross)
    return create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_id=eid,
            event_type=etype,
            trade_date=td,
            settlement_date=td,
            recorded_at=_OPENED_AT,
            idempotency_key=f"k-{eid}",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(iid) if iid is not None else None,
            quantity=Decimal(qty),
            price=Decimal(px),
            gross_amount=Decimal(gross),
            fees=Decimal("0"),
            tax=Decimal("0"),
            net_cash=net_val,
            flow_position=flow_position,
        ),
    )


def _seed_manual_jia(journal: SqliteAccountEventJournal) -> AccountDefinition:
    acct = AccountDefinition(
        account_id="manual-jia",
        kind=AccountKind.MANUAL,
        name="Manual 甲",
        opened_at=_OPENED_AT,
        currency="CNY",
    )
    journal.create_account(acct)
    journal.append_many(
        (
            _ev(
                acct,
                "jia-in",
                AccountEventType.OPENING_CASH,
                "2026-05-29",
                gross="327868.00",
                net="327868.00",
            ),
            _ev(
                acct,
                "jia-buy",
                AccountEventType.BUY,
                "2026-06-01",
                iid=_IID_A,
                qty="700",
                px="106.90",
                gross="74830.00",
                net="-74830.00",
            ),
            _ev(
                acct,
                "jia-sell",
                AccountEventType.SELL,
                "2026-06-03",
                iid=_IID_A,
                qty="300",
                px="106.90",
                gross="32070.00",
                net="32070.00",
            ),
        )
    )
    return acct


@pytest.mark.integration
@pytest.mark.pit
def test_r01_manual_jia_calendar_matrix_0605_0608_0615_0616_0617_1227(
    tmp_path: Path,
) -> None:
    """R01: Exact close, closed-day carry, open missing quote, future & unknown cal."""
    # Treat 2026-06-08 as a closed holiday so we test explicit closed_day_carry.
    env = _build_env(
        tmp_path,
        cal_start=date(2026, 5, 25),
        cal_end=date(2026, 6, 30),
        closed_weekdays={date(2026, 6, 8)},
    )
    try:
        _seed_manual_jia(env.journal)
        # Complete bars 06-01..06-05; NO 06-15..06-17 bars; future sentinel 06-18!
        rows = [
            _eq_row(_IID_A, date(2026, 6, 1), 106.90),
            _eq_row(_IID_A, date(2026, 6, 2), 100.00),
            _eq_row(_IID_A, date(2026, 6, 3), 106.90),
            _eq_row(_IID_A, date(2026, 6, 4), 70.00),
            _eq_row(_IID_A, date(2026, 6, 5), 38.00),
            # Future sentinel after 06-17 must NEVER backfill 06-17!
            _eq_row(_IID_A, date(2026, 6, 18), 120.00),
        ]
        env.writer.write_partition(
            "eq_bar_daily", pl.DataFrame(rows), partition_key="2026"
        )

        cockpit_svc = ReviewCockpitQueryService(
            journal=env.journal,
            lake_query=env.lake,
            reference_store=env.ref,
            signal_store=env.sig_store,
            strategy_store=env.strat_store,
            readers=ReviewCockpitReaders(plan_reader=_EmptyPlanReader()),
        )
        trust_svc = AccountTrustQueryService(
            journal=env.journal,
            lake_query=env.lake,
            reference_store=env.ref,
        )
        ledger_q = AccountLedgerQuery(journal=env.journal, lake_query=env.lake)

        # 06-05: complete exact close 38.00 -> equity 300,308, unrealized -27,560
        c0605 = cockpit_svc.get_cockpit(
            account_id="manual-jia",
            start_date=date(2026, 5, 29),
            end_date=date(2026, 6, 5),
        )
        assert c0605.opening_valuation_complete is True
        assert c0605.ending_valuation_complete is True
        assert c0605.daily_valuation_complete is True
        assert c0605.cash_identity.ending_equity == pytest.approx(300308.0)
        assert c0605.cash_identity.net_pnl_after_fees == pytest.approx(-27560.0)
        assert c0605.cash_identity.reconciles is True
        assert c0605.twr_rate == pytest.approx(-27560.0 / 327868.0, abs=1e-4)
        md_0605 = render_periodic_review_markdown(cockpit=c0605, tag_stats=()).markdown
        assert "已闭合" in md_0605

        # 06-08 (closed calendar day): carries 06-05 38.00 as closed_day_carry
        l0608 = ledger_q.get_for_display(
            kind="manual",
            account_id="manual-jia",
            as_of="2026-06-08",
            recorded_through=None,
            valuation_clock=QueryClock.post_close(date(2026, 6, 8)),
        )
        assert l0608.snapshot.valuation_complete is True
        assert l0608.snapshot.positions[0].valuation_status == "closed_day_carry"
        assert l0608.snapshot.positions[0].quote_date == "2026-06-05"
        assert l0608.snapshot.positions[0].last_price == Decimal("38.0000")

        # 06-15, 06-16, 06-17: open trading days missing quote -> fail closed!
        for target_d in (date(2026, 6, 15), date(2026, 6, 16), date(2026, 6, 17)):
            c = cockpit_svc.get_cockpit(
                account_id="manual-jia",
                start_date=date(2026, 5, 29),
                end_date=target_d,
            )
            assert c.ending_valuation_complete is False
            assert c.daily_valuation_complete is False
            assert c.cash_identity.reconciles is False
            assert c.cash_identity.cash_reconciled is True
            assert c.cash_identity.ending_equity is None
            assert c.cash_identity.net_pnl_after_fees is None
            assert c.cash_identity.is_zero_change is False
            assert c.twr_rate is None
            assert c.mwr_xirr_rate is None
            assert c.required_position_count == 1
            assert c.valued_position_count == 0
            assert c.missing_quote_instruments == (_IID_A,)
            assert c.equity_conservation is not None
            assert c.equity_conservation.is_reconciled is False
            assert c.equity_conservation.cash_reconciled is True

            md = render_periodic_review_markdown(cockpit=c, tag_stats=()).markdown
            assert "缺价待核" in md
            assert "已闭合" not in md
            assert "持平" not in md

            perf = trust_svc.get_performance_summary(
                account_id="manual-jia",
                start_date=date(2026, 5, 29),
                end_date=target_d,
            )
            assert perf.ending_valuation_complete is False
            assert perf.conservation.is_reconciled is False
            assert perf.twr_rate is None
            assert perf.mwr_xirr_rate is None
            assert perf.missing_ending_instruments == (_IID_A,)
            (ev_pos,) = perf.ending_valuations
            assert ev_pos.close_price is None
            assert ev_pos.market_value is None
            assert ev_pos.valuation_status == "missing_quote"
            assert ev_pos.reference_price == Decimal("38.0000")
            assert ev_pos.reference_quote_date == date(2026, 6, 5)
            assert ev_pos.cost_basis_value == Decimal("42760.00")

            # Trades view must NOT emit fake 0.0 or stale 38.00 MTM
            tview = cockpit_svc.list_trades(
                account_id="manual-jia",
                start_date=date(2026, 5, 29),
                end_date=target_d,
                include_overlays=False,
            )
            open_trades = [t for t in tview.trades if not t.is_closed]
            assert len(open_trades) == 1
            assert open_trades[0].mtm_valuation_complete is False
            assert open_trades[0].net_pnl is None
            assert open_trades[0].exit_price is None
            assert open_trades[0].mtm_reference_price == pytest.approx(38.0)
            assert open_trades[0].mtm_reference_quote_date == date(2026, 6, 5)

        # 12-27 outside trading_calendar -> calendar_unknown fail-closed
        l1227 = ledger_q.get_for_display(
            kind="manual",
            account_id="manual-jia",
            as_of="2026-12-27",
            recorded_through=None,
            valuation_clock=QueryClock.post_close(date(2026, 12, 27)),
        )
        assert l1227.snapshot.valuation_complete is False
        assert l1227.snapshot.positions[0].valuation_status == "calendar_unknown"
        assert l1227.snapshot.positions[0].reference_price == Decimal("120.0000")
    finally:
        env.close()


@pytest.mark.integration
@pytest.mark.pit
def test_r01_opening_missing_mid_period_partial_empty_and_suspended(
    tmp_path: Path,
) -> None:
    """R01: Opening missing, mid-period missing, 1/2 partial, empty, suspended row."""
    env = _build_env(tmp_path)
    try:
        acct = _seed_manual_jia(env.journal)
        # Seed 06-02..06-05 (NO 06-01 close!) and missing 06-03 for mid-period check
        env.writer.write_partition(
            "eq_bar_daily",
            pl.DataFrame(
                [
                    _eq_row(_IID_A, date(2026, 6, 2), 100.00),
                    _eq_row(_IID_A, date(2026, 6, 4), 70.00),
                    _eq_row(_IID_A, date(2026, 6, 5), 38.00),
                    # Explicit suspension row on 06-15 counts as valid suspended_quote!
                    _eq_row(_IID_A, date(2026, 6, 15), 38.00, is_suspended=True),
                ]
            ),
            partition_key="2026",
        )
        cockpit_svc = ReviewCockpitQueryService(
            journal=env.journal,
            lake_query=env.lake,
            reference_store=env.ref,
            signal_store=env.sig_store,
            strategy_store=env.strat_store,
            readers=ReviewCockpitReaders(plan_reader=_EmptyPlanReader()),
        )
        ledger_q = AccountLedgerQuery(journal=env.journal, lake_query=env.lake)

        # Opening missing quote: 06-02..06-05 (06-01 close missing!)
        c_open = cockpit_svc.get_cockpit(
            account_id="manual-jia",
            start_date=date(2026, 6, 2),
            end_date=date(2026, 6, 5),
        )
        assert c_open.opening_valuation_complete is False
        assert c_open.ending_valuation_complete is True
        assert c_open.cash_identity.opening_equity is None
        assert c_open.cash_identity.ending_equity == pytest.approx(300308.0)
        assert c_open.cash_identity.net_pnl_after_fees is None
        assert c_open.cash_identity.reconciles is False
        assert c_open.twr_rate is None
        assert c_open.mwr_xirr_rate is None

        # Explicit suspension valuation row on 06-15 is accepted
        l_susp = ledger_q.get_for_display(
            kind="manual",
            account_id="manual-jia",
            as_of="2026-06-15",
            recorded_through=None,
            valuation_clock=QueryClock.post_close(date(2026, 6, 15)),
        )
        assert l_susp.snapshot.valuation_complete is True
        assert l_susp.snapshot.positions[0].valuation_status == "suspended_quote"

        # Restore 06-01 close -> ends complete, mid-period 06-03 missing!
        env.writer.write_partition(
            "eq_bar_daily",
            pl.DataFrame(
                [
                    _eq_row(_IID_A, date(2026, 6, 1), 106.90),
                    _eq_row(_IID_A, date(2026, 6, 2), 100.00),
                    _eq_row(_IID_A, date(2026, 6, 4), 70.00),
                    _eq_row(_IID_A, date(2026, 6, 5), 38.00),
                    _eq_row(_IID_A, date(2026, 6, 15), 38.00, is_suspended=True),
                ]
            ),
            partition_key="2026",
        )
        c_mid = cockpit_svc.get_cockpit(
            account_id="manual-jia",
            start_date=date(2026, 6, 2),
            end_date=date(2026, 6, 5),
        )
        assert c_mid.opening_valuation_complete is True
        assert c_mid.ending_valuation_complete is True
        assert c_mid.daily_valuation_complete is False
        assert c_mid.twr_rate is None
        assert c_mid.cash_identity.ending_equity == pytest.approx(300308.0)

        # Partial holding: add 100 _IID_B with NO quote on 06-05 (1 of 2 valued)
        env.journal.append(
            _ev(
                acct,
                "jia-buy-b",
                AccountEventType.BUY,
                "2026-06-04",
                iid=_IID_B,
                qty="100",
                px="100.00",
                gross="10000.00",
                net="-10000.00",
            )
        )
        c_partial = cockpit_svc.get_cockpit(
            account_id="manual-jia",
            start_date=date(2026, 5, 29),
            end_date=date(2026, 6, 5),
        )
        assert c_partial.ending_valuation_complete is False
        assert c_partial.required_position_count == 2
        assert c_partial.valued_position_count == 1
        assert c_partial.missing_quote_instruments == (_IID_B,)

        # Empty positions account -> no stock quotes required, complete!
        empty_acct = AccountDefinition(
            account_id="cash-empty",
            kind=AccountKind.MANUAL,
            name="空仓账户",
            opened_at=_OPENED_AT,
            currency="CNY",
        )
        env.journal.create_account(empty_acct)
        env.journal.append(
            _ev(
                empty_acct,
                "ce-in",
                AccountEventType.OPENING_CASH,
                "2026-05-29",
                gross="50000.00",
                net="50000.00",
            )
        )
        c_empty = cockpit_svc.get_cockpit(
            account_id="cash-empty",
            start_date=date(2026, 5, 29),
            end_date=date(2026, 6, 15),
        )
        assert c_empty.opening_valuation_complete is True
        assert c_empty.ending_valuation_complete is True
        assert c_empty.daily_valuation_complete is True
        assert c_empty.cash_reconciled is True
        assert c_empty.required_position_count == 0
        assert c_empty.valued_position_count == 0
    finally:
        env.close()


@pytest.mark.integration
@pytest.mark.pit
def test_d02_risk_states_missing_valuation_unclassified_and_realized_dd_20d(
    tmp_path: Path,
) -> None:
    """D02 & 评15: missing_valuation, unclassified tracking, >=20d realized DD ready."""
    env = _build_env(tmp_path, cal_start=date(2026, 4, 1), cal_end=date(2026, 6, 30))
    try:
        acct = AccountDefinition(
            account_id="risk-acct",
            kind=AccountKind.MANUAL,
            name="风险测试账户",
            opened_at=datetime(2026, 5, 1, tzinfo=UTC),
            currency="CNY",
        )
        env.journal.create_account(acct)
        env.journal.append_many(
            (
                _ev(
                    acct,
                    "r-in",
                    AccountEventType.OPENING_CASH,
                    "2026-05-01",
                    gross="100000.00",
                    net="100000.00",
                ),
                _ev(
                    acct,
                    "r-buy",
                    AccountEventType.BUY,
                    "2026-05-04",
                    iid=_IID_A,
                    qty="100",
                    px="100.00",
                    gross="10000.00",
                    net="-10000.00",
                ),
            )
        )
        open_days = env.ref.list_trading_days(date(2026, 5, 4), date(2026, 6, 5))
        assert len(open_days) >= 23
        # 23 valid open-day bars (-0.75% equity DD on 100k nav -> -750)
        eq_rows = []
        for idx, day in enumerate(open_days):
            px = 100.0 if idx < 5 else (92.5 if idx == 15 else 99.0)
            eq_rows.append(_eq_row(_IID_A, day, px))
        env.writer.write_partition(
            "eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2026"
        )

        risk_svc = PortfolioRiskOverviewQueryService(
            journal=env.journal,
            lake_query=env.lake,
            reference_store=env.ref,
            strategy_store=env.strat_store,
        )
        # 23 valued days -> realized DD ready & unclassified tracked explicitly
        ov_ready = risk_svc.get_overview(
            account_id="risk-acct", as_of_date=open_days[-1]
        )
        assert ov_ready.account_state == "ready"
        assert ov_ready.is_valuation_complete is True
        assert ov_ready.realized_account_observation_days >= 20
        assert ov_ready.realized_account_max_drawdown_rate == pytest.approx(
            -0.0075, abs=0.0005
        )
        assert ov_ready.unclassified_industry_count == 1
        assert ov_ready.unclassified_industry_weight is not None
        assert ov_ready.unclassified_industry_weight > 0.0

        # Open day with missing quote (2026-06-15) -> missing_valuation state!
        ov_missing = risk_svc.get_overview(
            account_id="risk-acct", as_of_date=date(2026, 6, 15)
        )
        assert ov_missing.account_state == "missing_valuation"
        assert ov_missing.is_valuation_complete is False
        assert ov_missing.available_cash_cny == pytest.approx(90000.0)
        assert ov_missing.position_count == 1
        assert ov_missing.total_equity is None
        assert ov_missing.cash_weight is None
        assert ov_missing.top1_weight is None
        assert ov_missing.hhi is None
        assert ov_missing.industry_exposures == ()
        assert ov_missing.kill_switch_decision is None
        assert ov_missing.missing_price_instruments == (_IID_A,)
        # Missing open days (06-08..06-15) must NOT inflate realized observation days!
        assert (
            ov_missing.realized_account_observation_days
            == ov_ready.realized_account_observation_days
        )

        # Today summary with no bar past 06-05 honestly labels as_of=06-05 (D01)
        today_svc = TodaySummaryQueryService(
            lake_query=env.lake,
            reference_store=env.ref,
            catalog_store=env.cat,
            account_journal=env.journal,
        )
        summary_stale = today_svc.get_summary(
            clock=QueryClock.post_close(date(2026, 6, 15)),
            account_id="risk-acct",
        )
        assert summary_stale.account_pnl is not None
        assert summary_stale.account_pnl.as_of == "2026-06-05"
        assert summary_stale.account_pnl.valuation_complete is True

        # Once another stock advances market date to 06-15, missing _IID_A fails closed!
        env.writer.write_partition(
            "eq_bar_daily",
            pl.DataFrame([*eq_rows, _eq_row(_IID_B, date(2026, 6, 15), 1500.0)]),
            partition_key="2026",
        )
        summary_missing = today_svc.get_summary(
            clock=QueryClock.post_close(date(2026, 6, 15)),
            account_id="risk-acct",
        )
        assert summary_missing.account_pnl is not None
        assert summary_missing.account_pnl.as_of == "2026-06-15"
        assert summary_missing.account_pnl.valuation_complete is False
        assert summary_missing.account_pnl.reconciles is False
        assert summary_missing.account_pnl.missing_price_instruments == (_IID_A,)
    finally:
        env.close()
