"""Exposure pre-trade checks — 集中度等暴露度相关的盘前校验."""

from __future__ import annotations

from ditto_kernel.order import OrderSide

from ditto_risk._validation import validate_weight
from ditto_risk.constraints.context import (
    Decision,
    OrderCheckResult,
    PreTradeContext,
    accept_order,
)
from ditto_risk.contracts import PreTradeOrder

__all__ = ["ConcentrationPreCheck", "IndustryConcentrationPreCheck"]

_WEIGHT_TOL = 1e-12


class ConcentrationPreCheck:
    """集中度校验 — 单标的持仓占比 <= max_weight（默认 20%）。"""

    def __init__(self, max_weight: float = 0.20) -> None:
        validate_weight(max_weight, "max_weight")
        self._max_weight = max_weight

    def check_order(
        self,
        order: PreTradeOrder,
        context: PreTradeContext,
    ) -> OrderCheckResult:
        """检查单标的持仓占比是否超限。"""
        if order.direction == OrderSide.SELL:
            return accept_order(order.order_id)

        nav = context.account_view.nav
        if nav <= 0:
            return accept_order(order.order_id)

        price = context.price_for(order.instrument_id)
        if price is None:
            return accept_order(order.order_id)

        position = context.account_view.positions.get(order.instrument_id)
        current_value = position.market_value if position else 0.0
        total_weight = (current_value + order.quantity * price) / nav

        if total_weight > self._max_weight:
            return OrderCheckResult(
                decision=Decision.REJECT,
                order_id=order.order_id,
                reason=(
                    f"concentration: {order.instrument_id} "
                    f"weight={total_weight:.2%} > max={self._max_weight:.2%}"
                ),
                triggered_checks=("concentration",),
            )

        return accept_order(order.order_id)


class IndustryConcentrationPreCheck:
    """申万一级行业集中度硬拦截 — 单行业持仓+待买合计占比 <= max_industry_weight。"""

    def __init__(self, max_industry_weight: float = 0.30) -> None:
        validate_weight(max_industry_weight, "max_industry_weight")
        self._max_industry_weight = max_industry_weight

    def check_order(
        self,
        order: PreTradeOrder,
        context: PreTradeContext,
    ) -> OrderCheckResult:
        """检查订单提交后目标申万一级行业合计仓位是否突破硬上限。"""
        if order.direction == OrderSide.SELL or context.account_view.nav <= 0.0:
            return accept_order(order.order_id)

        target_industry = context.instrument_industries.get(order.instrument_id)
        order_price = context.usable_valuation_price(order)
        if not target_industry or order_price is None:
            return accept_order(order.order_id)

        projected_value = (
            self._projected_industry_value(target_industry, context)
            + order.quantity * order_price
        )
        projected_weight = projected_value / context.account_view.nav
        if projected_weight > self._max_industry_weight + _WEIGHT_TOL:
            return OrderCheckResult(
                decision=Decision.REJECT,
                order_id=order.order_id,
                reason=(
                    f"industry_concentration: {target_industry} "
                    f"weight={projected_weight:.2%} > "
                    f"max={self._max_industry_weight:.2%}"
                ),
                triggered_checks=("industry_concentration",),
            )
        return accept_order(order.order_id)

    @staticmethod
    def _projected_industry_value(
        target_industry: str,
        context: PreTradeContext,
    ) -> float:
        industries = context.instrument_industries
        existing_value = sum(
            pos.market_value
            for iid, pos in context.account_view.positions.items()
            if industries.get(iid) == target_industry
        )
        accepted_delta = 0.0
        for accepted in context.accepted_orders:
            if industries.get(accepted.instrument_id) != target_industry:
                continue
            px = context.usable_valuation_price(accepted)
            if px is None:
                continue
            sign = 1.0 if accepted.direction == OrderSide.BUY else -1.0
            accepted_delta += sign * accepted.quantity * px

        pending_buy_value = 0.0
        for ticket in context.pending_tickets:
            if (
                ticket.order.direction != OrderSide.BUY
                or industries.get(ticket.order.instrument_id) != target_industry
                or ticket.leaves_quantity <= 0
            ):
                continue
            px = context.usable_valuation_price(ticket.order)
            if px is not None:
                pending_buy_value += ticket.leaves_quantity * px
        return max(0.0, existing_value + accepted_delta) + pending_buy_value
