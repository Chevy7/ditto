"""目标差异计算 — target diff 与 pending delta."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ditto_kernel.identity import InstrumentId
from ditto_kernel.microstructure import round_order_quantity
from ditto_kernel.order import OrderSide
from ditto_kernel.trading import InstrumentRules, MarketSnapshot, SizingPriceField
from ditto_portfolio.accounting import AccountView

from ditto_execution._planner_types import BlockedOrder, BlockSeverity
from ditto_execution.cost_estimate import get_estimated_price
from ditto_execution.orders.book import OrderBookReadOnly
from ditto_execution.orders.model import Order
from ditto_execution.quantity_rounding import (
    get_lot_size,
    get_microstructure,
    target_quantity,
)
from ditto_execution.reality.fee import AShareFeeModel
from ditto_execution.targets import TargetPortfolioLike

__all__ = [
    "DiffContext",
    "DiffResult",
    "compute_diff",
    "compute_pending_buy_sell",
    "compute_pending_delta",
]


type _MakeOrderFn = Callable[[InstrumentId, OrderSide, int], Order]

type _PreCheckFn = Callable[
    [InstrumentId, int, dict[InstrumentId, MarketSnapshot]],
    BlockedOrder | None,
]


@dataclass(frozen=True, slots=True)
class DiffContext:
    """compute_diff 的参数上下文 — 将 10 参数收束为结构化对象。"""

    # Portfolio state
    target: TargetPortfolioLike
    account_view: AccountView
    pending_delta: dict[InstrumentId, int]
    # Scope + Market data
    all_instruments: set[InstrumentId]
    instrument_rules: dict[InstrumentId, InstrumentRules]
    market_snapshots: dict[InstrumentId, MarketSnapshot]
    default_lot_size: int
    # Policy
    locked_instruments: set[InstrumentId]
    pre_check_fn: _PreCheckFn
    # 订单定量所用的快照价格字段
    sizing_price_field: SizingPriceField = "close"
    # local-150: 可选最小调仓门槛（抑制微幅手续费净值波动引发的碎单）
    min_rebalance_notional_cny: float = 0.0
    min_rebalance_weight_delta: float = 0.0
    # 显式区分未成交买单余量与未成交卖单余量，防止买卖并存时净额抵消导致超卖
    pending_buy: dict[InstrumentId, int] | None = None
    pending_sell: dict[InstrumentId, int] | None = None


@dataclass(frozen=True)
class DiffResult:
    """单个标的的调仓差异结果。"""

    diff_qty: int
    target_qty: int
    effective_qty: int
    lot_size: int


def compute_pending_buy_sell(
    order_book: OrderBookReadOnly,
) -> tuple[dict[InstrumentId, int], dict[InstrumentId, int]]:
    """分别统计 pending 买单与卖单的未成交数量，避免正负抵消掩盖已挂卖单。"""
    pending_buy: dict[InstrumentId, int] = {}
    pending_sell: dict[InstrumentId, int] = {}
    for ticket in order_book.get_pending():
        iid = ticket.order.instrument_id
        if ticket.order.direction == OrderSide.BUY:
            pending_buy[iid] = pending_buy.get(iid, 0) + ticket.leaves_quantity
        elif ticket.order.direction == OrderSide.SELL:
            pending_sell[iid] = pending_sell.get(iid, 0) + ticket.leaves_quantity
    return pending_buy, pending_sell


def compute_pending_delta(
    order_book: OrderBookReadOnly,
) -> dict[InstrumentId, int]:
    """计算 pending 订单的净数量变动。"""
    delta: dict[InstrumentId, int] = {}
    for ticket in order_book.get_pending():
        iid = ticket.order.instrument_id
        if ticket.order.direction == OrderSide.BUY:
            delta[iid] = delta.get(iid, 0) + ticket.leaves_quantity
        elif ticket.order.direction == OrderSide.SELL:
            delta[iid] = delta.get(iid, 0) - ticket.leaves_quantity
    return delta


def _instrument_diff(
    iid: InstrumentId,
    ctx: DiffContext,
) -> DiffResult | None:
    """计算单个标的的 diff。返回 None 表示无需调仓。"""
    weight = ctx.target.positions.get(iid, 0.0)
    lot_size = get_lot_size(ctx.instrument_rules, iid, ctx.default_lot_size)
    price = get_estimated_price(
        ctx.market_snapshots,
        iid,
        sizing_price_field=ctx.sizing_price_field,
    )
    if ctx.sizing_price_field == "sizing_reference" and price <= 0:
        # 无事前参考价就不定量；披露由计划器按 missing_sizing_reference 记录。
        return None
    target_qty = target_quantity(
        weight,
        ctx.account_view.nav,
        lot_size,
        price,
    )

    position = ctx.account_view.positions.get(iid)
    current_qty = position.quantity if position else 0
    effective_qty = current_qty + ctx.pending_delta.get(iid, 0)
    diff_qty = target_qty - effective_qty

    if diff_qty == 0:
        return None
    return DiffResult(diff_qty, target_qty, effective_qty, lot_size)


def _handle_buy(
    dr: DiffResult,
    iid: InstrumentId,
    ctx: DiffContext,
    orders: list[Order],
    blocked: list[BlockedOrder],
    make_order: _MakeOrderFn,
) -> None:
    """处理买入逻辑 (100+1 取整, planner lock)。"""
    if dr.target_qty == 0 and dr.effective_qty <= 0:
        return

    micro = get_microstructure(ctx.instrument_rules, iid, ctx.default_lot_size)
    rounded = round_order_quantity(OrderSide.BUY, dr.diff_qty, 0, micro)
    if iid in ctx.locked_instruments:
        blocked.append(
            BlockedOrder(
                instrument_id=iid,
                direction=OrderSide.BUY,
                intended_quantity=rounded,
                reason="risk_locked",
                severity=BlockSeverity.BLOCK,
            )
        )
    elif rounded > 0:
        orders.append(make_order(iid, OrderSide.BUY, rounded))
    else:
        blocked.append(
            BlockedOrder(
                instrument_id=iid,
                direction=OrderSide.BUY,
                intended_quantity=dr.diff_qty,
                reason="order_quantity_below_dated_minimum"
                if micro.min_buy_qty > micro.buy_step_qty
                else "below_board_lot",
                severity=BlockSeverity.DEFER,
            )
        )


def _below_rebalance_threshold(
    dr: DiffResult,
    iid: InstrumentId,
    ctx: DiffContext,
) -> bool:
    """Return True when a partial rebalance diff falls below configured dust floors."""
    if dr.target_qty == 0:
        return False
    price = get_estimated_price(
        ctx.market_snapshots,
        iid,
        sizing_price_field=ctx.sizing_price_field,
    )
    notional = abs(dr.diff_qty) * price
    if (
        ctx.min_rebalance_notional_cny > 0.0
        and price > 0.0
        and notional < ctx.min_rebalance_notional_cny
    ):
        return True
    if (
        ctx.min_rebalance_weight_delta > 0.0
        and price > 0.0
        and ctx.account_view.nav > 0.0
    ):
        target_w = ctx.target.positions.get(iid, 0.0)
        current_w = (dr.effective_qty * price) / ctx.account_view.nav
        if abs(target_w - current_w) < ctx.min_rebalance_weight_delta:
            return True
    return False


def _handle_sell(
    dr: DiffResult,
    iid: InstrumentId,
    ctx: DiffContext,
    orders: list[Order],
    blocked: list[BlockedOrder],
    make_order: _MakeOrderFn,
    projected_cash: list[float],
) -> None:
    """
    处理卖出逻辑 (local-155 + local-150).

    1. 全品种（含 T+0 ETF/可转债）统一以早盘已交收 ``available_quantity`` 为可卖上限；
       前日未成交买单余量写入 ``deferred_unfilled_buy_remainder_shares`` 显式递延，
       根除 ``NoShortSellCheck`` 盘前整笔误拒清仓单。
    2. 同标的同日整手与零股合并为单一卖单（仅计 1 次 ¥5 最低佣金）。
    3. 低现金账户卖出极小零股且预计费用高于成交额、会产出负可用现金时自动拦截
       （跨同批次多笔碎单累计跟踪可用现金）。
    """
    if dr.effective_qty <= 0:
        return

    sell_qty = -dr.diff_qty
    position = ctx.account_view.positions.get(iid)
    raw_pending = ctx.pending_delta.get(iid, 0)
    pending_buy = (
        ctx.pending_buy.get(iid, 0)
        if ctx.pending_buy is not None
        else max(0, raw_pending)
    )
    pending_sell = (
        ctx.pending_sell.get(iid, 0)
        if ctx.pending_sell is not None
        else max(0, -raw_pending)
    )

    settled_available = position.available_quantity if position is not None else 0
    sellable = max(0, settled_available - pending_sell)
    actual_sell = min(sell_qty, sellable)

    shortfall = sell_qty - actual_sell
    if shortfall > 0:
        unfilled_buy_defer = min(shortfall, pending_buy)
        if unfilled_buy_defer > 0:
            blocked.append(
                BlockedOrder(
                    instrument_id=iid,
                    direction=OrderSide.SELL,
                    intended_quantity=unfilled_buy_defer,
                    reason="deferred_unfilled_buy_remainder_shares",
                    severity=BlockSeverity.DEFER,
                )
            )
        t_plus1_defer = shortfall - unfilled_buy_defer
        if t_plus1_defer > 0:
            blocked.append(
                BlockedOrder(
                    instrument_id=iid,
                    direction=OrderSide.SELL,
                    intended_quantity=t_plus1_defer,
                    reason="t_plus1_not_sellable",
                    severity=BlockSeverity.DEFER,
                )
            )

    if actual_sell <= 0:
        return

    # local-150: 低现金碎单卖出负现金保护（跨同批次多笔碎单累计跟踪可用现金）
    price = get_estimated_price(
        ctx.market_snapshots,
        iid,
        sizing_price_field=ctx.sizing_price_field,
    )
    rules = ctx.instrument_rules.get(iid)
    if rules is not None and price > 0.0:
        gross_proceeds = actual_sell * price
        est_fee = sum(
            AShareFeeModel.components(price, actual_sell, OrderSide.SELL, rules[2])
        )
        if est_fee > gross_proceeds and (
            projected_cash[0] + gross_proceeds - est_fee < 0.0
        ):
            blocked.append(
                BlockedOrder(
                    instrument_id=iid,
                    direction=OrderSide.SELL,
                    intended_quantity=actual_sell,
                    reason="sell_fee_exceeds_proceeds_negative_cash",
                    severity=BlockSeverity.DEFER,
                )
            )
            return
        projected_cash[0] += gross_proceeds - est_fee

    # local-150: 同标的同日整手与零股合并为单一卖单，避免双倍 ¥5 最低佣金。
    orders.append(make_order(iid, OrderSide.SELL, actual_sell))


def compute_diff(
    ctx: DiffContext,
    make_order: _MakeOrderFn,
) -> tuple[list[Order], list[BlockedOrder]]:
    """计算目标与实际持仓的差异，生成 orders + blocked_orders。"""
    orders: list[Order] = []
    blocked: list[BlockedOrder] = []
    projected_cash = [float(ctx.account_view.cash.available)]

    for iid in sorted(ctx.all_instruments, key=int):
        dr = _instrument_diff(iid, ctx)
        if dr is None:
            continue

        pre = ctx.pre_check_fn(iid, dr.diff_qty, ctx.market_snapshots)
        if pre is not None:
            blocked.append(pre)
            continue

        if _below_rebalance_threshold(dr, iid, ctx):
            blocked.append(
                BlockedOrder(
                    instrument_id=iid,
                    direction=OrderSide.BUY if dr.diff_qty > 0 else OrderSide.SELL,
                    intended_quantity=abs(dr.diff_qty),
                    reason="below_min_rebalance_threshold",
                    severity=BlockSeverity.DEFER,
                )
            )
            continue

        if dr.diff_qty > 0:
            _handle_buy(dr, iid, ctx, orders, blocked, make_order)
        elif dr.diff_qty < 0:
            _handle_sell(dr, iid, ctx, orders, blocked, make_order, projected_cash)

    return orders, blocked
