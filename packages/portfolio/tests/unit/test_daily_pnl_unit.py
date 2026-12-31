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
    reverses_event_id: str | None = None,
    corrects_event_id: str | None = None,
    replacement_event_type: AccountEventType | None = None,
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
            reverses_event_id=reverses_event_id,
            corrects_event_id=corrects_event_id,
            replacement_event_type=replacement_event_type,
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
    assert missing_rec.reconciles is False
    assert missing_rec.missing_price_instruments == (inst_a,)


@pytest.mark.unit
def test_cross_day_reversal_and_correction_reconcile_exact_deltas() -> None:
    """#16(a): Cross-day REVERSAL and CORRECTION of prior-day events reconcile."""
    inst_a = InstrumentId(100001)
    account = _account()

    # 1. Cross-day REVERSAL of a prior-day DEPOSIT
    dep_rev_events = (
        _ev(
            account,
            event_id="e1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("5000.00"),
        ),
        _ev(
            account,
            event_id="e2",
            event_type=AccountEventType.DEPOSIT,
            trade_date="2026-06-01",
            gross_amount=Decimal("1000.00"),
        ),
        _ev(
            account,
            event_id="e3",
            event_type=AccountEventType.REVERSAL,
            trade_date="2026-06-02",
            reverses_event_id="e2",
        ),
    )
    dep_rev = compute_daily_pnl_reconciliation(
        account=account,
        events=dep_rev_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={},
        curr_prices={},
    )
    assert dep_rev.reconciles is True
    assert dep_rev.equity_change == Decimal("-1000.00")
    assert dep_rev.net_external_flow == Decimal("-1000.00")
    assert dep_rev.daily_holding_pnl_after_fees == Decimal("0.00")

    # 2. Cross-day REVERSAL of a prior-day BUY (credits back fee & unwinds MTM)
    buy_rev_events = (
        _ev(
            account,
            event_id="b1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("10000.00"),
        ),
        _ev(
            account,
            event_id="b2",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-01",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
            fees=Decimal("5.00"),
        ),
        _ev(
            account,
            event_id="b3",
            event_type=AccountEventType.REVERSAL,
            trade_date="2026-06-02",
            reverses_event_id="b2",
        ),
    )
    buy_rev = compute_daily_pnl_reconciliation(
        account=account,
        events=buy_rev_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={inst_a: Decimal("11.00")},
        curr_prices={inst_a: Decimal("11.00")},
    )
    assert buy_rev.reconciles is True
    assert buy_rev.prev_equity == Decimal("10095.00")
    assert buy_rev.curr_equity == Decimal("10000.00")
    assert buy_rev.equity_change == Decimal("-95.00")
    assert buy_rev.gross_holding_pnl == Decimal("-100.00")
    assert buy_rev.fees_and_taxes == Decimal("5.00")
    assert buy_rev.daily_holding_pnl_after_fees == Decimal("-95.00")

    # 3. Cross-day CORRECTION of prior-day DEPOSIT (1000 -> 1500)
    dep_corr_events = (
        _ev(
            account,
            event_id="c1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("5000.00"),
        ),
        _ev(
            account,
            event_id="c2",
            event_type=AccountEventType.DEPOSIT,
            trade_date="2026-06-01",
            gross_amount=Decimal("1000.00"),
        ),
        _ev(
            account,
            event_id="c3",
            event_type=AccountEventType.CORRECTION,
            trade_date="2026-06-02",
            corrects_event_id="c2",
            replacement_event_type=AccountEventType.DEPOSIT,
            gross_amount=Decimal("1500.00"),
        ),
    )
    dep_corr = compute_daily_pnl_reconciliation(
        account=account,
        events=dep_corr_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={},
        curr_prices={},
    )
    assert dep_corr.reconciles is True
    assert dep_corr.equity_change == Decimal("500.00")
    assert dep_corr.net_external_flow == Decimal("500.00")
    assert dep_corr.daily_holding_pnl_after_fees == Decimal("0.00")

    # 4. Cross-day CORRECTION of prior-day BUY (100 @ 10 fee 5 -> 120 @ 10.50 fee 6)
    buy_corr_events = (
        _ev(
            account,
            event_id="d1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("10000.00"),
        ),
        _ev(
            account,
            event_id="d2",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-01",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
            fees=Decimal("5.00"),
        ),
        _ev(
            account,
            event_id="d3",
            event_type=AccountEventType.CORRECTION,
            trade_date="2026-06-02",
            corrects_event_id="d2",
            replacement_event_type=AccountEventType.BUY,
            instrument_id=inst_a,
            quantity=Decimal("120"),
            price=Decimal("10.50"),
            fees=Decimal("6.00"),
        ),
    )
    buy_corr = compute_daily_pnl_reconciliation(
        account=account,
        events=buy_corr_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={inst_a: Decimal("11.00")},
        curr_prices={inst_a: Decimal("12.00")},
    )
    assert buy_corr.reconciles is True
    # Prev: cash 8995 + 100*11 = 10095. Curr: cash 8734 + 120*12 = 10174. Delta = +79.
    assert buy_corr.equity_change == Decimal("79.00")
    assert buy_corr.fees_and_taxes == Decimal("-1.00")
    assert buy_corr.gross_holding_pnl == Decimal("80.00")
    assert buy_corr.daily_holding_pnl_after_fees == Decimal("79.00")


@pytest.mark.unit
def test_intraday_round_trip_no_negative_held_part_on_zero_held_shares() -> None:
    """#16(b): T+0 round-trip and sell > prev_qty split sold/held cleanly."""
    inst_a = InstrumentId(100001)
    account = _account()

    # Case 1: Pure intraday round-trip (prev_qty == 0, buy 100 @ 10, sell 100 @ 11)
    # Even when prev_prices contains yesterday's close (9.00), held_part must be 0.00.
    rt_events = (
        _ev(
            account,
            event_id="r1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("10000.00"),
        ),
        _ev(
            account,
            event_id="r2",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
            fees=Decimal("5.00"),
        ),
        _ev(
            account,
            event_id="r3",
            event_type=AccountEventType.SELL,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("11.00"),
            fees=Decimal("5.00"),
        ),
    )
    rt = compute_daily_pnl_reconciliation(
        account=account,
        events=rt_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={inst_a: Decimal("9.00")},
        curr_prices={inst_a: Decimal("11.50")},
    )
    assert rt.reconciles is True
    assert rt.gross_holding_pnl == Decimal("100.00")
    assert rt.fees_and_taxes == Decimal("-10.00")
    assert rt.daily_holding_pnl_after_fees == Decimal("90.00")
    by_id = {c.instrument_id: c for c in rt.contributions}
    assert by_id[inst_a].curr_quantity == Decimal("0")
    assert by_id[inst_a].sold_contribution == Decimal("100.00")
    assert by_id[inst_a].held_contribution == Decimal("0.00")
    assert by_id[inst_a].pre_fee_pnl == Decimal("100.00")

    # Case 2: Prior holding 100 @ prev_px 10 + intraday buy 100 @ 11 + sell 200 @ 12
    # (sold_qty > prev_qty, curr_qty == 0 -> sold_part == +300, held_part == 0)
    mixed_events = (
        _ev(
            account,
            event_id="m1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("10000.00"),
        ),
        _ev(
            account,
            event_id="m2",
            event_type=AccountEventType.OPENING_POSITION,
            trade_date="2026-06-01",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
        ),
        _ev(
            account,
            event_id="m3",
            event_type=AccountEventType.BUY,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("11.00"),
        ),
        _ev(
            account,
            event_id="m4",
            event_type=AccountEventType.SELL,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("200"),
            price=Decimal("12.00"),
        ),
    )
    mixed = compute_daily_pnl_reconciliation(
        account=account,
        events=mixed_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={inst_a: Decimal("10.00")},
        curr_prices={inst_a: Decimal("12.00")},
    )
    assert mixed.reconciles is True
    c_mixed = {c.instrument_id: c for c in mixed.contributions}[inst_a]
    assert c_mixed.sold_contribution == Decimal("300.00")
    assert c_mixed.held_contribution == Decimal("0.00")
    assert c_mixed.pre_fee_pnl == Decimal("300.00")

    # Case 3: Partial intraday sell exceeding prev_qty (sell 150 @ 12, hold 50 @ 13)
    partial_events = (
        *mixed_events[:3],
        _ev(
            account,
            event_id="m5",
            event_type=AccountEventType.SELL,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("150"),
            price=Decimal("12.00"),
        ),
    )
    partial = compute_daily_pnl_reconciliation(
        account=account,
        events=partial_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={inst_a: Decimal("10.00")},
        curr_prices={inst_a: Decimal("13.00")},
    )
    assert partial.reconciles is True
    c_partial = {c.instrument_id: c for c in partial.contributions}[inst_a]
    # Sold: 100*(12-10) + 50*(12-11) = 250; Held: 50*(13-11) = 100
    assert c_partial.sold_contribution == Decimal("250.00")
    assert c_partial.held_contribution == Decimal("100.00")
    assert c_partial.pre_fee_pnl == Decimal("350.00")


@pytest.mark.unit
def test_security_transfers_default_zero_gross_amount_valued_by_qty_price() -> None:
    """#16(c): OPENING_POSITION / TRANSFER_IN / TRANSFER_OUT default gross_amount=0."""
    inst_a = InstrumentId(100001)
    account = _account()

    # 1. Opening day with OPENING_POSITION omitting gross_amount (defaults to 0)
    open_events = (
        _ev(
            account,
            event_id="o1",
            event_type=AccountEventType.OPENING_POSITION,
            trade_date="2026-06-01",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
        ),
    )
    open_rec = compute_daily_pnl_reconciliation(
        account=account,
        events=open_events,
        prev_as_of=None,
        as_of="2026-06-01",
        prev_prices=None,
        curr_prices={inst_a: Decimal("10.20")},
    )
    assert open_rec.reconciles is True
    assert open_rec.net_security_transfers == Decimal("1000.00")
    assert open_rec.gross_holding_pnl == Decimal("20.00")
    assert open_rec.equity_change == Decimal("1020.00")

    # 2. Day 2 TRANSFER_IN omitting gross_amount -> counted in net_security_transfers
    in_events = (
        _ev(
            account,
            event_id="ti1",
            event_type=AccountEventType.OPENING_CASH,
            trade_date="2026-06-01",
            gross_amount=Decimal("5000.00"),
        ),
        _ev(
            account,
            event_id="ti2",
            event_type=AccountEventType.TRANSFER_IN,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
        ),
    )
    in_rec = compute_daily_pnl_reconciliation(
        account=account,
        events=in_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={},
        curr_prices={inst_a: Decimal("10.50")},
    )
    assert in_rec.reconciles is True
    assert in_rec.net_security_transfers == Decimal("1000.00")
    assert in_rec.gross_holding_pnl == Decimal("50.00")
    assert in_rec.equity_change == Decimal("1050.00")

    # 3. Day 2 TRANSFER_OUT omitting gross_amount -> negative net_security_transfers
    out_events = (
        _ev(
            account,
            event_id="to1",
            event_type=AccountEventType.OPENING_POSITION,
            trade_date="2026-06-01",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
        ),
        _ev(
            account,
            event_id="to2",
            event_type=AccountEventType.TRANSFER_OUT,
            trade_date="2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("50"),
            price=Decimal("10.00"),
        ),
    )
    out_rec = compute_daily_pnl_reconciliation(
        account=account,
        events=out_events,
        prev_as_of="2026-06-01",
        as_of="2026-06-02",
        prev_prices={inst_a: Decimal("10.00")},
        curr_prices={inst_a: Decimal("11.00")},
    )
    assert out_rec.reconciles is True
    assert out_rec.net_security_transfers == Decimal("-500.00")
    assert out_rec.gross_holding_pnl == Decimal("50.00")
    assert out_rec.equity_change == Decimal("-450.00")
