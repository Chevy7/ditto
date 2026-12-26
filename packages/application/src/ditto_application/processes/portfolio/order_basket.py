"""
Offline order checks for a single, version-checked simulation.

A comparison can project a sale. An offline buy cannot spend its proceeds until
the ledger actually credits them. Only unconfirmed quantities can be exported.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from ditto_kernel.microstructure import (
    is_valid_order_quantity,
    resolve_instrument_microstructure,
)
from ditto_kernel.order import OrderSide
from ditto_kernel.reference import InstrumentMasterRow
from ditto_risk.signal_batch_simulation import (
    BatchHoldingInput,
    BatchSignalItemInput,
    BatchSimulateResult,
    SinglePositionRiskCheck,
)

_CENT = Decimal("0.01")


@dataclass(frozen=True, slots=True)
class OrderCheckRequest:
    """Fee assumption for the selected signal date, separate from ledger facts."""

    signal_date: date
    fee_rate: Decimal


@dataclass(frozen=True, slots=True)
class CheckedOrder:
    """One priced row. A rejected basket never grants partial authorization."""

    instrument_id: int
    plan_id: str | None
    ticker: str
    name: str
    side: Literal["buy", "sell"]
    quantity: int
    price: float
    price_increment: float
    estimated_fee: float


@dataclass(frozen=True, slots=True)
class OrderCheck:
    """Execution diagnostics in addition to the gross, hypothetical comparison."""

    signal_date: date
    fee_rate: float
    rows: tuple[CheckedOrder, ...]
    reasons: tuple[str, ...]
    pending_buy_reserve: float
    required_cash: float
    shortfall: float


def _amount(shares: int, price: Decimal, fee_rate: Decimal) -> tuple[Decimal, Decimal]:
    gross = (price * shares).quantize(_CENT, rounding=ROUND_HALF_UP)
    return gross, (gross * fee_rate).quantize(_CENT, rounding=ROUND_HALF_UP)


def _buy_restrictions(label: str, risk: SinglePositionRiskCheck) -> list[str]:
    reasons: list[str] = []
    if risk.risk_1r_cny is None:
        reasons.append(f"{label} 缺少可验证的理论止损")
    elif risk.exceeds_1r_budget:
        reasons.append(f"{label} 单票风险超预算 {risk.risk_1r_excess_cny:.2f} 元")
    if risk.exceeds_industry_limit and risk.industry != "Unclassified":
        reasons.append(
            f"{label} {risk.industry} 超行业上限 "
            f"{risk.industry_excess_weight * 100:.1f} 个百分点"
        )
    return reasons


def check_order_basket(
    request: OrderCheckRequest,
    *,
    result: BatchSimulateResult,
    items: tuple[BatchSignalItemInput, ...],
    holdings: tuple[BatchHoldingInput, ...],
    masters: dict[int, InstrumentMasterRow],
    pending_legs: tuple[tuple[int, Literal["buy", "sell"], int, Decimal], ...],
    execution_date: date,
) -> OrderCheck:
    """Reserve pending buy fills first, then fund all new buys in selection order."""
    reasons: list[str] = []
    rows: list[CheckedOrder] = []
    sellable = {h.instrument_id: h.sellable_shares for h in holdings}
    reserve = Decimal(0)
    for instrument_id, side, shares, price in pending_legs:
        if side == "sell":
            sellable[instrument_id] = (sellable.get(instrument_id) or 0) - shares
            continue
        gross, fee = _amount(shares, price, request.fee_rate)
        reserve += gross + fee
    required = reserve
    seen: set[int] = set()
    for index, (item, risk) in enumerate(
        zip(items, result.single_position_risks, strict=True), start=1
    ):
        iid = item.instrument_id
        master = masters.get(iid)
        if (
            master is None
            or not master.is_active
            or master.market_region != "CN"
            or master.currency != "CNY"
            or master.asset_class not in {"stock", "etf", "cb"}
            or not master.vendor_code
            or (master.list_date and master.list_date > request.signal_date)
            or (master.delist_date and master.delist_date <= execution_date)
        ):
            reasons.append(f"第 {index} 行 {item.ticker or iid} 证券元数据不可用")
            continue
        label = f"第 {index} 行 {master.vendor_code}"
        if iid in seen:
            reasons.append(f"{label} 重复证券。请分别核对")
        seen.add(iid)
        if item.ticker and item.ticker not in {master.ticker, master.vendor_code}:
            reasons.append(f"{label} 与所选证券代码不一致")
        micro = resolve_instrument_microstructure(
            asset_class=master.asset_class,
            board=master.board,
            ticker=master.ticker,
            exchange=master.exchange,
            etf_category=master.etf_category,
            settlement_days=master.settlement_cycle,
        )
        price = Decimal(str(item.plan_price))
        if price % micro.price_increment:
            reasons.append(
                f"{label} 价格 {price} 不符合最小价位 {micro.price_increment} 元"
            )
        qty = (
            0
            if item.exclude_unconfirmed_remaining
            else item.remaining_unconfirmed_shares
        )
        gross, fee = _amount(qty, price, request.fee_rate)
        buying = item.side == "buy"
        available = sellable.get(iid) or 0
        valid, _ = is_valid_order_quantity(
            OrderSide.BUY if buying else OrderSide.SELL, qty, available, micro
        )
        if qty <= 0:
            reasons.append(f"{label} 没有可新报的未确认余量")
        elif not buying and (not valid or qty > available):
            reasons.append(f"{label} 可卖 {max(0, available)} 股。余股须一次卖清")
        elif not valid:
            reasons.append(
                f"{label} 起报 {micro.min_buy_qty} 股。递增 {micro.buy_step_qty} 股"
            )
        if buying:
            required += gross + fee
            reasons.extend(_buy_restrictions(label, risk))
        rows.append(
            CheckedOrder(
                iid,
                item.plan_id,
                master.vendor_code,
                master.name,
                item.side,
                qty,
                item.plan_price,
                float(micro.price_increment),
                float(fee),
            )
        )
    shortfall = max(Decimal(0), required - Decimal(str(result.starting_cash)))
    if shortfall:
        reasons.append(f"可用现金缺 {shortfall:,.2f} 元。未登记卖款不计入")
    return OrderCheck(
        request.signal_date,
        float(request.fee_rate),
        tuple(rows),
        tuple(reasons),
        float(reserve),
        float(required),
        float(shortfall),
    )
