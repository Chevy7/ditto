"""
Unit & Hypothesis property tests for Stage S5B statutory FIFO dividend tax,
XIRR (`scipy.optimize.brentq`), and exact 7-term Decimal equity conservation.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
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
    FlowPosition,
    create_account_event,
)
from ditto_portfolio.account_returns import (
    compute_seven_term_equity_conservation,
    compute_xirr_rate,
)
from ditto_portfolio.accounting.dividend_tax import (
    ExDateDistributionInput,
    StatutoryDividendEvent,
    apply_ex_date_distribution_to_lots,
    compute_fifo_sell_dividend_tax,
    holding_period_bucket,
    holding_period_tax_rate,
    replay_account_lots_with_dividends,
)
from ditto_portfolio.accounting.lots import (
    CbConversionTransferRequest,
    PositionLot,
    transfer_cb_lots_to_stock,
)
from ditto_portfolio.ledger_capital import ledger_capital_changes
from hypothesis import given, settings
from hypothesis import strategies as st

_NOW = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def _acct() -> AccountDefinition:
    return AccountDefinition(
        account_id="manual-s5b",
        kind=AccountKind.MANUAL,
        name="S5B Test Account",
        opened_at=datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
    )


def _ev(
    acct: AccountDefinition,
    *,
    idx: int,
    et: AccountEventType,
    d: date,
    iid: int | None = None,
    qty: Decimal = Decimal("0"),
    price: Decimal = Decimal("0"),
    gross: Decimal = Decimal("0"),
    fees: Decimal = Decimal("0"),
    tax: Decimal = Decimal("0"),
    flow_pos: FlowPosition | None = None,
) -> AccountEvent:
    return create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_type=et,
            event_id=f"ev-{idx}",
            trade_date=d.isoformat(),
            settlement_date=d.isoformat(),
            recorded_at=_NOW + timedelta(seconds=idx),
            idempotency_key=f"idem-{idx}",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(iid) if iid is not None else None,
            quantity=qty,
            price=price,
            gross_amount=gross,
            fees=fees,
            tax=tax,
            flow_position=flow_pos,
        ),
    )


# ---------------------------------------------------------------------------
# 1. Six Statutory FIFO Dividend Tax Scenarios (财税〔2015〕101号)
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_fifo_dividend_tax_three_holding_tiers_and_calendar_anniversary() -> None:
    """Scenario 1: <=1m 20%, 1m..1y 10%, >1y 0% on exact anniversary boundaries."""
    # Exact calendar-month & calendar-year anniversary boundaries (Jan 31 clamp).
    assert holding_period_tax_rate(date(2025, 1, 31), date(2025, 2, 28)) == Decimal(
        "0.20"
    )
    assert holding_period_bucket(date(2025, 1, 31), date(2025, 3, 1)) == "gt_1m_le_1y"
    assert holding_period_tax_rate(date(2025, 3, 10), date(2025, 4, 10)) == Decimal(
        "0.20"
    )
    assert holding_period_tax_rate(date(2025, 3, 10), date(2025, 4, 11)) == Decimal(
        "0.10"
    )
    assert holding_period_tax_rate(date(2025, 3, 10), date(2026, 3, 10)) == Decimal(
        "0.10"
    )
    assert holding_period_tax_rate(date(2025, 3, 10), date(2026, 3, 11)) == Decimal(
        "0.00"
    )

    # Stage 1: 100% pre-tax cash dividend on ex-date; Stage 2: sell within <=1m -> 20%
    lot = PositionLot(
        lot_id="buy-1",
        instrument_id=101,
        ticker="600519.SH",
        acquired_date=date(2026, 5, 1),
        shares=Decimal("1000"),
        total_cost_cny=Decimal("10000.00"),
    )
    ex_res = apply_ex_date_distribution_to_lots(
        (lot,),
        ExDateDistributionInput(
            instrument_id=101,
            asset_class="stock",
            ex_date=date(2026, 5, 10),
            cash_div_per_share_pretax=Decimal("1.00"),
        ),
    )
    assert ex_res.pretax_cash_dividend_cny == Decimal("1000.00")
    assert ex_res.taxable_base_accrued_cny == Decimal("1000.00")

    sell_le_1m = compute_fifo_sell_dividend_tax(
        ex_res.updated_lots,
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("1000"),
        sell_date=date(2026, 5, 25),
    )
    assert sell_le_1m.total_tax_cny == Decimal("200.00")

    sell_1m_1y = compute_fifo_sell_dividend_tax(
        ex_res.updated_lots,
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("1000"),
        sell_date=date(2026, 9, 1),
    )
    assert sell_1m_1y.total_tax_cny == Decimal("100.00")

    sell_gt_1y = compute_fifo_sell_dividend_tax(
        ex_res.updated_lots,
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("1000"),
        sell_date=date(2027, 5, 2),
    )
    assert sell_gt_1y.total_tax_cny == Decimal("0.00")


@pytest.mark.unit
def test_fifo_dividend_tax_partial_sell_across_multiple_lots() -> None:
    """Scenario 2: Cross-lot partial FIFO sell taxes oldest >1y at 0%, <=1m at 20%."""
    lot_old = PositionLot(
        lot_id="lot-old",
        instrument_id=101,
        ticker="600036.SH",
        acquired_date=date(2025, 1, 10),
        shares=Decimal("1000"),
        total_cost_cny=Decimal("30000.00"),
    )
    lot_mid = PositionLot(
        lot_id="lot-mid",
        instrument_id=101,
        ticker="600036.SH",
        acquired_date=date(2025, 11, 10),
        shares=Decimal("1000"),
        total_cost_cny=Decimal("35000.00"),
    )
    lot_new = PositionLot(
        lot_id="lot-new",
        instrument_id=101,
        ticker="600036.SH",
        acquired_date=date(2026, 4, 20),
        shares=Decimal("1000"),
        total_cost_cny=Decimal("38000.00"),
    )
    ex_res = apply_ex_date_distribution_to_lots(
        (lot_old, lot_mid, lot_new),
        ExDateDistributionInput(
            instrument_id=101,
            asset_class="stock",
            ex_date=date(2026, 5, 5),
            cash_div_per_share_pretax=Decimal("2.00"),
        ),
    )
    # Sell 2,500 shares on 2026-05-15:
    # - 1,000 from lot-old (>1y): 0% -> 0.00
    # - 1,000 from lot-mid (6m): 10% * 2000 = 200.00
    # - 500 from lot-new (25d <=1m): 20% * 1000 = 200.00
    # Total tax = 400.00; 500 sh remain in lot-new with cum_taxable_div_per_share=2.00.
    res = compute_fifo_sell_dividend_tax(
        ex_res.updated_lots,
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("2500"),
        sell_date=date(2026, 5, 15),
    )
    assert len(res.slices) == 3
    assert [s.tax_rate for s in res.slices] == [
        Decimal("0.00"),
        Decimal("0.10"),
        Decimal("0.20"),
    ]
    assert res.total_tax_cny == Decimal("400.00")
    assert len(res.remaining_lots) == 1
    assert res.remaining_lots[0].shares == Decimal("500")
    assert res.remaining_lots[0].cum_taxable_div_per_share == Decimal("2.00")


@pytest.mark.unit
def test_fifo_dividend_tax_bonus_shares_par_value_vs_transfer_shares_exempt() -> None:
    """Scenario 3 & 4: Bonus shares taxed at 1.00 par value; transfer shares exempt."""
    lot = PositionLot(
        lot_id="lot-1",
        instrument_id=202,
        ticker="000858.SZ",
        acquired_date=date(2026, 5, 1),
        shares=Decimal("1000"),
        total_cost_cny=Decimal("50000.00"),
    )
    # 10派5 + 10送3 + 10转7 => cash=0.50, bonus=0.30, transfer=0.70 (2000 sh)
    ex_res = apply_ex_date_distribution_to_lots(
        (lot,),
        ExDateDistributionInput(
            instrument_id=202,
            asset_class="stock",
            ex_date=date(2026, 5, 10),
            cash_div_per_share_pretax=Decimal("0.50"),
            bonus_share_ratio=Decimal("0.30"),
            transfer_share_ratio=Decimal("0.70"),
        ),
    )
    assert ex_res.pretax_cash_dividend_cny == Decimal("500.00")
    assert ex_res.bonus_shares_credited == 300
    assert ex_res.transfer_shares_credited == 700
    assert ex_res.total_new_shares_credited == 1000
    # Taxable base = 1000 * (0.50 + 0.30 * 1.00 par) = 800.00 (transfer = 0!)
    assert ex_res.taxable_base_accrued_cny == Decimal("800.00")
    updated_lot = ex_res.updated_lots[0]
    assert updated_lot.shares == Decimal("2000")
    # Inherits original acquired_date and preserves 100% total_cost_cny.
    assert updated_lot.acquired_date == date(2026, 5, 1)
    assert updated_lot.total_cost_cny == Decimal("50000.00")
    assert updated_lot.cum_taxable_div_per_share == Decimal("0.4")

    # Sell half (1,000 of 2,000 diluted shares) within 1 month -> 20% * 400.00 = 80.00
    sell_res = compute_fifo_sell_dividend_tax(
        ex_res.updated_lots,
        instrument_id=202,
        asset_class="stock",
        shares_to_sell=Decimal("1000"),
        sell_date=date(2026, 5, 20),
    )
    assert sell_res.total_taxable_dividend_base_cny == Decimal("400.00")
    assert sell_res.total_tax_cny == Decimal("80.00")


@pytest.mark.unit
def test_fifo_dividend_tax_public_etf_exempt() -> None:
    """Scenario 5: Public ETF cash dividends are 100% pre-tax and tax-exempt on sell."""
    etf_lot = PositionLot(
        lot_id="etf-1",
        instrument_id=303,
        ticker="510300.SH",
        acquired_date=date(2026, 5, 1),
        shares=Decimal("10000"),
        total_cost_cny=Decimal("40000.00"),
    )
    ex_res = apply_ex_date_distribution_to_lots(
        (etf_lot,),
        ExDateDistributionInput(
            instrument_id=303,
            asset_class="etf",
            ex_date=date(2026, 5, 8),
            cash_div_per_share_pretax=Decimal("0.08"),
        ),
    )
    assert ex_res.pretax_cash_dividend_cny == Decimal("800.00")
    assert ex_res.taxable_base_accrued_cny == Decimal("0.00")
    assert ex_res.updated_lots[0].cum_taxable_div_per_share == Decimal("0")

    sell_res = compute_fifo_sell_dividend_tax(
        ex_res.updated_lots,
        instrument_id=303,
        asset_class="etf",
        shares_to_sell=Decimal("10000"),
        sell_date=date(2026, 5, 15),
    )
    assert sell_res.total_tax_cny == Decimal("0.00")


@pytest.mark.unit
def test_fifo_dividend_tax_cb_conversion_resets_holding_period_and_tax_base() -> None:
    """Scenario 6: CB-converted stock resets acquired_date & has 0 prior tax base."""
    cb_lot = PositionLot(
        lot_id="cb-old",
        instrument_id=401,
        ticker="113050.SH",
        acquired_date=date(2023, 1, 10),  # Held > 3 years as CB
        shares=Decimal("100"),
        total_cost_cny=Decimal("11000.00"),
        cum_taxable_div_per_share=Decimal("1.50"),  # Bond interest must NOT carry over
    )
    conv = transfer_cb_lots_to_stock(
        (cb_lot,),
        CbConversionTransferRequest(
            cb_instrument_id=401,
            convert_cb_shares=Decimal("100"),
            stock_instrument_id=101,
            stock_ticker="600919.SH",
            converted_stock_shares=Decimal("1000"),
            trade_date=date(2026, 5, 1),
            transfer_pair_id="pair-cb-1",
        ),
    )
    assert conv.created_stock_lot.acquired_date == date(2026, 5, 1)
    assert conv.created_stock_lot.cum_taxable_div_per_share == Decimal("0")

    # Stock pays 1.00/sh dividend on 2026-05-10, then sold on 2026-05-20:
    # Holding period counts from 2026-05-01 (<=1m -> 20%), NOT 2023-01-10 (>1y -> 0%)!
    ex_res = apply_ex_date_distribution_to_lots(
        conv.updated_lots,
        ExDateDistributionInput(
            instrument_id=101,
            asset_class="stock",
            ex_date=date(2026, 5, 10),
            cash_div_per_share_pretax=Decimal("1.00"),
        ),
    )
    sell_res = compute_fifo_sell_dividend_tax(
        ex_res.updated_lots,
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("1000"),
        sell_date=date(2026, 5, 20),
    )
    assert sell_res.slices[0].holding_bucket == "le_1m"
    assert sell_res.total_taxable_dividend_base_cny == Decimal("1000.00")
    assert sell_res.total_tax_cny == Decimal("200.00")


@pytest.mark.unit
def test_replay_account_lots_with_dividends_tracks_split_dilution() -> None:
    """Replay combines ledger events + ex-date terms conserving taxable base."""
    acct = _acct()
    events = (
        _ev(
            acct,
            idx=1,
            et=AccountEventType.OPENING_CASH,
            d=date(2026, 5, 1),
            gross=Decimal("100000.00"),
        ),
        _ev(
            acct,
            idx=2,
            et=AccountEventType.BUY,
            d=date(2026, 5, 2),
            iid=101,
            qty=Decimal("1000"),
            price=Decimal("20.00"),
            gross=Decimal("20000.00"),
            fees=Decimal("10.00"),
        ),
        _ev(
            acct,
            idx=3,
            et=AccountEventType.DIVIDEND,
            d=date(2026, 5, 10),
            iid=101,
            gross=Decimal("500.00"),
        ),
        _ev(
            acct,
            idx=4,
            et=AccountEventType.SPLIT,
            d=date(2026, 5, 10),
            iid=101,
            qty=Decimal("1000"),
        ),
    )
    lots = replay_account_lots_with_dividends(
        events,
        as_of=date(2026, 5, 15),
        dividend_events=(
            StatutoryDividendEvent(
                instrument_id=101,
                asset_class="stock",
                ex_date=date(2026, 5, 10),
                cash_div_per_share_pretax=Decimal("0.50"),
                bonus_share_ratio=Decimal("0.50"),
                transfer_share_ratio=Decimal("0.50"),
            ),
        ),
    )
    assert len(lots) == 1
    assert lots[0].shares == Decimal("2000")
    # Old 1000 shares * (0.50 cash + 0.50 bonus par) = 1000.00 / 2000 new shares = 0.50
    assert lots[0].cum_taxable_div_per_share == Decimal("0.5")


# ---------------------------------------------------------------------------
# 2. XIRR (`scipy.optimize.brentq`) & 7-Term Decimal Equity Conservation
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_compute_xirr_rate_exact_and_extreme_cashflows() -> None:
    """XIRR matches exact compound returns and converges on deep losses & flows."""
    # Exact 1-year +20% return
    xirr_20 = compute_xirr_rate(
        [
            (date(2025, 1, 1), Decimal("-100000.00")),
            (date(2026, 1, 1), Decimal("120000.00")),
        ]
    )
    assert xirr_20 is not None
    assert float(xirr_20) == pytest.approx(0.20, abs=1e-5)

    # Deep -85% loss with mid-year deposit does not diverge
    xirr_loss = compute_xirr_rate(
        [
            (date(2025, 1, 1), Decimal("-100000.00")),
            (date(2025, 7, 2), Decimal("-50000.00")),
            (date(2026, 1, 1), Decimal("25000.00")),
        ]
    )
    assert xirr_loss is not None
    assert -0.99 < float(xirr_loss) < -0.5

    # Single-sided or zero-day span returns None
    assert compute_xirr_rate([(date(2026, 1, 1), Decimal("-100"))]) is None
    assert (
        compute_xirr_rate(
            [
                (date(2026, 1, 1), Decimal("-100")),
                (date(2026, 1, 1), Decimal("120")),
            ]
        )
        is None
    )


@pytest.mark.unit
@settings(max_examples=80, deadline=None)
@given(
    init_cash=st.integers(min_value=50_000, max_value=500_000),
    deposit_amt=st.integers(min_value=0, max_value=100_000),
    withdraw_amt=st.integers(min_value=0, max_value=20_000),
    buy_lots=st.integers(min_value=1, max_value=20),
    buy_price_cents=st.integers(min_value=500, max_value=5_000),
    sell_frac_pct=st.integers(min_value=0, max_value=100),
    sell_price_cents=st.integers(min_value=400, max_value=6_000),
    end_price_cents=st.integers(min_value=400, max_value=6_000),
    div_cents=st.integers(min_value=0, max_value=50_000),
    tax_cents=st.integers(min_value=0, max_value=10_000),
    fee_cents=st.integers(min_value=0, max_value=5_000),
    do_split=st.booleans(),
)
def test_seven_term_equity_conservation_hypothesis_zero_residual(
    init_cash: int,
    deposit_amt: int,
    withdraw_amt: int,
    buy_lots: int,
    buy_price_cents: int,
    sell_frac_pct: int,
    sell_price_cents: int,
    end_price_cents: int,
    div_cents: int,
    tax_cents: int,
    fee_cents: int,
    do_split: bool,
) -> None:
    """Hypothesis: 7-term equity identity residual is ALWAYS Decimal('0.00')."""
    acct = _acct()
    buy_px = Decimal(buy_price_cents) / Decimal("100")
    sell_px = Decimal(sell_price_cents) / Decimal("100")
    end_px = Decimal(end_price_cents) / Decimal("100")
    buy_qty = Decimal(buy_lots * 100)
    buy_gross = (buy_qty * buy_px).quantize(Decimal("0.01"))
    buy_fee = Decimal("5.00")

    # Guarantee enough initial cash to cover buy + withdrawal + tax + fee
    safe_init = Decimal(max(init_cash, int(buy_gross) + withdraw_amt + 5_000))
    events: list[AccountEvent] = [
        _ev(
            acct,
            idx=1,
            et=AccountEventType.OPENING_CASH,
            d=date(2026, 5, 1),
            gross=safe_init,
        ),
        _ev(
            acct,
            idx=2,
            et=AccountEventType.BUY,
            d=date(2026, 5, 2),
            iid=101,
            qty=buy_qty,
            price=buy_px,
            gross=buy_gross,
            fees=buy_fee,
        ),
    ]
    idx = 3
    if deposit_amt > 0:
        events.append(
            _ev(
                acct,
                idx=idx,
                et=AccountEventType.DEPOSIT,
                d=date(2026, 5, 5),
                gross=Decimal(deposit_amt),
                flow_pos=FlowPosition.END_OF_DAY,
            )
        )
        idx += 1
    if div_cents > 0:
        events.append(
            _ev(
                acct,
                idx=idx,
                et=AccountEventType.DIVIDEND,
                d=date(2026, 5, 6),
                iid=101,
                gross=Decimal(div_cents) / Decimal("100"),
            )
        )
        idx += 1
    held_qty = buy_qty
    if do_split:
        events.append(
            _ev(
                acct,
                idx=idx,
                et=AccountEventType.SPLIT,
                d=date(2026, 5, 7),
                iid=101,
                qty=buy_qty,
            )
        )
        held_qty += buy_qty
        idx += 1

    sell_qty = Decimal(int(held_qty) * sell_frac_pct // 100)
    if sell_qty > 0:
        sell_gross = (sell_qty * sell_px).quantize(Decimal("0.01"))
        sell_fee = Decimal("5.00")
        sell_stamp = (sell_gross * Decimal("0.0005")).quantize(Decimal("0.01"))
        events.append(
            _ev(
                acct,
                idx=idx,
                et=AccountEventType.SELL,
                d=date(2026, 5, 8),
                iid=101,
                qty=sell_qty,
                price=sell_px,
                gross=sell_gross,
                fees=sell_fee,
                tax=sell_stamp,
            )
        )
        idx += 1
    if tax_cents > 0:
        events.append(
            _ev(
                acct,
                idx=idx,
                et=AccountEventType.TAX,
                d=date(2026, 5, 9),
                iid=101,
                gross=Decimal(tax_cents) / Decimal("100"),
            )
        )
        idx += 1
    if fee_cents > 0:
        events.append(
            _ev(
                acct,
                idx=idx,
                et=AccountEventType.FEE,
                d=date(2026, 5, 10),
                gross=Decimal(fee_cents) / Decimal("100"),
            )
        )
        idx += 1
    if withdraw_amt > 0:
        events.append(
            _ev(
                acct,
                idx=idx,
                et=AccountEventType.WITHDRAWAL,
                d=date(2026, 5, 11),
                gross=Decimal(withdraw_amt),
                flow_pos=FlowPosition.END_OF_DAY,
            )
        )

    res = compute_seven_term_equity_conservation(
        account=acct,
        events=events,
        opening_as_of="2026-05-03",
        ending_as_of="2026-05-12",
        opening_prices={InstrumentId(101): buy_px},
        ending_prices={InstrumentId(101): end_px},
    )
    assert res.is_reconciled is True
    assert res.residual == Decimal("0.00")
    assert res.ending_equity == res.expected_ending_equity


@pytest.mark.unit
def test_merge_event_reduces_shares_and_conserves_cost_and_tax_pool() -> None:
    """MERGE subtracts quantity and preserves total cost and taxable div pool."""
    acct = _acct()
    buy_ev = _ev(
        acct,
        idx=1,
        et=AccountEventType.BUY,
        d=date(2026, 5, 1),
        iid=101,
        qty=Decimal("1000"),
        price=Decimal("10.00"),
        gross=Decimal("10000.00"),
    )
    merge_ev = _ev(
        acct,
        idx=2,
        et=AccountEventType.MERGE,
        d=date(2026, 5, 10),
        iid=101,
        qty=Decimal("500"),
    )
    div = StatutoryDividendEvent(
        instrument_id=101,
        asset_class="stock",
        ex_date=date(2026, 5, 5),
        cash_div_per_share_pretax=Decimal("1.00"),
        bonus_share_ratio=Decimal("0"),
        transfer_share_ratio=Decimal("0"),
    )
    lots = replay_account_lots_with_dividends(
        (buy_ev, merge_ev),
        as_of=date(2026, 5, 15),
        dividend_events=(div,),
        asset_class_by_iid={101: "stock"},
        apply_unbooked_dividends=True,
    )
    assert len(lots) == 1
    assert lots[0].shares == Decimal("500")
    assert lots[0].total_cost_cny == Decimal("10000.00")
    res = compute_fifo_sell_dividend_tax(
        lots,
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("500"),
        sell_date=date(2026, 5, 15),
    )
    # 1000 sh * 1.00/sh = 1000.00; merged 2:1 -> 500 sh * 2.00/sh = 1000.00
    assert res.total_taxable_dividend_base_cny == Decimal("1000.00")
    assert res.total_tax_cny == Decimal("200.00")


@pytest.mark.unit
def test_unbooked_pure_transfer_dilutes_div_and_same_day_split_precedes_sell() -> None:
    """Unbooked transfer dilutes per-share div; same-day SPLIT runs before SELL."""
    acct = _acct()
    buy_ev = _ev(
        acct,
        idx=1,
        et=AccountEventType.BUY,
        d=date(2026, 5, 1),
        iid=101,
        qty=Decimal("1000"),
        price=Decimal("20.00"),
        gross=Decimal("20000.00"),
    )
    # Day 5 cash div 1.00/sh; Day 10 pure 10-for-10 transfer (exempt, unbooked)
    div1 = StatutoryDividendEvent(
        instrument_id=101,
        asset_class="stock",
        ex_date=date(2026, 5, 5),
        cash_div_per_share_pretax=Decimal("1.00"),
        bonus_share_ratio=Decimal("0"),
        transfer_share_ratio=Decimal("0"),
    )
    div2 = StatutoryDividendEvent(
        instrument_id=101,
        asset_class="stock",
        ex_date=date(2026, 5, 10),
        cash_div_per_share_pretax=Decimal("0"),
        bonus_share_ratio=Decimal("0"),
        transfer_share_ratio=Decimal("1.0"),
    )
    lots_unbooked = replay_account_lots_with_dividends(
        (buy_ev,),
        as_of=date(2026, 5, 10),
        dividend_events=(div1, div2),
        asset_class_by_iid={101: "stock"},
        apply_unbooked_dividends=True,
    )
    res_unbooked = compute_fifo_sell_dividend_tax(
        lots_unbooked,
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("1000"),
        sell_date=date(2026, 5, 10),
    )
    # 1:1 transfer -> 2000 sh @ 0.50/sh; selling 1000 -> 500.00 base * 20% = 100.00
    assert res_unbooked.total_taxable_dividend_base_cny == Decimal("500.00")
    assert res_unbooked.total_tax_cny == Decimal("100.00")

    # Even if SPLIT is appended AFTER SELL on 2026-05-10, SPLIT runs first
    sell_ev = _ev(
        acct,
        idx=2,
        et=AccountEventType.SELL,
        d=date(2026, 5, 10),
        iid=101,
        qty=Decimal("1000"),
        price=Decimal("10.00"),
        gross=Decimal("10000.00"),
    )
    split_ev = _ev(
        acct,
        idx=3,
        et=AccountEventType.SPLIT,
        d=date(2026, 5, 10),
        iid=101,
        qty=Decimal("1000"),
    )
    lots_after = replay_account_lots_with_dividends(
        (buy_ev, sell_ev, split_ev),
        as_of=date(2026, 5, 10),
        dividend_events=(div1, div2),
        asset_class_by_iid={101: "stock"},
        apply_unbooked_dividends=True,
    )
    assert len(lots_after) == 1
    assert lots_after[0].shares == Decimal("1000")
    assert lots_after[0].cum_taxable_div_per_share == Decimal("0.50")


@pytest.mark.unit
def test_seven_term_conservation_correction_reversal_and_out_of_order_append() -> None:
    """7-term conservation hits 0.00 under CORRECTION and backdated appends."""
    acct = _acct()
    open_ev = _ev(
        acct,
        idx=1,
        et=AccountEventType.OPENING_CASH,
        d=date(2026, 5, 1),
        gross=Decimal("100000.00"),
    )
    buy_wrong = _ev(
        acct,
        idx=2,
        et=AccountEventType.BUY,
        d=date(2026, 5, 2),
        iid=101,
        qty=Decimal("1000"),
        price=Decimal("20.00"),
        gross=Decimal("20000.00"),
        fees=Decimal("10.00"),
    )
    # Post-opening CORRECTION fixing the 2026-05-02 buy quantity to 800 shares
    corr_ev = create_account_event(
        account=acct,
        draft=AccountEventDraft(
            event_type=AccountEventType.CORRECTION,
            event_id="ev-corr",
            trade_date="2026-05-02",
            settlement_date="2026-05-02",
            recorded_at=_NOW + timedelta(seconds=3),
            idempotency_key="k-corr",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            corrects_event_id="ev-2",
            replacement_event_type=AccountEventType.BUY,
            instrument_id=InstrumentId(101),
            quantity=Decimal("800"),
            price=Decimal("20.00"),
            gross_amount=Decimal("16000.00"),
            fees=Decimal("8.00"),
        ),
    )
    # Out-of-order append: 2026-05-08 SELL appended BEFORE 2026-05-06 DIVIDEND
    sell_ev = _ev(
        acct,
        idx=4,
        et=AccountEventType.SELL,
        d=date(2026, 5, 8),
        iid=101,
        qty=Decimal("400"),
        price=Decimal("25.00"),
        gross=Decimal("10000.00"),
        fees=Decimal("5.00"),
        tax=Decimal("5.00"),
    )
    div_backdated = _ev(
        acct,
        idx=5,
        et=AccountEventType.DIVIDEND,
        d=date(2026, 5, 6),
        iid=101,
        gross=Decimal("800.00"),
    )
    res = compute_seven_term_equity_conservation(
        account=acct,
        events=(open_ev, buy_wrong, corr_ev, sell_ev, div_backdated),
        opening_as_of="2026-05-03",
        ending_as_of="2026-05-10",
        opening_prices={InstrumentId(101): Decimal("21.00")},
        ending_prices={InstrumentId(101): Decimal("26.00")},
    )
    assert res.is_reconciled is True
    assert res.residual == Decimal("0.00")
    assert res.pretax_cash_dividends == Decimal("800.00")
    assert res.realized_price_pnl == Decimal("2000.00")

    # FIFO lot replay sees corrected BUY (800 sh) rather than raw CORRECTION type
    pre_sell_lots = replay_account_lots_with_dividends(
        (open_ev, buy_wrong, corr_ev, div_backdated),
        as_of=date(2026, 5, 7),
        dividend_events=(
            StatutoryDividendEvent(
                instrument_id=101,
                asset_class="stock",
                ex_date=date(2026, 5, 6),
                cash_div_per_share_pretax=Decimal("1.00"),
                bonus_share_ratio=Decimal("0"),
                transfer_share_ratio=Decimal("0"),
            ),
        ),
        asset_class_by_iid={101: "stock"},
        apply_unbooked_dividends=False,
    )
    tax_res = compute_fifo_sell_dividend_tax(
        pre_sell_lots,
        instrument_id=101,
        asset_class="stock",
        shares_to_sell=Decimal("400"),
        sell_date=date(2026, 5, 8),
    )
    assert tax_res.total_taxable_dividend_base_cny == Decimal("400.00")
    assert tax_res.total_tax_cny == Decimal("80.00")


@pytest.mark.unit
def test_non_unit_par_value_stock_bonus_shares_accrue_exact_statutory_tax_base() -> (
    None
):
    """Z5: 601899.SH (par_value = 0.10 CNY) bonus shares accrue 0.10 CNY tax base."""
    lot = PositionLot(
        lot_id="lot-zijin",
        instrument_id=601899,
        ticker="601899.SH",
        acquired_date=date(2026, 3, 2),
        shares=Decimal("1000"),
        total_cost_cny=Decimal("10000.00"),
    )
    dist = apply_ex_date_distribution_to_lots(
        (lot,),
        ExDateDistributionInput(
            instrument_id=601899,
            asset_class="stock",
            ex_date=date(2026, 3, 5),
            cash_div_per_share_pretax=Decimal("0.20"),
            bonus_share_ratio=Decimal("0.50"),
            transfer_share_ratio=Decimal("0"),
            par_value_cny=Decimal("0.10"),
        ),
    )
    assert dist.bonus_shares_credited == 500
    # 1000 * (0.20 + 0.50 * 0.10) = 250.00 CNY (NOT 700.00 CNY!)
    assert dist.taxable_base_accrued_cny == Decimal("250.00")

    sell_tax = compute_fifo_sell_dividend_tax(
        dist.updated_lots,
        instrument_id=601899,
        asset_class="stock",
        shares_to_sell=Decimal("1500"),
        sell_date=date(2026, 3, 9),
    )
    assert sell_tax.total_taxable_dividend_base_cny == Decimal("250.00")
    assert sell_tax.total_tax_cny == Decimal("50.00")

    with pytest.raises(ValueError, match="par_value_cny"):
        ExDateDistributionInput(
            instrument_id=601899,
            asset_class="stock",
            ex_date=date(2026, 3, 5),
            par_value_cny=Decimal("0"),
        )
    with pytest.raises(ValueError, match="par_value_cny"):
        StatutoryDividendEvent(
            instrument_id=601899,
            asset_class="stock",
            ex_date=date(2026, 3, 5),
            par_value_cny=Decimal("0"),
        )


def test_transfer_value_without_explicit_gross_and_its_reversal() -> None:
    account = _acct()
    for kind, amount in (
        (AccountEventType.TRANSFER_IN, 1000),
        (AccountEventType.TRANSFER_OUT, -1000),
    ):
        event = _ev(
            account,
            idx=1,
            et=kind,
            d=date(2026, 5, 11),
            iid=101,
            qty=Decimal("100"),
            price=Decimal("10"),
        )
        undo = create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.REVERSAL,
                event_id="undo",
                trade_date="2026-05-12",
                settlement_date="2026-05-12",
                recorded_at=_NOW + timedelta(seconds=2),
                idempotency_key="undo",
                actor="tester",
                source=AccountEventSource.MANUAL_ENTRY,
                reverses_event_id=event.event_id,
            ),
        )
        changes = ledger_capital_changes(
            [event, undo], start="2026-05-11", end="2026-05-12"
        )
        assert [change.signed_value for change in changes] == [amount, -amount]
