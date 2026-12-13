"""SQLite reopen integration tests for extended AccountEvent & zero-BLOB storage."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    decompose_cash_flow,
)
from hypothesis import given, settings
from hypothesis import strategies as st

_BASE_TS = datetime(2026, 3, 10, 9, 30, tzinfo=UTC)


@settings(max_examples=15, deadline=None)
@given(
    opening=st.integers(min_value=50_000, max_value=300_000),
    buy_lots=st.integers(min_value=1, max_value=8),
    buy_price=st.integers(min_value=10, max_value=40),
    sell_lots=st.integers(min_value=1, max_value=4),
    sell_price=st.integers(min_value=10, max_value=50),
)
def test_sqlite_ledger_persistence_reopen_matches_memory_ledger_hash(
    tmp_path_factory: object,
    opening: int,
    buy_lots: int,
    buy_price: int,
    sell_lots: int,
    sell_price: int,
) -> None:
    """SQLite persistence + reopen replay yields identical ledger_hash and snapshot."""
    import pytest

    assert isinstance(tmp_path_factory, pytest.TempPathFactory)
    db_path = tmp_path_factory.mktemp("ledger-prop") / "trading.sqlite"
    account = AccountDefinition(
        account_id="manual-sqlite-prop",
        kind=AccountKind.MANUAL,
        name="SQLite Roundtrip",
        opened_at=_BASE_TS,
    )
    qty_buy = Decimal(buy_lots * 100)
    px_buy = Decimal(buy_price)
    qty_sell = Decimal(min(buy_lots, sell_lots) * 100)
    px_sell = Decimal(sell_price)

    e1 = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id="e-open",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-03-10",
            settlement_date="2026-03-10",
            recorded_at=_BASE_TS,
            idempotency_key="k-open",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            gross_amount=Decimal(opening),
            net_cash=Decimal(opening),
        ),
    )
    e2 = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id="e-buy",
            event_type=AccountEventType.BUY,
            trade_date="2026-03-11",
            settlement_date="2026-03-12",
            recorded_at=_BASE_TS + timedelta(days=1),
            idempotency_key="k-buy",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(1001),
            quantity=qty_buy,
            price=px_buy,
            gross_amount=qty_buy * px_buy,
            fees=Decimal("5"),
            net_cash=-(qty_buy * px_buy + Decimal("5")),
            planned_entry=px_buy,
            planned_stop=px_buy - Decimal("1"),
            planned_target=px_buy + Decimal("3"),
            risk_1r=qty_buy,
            tags=("ICT_FVG", "PA_BOS_Retest"),
            signal_id="sig-1001",
            attachment_refs=("2026/03/sample.png",),
        ),
    )
    e3 = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id="e-sell",
            event_type=AccountEventType.SELL,
            trade_date="2026-03-13",
            settlement_date="2026-03-13",
            recorded_at=_BASE_TS + timedelta(days=3),
            idempotency_key="k-sell",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(1001),
            quantity=qty_sell,
            price=px_sell,
            gross_amount=qty_sell * px_sell,
            fees=Decimal("5"),
            tax=Decimal("2"),
            net_cash=qty_sell * px_sell - Decimal("7"),
        ),
    )

    journal_write = SqliteAccountEventJournal(str(db_path))
    try:
        journal_write.create_account(account)
        journal_write.append_many((e1, e2, e3))
    finally:
        journal_write.close()

    journal_read = SqliteAccountEventJournal(str(db_path))
    try:
        reloaded = journal_read.list_events(account.account_id)
    finally:
        journal_read.close()
    assert reloaded == (e1, e2, e3)
    assert reloaded[1].risk_1r == qty_buy
    assert reloaded[1].tags == ("ICT_FVG", "PA_BOS_Retest")
    assert reloaded[1].signal_id == "sig-1001"

    rebuilder = AccountLedgerRebuilder()
    mem_snap = rebuilder.rebuild(
        account=account, events=(e1, e2, e3), as_of="2026-03-15"
    )
    disk_snap = rebuilder.rebuild(account=account, events=reloaded, as_of="2026-03-15")
    assert disk_snap.ledger_hash == mem_snap.ledger_hash
    assert disk_snap.cash == mem_snap.cash
    assert disk_snap.positions == mem_snap.positions
    assert disk_snap.realized_pnl == mem_snap.realized_pnl
    assert decompose_cash_flow(reloaded, disk_snap).reconciles is True

    with sqlite3.connect(db_path) as conn:
        cols = conn.execute("PRAGMA table_info(account_journal_events)").fetchall()
        assert all("BLOB" not in str(col[2]).upper() for col in cols)
