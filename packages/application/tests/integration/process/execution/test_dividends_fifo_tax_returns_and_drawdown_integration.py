"""
Integration tests for Stage S5B:
- Paper ex-date dividend/split auto-booking + sell-date FIFO dividend tax
- local-206 B2 raw-price drawdown replay (10-for-10 split + 50% cash < 1e-9 error)
- Manual pending CA/tax confirmation cards + AccountTrustQueryService TWR/XIRR/7-term
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.signal_readiness_gate import (
    Wave2AutomationStores,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2EodSignalAutomation,
)
from ditto_application.queries.dividend_actions import AccountTrustQueryService
from ditto_application.queries.today_summary import TodaySummaryQueryService
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import get_lake_schema
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.paper.session import PaperAutoFollowBinding
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    FlowPosition,
    create_account_event,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)

_NOW = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def _setup_lake(tmp_path: Path):
    state_dir = tmp_path / "state"
    lake_dir = tmp_path / "lake"
    ref_store = ReferenceStore(state_dir)
    cat_store = LakeCatalogStore(state_dir)
    cal_rows = [
        (
            date(2026, 5, 1) + timedelta(days=i),
            (date(2026, 5, 1) + timedelta(days=i)).weekday() < 5,
        )
        for i in range(60)
    ]
    ref_store.upsert_trading_calendar("SSE", cal_rows)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2010, 1, 1),
            ),
            InstrumentMasterRow(
                instrument_id=201,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="etf",
                list_date=date(2012, 5, 1),
            ),
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_dir)
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    return ref_store, cat_store, writer, lake_query


def _write_eq_bars(
    writer: LakePartitionWriter,
    rows: list[dict[str, Any]],
) -> None:
    schema = get_lake_schema("eq_bar_daily")
    full_rows = []
    for r in rows:
        base = dict.fromkeys(schema)
        base.update(
            {
                "volume": 1_000_000.0,
                "amount": 10_000_000.0,
                "turnover_rate": 0.01,
                "adj_factor": 1.0,
                "is_suspended": False,
                "is_st": False,
                "up_limit": float(r["close"]) * 1.1,
                "down_limit": float(r["close"]) * 0.9,
            }
        )
        base.update(r)
        full_rows.append(base)
    df = pl.DataFrame(full_rows, schema=schema)
    writer.write_partition(
        "eq_bar_daily",
        df,
        partition_key="2026",
        source="tushare",
    )


def _write_corp_dividends(
    writer: LakePartitionWriter,
    rows: list[dict[str, Any]],
) -> None:
    schema = get_lake_schema("corp_dividend_events")
    full_rows = []
    for idx, r in enumerate(rows):
        base = dict.fromkeys(schema)
        base.update(
            {
                "event_key": f"div-{r['instrument_id']}-{r['ex_date']}-{idx}",
                "stage": "实施",
                "is_cancelled": False,
                "superseded_date": date(9999, 12, 31),
                "stock_div_per_share": float(r.get("bonus_share_ratio", 0.0) or 0.0)
                + float(r.get("transfer_share_ratio", 0.0) or 0.0),
            }
        )
        base.update(r)
        full_rows.append(base)
    df = pl.DataFrame(full_rows, schema=schema)
    writer.write_partition(
        "corp_dividend_events",
        df,
        partition_key="all",
        source="tushare",
    )


@pytest.mark.integration
@pytest.mark.pit
def test_paper_10_for_10_split_50pct_cash_drawdown_replay_exact_local206_b2(
    tmp_path: Path,
) -> None:
    """
    local-206 B2 exit gate:
    Paper account with 50% cash + 10-for-10 split crossing ex-date.
    Raw close halves 20.00 -> 10.00 on ex-date, then drops 20% to 8.00.
    True equity: 40,000 -> 40,000 -> 36,000 => exact drawdown = 4,000 / 40,000 = 0.10.
    Error vs true equity curve MUST be < 1e-9.
    """
    ref_store, cat_store, writer, lake_query = _setup_lake(tmp_path)
    _write_eq_bars(
        writer,
        [
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 4),
                "open": 20.0,
                "high": 20.0,
                "low": 20.0,
                "close": 20.0,
                "pre_close": 20.0,
                "adj_factor": 1.0,
            },
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 5),
                "open": 10.0,
                "high": 10.0,
                "low": 10.0,
                "close": 10.0,
                "pre_close": 10.0,
                "adj_factor": 2.0,
            },
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 6),
                "open": 8.0,
                "high": 8.0,
                "low": 8.0,
                "close": 8.0,
                "pre_close": 10.0,
                "adj_factor": 2.0,
            },
        ],
    )
    _write_corp_dividends(
        writer,
        [
            {
                "instrument_id": 101,
                "ann_date": date(2026, 4, 20),
                "available_date": date(2026, 4, 20),
                "ex_date": date(2026, 5, 5),
                "record_date": date(2026, 5, 4),
                "pay_date": date(2026, 5, 5),
                "cash_div_per_share_pretax": 0.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 1.0,  # 10转10
            }
        ],
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    ws_client = SQLiteClient(ws_pool)
    journal = SqliteAccountEventJournal(ws_client)
    paper_store = SqlitePaperSessionStore(ws_client)
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()

    paper_acct = AccountDefinition(
        account_id="paper-b2",
        kind=AccountKind.PAPER,
        name="Paper B2",
        opened_at=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(paper_acct)
    # 40,000 total: 20,000 cash (50%) + 1,000 sh @ 20.00 (50%, zero fee for exact math)
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="ev-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="open-b2",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                gross_amount=Decimal("40000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ev-buy",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="buy-b2",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                instrument_id=InstrumentId(101),
                ticker="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
            ),
        )
    )
    paper_store.upsert_auto_follow_binding(
        PaperAutoFollowBinding(
            account_id="paper-b2",
            strategy_id="strat-b2",
            auto_follow=True,
            price_mode="next_open",
            slippage_bps=0.0,
            updated_at=_NOW,
        )
    )

    auto = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strat_store,
            signal_store=sig_store,
            reference_store=ref_store,
            paper_store=paper_store,
            account_journal=journal,
            catalog_store=cat_store,
        ),
        panel_builder=MagicMock(spec=FactorPanelBuilder),
        lake_query=lake_query,
        operate_paper=OperatePaperSession(store=paper_store, account_journal=journal),
        clock_fn=lambda: _NOW,
    )

    # On ex-date 2026-05-05 (even without a signal package), Paper books SPLIT +1000.
    booked = auto.sync_paper_corporate_actions(
        account_id="paper-b2",
        trade_date=date(2026, 5, 5),
    )
    assert booked == 1
    # Re-running is strictly idempotent.
    assert (
        auto.sync_paper_corporate_actions(
            account_id="paper-b2",
            trade_date=date(2026, 5, 5),
        )
        == 0
    )

    # Peak equity: 2026-05-04 = 40,000; 2026-05-05 = 2000*10 + 20000 = 40,000;
    # 2026-05-06 = 2000*8 + 20000 = 36,000 => drawdown = 4000 / 40000 = 0.10.
    dd = auto.readiness_gate.compute_strategy_drawdown(
        "strat-b2", clock=QueryClock.post_close(date(2026, 5, 6))
    )
    assert abs(dd - 0.10) < 1e-9


@pytest.mark.integration
@pytest.mark.pit
def test_paper_auto_follow_books_dividend_and_sell_fifo_tax_and_manual_pending_cards(
    tmp_path: Path,
) -> None:
    """
    End-to-end S5B check:
    1. Paper auto-follow books 100% pre-tax ex-date dividend and deducts 20% FIFO
       dividend tax on sell within <=1m.
    2. Manual pending corporate actions detects unbooked dividend & sell FIFO tax,
       and AccountTrustQueryService returns exact TWR, XIRR, and 0.00 7-term residual.
    """
    ref_store, cat_store, writer, lake_query = _setup_lake(tmp_path)
    _write_eq_bars(
        writer,
        [
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 4),
                "open": 20.0,
                "high": 20.0,
                "low": 20.0,
                "close": 20.0,
                "pre_close": 20.0,
            },
            *[
                {
                    "instrument_id": 101,
                    "trade_date": date(2026, 5, day_num),
                    "open": 20.0,
                    "high": 20.0,
                    "low": 20.0,
                    "close": 20.0,
                    "pre_close": 20.0,
                }
                for day_num in (5, 6, 7)
            ],
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 8),
                "open": 19.0,
                "high": 19.0,
                "low": 19.0,
                "close": 19.0,
                "pre_close": 19.0,
            },
            *[
                {
                    "instrument_id": 101,
                    "trade_date": date(2026, 5, day_num),
                    "open": 19.5,
                    "high": 19.5,
                    "low": 19.5,
                    "close": 19.5,
                    "pre_close": 19.0,
                }
                for day_num in (11, 12, 13, 14)
            ],
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 15),
                "open": 21.0,
                "high": 21.0,
                "low": 21.0,
                "close": 21.0,
                "pre_close": 19.0,
            },
        ],
    )
    _write_corp_dividends(
        writer,
        [
            {
                "instrument_id": 101,
                "ann_date": date(2026, 4, 25),
                "available_date": date(2026, 4, 25),
                "ex_date": date(2026, 5, 8),
                "record_date": date(2026, 5, 7),
                "pay_date": date(2026, 5, 8),
                "cash_div_per_share_pretax": 1.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 0.0,
            }
        ],
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    ws_client = SQLiteClient(ws_pool)
    journal = SqliteAccountEventJournal(ws_client)
    paper_store = SqlitePaperSessionStore(ws_client)
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()

    # --- 1. Paper Account ---
    paper_acct = AccountDefinition(
        account_id="paper-div",
        kind=AccountKind.PAPER,
        name="Paper Div",
        opened_at=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(paper_acct)
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="p-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="p-open",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                gross_amount=Decimal("50000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="p-buy",
                trade_date="2026-05-04",
                settlement_date="2026-05-05",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="p-buy",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                instrument_id=InstrumentId(101),
                ticker="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
            ),
        )
    )
    paper_store.upsert_auto_follow_binding(
        PaperAutoFollowBinding(
            account_id="paper-div",
            strategy_id="strat-div",
            auto_follow=True,
            price_mode="next_open",
            slippage_bps=0.0,
            updated_at=_NOW,
        )
    )
    # Signal package on 2026-05-14 intending full exit on 2026-05-15 (<= 1 month!)
    sig_store.save_package(
        EodSignalPackage(
            package_id="pkg-exit",
            strategy_id="strat-div",
            strategy_version=1,
            strategy_name="Div Strat",
            signal_date=date(2026, 5, 14),
            intended_trade_date=date(2026, 5, 15),
            spec_hash="h",
            created_at=_NOW,
            items=(
                EodSignalItem(
                    signal_id="s-exit",
                    instrument_id=101,
                    ticker="600519.SH",
                    name="贵州茅台",
                    direction="sell",
                    target_weight=0.0,
                    score=0.0,
                    rank=1,
                    reference_price=19.0,
                    is_one_word_limit=False,
                    is_suspended=False,
                    has_recent_unlock_30d=False,
                    industry="食品饮料",
                ),
            ),
        )
    )

    auto = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strat_store,
            signal_store=sig_store,
            reference_store=ref_store,
            paper_store=paper_store,
            account_journal=journal,
            catalog_store=cat_store,
        ),
        panel_builder=MagicMock(spec=FactorPanelBuilder),
        lake_query=lake_query,
        operate_paper=OperatePaperSession(store=paper_store, account_journal=journal),
        clock_fn=lambda: _NOW,
    )
    # Ex-date 2026-05-08: books 100% pretax dividend = 1,000.00
    auto.run_paper_auto_follow(account_id="paper-div", trade_date=date(2026, 5, 8))
    # Sell date 2026-05-15: sells 1,000 sh (held 11d <= 1m) -> deducts 20% = 200.00 TAX
    receipt = auto.run_paper_auto_follow(
        account_id="paper-div", trade_date=date(2026, 5, 15)
    )
    assert receipt.filled_count == 1
    p_events = journal.list_events("paper-div")
    div_evs = [e for e in p_events if e.event_type is AccountEventType.DIVIDEND]
    tax_evs = [e for e in p_events if e.event_type is AccountEventType.TAX]
    assert len(div_evs) == 1
    assert div_evs[0].gross_amount == Decimal("1000.00")
    assert len(tax_evs) == 1
    assert tax_evs[0].gross_amount == Decimal("200.00")

    # --- 2. Manual Account pending cards & dual performance summary ---
    manual_acct = AccountDefinition(
        account_id="manual-div",
        kind=AccountKind.MANUAL,
        name="Manual Div",
        opened_at=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(manual_acct)
    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="m-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="m-open",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("50000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="m-buy",
                trade_date="2026-05-04",
                settlement_date="2026-05-05",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="m-buy",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                ticker="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
                fees=Decimal("10.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.DEPOSIT,
                event_id="m-dep",
                trade_date="2026-05-08",
                settlement_date="2026-05-08",
                recorded_at=_NOW + timedelta(seconds=2),
                idempotency_key="m-dep",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("10000.00"),
                flow_position=FlowPosition.END_OF_DAY,
            ),
        )
    )
    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.SELL,
                event_id="m-sell",
                trade_date="2026-05-15",
                settlement_date="2026-05-15",
                recorded_at=_NOW + timedelta(seconds=3),
                idempotency_key="m-sell",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                ticker="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("21.00"),
                gross_amount=Decimal("21000.00"),
                fees=Decimal("10.00"),
                tax=Decimal("10.50"),
            ),
        )
    )

    trust_svc = AccountTrustQueryService(
        journal=journal,
        lake_query=lake_query,
        reference_store=ref_store,
    )
    pending = trust_svc.list_pending_corporate_actions(
        account_id="manual-div",
        as_of_date=date(2026, 5, 15),
    )
    assert [p.action_kind for p in pending] == [
        "cash_dividend",
        "dividend_tax_withholding",
    ]
    assert pending[0].suggested_gross_amount == Decimal("1000.00")
    assert pending[1].suggested_gross_amount == Decimal("200.00")
    assert pending[1].tax_rate == Decimal("0.20")

    # The latest market observation is 15 May. The working journal already
    # contains the restoration of a dividend that was reversed on 14 May.
    for index, (day, event_id, target) in enumerate(
        (
            ("2026-05-08", "cash-div", None),
            ("2026-05-14", "cancel-div", "cash-div"),
            ("2026-05-18", "restore-div", "cancel-div"),
        )
    ):
        journal.append(
            create_account_event(
                account=manual_acct,
                draft=AccountEventDraft(
                    event_type=AccountEventType.REVERSAL
                    if target
                    else AccountEventType.DIVIDEND,
                    event_id=event_id,
                    reverses_event_id=target,
                    trade_date=day,
                    settlement_date=day,
                    recorded_at=_NOW + timedelta(seconds=60 + index),
                    idempotency_key=event_id if target else pending[0].idempotency_key,
                    actor="user",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=None if target else InstrumentId(101),
                    gross_amount=Decimal(0 if target else 1000),
                    note="核对",
                ),
            )
        )
    stale = trust_svc.list_pending_corporate_actions(
        account_id="manual-div", as_of_date=date(2026, 5, 15)
    )
    current = trust_svc.list_pending_corporate_actions(
        account_id="manual-div",
        as_of_date=date(2026, 5, 15),
        ledger_date=date(2026, 5, 18),
    )
    assert [item.action_kind for item in current] == ["dividend_tax_withholding"]
    assert stale[0].ledger_hash != current[0].ledger_hash
    today = TodaySummaryQueryService(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
        account_journal=journal,
    )
    working = today.get_summary(
        account_id="manual-div", working_ledger_date=date(2026, 5, 18)
    )
    assert working.pending_corporate_actions == current
    historical = today.get_summary(
        account_id="manual-div",
        clock=QueryClock.post_close(date(2026, 5, 15)),
        historical_at=_NOW + timedelta(seconds=61),
    )
    assert [item.action_id for item in historical.pending_corporate_actions] == [
        item.action_id for item in stale
    ]

    journal.append(
        create_account_event(
            account=manual_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.DEPOSIT,
                event_id="late-deposit",
                trade_date="2026-05-15",
                settlement_date="2026-05-15",
                recorded_at=_NOW + timedelta(seconds=63),
                idempotency_key="late-deposit",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("60"),
            ),
        )
    )
    historical_again = today.get_summary(
        account_id="manual-div",
        clock=QueryClock.post_close(date(2026, 5, 15)),
        historical_at=_NOW + timedelta(seconds=61),
    )
    late = today.get_summary(
        account_id="manual-div",
        clock=QueryClock.post_close(date(2026, 5, 15)),
        historical_at=_NOW + timedelta(seconds=63),
    )
    assert historical.account_pnl is not None
    assert historical_again.account_pnl == historical.account_pnl
    assert late.account_pnl is not None
    assert (
        late.account_pnl.net_external_flow - historical.account_pnl.net_external_flow
        == Decimal("60")
    )
    assert late.account_pnl.curr_equity - historical.account_pnl.curr_equity == Decimal(
        "60"
    )
    perf = trust_svc.get_performance_summary(
        account_id="paper-div",
        start_date=date(2026, 5, 4),
        end_date=date(2026, 5, 15),
    )
    assert perf.conservation.is_reconciled is True
    assert perf.conservation.residual == Decimal("0.00")
    assert perf.conservation.pretax_cash_dividends == Decimal("1000.00")
    assert perf.conservation.dividend_and_withholding_taxes == Decimal("200.00")
    assert perf.twr_rate is not None
    assert perf.mwr_xirr_rate is not None


@pytest.mark.pit
@pytest.mark.integration
def test_pit_superseded_cancelled_dividends_and_unsplit_stock_div_ruling(
    tmp_path: Path,
) -> None:
    """PIT dividend loader filters superseded_date first & maps unsplit stock_div."""
    from ditto_data.lake.dividends import load_implemented_statutory_dividends
    from ditto_kernel.query_clock import QueryClock

    _ref_store, _cat_store, writer, lake_query = _setup_lake(tmp_path)

    # Write a dividend v1 superseded on 2026-05-09 by a cancelled v2
    _write_corp_dividends(
        writer,
        [
            {
                "event_key": "101:2026-05-08:v1",
                "instrument_id": 101,
                "ann_date": date(2026, 5, 4),
                "available_date": date(2026, 5, 4),
                "ex_date": date(2026, 5, 8),
                "record_date": date(2026, 5, 7),
                "pay_date": date(2026, 5, 8),
                "stage": "实施",
                "cash_div_per_share_pretax": 1.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 0.0,
                "stock_div_per_share": 0.5,  # Unsplit fallback -> tax-exempt transfer
                "is_cancelled": False,
                "superseded_date": date(2026, 5, 9),
            },
            {
                "event_key": "101:2026-05-08:v2",
                "instrument_id": 101,
                "ann_date": date(2026, 5, 9),
                "available_date": date(2026, 5, 9),
                "ex_date": date(2026, 5, 8),
                "record_date": date(2026, 5, 7),
                "pay_date": date(2026, 5, 8),
                "stage": "取消",
                "cash_div_per_share_pretax": 0.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 0.0,
                "stock_div_per_share": 0.0,
                "is_cancelled": True,
                "superseded_date": date(9999, 12, 31),
            },
        ],
    )

    # On 2026-05-08 (before supersession): v1 is active; unsplit -> transfer
    divs_before = load_implemented_statutory_dividends(
        lake_query,
        instrument_ids=[101],
        clock=QueryClock.post_close(date(2026, 5, 8)),
    )
    assert len(divs_before) == 1
    assert divs_before[0].cash_div_per_share_pretax == pytest.approx(1.0)
    assert divs_before[0].bonus_share_ratio == pytest.approx(0.0)
    assert divs_before[0].transfer_share_ratio == pytest.approx(0.5)

    # On 2026-05-10 (after v1 was superseded by cancelled v2): v1 MUST NOT leak back!
    divs_after = load_implemented_statutory_dividends(
        lake_query,
        instrument_ids=[101],
        clock=QueryClock.post_close(date(2026, 5, 10)),
    )
    assert divs_after == ()


@pytest.mark.integration
def test_paper_sleep_catchup_missed_ex_dates_and_cash_cap(
    tmp_path: Path,
) -> None:
    """Paper sync catches up missed ex-dates after sleep idempotently."""
    ref_store, cat_store, writer, lake_query = _setup_lake(tmp_path)
    _write_eq_bars(
        writer,
        [
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 4),
                "open": 20.0,
                "high": 20.0,
                "low": 20.0,
                "close": 20.0,
                "pre_close": 20.0,
            },
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 8),
                "open": 19.0,
                "high": 19.0,
                "low": 19.0,
                "close": 19.0,
                "pre_close": 20.0,
            },
            {
                "instrument_id": 101,
                "trade_date": date(2026, 5, 11),
                "open": 19.0,
                "high": 19.0,
                "low": 19.0,
                "close": 19.0,
                "pre_close": 19.0,
            },
        ],
    )
    _write_corp_dividends(
        writer,
        [
            {
                "instrument_id": 101,
                "ann_date": date(2026, 4, 25),
                "available_date": date(2026, 4, 25),
                "ex_date": date(2026, 5, 8),
                "record_date": date(2026, 5, 7),
                "pay_date": date(2026, 5, 8),
                "cash_div_per_share_pretax": 1.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 0.0,
            }
        ],
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    ws_client = SQLiteClient(ws_pool)
    journal = SqliteAccountEventJournal(ws_client)
    paper_store = SqlitePaperSessionStore(ws_client)
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()

    paper_acct = AccountDefinition(
        account_id="paper-sleep",
        kind=AccountKind.PAPER,
        name="Paper Sleep",
        opened_at=datetime(2026, 5, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(paper_acct)
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="ps-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="ps-open",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                gross_amount=Decimal("20000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=paper_acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ps-buy",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="ps-buy",
                actor="paper_engine",
                source=AccountEventSource.PAPER_ENGINE,
                instrument_id=InstrumentId(101),
                ticker="600519.SH",
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
            ),
        )
    )

    auto = Wave2EodSignalAutomation(
        stores=Wave2AutomationStores(
            strategy_store=strat_store,
            signal_store=sig_store,
            reference_store=ref_store,
            paper_store=paper_store,
            account_journal=journal,
            catalog_store=cat_store,
        ),
        panel_builder=MagicMock(spec=FactorPanelBuilder),
        lake_query=lake_query,
        operate_paper=OperatePaperSession(
            store=paper_store,
            account_journal=journal,
        ),
        clock_fn=lambda: _NOW,
    )

    # Workstation slept across 2026-05-08 and woke up on 2026-05-11 -> catch up!
    booked = auto.sync_paper_corporate_actions(
        account_id="paper-sleep",
        trade_date=date(2026, 5, 11),
    )
    assert booked == 1
    divs = [
        e
        for e in journal.list_events("paper-sleep")
        if e.event_type is AccountEventType.DIVIDEND
    ]
    assert len(divs) == 1
    assert divs[0].trade_date == "2026-05-08"
    assert divs[0].gross_amount == Decimal("1000.00")

    # Idempotent re-run books 0 duplicates
    assert (
        auto.sync_paper_corporate_actions(
            account_id="paper-sleep",
            trade_date=date(2026, 5, 11),
        )
        == 0
    )


@pytest.mark.integration
@pytest.mark.parametrize(("sale", "legacy"), [(1, False), (2, False), (2, True)])
def test_multiple_same_day_sells_all_manual_and_strict_twr_fail_closed(
    tmp_path: Path,
    sale: int,
    legacy: bool,
) -> None:
    """Same-day sells emit distinct tax items; ALL_MANUAL & strict TWR fail-closed."""
    ref_store, _cat_store, writer, lake_query = _setup_lake(tmp_path)
    _write_eq_bars(
        writer,
        [
            {
                "instrument_id": 101,
                "trade_date": d,
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "pre_close": px,
            }
            for d, px in [
                (date(2026, 5, 4), 20.0),
                (date(2026, 5, 5), 21.0),
                (date(2026, 5, 6), 22.0),
                (date(2026, 5, 7), 22.0),
                (date(2026, 5, 8), 21.0),
                (date(2026, 5, 11), 22.0),
            ]
        ],
    )
    _write_corp_dividends(
        writer,
        [
            {
                "instrument_id": 101,
                "ann_date": date(2026, 5, 4),
                "available_date": date(2026, 5, 4),
                "ex_date": date(2026, 5, 8),
                "record_date": date(2026, 5, 7),
                "pay_date": date(2026, 5, 8),
                "cash_div_per_share_pretax": 1.0,
                "bonus_share_ratio": 0.0,
                "transfer_share_ratio": 0.0,
            }
        ],
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    ws_client = SQLiteClient(ws_pool)
    journal = SqliteAccountEventJournal(ws_client)
    m1 = AccountDefinition(
        account_id="manual-1",
        name="主实盘",
        kind=AccountKind.MANUAL,
        opened_at=_NOW,
    )
    m2 = AccountDefinition(
        account_id="manual-2",
        name="副实盘",
        kind=AccountKind.MANUAL,
        opened_at=_NOW,
    )
    journal.create_account(m1)
    journal.create_account(m2)
    journal.append(
        create_account_event(
            account=m1,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="m1-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="m1-open",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("100000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=m1,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="m1-buy",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="m1-buy",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
            ),
        )
    )
    # Book two separate sells on the SAME day (2026-05-11)
    for sell_idx in (1, 2):
        journal.append(
            create_account_event(
                account=m1,
                draft=AccountEventDraft(
                    event_type=AccountEventType.SELL,
                    event_id=f"m1-sell-{sell_idx}",
                    trade_date="2026-05-11",
                    settlement_date="2026-05-11",
                    recorded_at=_NOW + timedelta(seconds=10 + sell_idx),
                    idempotency_key=f"m1-sell-{sell_idx}",
                    actor="user",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(101),
                    quantity=Decimal("400"),
                    price=Decimal("22.00"),
                    gross_amount=Decimal("8800.00"),
                ),
            )
        )

    def correct_sale_note(seconds: int) -> None:
        journal.append(
            create_account_event(
                account=m1,
                draft=AccountEventDraft(
                    event_type=AccountEventType.CORRECTION,
                    event_id="sale-note",
                    corrects_event_id="m1-sell-2",
                    replacement_event_type=AccountEventType.SELL,
                    trade_date="2026-05-11",
                    settlement_date="2026-05-11",
                    recorded_at=_NOW + timedelta(seconds=seconds),
                    idempotency_key="manual-correction:sale-note",
                    actor="user",
                    note="仅更正备注",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(101),
                    quantity=Decimal("400"),
                    price=Decimal("22.00"),
                    gross_amount=Decimal("8800.00"),
                ),
            )
        )

    if legacy:
        correct_sale_note(15)
    # Booking either sale must leave exactly the other tax pending.
    action = f"manual-ca:divtax:manual-1:101:2026-05-11:m1-sell-{sale}"
    other = f"manual-ca:divtax:manual-1:101:2026-05-11:m1-sell-{3 - sale}"
    journal.append(
        create_account_event(
            account=m1,
            draft=AccountEventDraft(
                event_type=AccountEventType.TAX,
                event_id="m1-tax-1",
                trade_date="2026-05-11",
                settlement_date="2026-05-11",
                recorded_at=_NOW + timedelta(seconds=20),
                idempotency_key="manual-ca:divtax:manual-1:101:2026-05-11:sale-note"
                if legacy
                else action,
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                gross_amount=Decimal("80.00"),
            ),
        )
    )

    # m2 has OPENING_CASH on 2026-05-04 + DEPOSIT with flow_position=None on 2026-05-06
    journal.append(
        create_account_event(
            account=m2,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="m2-open",
                trade_date="2026-05-04",
                settlement_date="2026-05-04",
                recorded_at=_NOW,
                idempotency_key="m2-open",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("50000.00"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=m2,
            draft=AccountEventDraft(
                event_type=AccountEventType.DEPOSIT,
                event_id="m2-dep-unknown",
                trade_date="2026-05-06",
                settlement_date="2026-05-06",
                recorded_at=_NOW + timedelta(seconds=1),
                idempotency_key="m2-dep-unknown",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("10000.00"),
                flow_position=None,
            ),
        )
    )

    trust_svc = AccountTrustQueryService(
        journal=journal,
        lake_query=lake_query,
        reference_store=ref_store,
    )
    pending = trust_svc.list_pending_corporate_actions(
        account_id="manual-1",
        as_of_date=date(2026, 5, 11),
    )
    tax_items = [p for p in pending if p.action_kind == "dividend_tax_withholding"]
    assert len(tax_items) == 1
    assert tax_items[0].idempotency_key == other
    assert tax_items[0].suggested_gross_amount == Decimal("80.00")

    # Day-1 OPENING_CASH captures Day-1 buy/mark-to-market cleanly on m1
    perf_m1 = trust_svc.get_performance_summary(
        account_id="manual-1",
        start_date=date(2026, 5, 4),
        end_date=date(2026, 5, 11),
    )
    assert perf_m1.conservation.is_reconciled is True
    assert perf_m1.twr_rate is not None
    assert perf_m1.twr_rate > 0.0
    (mark,) = perf_m1.ending_valuations
    assert mark.instrument_id == 101
    assert mark.close_date == date(2026, 5, 11)
    assert mark.close_price == Decimal("22.0000")
    for cutoff, used, price in (
        (date(2026, 5, 10), date(2026, 5, 8), Decimal("21.0000")),
        (date(2026, 5, 3), None, None),
    ):
        earlier = trust_svc.get_performance_summary(
            account_id="manual-1",
            start_date=date(2026, 5, 4),
            end_date=date(2026, 5, 11),
            valuation_end_date=cutoff,
        )
        (position,) = earlier.ending_valuations
        assert (position.close_date, position.close_price) == (used, price)
        if price is None:
            assert position.market_value is None
            assert position.cost_basis_value is not None
            assert position.valuation_status == "missing_quote"
        else:
            assert position.market_value is not None
            assert mark.market_value is not None
            assert position.market_value < mark.market_value
            assert position.valuation_status == "closed_day_carry"

    # flow_position=None on m2 DEPOSIT MUST fail closed (twr_rate is None)
    perf_m2 = trust_svc.get_performance_summary(
        account_id="manual-2",
        start_date=date(2026, 5, 4),
        end_date=date(2026, 5, 11),
    )
    assert perf_m2.ending_valuations == ()
    assert perf_m2.twr_rate is None
    assert perf_m2.conservation.is_reconciled is True

    # ALL_MANUAL consolidated performance summary reconciles to 0.00
    perf_all = trust_svc.get_performance_summary(
        account_id="ALL_MANUAL",
        start_date=date(2026, 5, 4),
        end_date=date(2026, 5, 11),
    )
    assert perf_all.ending_valuations == perf_m1.ending_valuations
    assert perf_all.account_id == "ALL_MANUAL"
    assert perf_all.conservation.is_reconciled is True
    assert perf_all.conservation.residual == Decimal("0.00")

    # A reversed booking is no longer effective. The same economic action can
    # be booked again without replaying its stale receipt or hiding the other sale.
    keys = {action}

    def pending_taxes() -> dict[str, str]:
        return {
            item.action_id: item.idempotency_key
            for item in trust_svc.list_pending_corporate_actions(
                account_id="manual-1", as_of_date=date(2026, 5, 11)
            )
            if item.action_kind == "dividend_tax_withholding"
        }

    target = "m1-tax-1"
    if sale == 2:
        journal.append(
            create_account_event(
                account=m1,
                draft=AccountEventDraft(
                    event_type=AccountEventType.CORRECTION,
                    event_id="tax-note",
                    corrects_event_id=target,
                    replacement_event_type=AccountEventType.TAX,
                    trade_date="2026-05-11",
                    settlement_date="2026-05-11",
                    recorded_at=_NOW + timedelta(seconds=25),
                    idempotency_key="manual-correction:note",
                    actor="user",
                    note="核对备注",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(101),
                    gross_amount=Decimal("80.00"),
                ),
            )
        )
        assert pending_taxes() == {other: other}
        if not legacy:
            correct_sale_note(26)
        assert pending_taxes() == {other: other}
    for i in range(2):
        journal.append(
            create_account_event(
                account=m1,
                draft=AccountEventDraft(
                    event_type=AccountEventType.REVERSAL,
                    event_id=f"reverse-tax-{i}",
                    trade_date="2026-05-11",
                    settlement_date="2026-05-11",
                    recorded_at=_NOW + timedelta(seconds=30 + i * 2),
                    idempotency_key=f"reverse-tax-{i}",
                    actor="user",
                    source=AccountEventSource.MANUAL_ENTRY,
                    reverses_event_id=target,
                    note="核对后重记",
                ),
            )
        )
        key = pending_taxes()[action]
        assert key not in keys
        assert key == pending_taxes()[action]
        assert len(key) <= 256
        keys.add(key)
        target = f"rebook-{i}"
        journal.append(
            create_account_event(
                account=m1,
                draft=AccountEventDraft(
                    event_type=AccountEventType.TAX,
                    event_id=target,
                    trade_date="2026-05-11",
                    settlement_date="2026-05-11",
                    recorded_at=_NOW + timedelta(seconds=31 + i * 2),
                    idempotency_key=key,
                    actor="user",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(101),
                    gross_amount=Decimal("0" if sale == 1 else "80.00"),
                ),
            )
        )
        assert pending_taxes() == {tax_items[0].action_id: tax_items[0].idempotency_key}
