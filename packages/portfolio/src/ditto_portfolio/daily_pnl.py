"""
Deterministic money-precise daily holding P&L decomposition and reconciliation.

Separates daily after-fee holding P&L from external deposits/withdrawals so
workstation surfaces (Today v2) never conflate equity change with investment
performance:

    equity_change
      == daily_holding_pnl_after_fees + cash_income
         + net_external_flow + net_security_transfers

where:
    daily_holding_pnl_after_fees == sum(item.pre_fee_pnl) + fees_and_taxes

Each fee/tax charge (whether embedded in BUY/SELL fills or standalone FEE/TAX
events) is counted exactly once in ``fees_and_taxes`` (<= 0) and excluded from
per-holding ``pre_fee_pnl``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from ditto_kernel.identity import InstrumentId

from ditto_portfolio.account_ledger import (
    LEDGER_ZERO as _ZERO,
)
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventType,
)
from ditto_portfolio.account_ledger import (
    ledger_money as _money,
)
from ditto_portfolio.account_ledger import (
    ledger_price as _price,
)
from ditto_portfolio.account_ledger import (
    ledger_quantity as _quantity,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    PortfolioPositionSnapshot,
    PortfolioSnapshot,
    resolve_effective_events,
)

__all__ = [
    "DailyHoldingContribution",
    "DailyPnlReconciliation",
    "compute_daily_pnl_reconciliation",
]


@dataclass(frozen=True, kw_only=True)
class DailyHoldingContribution:
    """Per-instrument pre-fee daily contribution (sold + held portions)."""

    instrument_id: InstrumentId
    prev_quantity: Decimal
    curr_quantity: Decimal
    prev_price: Decimal | None
    curr_price: Decimal | None
    sold_contribution: Decimal
    held_contribution: Decimal
    pre_fee_pnl: Decimal
    fees_and_taxes_for_instrument: Decimal


@dataclass(frozen=True, kw_only=True)
class DailyPnlReconciliation:
    """Reconciled daily holding P&L vs equity change for one account & session."""

    account_id: str
    prev_as_of: str | None
    as_of: str
    currency: str
    prev_equity: Decimal
    curr_equity: Decimal
    equity_change: Decimal
    gross_holding_pnl: Decimal
    fees_and_taxes: Decimal
    daily_holding_pnl_after_fees: Decimal
    cash_income: Decimal
    net_external_flow: Decimal
    net_security_transfers: Decimal
    contributions: tuple[DailyHoldingContribution, ...]
    reconciles: bool
    valuation_complete: bool
    missing_price_instruments: tuple[InstrumentId, ...] = ()


def _resolve_snapshot(
    rebuilder: AccountLedgerRebuilder,
    *,
    account: AccountDefinition,
    events: tuple[AccountEvent, ...],
    as_of: str | None,
    prices: Mapping[InstrumentId, Decimal] | None,
) -> PortfolioSnapshot | None:
    if as_of is None:
        return None
    return rebuilder.rebuild(
        account=account,
        events=events,
        as_of=as_of,
        valuation_prices=prices,
    )


@dataclass
class _PeriodFlows:
    """Aggregated effective cash, trade, fee, and transfer flows for one period."""

    buys_gross: dict[InstrumentId, Decimal]
    buys_qty: dict[InstrumentId, Decimal]
    sells_gross: dict[InstrumentId, Decimal]
    sells_qty: dict[InstrumentId, Decimal]
    transfers_net: dict[InstrumentId, Decimal]
    inst_fees: dict[InstrumentId, Decimal]
    fees_and_taxes: Decimal = _ZERO
    cash_income: Decimal = _ZERO
    net_external_flow: Decimal = _ZERO
    net_security_transfers: Decimal = _ZERO


_EXTERNAL_FLOW_TYPES = frozenset(
    {
        AccountEventType.OPENING_CASH,
        AccountEventType.DEPOSIT,
        AccountEventType.WITHDRAWAL,
    }
)
_CASH_INCOME_TYPES = frozenset({AccountEventType.DIVIDEND, AccountEventType.INTEREST})
_FEE_TAX_TYPES = frozenset({AccountEventType.FEE, AccountEventType.TAX})
_TRANSFER_IN_TYPES = frozenset(
    {AccountEventType.OPENING_POSITION, AccountEventType.TRANSFER_IN}
)


def _record_trade_flow(
    flows: _PeriodFlows,
    *,
    event: AccountEvent,
    gross_map: dict[InstrumentId, Decimal],
    qty_map: dict[InstrumentId, Decimal],
    direction: Decimal = Decimal(1),
) -> None:
    iid = event.instrument_id
    if iid is None:
        return
    gross_map[iid] = _money(gross_map.get(iid, _ZERO) + direction * event.gross_amount)
    qty_map[iid] = _quantity(qty_map.get(iid, _ZERO) + direction * event.quantity)
    trade_fee = _money(event.fees + event.tax)
    flows.fees_and_taxes = _money(flows.fees_and_taxes - direction * trade_fee)
    flows.inst_fees[iid] = _money(
        flows.inst_fees.get(iid, _ZERO) - direction * trade_fee
    )


def _record_transfer_flow(
    flows: _PeriodFlows,
    *,
    event: AccountEvent,
    sign: Decimal,
) -> None:
    iid = event.instrument_id
    if iid is None:
        return
    transfer_value = (
        event.gross_amount
        if event.gross_amount != _ZERO
        else _money(event.quantity * event.price)
    )
    delta = _money(sign * transfer_value)
    flows.transfers_net[iid] = _money(flows.transfers_net.get(iid, _ZERO) + delta)
    flows.net_security_transfers = _money(flows.net_security_transfers + delta)


def _apply_event_flow(
    flows: _PeriodFlows,
    *,
    event: AccountEvent,
    direction: Decimal,
) -> None:
    etype = event.replacement_event_type or event.event_type
    if etype in _EXTERNAL_FLOW_TYPES:
        flows.net_external_flow = _money(
            flows.net_external_flow + direction * event.net_cash
        )
    elif etype in _CASH_INCOME_TYPES:
        flows.cash_income = _money(flows.cash_income + direction * event.net_cash)
    elif etype in _FEE_TAX_TYPES:
        charge = _money(event.gross_amount + event.fees + event.tax)
        flows.fees_and_taxes = _money(flows.fees_and_taxes - direction * charge)
    elif etype is AccountEventType.BUY:
        _record_trade_flow(
            flows,
            event=event,
            gross_map=flows.buys_gross,
            qty_map=flows.buys_qty,
            direction=direction,
        )
    elif etype is AccountEventType.SELL:
        _record_trade_flow(
            flows,
            event=event,
            gross_map=flows.sells_gross,
            qty_map=flows.sells_qty,
            direction=direction,
        )
    elif etype in _TRANSFER_IN_TYPES:
        _record_transfer_flow(flows, event=event, sign=direction)
    elif etype is AccountEventType.TRANSFER_OUT:
        _record_transfer_flow(flows, event=event, sign=-direction)


def _aggregate_period_flows(
    *,
    effective_up_to_prev: tuple[AccountEvent, ...],
    effective_up_to_curr: tuple[AccountEvent, ...],
) -> _PeriodFlows:
    flows = _PeriodFlows(
        buys_gross={},
        buys_qty={},
        sells_gross={},
        sells_qty={},
        transfers_net={},
        inst_fees={},
    )
    prev_ids = {event.event_id for event in effective_up_to_prev}
    curr_ids = {event.event_id for event in effective_up_to_curr}
    for event in effective_up_to_curr:
        if event.event_id not in prev_ids:
            _apply_event_flow(flows, event=event, direction=Decimal(1))
    for event in effective_up_to_prev:
        if event.event_id not in curr_ids:
            _apply_event_flow(flows, event=event, direction=Decimal(-1))
    return flows


def _resolve_unit_price(
    position: PortfolioPositionSnapshot | None,
    prices: Mapping[InstrumentId, Decimal] | None,
    iid: InstrumentId,
) -> Decimal | None:
    if position is not None:
        return position.last_price
    if prices and iid in prices:
        return _price(prices[iid])
    return None


def _compute_sold_contribution(
    *,
    prev_qty: Decimal,
    prev_px: Decimal | None,
    buy_amt: Decimal,
    buy_q: Decimal,
    sell_amt: Decimal,
    sell_q: Decimal,
) -> Decimal:
    """Split realized sold contribution across prior holdings and intraday buys."""
    if sell_q <= _ZERO:
        return _ZERO
    sold_from_prev = (
        min(sell_q, prev_qty) if prev_px is not None and prev_qty > _ZERO else _ZERO
    )
    remaining_sell_q = sell_q - sold_from_prev
    sold_from_buy = (
        min(remaining_sell_q, buy_q)
        if buy_q > _ZERO and remaining_sell_q > _ZERO
        else _ZERO
    )
    covered_q = sold_from_prev + sold_from_buy
    if covered_q <= _ZERO:
        return _ZERO
    proceeds = sell_amt if covered_q == sell_q else (sell_amt * covered_q / sell_q)
    prev_cost = (
        prev_px * sold_from_prev
        if sold_from_prev > _ZERO and prev_px is not None
        else _ZERO
    )
    if sold_from_buy <= _ZERO:
        buy_cost = _ZERO
    elif sold_from_buy == buy_q:
        buy_cost = buy_amt
    else:
        buy_cost = buy_amt * sold_from_buy / buy_q
    return _money(proceeds - prev_cost - buy_cost)


def _compute_holding_contributions(
    *,
    prev_pos_map: Mapping[InstrumentId, PortfolioPositionSnapshot],
    curr_pos_map: Mapping[InstrumentId, PortfolioPositionSnapshot],
    flows: _PeriodFlows,
    prev_prices: Mapping[InstrumentId, Decimal] | None,
    curr_prices: Mapping[InstrumentId, Decimal] | None,
) -> tuple[tuple[DailyHoldingContribution, ...], Decimal]:
    all_ids = sorted(
        set(prev_pos_map)
        | set(curr_pos_map)
        | set(flows.buys_gross)
        | set(flows.sells_gross)
        | set(flows.transfers_net)
        | set(flows.inst_fees),
        key=int,
    )
    contributions: list[DailyHoldingContribution] = []
    gross_holding_pnl = _ZERO

    for iid in all_ids:
        prev_p = prev_pos_map.get(iid)
        curr_p = curr_pos_map.get(iid)
        prev_qty = prev_p.quantity if prev_p is not None else _ZERO
        curr_qty = curr_p.quantity if curr_p is not None else _ZERO
        prev_val = prev_p.market_value if prev_p is not None else _ZERO
        curr_val = curr_p.market_value if curr_p is not None else _ZERO
        prev_px = _resolve_unit_price(prev_p, prev_prices, iid)
        curr_px = _resolve_unit_price(curr_p, curr_prices, iid)

        buy_amt = flows.buys_gross.get(iid, _ZERO)
        buy_q = flows.buys_qty.get(iid, _ZERO)
        sell_amt = flows.sells_gross.get(iid, _ZERO)
        sell_q = flows.sells_qty.get(iid, _ZERO)
        xfer_amt = flows.transfers_net.get(iid, _ZERO)

        # Exact algebraic identity:
        # pre_fee_pnl = V_curr - V_prev + gross_sells - gross_buys - net_transfers
        pre_fee = _money(curr_val - prev_val + sell_amt - buy_amt - xfer_amt)

        # Split pre_fee into sold_contribution + held_contribution so the two
        # parts always sum identically to pre_fee.
        sold_part = _compute_sold_contribution(
            prev_qty=prev_qty,
            prev_px=prev_px,
            buy_amt=buy_amt,
            buy_q=buy_q,
            sell_amt=sell_amt,
            sell_q=sell_q,
        )
        held_part = _money(pre_fee - sold_part)

        gross_holding_pnl = _money(gross_holding_pnl + pre_fee)
        contributions.append(
            DailyHoldingContribution(
                instrument_id=iid,
                prev_quantity=prev_qty,
                curr_quantity=curr_qty,
                prev_price=prev_px,
                curr_price=curr_px,
                sold_contribution=sold_part,
                held_contribution=held_part,
                pre_fee_pnl=pre_fee,
                fees_and_taxes_for_instrument=flows.inst_fees.get(iid, _ZERO),
            )
        )
    return tuple(contributions), gross_holding_pnl


def _missing_price_instruments(
    *,
    prev_snap: PortfolioSnapshot | None,
    curr_snap: PortfolioSnapshot,
    prev_prices: Mapping[InstrumentId, Decimal] | None,
    curr_prices: Mapping[InstrumentId, Decimal] | None,
) -> tuple[InstrumentId, ...]:
    missing_ids: set[InstrumentId] = set()
    if prev_snap is not None:
        prev_px_map = prev_prices or {}
        missing_ids.update(
            p.instrument_id
            for p in prev_snap.positions
            if p.quantity > _ZERO and p.instrument_id not in prev_px_map
        )
    curr_px_map = curr_prices or {}
    missing_ids.update(
        p.instrument_id
        for p in curr_snap.positions
        if p.quantity > _ZERO and p.instrument_id not in curr_px_map
    )
    return tuple(sorted(missing_ids, key=int))


def compute_daily_pnl_reconciliation(
    *,
    account: AccountDefinition,
    events: Iterable[AccountEvent],
    as_of: str,
    prev_as_of: str | None,
    curr_prices: Mapping[InstrumentId, Decimal] | None = None,
    prev_prices: Mapping[InstrumentId, Decimal] | None = None,
) -> DailyPnlReconciliation:
    """
    Reconcile daily after-fee holding P&L against daily equity change.

    Parameters
    ----------
    account:
        Account metadata definition.
    events:
        Complete account ledger stream (events after ``as_of`` are ignored).
    as_of:
        Target business date (``YYYY-MM-DD``).
    prev_as_of:
        Prior valuation date (``YYYY-MM-DD``), or ``None`` for an account
        opened on ``as_of``.
    curr_prices:
        Raw closing prices at ``as_of`` keyed by ``InstrumentId``.
    prev_prices:
        Raw closing prices at ``prev_as_of`` keyed by ``InstrumentId``.

    """
    event_tuple = tuple(events)
    rebuilder = AccountLedgerRebuilder()
    prev_snap = _resolve_snapshot(
        rebuilder,
        account=account,
        events=event_tuple,
        as_of=prev_as_of,
        prices=prev_prices,
    )
    curr_snap = rebuilder.rebuild(
        account=account,
        events=event_tuple,
        as_of=as_of,
        valuation_prices=curr_prices,
    )

    # Net effective event delta between prev_as_of and as_of so cross-day
    # reversals and corrections targeting prior-day events reconcile exactly.
    effective_up_to_prev = (
        resolve_effective_events(
            tuple(e for e in event_tuple if e.trade_date <= prev_as_of)
        )
        if prev_as_of is not None
        else ()
    )
    effective_up_to_curr = resolve_effective_events(
        tuple(e for e in event_tuple if e.trade_date <= as_of)
    )
    flows = _aggregate_period_flows(
        effective_up_to_prev=effective_up_to_prev,
        effective_up_to_curr=effective_up_to_curr,
    )

    prev_pos_map = (
        {p.instrument_id: p for p in prev_snap.positions}
        if prev_snap is not None
        else {}
    )
    curr_pos_map = {p.instrument_id: p for p in curr_snap.positions}
    contributions, gross_holding_pnl = _compute_holding_contributions(
        prev_pos_map=prev_pos_map,
        curr_pos_map=curr_pos_map,
        flows=flows,
        prev_prices=prev_prices,
        curr_prices=curr_prices,
    )

    prev_equity = prev_snap.total_value if prev_snap is not None else _ZERO
    curr_equity = curr_snap.total_value
    equity_change = _money(curr_equity - prev_equity)
    daily_after_fees = _money(gross_holding_pnl + flows.fees_and_taxes)

    reconciled_total = _money(
        daily_after_fees
        + flows.cash_income
        + flows.net_external_flow
        + flows.net_security_transfers
    )
    valuation_complete = curr_snap.valuation_complete and (
        prev_snap.valuation_complete if prev_snap is not None else True
    )
    missing_ids = _missing_price_instruments(
        prev_snap=prev_snap,
        curr_snap=curr_snap,
        prev_prices=prev_prices,
        curr_prices=curr_prices,
    )

    return DailyPnlReconciliation(
        account_id=account.account_id,
        prev_as_of=prev_as_of,
        as_of=as_of,
        currency=account.currency,
        prev_equity=prev_equity,
        curr_equity=curr_equity,
        equity_change=equity_change,
        gross_holding_pnl=gross_holding_pnl,
        fees_and_taxes=flows.fees_and_taxes,
        daily_holding_pnl_after_fees=daily_after_fees,
        cash_income=flows.cash_income,
        net_external_flow=flows.net_external_flow,
        net_security_transfers=flows.net_security_transfers,
        contributions=contributions,
        reconciles=(reconciled_total == equity_change),
        valuation_complete=valuation_complete,
        missing_price_instruments=missing_ids,
    )
