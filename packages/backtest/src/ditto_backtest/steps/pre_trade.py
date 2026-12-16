"""
PreTradeStep -- PreTrade 校验 + 订单提交.

对应 EngineLoop._step() 中 PreTrade 部分:
  1. 构建 PreTradeContext
  2. 逐单校验 (composite_pre_trade_check.check_order)
  3. ACCEPT/RESIZE -> 提交订单 + 发布 OrderSubmitted 事件
  4. REJECT -> 跳过
  5. F1: 滚动更新 PreTradeContext
  6. 记录 PreTrade 决策审计
  7. 仅在调仓日 + 有 execution_plan 时执行

引擎 0.3.0 起：同批次卖单先于买单，卖出款项计入买单验资；整单买不起时缩到
按估值价买得起的整手。口径由构造时的引擎版本决定。
"""

from __future__ import annotations

from typing import ClassVar

from ditto_execution.brokerage import Brokerage
from ditto_execution.events import OrderSubmitted
from ditto_execution.orders.model import Order
from ditto_execution.quantity_rounding import affordable_buy_quantity
from ditto_execution.reality.order import (
    daily_buy_rejection,
    minimum_order_rejection,
    order_rule_rejection,
)
from ditto_kernel import traced
from ditto_kernel.clock import Clock
from ditto_kernel.events import EventBus
from ditto_kernel.order import OrderSide
from ditto_kernel.trading import FeeModel, SizingPriceField
from ditto_portfolio.accounting import CashAccountBuyingPower
from ditto_risk.pre_trade import (
    BUYING_POWER_CHECK,
    CompositePreTradeCheck,
    Decision,
    OrderCheckResult,
    PreTradeContext,
)

from ditto_backtest.audit.records import PreTradeDecisionRecord
from ditto_backtest.config import same_batch_proceeds_for, sizing_price_field_for
from ditto_backtest.risk_runtime import BacktestRiskContext, BacktestRiskRuntime
from ditto_backtest.steps.types import StepContext, StepResult

__all__ = ["PreTradeStep"]


class PreTradeStep:
    """PreTrade 校验步骤 -- 逐单检查 + 提交订单."""

    _DECISION_MAP: ClassVar[dict[Decision, str]] = {
        Decision.ACCEPT: "accepted",
        Decision.REJECT: "rejected",
        Decision.RESIZE: "resized",
    }

    def __init__(
        self,
        pre_trade_check: CompositePreTradeCheck,
        brokerage: Brokerage,
        fee_model: FeeModel | None,
        event_bus: EventBus | None,
        clock: Clock,
        risk_runtime: BacktestRiskRuntime | None = None,
        *,
        engine_version: str,
    ) -> None:
        self._pre_trade_check = pre_trade_check
        self._brokerage = brokerage
        self._fee_model = fee_model
        self._event_bus = event_bus
        self._clock = clock
        self._risk_runtime = risk_runtime
        # 盘前估值与验资的现金口径随引擎版本：0.2.0 起用事前参考价定量，
        # 0.3.0 起同批次卖出款项可用于买单。必须显式给出，不留隐式默认。
        self._sizing_price_field: SizingPriceField = sizing_price_field_for(
            engine_version
        )
        self._sell_proceeds_available = same_batch_proceeds_for(engine_version)

    @traced("backtest.step.pre_trade")
    def execute(self, ctx: StepContext) -> StepResult:
        """执行 PreTrade 校验循环。"""
        if not ctx.is_rebalance_day:
            return StepResult.skipped()

        if ctx.execution_plan is None:
            return StepResult.skipped()

        ctx.require_slice()
        ctx.require_account_view()

        # 构建 PreTradeContext
        pre_trade_context = self._build_pre_trade_context(ctx)

        # 逐单校验
        decisions = [
            PreTradeDecisionRecord(
                trade_date=ctx.time_context.trade_date,
                order_id=f"{ctx.execution_plan.plan_id}:blocked:{index}",
                instrument_id=blocked.instrument_id,
                direction=blocked.direction.value,
                original_quantity=blocked.intended_quantity,
                final_quantity=0,
                decision="rejected",
                reason=blocked.reason,
                check_sequence=("planner", blocked.severity.value),
            )
            for index, blocked in enumerate(ctx.execution_plan.blocked_orders)
        ]
        for order in self._sells_first(ctx.execution_plan.orders):
            result = self._adjudicate(order, ctx, pre_trade_context)

            # 计算最终数量
            if result.decision == Decision.REJECT:
                final_qty = 0
            elif result.resized_quantity is not None:
                final_qty = result.resized_quantity
            else:
                final_qty = order.quantity

            # 审计记录
            decisions.append(
                PreTradeDecisionRecord(
                    trade_date=ctx.time_context.trade_date,
                    order_id=order.order_id,
                    instrument_id=order.instrument_id,
                    direction=order.direction.value,
                    original_quantity=order.quantity,
                    final_quantity=final_qty,
                    decision=self._DECISION_MAP.get(
                        result.decision,
                        result.decision.value,
                    ),
                    reason=result.reason,
                    check_sequence=result.triggered_checks,
                )
            )

            if result.decision == Decision.REJECT:
                continue

            # 确定最终订单
            final_order = (
                order.with_quantity(result.resized_quantity)
                if result.resized_quantity is not None
                else order
            )

            # 提交订单
            self._place_order(final_order)

            # 追加到 step_orders
            ctx.step_orders.append(final_order)

            # 发布 OrderSubmitted 事件
            self._publish_order_submitted(final_order)

            # F1: 滚动更新 PreTradeContext
            pre_trade_context = pre_trade_context.with_order_accepted(final_order)

        # 记录 PreTrade 决策
        ctx.pre_trade_decisions.extend(decisions)

        return StepResult.ok()

    def _sells_first(self, orders: tuple[Order, ...]) -> list[Order]:
        """引擎 0.3.0 起卖单排在买单前：卖出款项先计入验资，成交时也先到账。"""
        if not self._sell_proceeds_available:
            return list(orders)
        return sorted(orders, key=lambda order: order.direction is not OrderSide.SELL)

    def _adjudicate(
        self, order: Order, ctx: StepContext, pre_trade_context: PreTradeContext
    ) -> OrderCheckResult:
        """盘前校验、资金缩量、连续风控与申报规则复核依次作用于一笔订单。"""
        result = self._check_order(order, pre_trade_context)

        if (
            self._sell_proceeds_available
            and result.decision is Decision.REJECT
            and BUYING_POWER_CHECK in result.triggered_checks
        ):
            result = self._resize_to_cash(order, pre_trade_context) or result

        if result.decision is not Decision.REJECT:
            result = self._continuous_gate(order, ctx, pre_trade_context, result)

        if result.decision is not Decision.REJECT:
            # Risk resizing must not turn a valid submission into an illegal one.
            candidate = (
                order.with_quantity(result.resized_quantity)
                if result.resized_quantity is not None
                else order
            )
            result = self._dated_order_check(candidate, pre_trade_context) or result
        return result

    def _continuous_gate(
        self,
        order: Order,
        ctx: StepContext,
        pre_trade_context: PreTradeContext,
        result: OrderCheckResult,
    ) -> OrderCheckResult:
        """连续风控对已通过盘前校验的订单再裁一次，可以缩量或拒绝；未装配时原样返回。"""
        if self._risk_runtime is None:
            return result
        legacy_order = (
            order.with_quantity(result.resized_quantity)
            if result.resized_quantity is not None
            else order
        )
        risk_result = self._risk_runtime.pre_trade(
            legacy_order,
            BacktestRiskContext(
                trade_date=ctx.time_context.trade_date,
                account_view=ctx.require_account_view(),
                bars=ctx.bars,
                pre_trade_context=pre_trade_context,
            ),
        )
        if not risk_result.allow or risk_result.adjusted_order is None:
            return OrderCheckResult(
                decision=Decision.REJECT,
                order_id=order.order_id,
                reason=_risk_reason(
                    risk_result.reason_code,
                    risk_result.reason,
                ),
                triggered_checks=risk_result.triggered_checks,
            )
        # 连续风控只缩不放：放行量不超过交给它的数量。
        final_quantity = min(risk_result.adjusted_order.quantity, legacy_order.quantity)
        return OrderCheckResult(
            decision=(
                Decision.RESIZE if final_quantity != order.quantity else Decision.ACCEPT
            ),
            order_id=order.order_id,
            resized_quantity=(
                final_quantity if final_quantity != order.quantity else None
            ),
            reason=result.reason,
            triggered_checks=(*result.triggered_checks, *risk_result.triggered_checks),
        )

    def _build_pre_trade_context(self, ctx: StepContext) -> PreTradeContext:
        """构建 PreTrade 校验上下文。"""
        # require_*() 已在 execute() 中调用，此处一定非 None
        account_view = ctx.require_account_view()

        return PreTradeContext(
            account_view=account_view,
            rules=ctx.rules or {},
            market_snapshots=ctx.bars,
            fee_model=self._fee_model,
            buying_power_model=CashAccountBuyingPower(),
            pending_tickets=ctx.order_book.get_pending() if ctx.order_book else (),
            sizing_price_field=self._sizing_price_field,
            sell_proceeds_available=self._sell_proceeds_available,
            instrument_industries=ctx.instrument_industries,
        )

    def _resize_to_cash(
        self, order: Order, pre_trade_context: PreTradeContext
    ) -> OrderCheckResult | None:
        """
        整单买不起的买单缩到按估值价买得起的整手；一手都买不起返回 None。

        缩量后的订单按新订单把盘前规则重过一遍：组合里排在购买力之后的规则还没有
        对它裁过。重过被拒就按那次拒绝返回。
        """
        price = pre_trade_context.usable_valuation_price(order)
        if price is None:
            return None
        quantity = affordable_buy_quantity(
            order.quantity,
            price,
            pre_trade_context.buying_power_model.available_buying_power(
                pre_trade_context.account_view,
                order.direction,
            ),
            lambda shares: pre_trade_context.estimate_order_cost(
                order.with_quantity(shares)
            ),
            pre_trade_context.lot_size_for(order.instrument_id),
        )
        if quantity <= 0:
            return None
        recheck = self._pre_trade_check.check_order(
            order.with_quantity(quantity), pre_trade_context
        )
        if recheck.decision is Decision.REJECT:
            return recheck
        return OrderCheckResult(
            decision=Decision.RESIZE,
            order_id=order.order_id,
            resized_quantity=recheck.resized_quantity or quantity,
            reason=f"{BUYING_POWER_CHECK}: resized to affordable {quantity}",
            triggered_checks=(BUYING_POWER_CHECK, *recheck.triggered_checks),
        )

    def _check_order(
        self,
        order: Order,
        pre_trade_context: PreTradeContext,
    ) -> OrderCheckResult:
        """Reject unsupported order types before submission; retain the reason."""
        rejection = self._dated_order_check(order, pre_trade_context)
        return rejection or self._pre_trade_check.check_order(order, pre_trade_context)

    @staticmethod
    def _dated_order_check(
        order: Order, pre_trade_context: PreTradeContext
    ) -> OrderCheckResult | None:
        rules = pre_trade_context.rules.get(order.instrument_id)
        if rules is None:
            return None
        position = pre_trade_context.account_view.positions.get(order.instrument_id)
        reason = order_rule_rejection(
            order, rules[1], board=rules[0].board_segment
        ) or minimum_order_rejection(
            order, rules[1], position_quantity=position.quantity if position else 0
        )
        if reason is None and rules[1].max_daily_buy_quantity is not None:
            accepted = [
                item
                for item in pre_trade_context.accepted_orders
                if item.instrument_id == order.instrument_id
            ]
            # Remove listing locks and temporary sell reservations to isolate
            # today's T+1 purchases, which alone consume the daily buy cap.
            bought = (
                (position.quantity - position.available_quantity if position else 0)
                - pre_trade_context.account_view.dividends.unlisted_shares(
                    order.instrument_id
                )
                - sum(
                    item.quantity
                    for item in accepted
                    if item.direction is OrderSide.SELL
                )
            )
            pending = sum(
                item.quantity for item in accepted if item.direction is OrderSide.BUY
            ) + sum(
                ticket.leaves_quantity
                for ticket in pre_trade_context.pending_tickets
                if ticket.order.instrument_id == order.instrument_id
                and ticket.order.direction is OrderSide.BUY
            )
            reason = daily_buy_rejection(
                order,
                rules[1],
                bought_quantity=max(0, bought),
                pending_quantity=pending,
            )
        if reason is not None:
            return OrderCheckResult(
                decision=Decision.REJECT,
                order_id=order.order_id,
                reason=reason,
                triggered_checks=("dated_order_rule",),
            )
        return None

    def _place_order(self, order: Order) -> None:
        """通过 brokerage 提交订单。"""
        self._brokerage.place_order(order)

    def _publish_order_submitted(self, order: Order) -> None:
        """发布 OrderSubmitted 事件。"""
        if self._event_bus is not None:
            self._event_bus.publish(
                OrderSubmitted(
                    order_id=order.order_id,
                    instrument_id=order.instrument_id,
                    side=order.direction.value,
                    quantity=order.quantity,
                    timestamp=self._clock.now(),
                ),
            )


def _risk_reason(code: str | None, reason: str | None) -> str:
    if code is None:
        return reason or "continuous risk gate rejected order"
    if reason is None:
        return code
    return f"{code}: {reason}"
