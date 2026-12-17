"""Unit tests for Stage N4C ALL_MANUAL consolidated read-only snapshot projection."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    create_account_event,
)
from ditto_portfolio.account_projection import (
    CONSOLIDATED_MANUAL_ACCOUNT_ID,
    AccountLedgerRebuilder,
    consolidate_cash_flow_decompositions,
    consolidate_portfolio_snapshots,
    decompose_cash_flow,
    is_consolidated_manual_account_id,
)

NOW = datetime(2025, 1, 10, 9, 0, tzinfo=UTC)


def _acct(account_id: str, kind: AccountKind = AccountKind.MANUAL) -> AccountDefinition:
    return AccountDefinition(
        account_id=account_id,
        kind=kind,
        name=f"Account {account_id}",
        opened_at=NOW,
        currency="CNY",
    )


def test_consolidated_id_predicate() -> None:
    """ALL_MANUAL identifier predicate detects exact, case-variant, & padded IDs."""
    assert CONSOLIDATED_MANUAL_ACCOUNT_ID == "ALL_MANUAL"
    assert is_consolidated_manual_account_id("ALL_MANUAL") is True
    assert is_consolidated_manual_account_id(" ALL_MANUAL ") is True
    assert is_consolidated_manual_account_id("all_manual") is True
    assert is_consolidated_manual_account_id("manual-a") is False
    assert is_consolidated_manual_account_id(None) is False


def test_consolidate_portfolio_snapshots_merges_cash_positions_and_cost_basis() -> None:
    """Two MANUAL accounts consolidate with exact equity and avg-cost conservation."""
    rebuilder = AccountLedgerRebuilder()
    acct_a = _acct("manual-a")
    acct_b = _acct("manual-b")

    events_a = (
        create_account_event(
            account=acct_a,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="ev-a1",
                trade_date="2025-01-02",
                settlement_date="2025-01-02",
                recorded_at=NOW,
                idempotency_key="a-open",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("50000"),
            ),
        ),
        create_account_event(
            account=acct_a,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ev-a2",
                trade_date="2025-01-02",
                settlement_date="2025-01-03",
                recorded_at=NOW,
                idempotency_key="a-buy-1",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(1),
                quantity=Decimal("1000"),
                price=Decimal("10.00"),
                fees=Decimal("0"),
            ),
        ),
    )
    events_b = (
        create_account_event(
            account=acct_b,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="ev-b1",
                trade_date="2025-01-02",
                settlement_date="2025-01-02",
                recorded_at=NOW,
                idempotency_key="b-open",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("40000"),
            ),
        ),
        create_account_event(
            account=acct_b,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ev-b2",
                trade_date="2025-01-02",
                settlement_date="2025-01-03",
                recorded_at=NOW,
                idempotency_key="b-buy-1",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(1),
                quantity=Decimal("500"),
                price=Decimal("13.00"),
                fees=Decimal("0"),
            ),
        ),
        create_account_event(
            account=acct_b,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ev-b3",
                trade_date="2025-01-02",
                settlement_date="2025-01-03",
                recorded_at=NOW,
                idempotency_key="b-buy-2",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(2),
                quantity=Decimal("200"),
                price=Decimal("20.00"),
                fees=Decimal("5.00"),
            ),
        ),
    )

    prices = {InstrumentId(1): Decimal("12.00"), InstrumentId(2): Decimal("25.00")}
    snap_a = rebuilder.rebuild(
        account=acct_a, events=events_a, as_of="2025-01-03", valuation_prices=prices
    )
    snap_b = rebuilder.rebuild(
        account=acct_b, events=events_b, as_of="2025-01-03", valuation_prices=prices
    )

    merged = consolidate_portfolio_snapshots((snap_a, snap_b), as_of="2025-01-03")
    merged_rev = consolidate_portfolio_snapshots((snap_b, snap_a), as_of="2025-01-03")

    # Deterministic regardless of input order
    assert merged == merged_rev
    assert merged.account_id == CONSOLIDATED_MANUAL_ACCOUNT_ID
    assert merged.account_kind is AccountKind.MANUAL
    assert merged.total_value == snap_a.total_value + snap_b.total_value
    assert merged.cash.available == snap_a.cash.available + snap_b.cash.available
    assert merged.event_count == snap_a.event_count + snap_b.event_count
    assert merged.ledger_hash.startswith("account-ledger:sha256:")

    pos1 = merged.position(InstrumentId(1))
    assert pos1.quantity == Decimal("1500.0000")
    # Weighted avg cost: (1000*10 + 500*13) / 1500 = 11.0000
    assert pos1.average_cost == Decimal("11.0000")
    assert pos1.market_value == Decimal("18000.00")
    assert pos1.unrealized_pnl == Decimal("1500.00")

    pos2 = merged.position(InstrumentId(2))
    assert pos2.quantity == Decimal("200.0000")
    assert pos2.market_value == Decimal("5000.00")

    cf_a = decompose_cash_flow(events_a, snap_a)
    cf_b = decompose_cash_flow(events_b, snap_b)
    merged_cf = consolidate_cash_flow_decompositions((cf_a, cf_b), merged)
    assert merged_cf.reconciles is True
    assert merged_cf.opening_cash == Decimal("90000.00")
    assert merged_cf.snapshot_cash_total == merged.cash.total


def test_consolidate_portfolio_snapshots_rejects_non_manual_account() -> None:
    """Consolidation fails closed if a PAPER snapshot is passed in."""
    rebuilder = AccountLedgerRebuilder()
    paper = _acct("paper-1", kind=AccountKind.PAPER)
    snap = rebuilder.rebuild(account=paper, events=(), as_of="2025-01-03")
    with pytest.raises(AccountLedgerError, match="MANUAL"):
        consolidate_portfolio_snapshots((snap,), as_of="2025-01-03")
