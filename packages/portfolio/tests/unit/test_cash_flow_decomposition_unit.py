"""Hand-computed cash-flow decomposition tests (票 771).

Every number below is derived by hand from the event semantics in
``ditto_portfolio.account_ledger`` (net_cash signs) and the replay rules in
``ditto_portfolio.account_projection``; the test locks that the decomposition
ties out to the rebuilt snapshot cash and keeps investment P&L out of the
cash-source buckets.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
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

_NOW = datetime(2026, 9, 4, 9, 30, tzinfo=UTC)
_AS_OF = "2026-09-04"


def _account() -> AccountDefinition:
    return AccountDefinition(
        account_id="manual-main",
        kind=AccountKind.MANUAL,
        name="Manual account",
        opened_at=_NOW,
    )


def _event(
    event_type: AccountEventType,
    event_id: str,
    *,
    instrument_id: InstrumentId | None = None,
    quantity: str = "0",
    price: str = "0",
    gross_amount: str = "0",
    fees: str = "0",
    tax: str = "0",
    corrects_event_id: str | None = None,
    reverses_event_id: str | None = None,
    replacement_event_type: AccountEventType | None = None,
) -> AccountEvent:
    return create_account_event(
        account=_account(),
        draft=AccountEventDraft(
            event_type=event_type,
            event_id=event_id,
            trade_date=_AS_OF,
            settlement_date=_AS_OF,
            recorded_at=_NOW,
            idempotency_key=f"request-{event_id}",
            actor="user:chevy",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=instrument_id,
            quantity=Decimal(quantity),
            price=Decimal(price),
            gross_amount=Decimal(gross_amount),
            fees=Decimal(fees),
            tax=Decimal(tax),
            corrects_event_id=corrects_event_id,
            reverses_event_id=reverses_event_id,
            replacement_event_type=replacement_event_type,
        ),
    )


def _base_events() -> tuple[AccountEvent, ...]:
    """One stream covering every non-trade bucket plus anchoring trades."""
    return (
        _event(AccountEventType.OPENING_CASH, "o1", gross_amount="100000"),
        # buy 100@10 fee 5 -> net -1005.00, average cost 10.05
        _event(
            AccountEventType.BUY,
            "b1",
            instrument_id=InstrumentId(42),
            quantity="100",
            price="10",
            gross_amount="1000",
            fees="5",
        ),
        # sell 50@12 fee 3 tax 2 -> net +595.00, realized 595 - 502.50 = 92.50
        _event(
            AccountEventType.SELL,
            "s1",
            instrument_id=InstrumentId(42),
            quantity="50",
            price="12",
            gross_amount="600",
            fees="3",
            tax="2",
        ),
        _event(AccountEventType.DEPOSIT, "d1", gross_amount="50000"),
        _event(AccountEventType.WITHDRAWAL, "w1", gross_amount="20000"),
        _event(AccountEventType.FEE, "f1", gross_amount="30"),
        _event(AccountEventType.TAX, "t1", gross_amount="12"),
        _event(AccountEventType.INTEREST, "i1", gross_amount="8.5"),
        _event(
            AccountEventType.DIVIDEND,
            "dv1",
            instrument_id=InstrumentId(42),
            gross_amount="500",
        ),
        # security legs: zero cash effect by construction
        _event(
            AccountEventType.TRANSFER_IN,
            "ti1",
            instrument_id=InstrumentId(43),
            quantity="200",
            price="5",
            gross_amount="1000",
        ),
        _event(
            AccountEventType.SPLIT,
            "sp1",
            instrument_id=InstrumentId(42),
            quantity="50",
        ),
        _event(
            AccountEventType.TRANSFER_OUT,
            "to1",
            instrument_id=InstrumentId(43),
            quantity="200",
            price="5",
            gross_amount="1000",
        ),
    )


def _rebuild(events: tuple[AccountEvent, ...]):
    return AccountLedgerRebuilder().rebuild(
        account=_account(),
        events=events,
        as_of=_AS_OF,
    )


def test_decomposition_ties_out_with_hand_computed_buckets() -> None:
    snapshot = _rebuild(_base_events())

    decomposition = decompose_cash_flow(_base_events(), snapshot)

    # Hand-computed net_cash sums per bucket.
    assert decomposition.opening_cash == Decimal("100000")
    assert decomposition.external_inflows == Decimal("50000")
    assert decomposition.external_outflows == Decimal("-20000")
    assert decomposition.fees == Decimal("-30")
    assert decomposition.taxes == Decimal("-12")
    assert decomposition.interest == Decimal("8.5")
    assert decomposition.dividends == Decimal("500")
    assert decomposition.trade_net_cash == Decimal("-410")
    # 100000 + 50000 - 20000 - 30 - 12 + 8.5 + 500 - 410 = 130056.50
    assert decomposition.derived_cash_total == Decimal("130056.5")
    assert decomposition.snapshot_cash_total == snapshot.cash.total
    assert decomposition.snapshot_cash_total == Decimal("130056.5")
    assert decomposition.reconciles is True
    assert decomposition.security_transfer_count == 2
    assert decomposition.corporate_action_count == 1
    # Investment P&L stays on the snapshot and never joins the cash buckets:
    # the 50,000 deposit is external funding, not a return, and the dividend
    # is cash income — realized P&L comes from the sell alone.
    assert snapshot.realized_pnl == Decimal("92.5")


def test_correction_replaces_the_deposit_bucket_exactly() -> None:
    base = _base_events()
    correction = _event(
        AccountEventType.CORRECTION,
        "c1",
        corrects_event_id="d1",
        replacement_event_type=AccountEventType.DEPOSIT,
        gross_amount="40000",
    )
    events = (*base, correction)
    snapshot = _rebuild(events)

    decomposition = decompose_cash_flow(events, snapshot)

    assert decomposition.external_inflows == Decimal("40000")
    # 130056.50 - 10000 = 120056.50
    assert decomposition.derived_cash_total == Decimal("120056.5")
    assert decomposition.snapshot_cash_total == Decimal("120056.5")
    assert decomposition.reconciles is True


def test_reversal_removes_the_withdrawal_bucket_completely() -> None:
    base = _base_events()
    reversal = _event(
        AccountEventType.REVERSAL,
        "r1",
        reverses_event_id="w1",
    )
    events = (*base, reversal)
    snapshot = _rebuild(events)

    decomposition = decompose_cash_flow(events, snapshot)

    assert decomposition.external_outflows == Decimal("0")
    # 130056.50 + 20000 = 150056.50
    assert decomposition.derived_cash_total == Decimal("150056.5")
    assert decomposition.reconciles is True


def test_mismatched_snapshot_fails_the_reconciliation_flag() -> None:
    full = _base_events()
    full_snapshot = _rebuild(full)
    without_withdrawal = tuple(event for event in full if event.event_id != "w1")

    decomposition = decompose_cash_flow(without_withdrawal, full_snapshot)

    # Decomposing a shorter stream against the full snapshot must not claim a
    # tie-out: the derived total misses the 20,000 withdrawal.
    assert decomposition.derived_cash_total == Decimal("150056.5")
    assert decomposition.snapshot_cash_total == Decimal("130056.5")
    assert decomposition.reconciles is False
