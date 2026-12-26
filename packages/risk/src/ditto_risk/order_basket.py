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
class PendingOrderLeg:
    instrument_id: int
    side: Literal["buy", "sell"]
    quantity: int
    price: Decimal


@dataclass(frozen=True, slots=True)
class CheckedOrder:
    """One priced row. A rejected basket never grants partial authorization."""

    instrument_id: int
    plan_id: str | None
    ticker: str
    name: str
    side: Literal["buy", "sell"]
    quantity: int
    price: Decimal
    price_increment: Decimal
    estimated_fee: Decimal


@dataclass(frozen=True, slots=True)
class OrderCheck:
    """Execution diagnostics in addition to the gross, hypothetical comparison."""

    signal_date: date
    fee_rate: Decimal
    rows: tuple[CheckedOrder, ...]
    reasons: tuple[str, ...]
    pending_buy_reserve: Decimal
    required_cash: Decimal
    shortfall: Decimal


def _amount(shares: int, price: Decimal, fee_rate: Decimal) -> tuple[Decimal, Decimal]:
    gross = (price * shares).quantize(_CENT, rounding=ROUND_HALF_UP)
    return gross, (gross * fee_rate).quantize(_CENT, rounding=ROUND_HALF_UP)


def _buy_restrictions(label: str, risk: SinglePositionRiskCheck) -> list[str]:
    if risk.risk_1r_cny is None:
        return [f"{label} 缺少可验证的理论止损"]
    if risk.exceeds_1r_budget:
        return [f"{label} 单票风险超预算 {risk.risk_1r_excess_cny:.2f} 元"]
    return []


def _stock_industry(
    iid: int, masters: dict[int, InstrumentMasterRow], industries: dict[int, str]
) -> str | None:
    master = masters.get(iid)
    if master and master.asset_class != "stock":
        return None
    return (industries.get(iid) or "Unclassified").strip() or "Unclassified"


@dataclass(frozen=True, slots=True)
class OrderAccount:
    """Marked portfolio and commitments for the same ledger prefix."""

    holdings: tuple[BatchHoldingInput, ...]
    pending_legs: tuple[PendingOrderLeg, ...]
    industries: dict[int, str]
    equity: Decimal
    available_cash: Decimal
    valuation_complete: bool


def _reserve_pending(
    fee_rate: Decimal,
    account: OrderAccount,
    masters: dict[int, InstrumentMasterRow],
) -> tuple[dict[int, int | None], dict[str, Decimal], Decimal]:
    holdings = account.holdings
    industries = account.industries
    pending_legs = account.pending_legs
    sellable = {h.instrument_id: h.sellable_shares for h in holdings}
    reserve = Decimal(0)
    # Registration is the point at which a sale releases cash and industry capacity.
    exposure: dict[str, Decimal] = {}
    for holding in holdings:
        key = _stock_industry(holding.instrument_id, masters, industries)
        if key:
            exposure[key] = exposure.get(key, Decimal(0)) + Decimal(
                str(holding.market_value)
            )
    for leg in pending_legs:
        instrument_id, side, shares, price = (
            leg.instrument_id,
            leg.side,
            leg.quantity,
            leg.price,
        )
        if side == "sell":
            sellable[instrument_id] = (sellable.get(instrument_id) or 0) - shares
            continue
        gross, fee = _amount(shares, price, fee_rate)
        reserve += gross + fee
        key = _stock_industry(instrument_id, masters, industries)
        if key:
            exposure[key] = exposure.get(key, Decimal(0)) + gross
    return sellable, exposure, reserve


def _supported(master: InstrumentMasterRow, day: date, execution_date: date) -> bool:
    return not (
        not master.is_active
        or master.market_region != "CN"
        or master.currency != "CNY"
        or master.asset_class not in {"stock", "etf", "cb"}
        or not master.vendor_code
        or (master.list_date and master.list_date > day)
        or (master.delist_date and master.delist_date <= execution_date)
    )


def _charge_buy(
    label: str,
    risk: SinglePositionRiskCheck,
    gross: Decimal,
    account: OrderAccount,
    masters: dict[int, InstrumentMasterRow],
    exposure: dict[str, Decimal],
) -> list[str]:
    reasons: list[str] = []
    equity = account.equity
    industries = account.industries
    iid = risk.instrument_id
    reasons.extend(_buy_restrictions(label, risk))
    if not account.valuation_complete or equity <= 0:
        reasons.append(f"{label} 账户估值不完整。无法核算风险预算")
    key = _stock_industry(iid, masters, industries)
    if key:
        exposure[key] = exposure.get(key, Decimal(0)) + gross
        if key == "Unclassified" or exposure.get("Unclassified", 0) > 0:
            reasons.append(f"{label} 缺少股票行业资料。无法核对行业上限")
        elif equity > 0:
            excess = exposure[key] / equity - Decimal(str(risk.industry_limit_weight))
            if excess > 0:
                reasons.append(f"{label} {key} 超行业上限 {excess * 100:.1f} 个百分点")
    return reasons


def check_order_basket(
    *,
    signal_date: date,
    fee_rate: Decimal,
    result: BatchSimulateResult,
    items: tuple[BatchSignalItemInput, ...],
    masters: dict[int, InstrumentMasterRow],
    account: OrderAccount,
    execution_date: date,
) -> OrderCheck:
    """Reserve pending buy fills first, then fund all new buys in selection order."""
    reasons: list[str] = []
    rows: list[CheckedOrder] = []
    sellable, exposure, reserve = _reserve_pending(fee_rate, account, masters)
    required = reserve
    seen: set[int] = set()
    for index, (item, risk) in enumerate(
        zip(items, result.single_position_risks, strict=True), start=1
    ):
        iid = item.instrument_id
        master = masters.get(iid)
        if master is None or not _supported(master, signal_date, execution_date):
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
        gross, fee = _amount(qty, price, fee_rate)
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
            reasons.extend(_charge_buy(label, risk, gross, account, masters, exposure))
        rows.append(
            CheckedOrder(
                iid,
                item.plan_id,
                master.vendor_code,
                master.name,
                item.side,
                qty,
                price,
                micro.price_increment,
                fee,
            )
        )
    shortfall = max(Decimal(0), required - account.available_cash)
    if shortfall:
        reasons.append(f"可用现金缺 {shortfall:,.2f} 元。未登记卖款不计入")
    return OrderCheck(
        signal_date,
        fee_rate,
        tuple(rows),
        tuple(reasons),
        reserve,
        required,
        shortfall,
    )
