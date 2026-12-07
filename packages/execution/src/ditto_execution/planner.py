"""
ExecutionPlanner — 将 TargetPortfolio (目标权重) 转换为 Order 列表.

ExecutionPlanner 是策略决策层与执行层之间的桥梁：
  TargetPortfolio → ExecutionPlan (orders + blocked_orders).

Phase 2: 简单实现 (pending-aware, planner lock, lot size).
Phase 3: A 股完整规则 (T+1, 涨跌停, 停牌, 100+1, 三层规则).

依赖方向: execution → accounting (单向，无循环).
"""

from __future__ import annotations

import math
from dataclasses import replace
from typing import Protocol

from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.tracing import traced
from ditto_kernel.trading import (
    DEFAULT_LOT_SIZE,
    InstrumentRules,
    MarketSnapshot,
    SizingPriceField,
)
from ditto_portfolio.accounting import AccountView

from ditto_execution._planner_types import (
    BlockedOrder,
    BlockSeverity,
    ExecutionPlan,
)
from ditto_execution.cost_estimate import calc_cost, calc_turnover
from ditto_execution.market_precheck import pre_check
from ditto_execution.orders.book import OrderBookReadOnly
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.model import Order
from ditto_execution.target_diff import DiffContext, compute_diff, compute_pending_delta
from ditto_execution.targets import TargetPortfolioLike

__all__ = [
    "BlockSeverity",
    "BlockedOrder",
    "ExecutionPlan",
    "ExecutionPlanner",
    "SimpleExecutionPlanner",
]


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------


class ExecutionPlanner(Protocol):
    """ExecutionPlanner 协议 — 将 TargetPortfolio 转换为 ExecutionPlan."""

    def plan(  # noqa: PLR0913 — 定量价由引擎按版本逐次传入，调用方零组装
        self,
        target: TargetPortfolioLike,
        account_view: AccountView,
        trade_date: str,
        rules: dict[InstrumentId, InstrumentRules] | None = None,
        market_snapshots: dict[InstrumentId, MarketSnapshot] | None = None,
        locked_instruments: set[InstrumentId] | None = None,
        order_book: OrderBookReadOnly | None = None,
        *,
        sizing_price_field: SizingPriceField = "close",
    ) -> ExecutionPlan:
        """
        根据 target 和 account_view 生成执行计划。

        sizing_price_field 选订单定量所用价格：默认是执行日收盘；回测引擎自
        0.2.0 起传 "sizing_reference"，按提交前已可见的参考价定量。
        """
        ...


# ---------------------------------------------------------------------------
# SimpleExecutionPlanner
# ---------------------------------------------------------------------------


def _usable_reference(snapshot: MarketSnapshot | None, trade_date: str) -> bool:
    """参考价须为正且有限，并在提交日之前已可用。"""
    reference = snapshot.sizing_reference if snapshot is not None else None
    return (
        reference is not None
        and reference.known_on <= trade_date
        and reference.price > 0
        and math.isfinite(reference.price)
    )


class SimpleExecutionPlanner:
    """
    简单执行计划器 — 支持 A 股完整规则。

    特性：
    - F2 (pending-aware): 考虑 pending 订单的净变动
    - S1 (planner lock): 锁定标的生成 BlockedOrder
    - R2 (all_instruments merge): 包含待退出持仓
    - T+1: 卖出数量受限于 available_quantity
    - 涨跌停: 买入+涨停 或 卖出+跌停 → defer
    - 停牌: 停牌标的 → block
    - 100+1: 买入最小1手，卖出拆分整手+零股
    - 事前定量 (plan(sizing_price_field="sizing_reference")): 按提交前已可见的
      参考价换算股数，缺价的证券跳过并记 missing_sizing_reference

    """

    def __init__(
        self,
        default_lot_size: int = DEFAULT_LOT_SIZE,
        default_order_type: OrderType = OrderType.MARKET,
    ) -> None:
        self._counter = 0
        self._default_lot_size = default_lot_size
        self._default_order_type = default_order_type

    @traced("engine.execution.plan")
    def plan(  # noqa: PLR0913 — 定量价由引擎按版本逐次传入，调用方零组装
        self,
        target: TargetPortfolioLike,
        account_view: AccountView,
        trade_date: str,
        rules: dict[InstrumentId, InstrumentRules] | None = None,
        market_snapshots: dict[InstrumentId, MarketSnapshot] | None = None,
        locked_instruments: set[InstrumentId] | None = None,
        order_book: OrderBookReadOnly | None = None,
        *,
        sizing_price_field: SizingPriceField = "close",
    ) -> ExecutionPlan:
        """生成执行计划；sizing_price_field 选订单定量所用价格。"""
        locked = locked_instruments or set()
        market = market_snapshots or {}
        instrument_rules = rules or {}

        pending_delta = (
            compute_pending_delta(order_book) if order_book is not None else {}
        )

        all_instruments = set(target.positions.keys())
        all_instruments |= set(account_view.positions.keys())
        all_instruments |= set(pending_delta.keys())

        unpriced: set[InstrumentId] = set()
        if market_snapshots is not None:
            unpriced = all_instruments.difference(market)
        # 事前价缺失的证券不定量；跳过原因与「缺报价」分别记录。
        missing_reference: set[InstrumentId] = set()
        if sizing_price_field == "sizing_reference":
            missing_reference = {
                iid
                for iid in all_instruments
                if not _usable_reference(market.get(iid), trade_date)
            } - unpriced
        ctx = DiffContext(
            target=target,
            account_view=account_view,
            pending_delta=pending_delta,
            all_instruments=all_instruments - unpriced - missing_reference,
            instrument_rules=instrument_rules,
            market_snapshots=market,
            default_lot_size=self._default_lot_size,
            locked_instruments=locked,
            pre_check_fn=pre_check,
            sizing_price_field=sizing_price_field,
        )
        orders, blocked_orders = compute_diff(ctx, self._make_order)

        for index, order in enumerate(orders):
            rule = instrument_rules.get(order.instrument_id)
            if (
                order.order_type is OrderType.MARKET
                and rule
                and rule[0].board_segment == "beijing"
            ):
                snapshot = market.get(order.instrument_id)
                if snapshot is not None:
                    # The exchange's published daily band bounds this market order.
                    protection = (
                        snapshot.limit_up
                        if order.direction is OrderSide.BUY
                        else snapshot.limit_down
                    )
                    orders[index] = replace(order, price=protection)

        for iid in sorted(unpriced):
            if target.positions.get(iid, 0) > 0 and iid not in pending_delta:
                blocked_orders.append(
                    BlockedOrder(
                        iid,
                        OrderSide.BUY,
                        0,
                        "missing_execution_quote",
                        BlockSeverity.DEFER,
                    )
                )
        for iid in sorted(missing_reference):
            blocked_orders.append(
                BlockedOrder(
                    iid,
                    (
                        OrderSide.BUY
                        if target.positions.get(iid, 0.0) > 0
                        else OrderSide.SELL
                    ),
                    0,
                    "missing_sizing_reference",
                    BlockSeverity.DEFER,
                )
            )
        turnover = calc_turnover(orders, market)
        cost = calc_cost(orders, market, instrument_rules)

        return ExecutionPlan(
            plan_id=self._next_id(),
            trade_date=trade_date,
            orders=tuple(orders),
            estimated_turnover=turnover,
            estimated_cost=cost,
            blocked_orders=tuple(blocked_orders),
        )

    def snapshot_id_counter(self) -> int:
        """Capture the monotonic planner/order ID counter for checkpointing."""
        return self._counter

    def restore_id_counter(self, counter: int) -> None:
        """Restore the monotonic ID counter from a verified checkpoint."""
        if type(counter) is not int or counter < 0:
            msg = "planner ID counter must be a non-negative integer"
            raise ValueError(msg)
        self._counter = counter

    # -- order creation & id generation -----------------------------------

    def _make_order(
        self,
        instrument_id: InstrumentId,
        direction: OrderSide,
        quantity: int,
        order_type: OrderType | None = None,
        price: float | None = None,
    ) -> Order:
        """创建 Order 对象。"""
        return Order(
            client_id=ClientOrderId(value=self._next_id()),
            instrument_id=instrument_id,
            order_type=order_type or self._default_order_type,
            direction=direction,
            quantity=quantity,
            price=price,
        )

    def _next_id(self) -> str:
        """生成唯一 ID。"""
        self._counter += 1
        return f"plan-order-{self._counter}"
