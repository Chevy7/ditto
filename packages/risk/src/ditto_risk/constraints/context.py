"""Pre-trade context and data models — 订单提交前校验的上下文与结果类型."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum

from ditto_kernel.identity import (
    InstrumentId as _InstrumentId,
)
from ditto_kernel.microstructure import (
    InstrumentMicrostructure,
    microstructure_from_rules,
)
from ditto_kernel.order import OrderSide
from ditto_kernel.trading import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_LOT_SIZE,
    DEFAULT_MIN_COMMISSION,
    FeeModel,
    FeeSchedule,
    InstrumentRules,
    MarketSnapshot,
    SizingPriceField,
)
from ditto_portfolio.accounting import (
    AccountView,
    BuyingPowerModel,
    CashBook,
)

from ditto_risk.contracts import PreTradeOrder, PreTradeTicket

__all__ = [
    "Decision",
    "OrderCheckResult",
    "PreTradeContext",
]


# ---------------------------------------------------------------------------
# Decision
# ---------------------------------------------------------------------------


class Decision(StrEnum):
    """PreTrade 校验决策类型。"""

    ACCEPT = "accept"
    REJECT = "reject"
    RESIZE = "resize"


# ---------------------------------------------------------------------------
# PreTradeContext — F1 rolling context (V3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PreTradeContext:
    """
    PreTrade 校验所需的只读上下文 — 每笔订单通过后滚动更新。

    V3 完整版：使用 rules + market_snapshots + buying_power_model
    替代 V1 的 estimated_prices / lot_size / fee_schedule。

    Attributes:
        account_view: 账户只读快照
        rules: 三层规则映射 (instrument_id -> InstrumentRules)
        market_snapshots: 市场快照映射 (instrument_id -> MarketSnapshot)
        fee_model: 手续费估算模型
        buying_power_model: 购买力模型
        pending_tickets: 当日已提交待处理订单
        accepted_orders: 当前规划批次内已通过盘前风控的订单
        sizing_price_field: 盘前为订单估值所用的价格来源
        sell_proceeds_available: 同批次已通过的卖单款项是否立即可用于买单验资

    """

    account_view: AccountView
    rules: dict[_InstrumentId, InstrumentRules]
    market_snapshots: dict[_InstrumentId, MarketSnapshot]
    buying_power_model: BuyingPowerModel
    fee_model: FeeModel | None = None
    pending_tickets: tuple[PreTradeTicket, ...] = ()
    accepted_orders: tuple[PreTradeOrder, ...] = ()
    sizing_price_field: SizingPriceField = "close"
    sell_proceeds_available: bool = False
    instrument_industries: Mapping[_InstrumentId, str] = field(default_factory=dict)

    # -- 辅助方法 ---------------------------------------------------------

    def price_for(self, iid: _InstrumentId) -> float | None:
        """
        按 sizing_price_field 取盘前估值价格。

        参考价模式沿用 MarketSnapshot 对「参考价可用」的判定。盘前拿到的是
        当日行情快照，快照日期即决策日，可见时刻晚于决策日的参考价不用于估值。
        """
        snapshot = self.market_snapshots.get(iid)
        if snapshot is None:
            return None
        if self.sizing_price_field == "sizing_reference":
            return snapshot.sizing_price(snapshot.trade_date)
        return snapshot.close

    def valuation_price(self, order: PreTradeOrder) -> float | None:
        """订单的估值价：限价单用委托价，其余按 sizing_price_field 取盘前估值价格。"""
        if order.price is not None:
            return order.price
        return self.price_for(order.instrument_id)

    def usable_valuation_price(self, order: PreTradeOrder) -> float | None:
        """可用的估值价：缺失、非有限或非正时记 None，调用方按无从估值处理。"""
        price = self.valuation_price(order)
        if price is None or not math.isfinite(price) or price <= 0:
            return None
        return price

    def lot_size_for(self, iid: _InstrumentId) -> int:
        """从 rules[iid][0].lot_size 获取，默认 DEFAULT_LOT_SIZE。"""
        instrument_rules = self.rules.get(iid)
        if instrument_rules is None:
            return DEFAULT_LOT_SIZE
        return instrument_rules[0].lot_size

    def microstructure_for(self, iid: _InstrumentId) -> InstrumentMicrostructure | None:
        """从 rules[iid] 派生标的微观交易结构；若规则缺失或 lot_size <= 0 返回 None。"""
        instrument_rules = self.rules.get(iid)
        if instrument_rules is None:
            return None
        definition, trading_rule, _ = instrument_rules
        if definition.lot_size <= 0:
            return None
        return microstructure_from_rules(definition, trading_rule)

    def fee_schedule_for(self, iid: _InstrumentId) -> FeeSchedule:
        """从 rules[iid][2] 获取。"""
        instrument_rules = self.rules.get(iid)
        if instrument_rules is None:
            return FeeSchedule(
                instrument_id=_InstrumentId(0),
                as_of_date="",
                commission_rate=DEFAULT_COMMISSION_RATE,
                min_commission=DEFAULT_MIN_COMMISSION,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
            )
        return instrument_rules[2]

    def estimate_order_fee(self, order: PreTradeOrder, price: float) -> float:
        """估算某笔订单按给定价格成交的费用。"""
        fee_schedule = self.fee_schedule_for(order.instrument_id)
        if self.fee_model is None:
            return 0.0
        return self.fee_model.estimate(order, price, fee_schedule)

    def estimate_order_cost(self, order: PreTradeOrder) -> float:
        """估算订单成本 = price * quantity + fee。"""
        price = self.valuation_price(order)
        if price is None:
            # 事前参考价缺失时无从估值：按买不起处理，不按零成本放行。
            return math.inf if self.sizing_price_field == "sizing_reference" else 0.0
        return order.quantity * price + self.estimate_order_fee(order, price)

    def with_order_accepted(self, order: PreTradeOrder) -> PreTradeContext:
        """返回包含此订单影响的新上下文 — 保持 frozen 语义 (F1)。"""
        price = self.valuation_price(order)
        if price is None:
            return self

        estimated_cost = self.estimate_order_cost(order)

        if order.direction == OrderSide.BUY:
            new_cash = CashBook(
                available=self.account_view.cash.available - estimated_cost,
                settled=self.account_view.cash.settled,
                frozen=self.account_view.cash.frozen + estimated_cost,
            )
            new_view = replace(
                self.account_view,
                cash=new_cash,
            )
        else:
            # B3: 卖出时递减 available_quantity — 防止批内超卖
            position = self.account_view.positions.get(order.instrument_id)
            if position is not None:
                new_available = max(
                    0,
                    position.available_quantity - order.quantity,
                )
                new_position = replace(
                    position,
                    available_quantity=new_available,
                )
                new_positions = dict(self.account_view.positions)
                new_positions[order.instrument_id] = new_position
                new_view = replace(
                    self.account_view,
                    positions=new_positions,
                )
            else:
                new_view = self.account_view
            if (
                self.sell_proceeds_available
                and self.usable_valuation_price(order) is not None
            ):
                # 当日卖出资金当日可用（买入）、次日才可取：只加可用，不加已结算。
                new_view = replace(
                    new_view,
                    cash=CashBook(
                        available=self.account_view.cash.available
                        + order.quantity * price
                        - self.estimate_order_fee(order, price),
                        settled=self.account_view.cash.settled,
                        frozen=self.account_view.cash.frozen,
                    ),
                )

        return replace(
            self,
            account_view=new_view,
            accepted_orders=(*self.accepted_orders, order),
        )


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OrderCheckResult:
    """
    PreTrade 校验结果。

    Attributes:
        decision: 校验决策 (ACCEPT / REJECT / RESIZE)
        order_id: 关联订单 ID
        resized_quantity: RESIZE 时的建议数量 (None = 未 resize)
        reason: 拒绝原因 (None = 通过或无原因)
        triggered_checks: 触发的规则名称列表

    """

    decision: Decision
    order_id: str
    resized_quantity: int | None = None
    reason: str | None = None
    triggered_checks: tuple[str, ...] = ()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def accept_order(order_id: str) -> OrderCheckResult:
    """构建 accept 结果的简写 — constraints/exposure 共享。"""
    return OrderCheckResult(decision=Decision.ACCEPT, order_id=order_id)
