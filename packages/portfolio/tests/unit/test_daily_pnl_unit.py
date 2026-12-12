"""Unit tests for daily after-fee holding P&L reconciliation (+390 vs +1,390)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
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
from ditto_portfolio.daily_pnl import compute_daily_pnl_reconciliation


def _account() -> AccountDefinition:
    return AccountDefinition(
        account_id="manual-main",
        kind=AccountKind.MANUAL,
        name="主力手工账户",
        currency="CNY",
        opened_at=datetime(2026, 6, 1, tzinfo=UTC),
    )


def _ev(
    account: AccountDefinition,
    *,
    event_id: str,
    event_type: AccountEventType,
    trade_date: str,
    instrument_id: InstrumentId | None = None,
    quantity: Decimal = Decimal("0"),
    price: Decimal = Decimal("0"),
    gross_amount: Decimal = Decimal("0"),
    fees: Decimal = Decimal("0"),
    tax: Decimal = Decimal("0"),
    net_cash: Decimal | None = None,
) -> AccountEvent:
    return create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id=event_id,
            event_type=event_type,
            trade_date=trade_date,
            settlement_date=trade_date,
            recorded_at=datetime(2026, 6, 2, 16, 0, tzinfo=UTC),
            idempotency_key=f"key-{event_id}",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=instrument_id,
            quantity=quantity,
            price=price,
            gross_amount=gross_amount,
            fees=fees,
            tax=tax,
            net_cash=net_cash,
        ),
    )


@pytest.mark.unit
def test_today_390_holding_pnl_vs_1390_equity_change_reconciliation() -> None:
    """Phase 1B regression: A +300, B +100, fees -10, deposit +1000."""
    inst_a = InstrumentId(100001)
    inst_b = InstrumentId(100002)
    account = _account()

    events = (
        _ev(
            account,
            event_id="e1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("10000.00"),
            net_cash=Decimal("10000.00"),
        ),
        _ev(
            account,
            event_id="e2",
            event_type=AccountEventType.OPENING_POSITION,
            trade_date="2026-06-01",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
            gross_amount=Decimal("1000.00"),
            net_cash=Decimal("0.00"),
        ),
        _ev(
            account,
            event_id="e3",
            event_type=AccountEventType.OPENING_POSITION,
            trade_date="2026-06-01",
            instrument_id=inst_b,
            quantity=Decimal("100"),
            price=Decimal("20.00"),
            gross_amount=Decimal("2000.00"),
            net_cash=Decimal("0.00"),
        ),
        # Day 2: +1,000 external deposit (MUST NOT enter holding P&L!)
        _ev(
            account,
            event_id="e4",
            event_type=AccountEventType.DEPOSIT,
            trade_date="2026-06-02",
            gross_amount=Decimal("1000.00"),
            net_cash=Decimal("1000.00"),
        ),
        # Day 2: Sell 50 shares of A at 13.00
        # (gross 650, fee 6 + tax 4 = 10 -> net_cash 640)
        _ev(
            account,
            event_id="e5",
            event_type=AccountEventType.SELL,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("50"),
            price=Decimal("13.00"),
            gross_amount=Decimal("650.00"),
            fees=Decimal("6.00"),
            tax=Decimal("4.00"),
            net_cash=Decimal("640.00"),
        ),
    )

    rec = compute_daily_pnl_reconciliation(
        account=account,
        events=events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={inst_a: Decimal("10.00"), inst_b: Decimal("20.00")},
        curr_prices={inst_a: Decimal("13.00"), inst_b: Decimal("21.00")},
    )

    assert rec.reconciles is True
    assert rec.valuation_complete is True
    assert rec.prev_equity == Decimal("13000.00")
    assert rec.curr_equity == Decimal("14390.00")
    assert rec.equity_change == Decimal("1390.00")
    assert rec.gross_holding_pnl == Decimal("400.00")
    assert rec.fees_and_taxes == Decimal("-10.00")
    assert rec.daily_holding_pnl_after_fees == Decimal("390.00")
    assert rec.net_external_flow == Decimal("1000.00")

    by_id = {c.instrument_id: c for c in rec.contributions}
    assert by_id[inst_a].sold_contribution == Decimal("150.00")
    assert by_id[inst_a].held_contribution == Decimal("150.00")
    assert by_id[inst_a].pre_fee_pnl == Decimal("300.00")
    assert by_id[inst_b].sold_contribution == Decimal("0.00")
    assert by_id[inst_b].held_contribution == Decimal("100.00")
    assert by_id[inst_b].pre_fee_pnl == Decimal("100.00")


@pytest.mark.unit
def test_intraday_buy_dividend_and_missing_price_fail_closed() -> None:
    """Verify intraday buy MTM, dividend attribution, and missing price fail-closed."""
    inst_a = InstrumentId(100001)
    account = _account()
    events = (
        _ev(
            account,
            event_id="e1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("5000.00"),
            net_cash=Decimal("5000.00"),
        ),
        _ev(
            account,
            event_id="e2",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
            gross_amount=Decimal("1000.00"),
            fees=Decimal("5.00"),
            net_cash=Decimal("-1005.00"),
        ),
        _ev(
            account,
            event_id="e3",
            event_type=AccountEventType.DIVIDEND,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            gross_amount=Decimal("25.00"),
            net_cash=Decimal("25.00"),
        ),
    )

    rec = compute_daily_pnl_reconciliation(
        account=account,
        events=events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={},
        curr_prices={inst_a: Decimal("11.00")},
    )
    assert rec.reconciles is True
    assert rec.valuation_complete is True
    # Bought 100 @ 10, closed @ 11 -> +100 gross, -5 fee -> +95 holding pnl,
    # +25 dividend -> +120 equity change.
    assert rec.gross_holding_pnl == Decimal("100.00")
    assert rec.fees_and_taxes == Decimal("-5.00")
    assert rec.daily_holding_pnl_after_fees == Decimal("95.00")
    assert rec.cash_income == Decimal("25.00")
    assert rec.equity_change == Decimal("120.00")

    # Missing current quote must fail closed
    missing_rec = compute_daily_pnl_reconciliation(
        account=account,
        events=events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={},
        curr_prices={},
    )
    assert missing_rec.valuation_complete is False
    assert missing_rec.missing_price_instruments == (inst_a,)
