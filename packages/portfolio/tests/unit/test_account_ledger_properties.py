"""Hypothesis property tests for the single-ledger replay engine & 1R sizing."""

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
    AccountLedgerError,
    create_account_event,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    decompose_cash_flow,
)
from ditto_portfolio.position_sizing import (
    HoldingIndustryExposure,
    PositionSizingError,
    PreTrade1RRequest,
    board_lot_step,
    calculate_pre_trade_1r,
)
from hypothesis import given, settings
from hypothesis import strategies as st

_ZERO = Decimal("0")
_ONE = Decimal("1")
_BASE_DAY = date(2026, 1, 5)
_BASE_TS = datetime(2026, 1, 5, 9, 30, tzinfo=UTC)


def _make_account(
    account_id: str = "manual-prop-1",
    kind: AccountKind = AccountKind.MANUAL,
) -> AccountDefinition:
    return AccountDefinition(
        account_id=account_id,
        kind=kind,
        name=f"Property Test {kind.value}",
        opened_at=_BASE_TS,
    )


def _day_str(offset: int) -> str:
    return (_BASE_DAY + timedelta(days=offset)).isoformat()


def _make_event(
    account: AccountDefinition,
    *,
    seq: int,
    event_type: AccountEventType,
    trade_day: int,
    settle_day: int,
    instrument_id: int | None = None,
    quantity: Decimal = _ZERO,
    price: Decimal = _ZERO,
    gross_amount: Decimal = _ZERO,
    fees: Decimal = _ZERO,
    tax: Decimal = _ZERO,
    net_cash: Decimal | None = None,
    reverses_event_id: str | None = None,
) -> AccountEvent:
    source = (
        AccountEventSource.PAPER_ENGINE
        if account.kind is AccountKind.PAPER
        else AccountEventSource.MANUAL_ENTRY
    )
    return create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id=f"evt-{seq}",
            event_type=event_type,
            trade_date=_day_str(trade_day),
            settlement_date=_day_str(settle_day),
            recorded_at=_BASE_TS + timedelta(minutes=seq),
            idempotency_key=f"idem-{seq}",
            actor="hypothesis",
            source=source,
            instrument_id=(
                InstrumentId(instrument_id) if instrument_id is not None else None
            ),
            quantity=quantity,
            price=price,
            gross_amount=gross_amount,
            fees=fees,
            tax=tax,
            net_cash=net_cash,
            reverses_event_id=reverses_event_id,
        ),
    )


class _StreamBuilder:
    """Stateful helper generating valid randomized single-ledger event streams."""

    _INSTRUMENTS = (1001, 1002, 1003)

    def __init__(self, account: AccountDefinition, opening_cash: Decimal) -> None:
        self.account = account
        self.events: list[AccountEvent] = [
            _make_event(
                account,
                seq=1,
                event_type=AccountEventType.OPENING_CASH,
                trade_day=0,
                settle_day=0,
                gross_amount=opening_cash,
                net_cash=opening_cash,
            )
        ]
        self.cash = opening_cash
        self.holdings: dict[int, Decimal] = {}
        self.settled_by_day: dict[int, list[tuple[int, Decimal]]] = {}
        self.day = 0
        self.seq = 2

    def available_qty(self, iid: int) -> Decimal:
        total = self.holdings.get(iid, _ZERO)
        unsettled = sum(
            (q for sday, q in self.settled_by_day.get(iid, ()) if sday > self.day),
            _ZERO,
        )
        return max(_ZERO, total - unsettled)

    def _emit(
        self,
        *,
        event_type: AccountEventType,
        settle_offset: int = 0,
        instrument_id: int | None = None,
        quantity: Decimal = _ZERO,
        price: Decimal = _ZERO,
        gross_amount: Decimal = _ZERO,
        fees: Decimal = _ZERO,
        tax: Decimal = _ZERO,
        net_cash: Decimal | None = None,
    ) -> None:
        self.events.append(
            _make_event(
                self.account,
                seq=self.seq,
                event_type=event_type,
                trade_day=self.day,
                settle_day=self.day + settle_offset,
                instrument_id=instrument_id,
                quantity=quantity,
                price=price,
                gross_amount=gross_amount,
                fees=fees,
                tax=tax,
                net_cash=net_cash,
            )
        )
        self.seq += 1

    def _step_cash_op(self, draw: st.DrawFn, op: str) -> None:
        if op == "deposit":
            amt = Decimal(draw(st.integers(min_value=500, max_value=50_000)))
            self._emit(
                event_type=AccountEventType.DEPOSIT,
                gross_amount=amt,
                net_cash=amt,
            )
            self.cash += amt
        elif op == "withdrawal":
            max_w = int(min(self.cash, Decimal("30000")))
            if max_w < 100:
                return
            amt = Decimal(draw(st.integers(min_value=100, max_value=max_w)))
            self._emit(
                event_type=AccountEventType.WITHDRAWAL,
                gross_amount=amt,
                net_cash=-amt,
            )
            self.cash -= amt
        elif op in {"fee", "tax"}:
            if self.cash < Decimal("10"):
                return
            amt = Decimal(
                draw(st.integers(min_value=1, max_value=min(int(self.cash), 50)))
            )
            is_fee = op == "fee"
            self._emit(
                event_type=AccountEventType.FEE if is_fee else AccountEventType.TAX,
                gross_amount=amt,
                fees=amt if is_fee else _ZERO,
                tax=_ZERO if is_fee else amt,
                net_cash=-amt,
            )
            self.cash -= amt
        elif op == "dividend":
            iid = draw(st.sampled_from(self._INSTRUMENTS))
            amt = Decimal(draw(st.integers(min_value=10, max_value=500)))
            self._emit(
                event_type=AccountEventType.DIVIDEND,
                instrument_id=iid,
                gross_amount=amt,
                net_cash=amt,
            )
            self.cash += amt

    def _step_trade_op(
        self, draw: st.DrawFn, op: str, sellable: list[int], held: list[int]
    ) -> None:
        if op == "buy":
            iid = draw(st.sampled_from(self._INSTRUMENTS))
            price = Decimal(draw(st.integers(min_value=5, max_value=80)))
            fee = Decimal("5")
            max_lots = int((self.cash - fee) // (price * Decimal("100")))
            if max_lots < 1:
                return
            lots = draw(st.integers(min_value=1, max_value=min(max_lots, 10)))
            qty = Decimal(lots * 100)
            gross = qty * price
            net = -(gross + fee)
            if self.cash + net < _ZERO:
                return
            self._emit(
                event_type=AccountEventType.BUY,
                settle_offset=1,
                instrument_id=iid,
                quantity=qty,
                price=price,
                gross_amount=gross,
                fees=fee,
                net_cash=net,
            )
            self.cash += net
            self.holdings[iid] = self.holdings.get(iid, _ZERO) + qty
            self.settled_by_day.setdefault(iid, []).append((self.day + 1, qty))
        elif op == "sell":
            iid = draw(st.sampled_from(sellable))
            max_lots = int(self.available_qty(iid) // Decimal("100"))
            if max_lots < 1:
                return
            lots = draw(st.integers(min_value=1, max_value=max_lots))
            qty = Decimal(lots * 100)
            price = Decimal(draw(st.integers(min_value=5, max_value=100)))
            gross = qty * price
            fee, tax = Decimal("5"), Decimal("1")
            net = gross - fee - tax
            if self.cash + net < _ZERO:
                return
            self._emit(
                event_type=AccountEventType.SELL,
                instrument_id=iid,
                quantity=qty,
                price=price,
                gross_amount=gross,
                fees=fee,
                tax=tax,
                net_cash=net,
            )
            self.cash += net
            self.holdings[iid] = self.holdings[iid] - qty
        elif op == "split":
            iid = draw(st.sampled_from(held))
            add_qty = Decimal("100")
            self._emit(
                event_type=AccountEventType.SPLIT,
                instrument_id=iid,
                quantity=add_qty,
                net_cash=_ZERO,
            )
            self.holdings[iid] = self.holdings[iid] + add_qty
        elif op == "merge":
            iid = draw(st.sampled_from(held))
            if self.available_qty(iid) < Decimal("100"):
                return
            rem_qty = Decimal("100")
            self._emit(
                event_type=AccountEventType.MERGE,
                instrument_id=iid,
                quantity=rem_qty,
                net_cash=_ZERO,
            )
            self.holdings[iid] = self.holdings[iid] - rem_qty

    def step(self, draw: st.DrawFn) -> None:
        self.day += draw(st.integers(min_value=0, max_value=2))
        possible_ops = ["deposit", "buy", "fee", "tax", "dividend"]
        if self.cash >= Decimal("1000"):
            possible_ops.append("withdrawal")
        sellable = [
            iid
            for iid in self._INSTRUMENTS
            if self.available_qty(iid) >= Decimal("100")
        ]
        if sellable:
            possible_ops.append("sell")
        held = [
            iid
            for iid in self._INSTRUMENTS
            if self.holdings.get(iid, _ZERO) >= Decimal("200")
        ]
        if held:
            possible_ops.extend(["split", "merge"])
        op = draw(st.sampled_from(possible_ops))
        if op in {"deposit", "withdrawal", "fee", "tax", "dividend"}:
            self._step_cash_op(draw, op)
        else:
            self._step_trade_op(draw, op, sellable, held)


@st.composite
def valid_ledger_stream(
    draw: st.DrawFn,
) -> tuple[AccountDefinition, list[AccountEvent], str]:
    """Generate valid randomized single-ledger event streams for MANUAL & PAPER."""
    kind = draw(st.sampled_from([AccountKind.MANUAL, AccountKind.PAPER]))
    builder = _StreamBuilder(
        account=_make_account(f"{kind.value}-prop-1", kind=kind),
        opening_cash=Decimal(draw(st.integers(min_value=20_000, max_value=500_000))),
    )
    n_ops = draw(st.integers(min_value=3, max_value=24))
    for _ in range(n_ops):
        builder.step(draw)
    return builder.account, builder.events, _day_str(builder.day + 2)


@settings(max_examples=40, deadline=None)
@given(stream=valid_ledger_stream())
def test_property_cash_position_conservation_and_cashflow_reconciliation(
    stream: tuple[AccountDefinition, list[AccountEvent], str],
) -> None:
    """Valid random streams conserve cash/holdings and reconcile decomposition."""
    account, events, as_of = stream
    rebuilder = AccountLedgerRebuilder()
    snap = rebuilder.rebuild(account=account, events=events, as_of=as_of)

    assert snap.cash.available >= _ZERO
    assert snap.cash.settled >= _ZERO
    assert snap.cash.total == snap.cash.available + snap.cash.frozen
    for pos in snap.positions:
        assert pos.quantity > _ZERO
        assert _ZERO <= pos.available_quantity <= pos.quantity
        assert pos.market_value >= _ZERO

    expected_total = snap.cash.total + sum(
        (p.market_value for p in snap.positions), _ZERO
    )
    assert snap.total_value == expected_total

    decomp = decompose_cash_flow(events, snap)
    assert decomp.reconciles is True
    assert decomp.derived_cash_total == snap.cash.total


@settings(max_examples=30, deadline=None)
@given(
    opening=st.integers(min_value=1000, max_value=50_000),
    overdraft=st.integers(min_value=1, max_value=10_000),
    outflow_kind=st.sampled_from(["buy", "withdrawal", "fee", "tax"]),
)
def test_property_negative_cash_always_rejected_fail_closed(
    opening: int,
    overdraft: int,
    outflow_kind: str,
) -> None:
    """Any outflow causing available_cash < 0 raises AccountLedgerError."""
    account = _make_account("manual-overdraft")
    open_evt = _make_event(
        account,
        seq=1,
        event_type=AccountEventType.OPENING_CASH,
        trade_day=0,
        settle_day=0,
        gross_amount=Decimal(opening),
        net_cash=Decimal(opening),
    )
    amount = Decimal(opening + overdraft)
    if outflow_kind == "buy":
        bad_evt = _make_event(
            account,
            seq=2,
            event_type=AccountEventType.BUY,
            trade_day=1,
            settle_day=2,
            instrument_id=1001,
            quantity=Decimal("100"),
            price=(amount / Decimal("100")),
            gross_amount=amount,
            fees=Decimal("5"),
            net_cash=-(amount + Decimal("5")),
        )
    elif outflow_kind == "withdrawal":
        bad_evt = _make_event(
            account,
            seq=2,
            event_type=AccountEventType.WITHDRAWAL,
            trade_day=1,
            settle_day=1,
            gross_amount=amount,
            net_cash=-amount,
        )
    elif outflow_kind == "fee":
        bad_evt = _make_event(
            account,
            seq=2,
            event_type=AccountEventType.FEE,
            trade_day=1,
            settle_day=1,
            gross_amount=amount,
            fees=amount,
            net_cash=-amount,
        )
    else:
        bad_evt = _make_event(
            account,
            seq=2,
            event_type=AccountEventType.TAX,
            trade_day=1,
            settle_day=1,
            gross_amount=amount,
            tax=amount,
            net_cash=-amount,
        )

    rebuilder = AccountLedgerRebuilder()
    with pytest.raises(AccountLedgerError, match="insufficient available cash"):
        rebuilder.rebuild(
            account=account,
            events=(open_evt, bad_evt),
            as_of=_day_str(5),
        )


@settings(max_examples=25, deadline=None)
@given(
    bought_lots=st.integers(min_value=1, max_value=10),
    extra_lots=st.integers(min_value=1, max_value=5),
)
def test_property_oversell_always_rejected_fail_closed(
    bought_lots: int,
    extra_lots: int,
) -> None:
    """Selling more shares than settled quantity always fails closed."""
    account = _make_account("manual-oversell")
    qty_buy = Decimal(bought_lots * 100)
    qty_sell = Decimal((bought_lots + extra_lots) * 100)
    price = Decimal("10")
    events = (
        _make_event(
            account,
            seq=1,
            event_type=AccountEventType.OPENING_CASH,
            trade_day=0,
            settle_day=0,
            gross_amount=Decimal("500000"),
            net_cash=Decimal("500000"),
        ),
        _make_event(
            account,
            seq=2,
            event_type=AccountEventType.BUY,
            trade_day=1,
            settle_day=2,
            instrument_id=1001,
            quantity=qty_buy,
            price=price,
            gross_amount=qty_buy * price,
            net_cash=-(qty_buy * price),
        ),
        _make_event(
            account,
            seq=3,
            event_type=AccountEventType.SELL,
            trade_day=3,
            settle_day=3,
            instrument_id=1001,
            quantity=qty_sell,
            price=price,
            gross_amount=qty_sell * price,
            net_cash=qty_sell * price,
        ),
    )
    rebuilder = AccountLedgerRebuilder()
    with pytest.raises(AccountLedgerError):
        rebuilder.rebuild(account=account, events=events, as_of=_day_str(5))


@settings(max_examples=30, deadline=None)
@given(
    deposit_amt=st.integers(min_value=1000, max_value=20_000),
    buy_lots=st.integers(min_value=1, max_value=5),
    buy_price=st.integers(min_value=10, max_value=50),
)
def test_property_reversal_is_exact_inverse_and_double_reversal_fails_closed(
    deposit_amt: int,
    buy_lots: int,
    buy_price: int,
) -> None:
    """Reversing an event matches omitting it; double-reversal fails closed."""
    account = _make_account("manual-reversal-prop")
    e1 = _make_event(
        account,
        seq=1,
        event_type=AccountEventType.OPENING_CASH,
        trade_day=0,
        settle_day=0,
        gross_amount=Decimal("100000"),
        net_cash=Decimal("100000"),
    )
    e2 = _make_event(
        account,
        seq=2,
        event_type=AccountEventType.DEPOSIT,
        trade_day=1,
        settle_day=1,
        gross_amount=Decimal(deposit_amt),
        net_cash=Decimal(deposit_amt),
    )
    qty = Decimal(buy_lots * 100)
    px = Decimal(buy_price)
    e3 = _make_event(
        account,
        seq=3,
        event_type=AccountEventType.BUY,
        trade_day=2,
        settle_day=3,
        instrument_id=1001,
        quantity=qty,
        price=px,
        gross_amount=qty * px,
        fees=Decimal("5"),
        net_cash=-(qty * px + Decimal("5")),
    )
    rev_e3 = _make_event(
        account,
        seq=4,
        event_type=AccountEventType.REVERSAL,
        trade_day=2,
        settle_day=2,
        reverses_event_id=e3.event_id,
    )
    rebuilder = AccountLedgerRebuilder()
    without_e3 = rebuilder.rebuild(account=account, events=(e1, e2), as_of=_day_str(5))
    with_rev = rebuilder.rebuild(
        account=account, events=(e1, e2, e3, rev_e3), as_of=_day_str(5)
    )

    assert with_rev.cash == without_e3.cash
    assert with_rev.positions == without_e3.positions
    assert with_rev.realized_pnl == without_e3.realized_pnl
    assert with_rev.total_fees == without_e3.total_fees
    assert decompose_cash_flow((e1, e2, e3, rev_e3), with_rev).reconciles is True

    # Double reversal of the same event MUST fail closed
    rev_e3_again = _make_event(
        account,
        seq=5,
        event_type=AccountEventType.REVERSAL,
        trade_day=3,
        settle_day=3,
        reverses_event_id=e3.event_id,
    )
    with pytest.raises(AccountLedgerError, match="already reversed"):
        rebuilder.rebuild(
            account=account,
            events=(e1, e2, e3, rev_e3, rev_e3_again),
            as_of=_day_str(5),
        )


# ── Pre-trade 1R position sizing tests (Option A: 100 / STAR 200 lot floor) ──


def test_pre_trade_1r_board_lot_rules_mainboard_vs_star() -> None:
    """Confirm Option A: Mainboard/ChiNext/ETF=100, STAR 688*/689*=200 (<200 -> 0)."""
    assert board_lot_step(instrument_code="600519.SH") == (100, False)
    assert board_lot_step(instrument_code="300750.SZ") == (100, False)
    assert board_lot_step(instrument_code="510300.SH") == (100, False)
    assert board_lot_step(instrument_code="688981.SH") == (200, True)
    assert board_lot_step(instrument_code="689009.SH") == (200, True)
    assert board_lot_step(instrument_code="000001.SZ", board="STAR") == (200, True)

    # Mainboard: 100k * 1% = 1k, entry=10, stop=9.3 -> risk/sh=0.7 -> 1428 -> 1400
    main_res = calculate_pre_trade_1r(
        PreTrade1RRequest(
            total_capital=Decimal("100000"),
            risk_pct=Decimal("0.01"),
            entry_price=Decimal("10.00"),
            stop_price=Decimal("9.30"),
            target_price=Decimal("12.10"),
            instrument_code="600519.SH",
            instrument_industry="食品饮料",
            current_holdings=(
                HoldingIndustryExposure(
                    instrument_id=1002,
                    market_value=Decimal("20000"),
                    industry="食品饮料",
                ),
            ),
        )
    )
    assert main_res.lot_step == 100
    assert main_res.is_star_board is False
    assert main_res.suggested_shares == 1400
    assert main_res.notional_amount == Decimal("14000.00")
    assert main_res.risk_1r == Decimal("980.00")
    assert main_res.reward_risk_ratio == Decimal("3.00")
    # Post-buy SW L1 concentration = (20000 + 14000) / 100000 = 34.00%
    assert main_res.pre_buy_industry_weight_pct == Decimal("20.00")
    assert main_res.post_buy_industry_weight_pct == Decimal("34.00")
    assert main_res.capped_by_cash is False
    assert main_res.capped_by_weight is False

    # STAR board 200+1 rule: raw=349 (>=200) -> 349 shares
    star_res = calculate_pre_trade_1r(
        PreTrade1RRequest(
            total_capital=Decimal("100000"),
            risk_pct=Decimal("0.01"),
            entry_price=Decimal("50.00"),
            stop_price=Decimal("47.14"),  # risk/sh = 2.86 -> raw = 349 -> 349
            instrument_code="688981.SH",
        )
    )
    assert star_res.lot_step == 200
    assert star_res.is_star_board is True
    assert star_res.suggested_shares == 349

    # BSE 100+1 rule: raw=101 (>=100) -> 101 shares; raw=99 (<100) -> 0 shares
    bse_res = calculate_pre_trade_1r(
        PreTrade1RRequest(
            total_capital=Decimal("100000"),
            risk_pct=Decimal("0.01"),
            entry_price=Decimal("10.00"),
            stop_price=Decimal("0.10"),  # risk/sh = 9.90 -> raw = 101 -> 101
            instrument_code="920001.BJ",
        )
    )
    assert bse_res.lot_step == 100
    assert bse_res.is_star_board is False
    assert bse_res.suggested_shares == 101

    bse_zero = calculate_pre_trade_1r(
        PreTrade1RRequest(
            total_capital=Decimal("99000"),
            risk_pct=Decimal("0.01"),  # 990 risk budget
            entry_price=Decimal("20.00"),
            stop_price=Decimal("10.00"),  # risk/sh = 10 -> raw = 99 < 100 -> 0
            instrument_code="920001.BJ",
        )
    )
    assert bse_zero.suggested_shares == 0

    # STAR board with raw=166 (< 200) -> 0 shares
    star_zero = calculate_pre_trade_1r(
        PreTrade1RRequest(
            total_capital=Decimal("50000"),
            risk_pct=Decimal("0.01"),  # 500 risk budget
            entry_price=Decimal("50.00"),
            stop_price=Decimal("47.00"),  # risk/sh = 3.0 -> raw = 166 < 200
            instrument_code="688981.SH",
        )
    )
    assert star_zero.suggested_shares == 0
    assert star_zero.notional_amount == Decimal("0.00")
    assert star_zero.risk_1r == Decimal("0.00")


def test_pre_trade_1r_caps_and_validation_fail_closed() -> None:
    """Cash cap, max position weight cap, and invalid stop >= entry fail closed."""
    cash_capped = calculate_pre_trade_1r(
        PreTrade1RRequest(
            total_capital=Decimal("100000"),
            risk_pct=Decimal("0.02"),
            entry_price=Decimal("10.00"),
            stop_price=Decimal("9.50"),  # raw=4000 (40k), cash=5500 -> 500 shares
            available_cash=Decimal("5500"),
            instrument_code="000001.SZ",
        )
    )
    assert cash_capped.suggested_shares == 500
    assert cash_capped.capped_by_cash is True

    weight_capped = calculate_pre_trade_1r(
        PreTrade1RRequest(
            total_capital=Decimal("100000"),
            risk_pct=Decimal("0.05"),
            entry_price=Decimal("10.00"),
            stop_price=Decimal("9.50"),  # raw=10000, max_weight=15% (15k) -> 1500
            max_position_weight=Decimal("0.15"),
            instrument_code="000001.SZ",
        )
    )
    assert weight_capped.suggested_shares == 1500
    assert weight_capped.capped_by_weight is True

    with pytest.raises(PositionSizingError, match="stop_price must be strictly below"):
        calculate_pre_trade_1r(
            PreTrade1RRequest(
                total_capital=Decimal("100000"),
                risk_pct=Decimal("0.01"),
                entry_price=Decimal("10.00"),
                stop_price=Decimal("10.00"),
                instrument_code="000001.SZ",
            )
        )


def test_three_deep_reversal_chain_and_backdated_reversal_fail_closed() -> None:
    """E1<-R1<-R2<-R3 rejects duplicate R4->E1; backdated reversal fails closed."""
    account = _make_account("manual-rev-chain")
    e0 = _make_event(
        account,
        seq=1,
        event_type=AccountEventType.OPENING_CASH,
        trade_day=0,
        settle_day=0,
        gross_amount=Decimal("50000"),
        net_cash=Decimal("50000"),
    )
    e1 = _make_event(
        account,
        seq=2,
        event_type=AccountEventType.DEPOSIT,
        trade_day=5,
        settle_day=5,
        gross_amount=Decimal("10000"),
        net_cash=Decimal("10000"),
    )
    r1 = _make_event(
        account,
        seq=3,
        event_type=AccountEventType.REVERSAL,
        trade_day=5,
        settle_day=5,
        reverses_event_id=e1.event_id,
    )
    r2 = _make_event(
        account,
        seq=4,
        event_type=AccountEventType.REVERSAL,
        trade_day=6,
        settle_day=6,
        reverses_event_id=r1.event_id,
    )
    r3 = _make_event(
        account,
        seq=5,
        event_type=AccountEventType.REVERSAL,
        trade_day=7,
        settle_day=7,
        reverses_event_id=r2.event_id,
    )
    r4_dup = _make_event(
        account,
        seq=6,
        event_type=AccountEventType.REVERSAL,
        trade_day=8,
        settle_day=8,
        reverses_event_id=e1.event_id,
    )
    rebuilder = AccountLedgerRebuilder()
    # After E1 <- R1 <- R2 <- R3, R1 is active so E1 is already reversed!
    snap_after_r3 = rebuilder.rebuild(
        account=account, events=(e0, e1, r1, r2, r3), as_of=_day_str(10)
    )
    assert snap_after_r3.cash.available == Decimal("50000.00")
    with pytest.raises(AccountLedgerError, match="already reversed"):
        rebuilder.rebuild(
            account=account,
            events=(e0, e1, r1, r2, r3, r4_dup),
            as_of=_day_str(10),
        )

    # Backdated reversal (trade_date < target.trade_date) fails closed.
    r_backdated = _make_event(
        account,
        seq=7,
        event_type=AccountEventType.REVERSAL,
        trade_day=2,
        settle_day=2,
        reverses_event_id=e1.event_id,
    )
    with pytest.raises(AccountLedgerError, match="cannot precede target trade_date"):
        rebuilder.rebuild(
            account=account, events=(e0, e1, r_backdated), as_of=_day_str(10)
        )


@settings(max_examples=40, deadline=None)
@given(
    qty_lots=st.integers(min_value=1, max_value=50),
    price_fen=st.integers(min_value=100, max_value=50_000),
    fees_fen=st.integers(min_value=0, max_value=500),
    note=st.text(max_size=24),
)
def test_property_executed_at_none_preserves_legacy_event_hash_byte_for_byte(
    qty_lots: int,
    price_fen: int,
    fees_fen: int,
    note: str,
) -> None:
    """Omitting executed_at produces byte-identical hashes to pre-Phase-4 formula."""
    import json
    from hashlib import sha256

    account = _make_account("manual-hash-compat")
    qty = Decimal(qty_lots * 100)
    price = (Decimal(price_fen) / Decimal("100")).quantize(Decimal("0.0001"))
    fees = (Decimal(fees_fen) / Decimal("100")).quantize(Decimal("0.01"))
    gross = (qty * price).quantize(Decimal("0.01"))
    net = -(gross + fees)

    event_omitted = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_type=AccountEventType.BUY,
            event_id="evt-compat",
            trade_date="2026-08-31",
            settlement_date="2026-09-01",
            recorded_at=_BASE_TS,
            idempotency_key="idem-compat",
            actor="user:chevy",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(600519),
            quantity=qty,
            price=price,
            gross_amount=gross,
            fees=fees,
            tax=_ZERO,
            net_cash=net,
            note=note,
        ),
    )
    event_explicit_none = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_type=AccountEventType.BUY,
            event_id="evt-compat",
            trade_date="2026-08-31",
            settlement_date="2026-09-01",
            recorded_at=_BASE_TS,
            idempotency_key="idem-compat",
            actor="user:chevy",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(600519),
            quantity=qty,
            price=price,
            gross_amount=gross,
            fees=fees,
            tax=_ZERO,
            net_cash=net,
            note=note,
            executed_at=None,
        ),
    )
    assert event_omitted.executed_at is None
    assert event_omitted.event_hash == event_explicit_none.event_hash

    # Independently compute pre-Phase-4 canonical payload without any executed_at key.
    legacy_canonical = {
        "account_id": account.account_id,
        "account_kind": account.kind.value,
        "actor": "user:chevy",
        "attachment_refs": [],
        "corrects_event_id": None,
        "currency": "CNY",
        "event_id": "evt-compat",
        "event_type": "buy",
        "external_reference": None,
        "fees": format(event_omitted.fees, "f"),
        "gross_amount": format(event_omitted.gross_amount, "f"),
        "idempotency_key": "idem-compat",
        "instrument_id": 600519,
        "net_cash": format(event_omitted.net_cash, "f"),
        "note": note,
        "price": format(event_omitted.price, "f"),
        "quantity": format(event_omitted.quantity, "f"),
        "recorded_at": _BASE_TS.isoformat(),
        "replacement_event_type": None,
        "reverses_event_id": None,
        "settlement_date": "2026-09-01",
        "source": "manual_entry",
        "tax": format(event_omitted.tax, "f"),
        "trade_date": "2026-08-31",
    }
    expected_digest = sha256(
        json.dumps(legacy_canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert event_omitted.event_hash == f"account-event:sha256:{expected_digest}"


def test_executed_at_roundtrips_through_rebuilder_and_rejects_invalid_or_reversal() -> (
    None
):
    """Valid HH:MM:SS executed_at survives replay hash check; invalid/REVERSAL fail."""
    account = _make_account("manual-exec-at")
    opening = _make_event(
        account,
        seq=1,
        event_type=AccountEventType.OPENING_CASH,
        trade_day=0,
        settle_day=0,
        gross_amount=Decimal("100000"),
        net_cash=Decimal("100000"),
    )
    buy_with_ts = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_type=AccountEventType.BUY,
            event_id="evt-buy-ts",
            trade_date=_day_str(1),
            settlement_date=_day_str(2),
            recorded_at=_BASE_TS,
            idempotency_key="idem-buy-ts",
            actor="user:chevy",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(600519),
            quantity=Decimal("100"),
            price=Decimal("50"),
            executed_at="09:35:12",
        ),
    )
    assert buy_with_ts.executed_at == "09:35:12"

    # AccountLedgerRebuilder re-hashes every event via _event_values(); must match!
    snap = AccountLedgerRebuilder().rebuild(
        account=account,
        events=(opening, buy_with_ts),
        as_of=_day_str(3),
    )
    assert len(snap.positions) == 1

    # Different executed_at must change event_hash (field is part of canonical hash).
    buy_other_ts = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_type=AccountEventType.BUY,
            event_id="evt-buy-ts",
            trade_date=_day_str(1),
            settlement_date=_day_str(2),
            recorded_at=_BASE_TS,
            idempotency_key="idem-buy-ts",
            actor="user:chevy",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(600519),
            quantity=Decimal("100"),
            price=Decimal("50"),
            executed_at="14:55:00",
        ),
    )
    assert buy_other_ts.event_hash != buy_with_ts.event_hash

    for bad_ts in ("", "   ", "9:35:00", "09:35", "25:00:00", "10:60:00", "not-a-time"):
        with pytest.raises(AccountLedgerError, match="executed_at"):
            create_account_event(
                account=account,
                draft=AccountEventDraft(
                    event_type=AccountEventType.BUY,
                    event_id="evt-bad-ts",
                    trade_date=_day_str(1),
                    settlement_date=_day_str(2),
                    recorded_at=_BASE_TS,
                    idempotency_key="idem-bad-ts",
                    actor="user:chevy",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=InstrumentId(600519),
                    quantity=Decimal("100"),
                    price=Decimal("50"),
                    executed_at=bad_ts,
                ),
            )

    with pytest.raises(AccountLedgerError, match="reversal cannot carry executed_at"):
        create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.REVERSAL,
                event_id="evt-rev-ts",
                trade_date=_day_str(1),
                settlement_date=_day_str(1),
                recorded_at=_BASE_TS,
                idempotency_key="idem-rev-ts",
                actor="user:chevy",
                source=AccountEventSource.MANUAL_ENTRY,
                reverses_event_id=buy_with_ts.event_id,
                executed_at="09:40:00",
            ),
        )
