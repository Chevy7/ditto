"""
BacktestBrokerage — 回测经纪商.

BacktestBrokerage 是 state owner, 持有可变 Account 实例,
通过 fill / slippage / fee 模型处理订单成交。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal

from ditto_execution.brokerage import ProcessInput
from ditto_execution.errors import FillProcessingError
from ditto_execution.fills import Filled, NoFill
from ditto_execution.orders.book import OrderBook, OrderBookReadOnly
from ditto_execution.orders.event import OrderEvent
from ditto_execution.orders.fsm import OrderStateError, transition
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.model import Order
from ditto_execution.orders.status import OrderStatus
from ditto_execution.orders.ticket import OrderTicket
from ditto_execution.orders.trigger import OrderTrigger
from ditto_execution.quantity_rounding import affordable_buy_quantity
from ditto_execution.reality.order import daily_buy_rejection, minimum_order_rejection
from ditto_execution.reality.price import round_to_tick
from ditto_kernel.identity import InstrumentId
from ditto_kernel.microstructure import normalize_board
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_LOT_SIZE,
    DEFAULT_MIN_COMMISSION,
    FeeSchedule,
    InstrumentDefinition,
    InstrumentRules,
    MarketSnapshot,
    RulesGetter,
    TradingRuleSet,
)
from ditto_portfolio.accounting import Account, AccountView, FillEvent, Position
from ditto_portfolio.accounting.conversions import ShareConversion
from ditto_portfolio.accounting.paid_rights import PaidShareAllocation

from ditto_backtest.audit.records import OrderExecutionGap
from ditto_backtest.paid_rights import (
    PaidRightsCheckpoint,
    PaidRightsDecision,
    PaidRightsPolicy,
    PaidRightsStage,
    PaidRightsTerms,
)
from ditto_backtest.result import BacktestSettlementStateSnapshot
from ditto_backtest.simulation import BrokerageModel
from ditto_backtest.simulation.settlement import SettlementModel

__all__ = ["BacktestBrokerage"]

# 买单资金不足的原因词，与 Paper 成交拒绝用同一个词
# （ditto_execution/paper/reality.py）；原因词按仓库惯例各自写字面量。
_INSUFFICIENT_CASH = "insufficient_cash"


@dataclass(frozen=True, slots=True)
class _FillAttemptContext:
    market: MarketSnapshot
    trade_date: str
    step_time: datetime
    rules: InstrumentRules
    slippage: float
    funded_buys_only: bool


# ---------------------------------------------------------------------------
# Default helpers
# ---------------------------------------------------------------------------


def _default_rules_getter(
    instrument_id: InstrumentId,
    trade_date: str,
) -> InstrumentRules:
    """默认规则获取 — 用于无 rules_getter 时的 fallback。"""
    return (
        InstrumentDefinition(
            instrument_id=instrument_id,
            asset_class="etf",
            exchange="XSHE",
            currency="CNY",
            tick_size=0.001,
            lot_size=DEFAULT_LOT_SIZE,
            multiplier=1.0,
            board_segment="main",
            lifecycle_state="normal",
        ),
        TradingRuleSet(
            instrument_id=instrument_id,
            as_of_date=trade_date,
            settlement_cycle=0,
            fund_settlement_cycle=0,
            price_limit_pct=None,
            order_types_supported=("market", "limit"),
            call_auction_sessions=(),
        ),
        FeeSchedule(
            instrument_id=instrument_id,
            as_of_date=trade_date,
            commission_rate=DEFAULT_COMMISSION_RATE,
            min_commission=DEFAULT_MIN_COMMISSION,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
        ),
    )


def _is_order_executable(
    ticket: OrderTicket,
    position: Position | None,
    settlement_model: SettlementModel,
    instrument_id: InstrumentId,
    trade_date: str,
    trading_rule: TradingRuleSet,
) -> bool:
    """
    检查订单是否可执行 — 结算可交易性 + 卖出可用份额检查。

    Args:
        ticket: 待检查的订单票据
        position: 当前持仓（可为 None）
        settlement_model: 结算模型（需支持 is_tradable）
        instrument_id: 标的 ID
        trade_date: 交易日
        trading_rule: 交易规则

    Returns:
        True 表示订单可以继续执行流程

    """
    # Settlement check
    if not settlement_model.is_tradable(
        instrument_id,
        trade_date,
        ticket.order.direction,
        position,
        trading_rule,
    ):
        return False

    # 卖出时检查可用份额（position 存在时）
    return not (
        ticket.order.direction == OrderSide.SELL
        and position is not None
        and ticket.leaves_quantity > position.available_quantity
    )


def _model_quantity(ticket: OrderTicket, filled: Filled) -> int:
    """成交模型给出的本次成交量；越界即拒绝处理。"""
    order = ticket.order
    model_qty = filled.fill_event.filled_quantity
    if model_qty <= 0:
        raise FillProcessingError(
            f"Fill model returned non-positive qty {model_qty} "
            + f"for order {order.order_id}. Fill models must return NoFill "
            + "when no quantity can be executed.",
            order_id=order.order_id,
            model_quantity=model_qty,
            leaves_quantity=ticket.leaves_quantity,
        )
    if model_qty > ticket.leaves_quantity:
        raise FillProcessingError(
            f"Fill model returned qty {model_qty} > leaves qty "
            + f"{ticket.leaves_quantity} for order {order.order_id}.",
            order_id=order.order_id,
            model_quantity=model_qty,
            leaves_quantity=ticket.leaves_quantity,
        )
    return model_qty


# ---------------------------------------------------------------------------
# BacktestBrokerage
# ---------------------------------------------------------------------------


class BacktestBrokerage:
    """
    回测经纪商 -- state owner, 持有 Account 并处理订单成交。

    Args:
        account: 可变账户实例
        order_book: 执行层订单簿（OMS）
        model: 模型组合包 (fill / slippage / fee / settlement)
        rules_getter: 规则获取函数 (instrument_id, trade_date) → 三层规则

    """

    _order_gaps: list[OrderExecutionGap] | None = None

    def __init__(
        self,
        account: Account,
        order_book: OrderBook,
        model: BrokerageModel | None = None,
        rules_getter: RulesGetter | None = None,
        *,
        paid_rights: tuple[PaidRightsTerms, ...] = (),
        paid_rights_policy: PaidRightsPolicy | None = None,
        record_execution_gaps: bool = False,
    ) -> None:
        self._account = account
        self._order_book = order_book
        self._model = model or BrokerageModel()
        self._rules_getter = rules_getter or _default_rules_getter
        self._fill_counter = 0
        # T+1 冻结: {instrument_id: {settle_date: frozen_qty}}
        self._frozen_quantities: dict[InstrumentId, dict[str, int]] = {}
        # 最近一次 process_pending 的 trade_date (用于 T+0 即时解冻)
        self._current_trade_date: str = ""
        self._paid_rights = {issue.identity: issue for issue in paid_rights}
        self._paid_rights_policy = paid_rights_policy
        self._paid_rights_state: dict[str, PaidRightsCheckpoint] = {}
        if record_execution_gaps:
            self._order_gaps = []

    # -- Brokerage interface ------------------------------------------------

    def connect(self) -> None:
        """回测环境无需连接。"""

    def get_account(self) -> AccountView:
        """获取只读账户快照。"""
        return self._account.get_view()

    def settle(self, trade_date: str) -> None:
        """Make due quantities available before the day's account snapshot."""
        self.settle_with_paid_allocations(trade_date)

    def settle_with_paid_allocations(
        self, trade_date: str
    ) -> tuple[PaidShareAllocation, ...]:
        """Settle the account and return the newly acquired issuer cost lots."""
        self._current_trade_date = trade_date
        self._thaw_frozen(trade_date)
        self._account.settle_dividends(trade_date)
        for conversion in self._account.apply_share_conversions(trade_date):
            self._scale_frozen_shares(conversion)
        return (
            self._settle_paid_rights(date.fromisoformat(trade_date))
            if self._paid_rights_state
            else ()
        )

    def _settle_paid_rights(self, day: date) -> tuple[PaidShareAllocation, ...]:
        allocations: list[PaidShareAllocation] = []
        for issue_id, state in self._paid_rights_state.items():
            terms = self._paid_rights[issue_id]
            full_allocation = terms.allocation(state.registered_quantity)
            allocation = terms.allocation(
                state.registered_quantity,
                max_shares=state.subscribed_quantity,
            )
            if day == terms.payment_date and state.stage is PaidRightsStage.REGISTERED:
                stage = PaidRightsStage.NO_WHOLE_SHARES
                subscribed_qty: int | None = None
                if state.registered_quantity > 0 and self._paid_rights_policy is None:
                    raise ValueError(f"paid rights policy missing: {issue_id}")
                if full_allocation.quantity:
                    stage = PaidRightsStage.DECLINED
                    if self._paid_rights_policy is PaidRightsPolicy.SUBSCRIBE:
                        self._account.reserve_paid_subscription(full_allocation)
                        stage = PaidRightsStage.PAID
                        subscribed_qty = full_allocation.quantity
                    elif (
                        self._paid_rights_policy
                        is PaidRightsPolicy.SUBSCRIBE_AFFORDABLE
                    ):
                        spendable = max(
                            0.0,
                            min(
                                self._account.cash.available,
                                self._account.cash.settled,
                            ),
                        )
                        affordable_shares = (
                            int(Decimal(str(spendable)) // terms.subscription_price)
                            if terms.subscription_price > Decimal("0")
                            else full_allocation.quantity
                        )
                        actual_alloc = terms.allocation(
                            state.registered_quantity,
                            max_shares=affordable_shares,
                        )
                        if actual_alloc.quantity > 0:
                            self._account.reserve_paid_subscription(actual_alloc)
                            stage = PaidRightsStage.PAID
                            subscribed_qty = actual_alloc.quantity
                        else:
                            subscribed_qty = 0
                self._paid_rights_state[issue_id] = replace(
                    state,
                    stage=stage,
                    subscribed_quantity=subscribed_qty,
                )
            elif day == terms.ex_date and state.stage is PaidRightsStage.PAID:
                self._account.credit_paid_subscription(allocation)
                self._register_frozen(
                    allocation.instrument_id,
                    str(allocation.sellable_on),
                    allocation.quantity,
                )
                self._paid_rights_state[issue_id] = replace(
                    state, stage=PaidRightsStage.ALLOCATED
                )
                allocations.append(allocation)
            elif (
                day > terms.payment_date and state.stage is PaidRightsStage.REGISTERED
            ) or (day > terms.ex_date and state.stage is PaidRightsStage.PAID):
                raise ValueError(f"missing paid rights settlement session: {issue_id}")
        return tuple(allocations)

    def paid_valuations_due(self, day: str) -> set[InstrumentId]:
        """Identify confirmed allotments that need an ex-date execution mark."""
        return {
            terms.instrument_id
            for key, terms in self._paid_rights.items()
            if str(terms.ex_date) == day
            and (state := self._paid_rights_state.get(key)) is not None
            and state.stage is PaidRightsStage.PAID
        }

    def paid_rights_decisions(self, as_of: str) -> tuple[PaidRightsDecision, ...]:
        """Report only decisions and issuer stages reached by the account."""
        day = date.fromisoformat(as_of)
        decisions: list[PaidRightsDecision] = []
        for state in self.get_settlement_state_snapshot().paid_rights:
            terms = self._paid_rights[state.issue_id]
            if terms.record_date > day:
                continue
            full_allocation = terms.allocation(state.registered_quantity)
            allocation = terms.allocation(
                state.registered_quantity,
                max_shares=state.subscribed_quantity,
            )
            stage = state.stage
            if day < terms.payment_date:
                stage = PaidRightsStage.REGISTERED
            elif day < terms.ex_date and stage is PaidRightsStage.ALLOCATED:
                stage = PaidRightsStage.PAID
            allocated = stage is PaidRightsStage.ALLOCATED
            listed = day >= terms.sellable_on
            forfeited = (
                max(0, full_allocation.quantity - allocation.quantity)
                if stage in (PaidRightsStage.PAID, PaidRightsStage.ALLOCATED)
                else (
                    full_allocation.quantity if stage is PaidRightsStage.DECLINED else 0
                )
            )
            decisions.append(
                PaidRightsDecision(
                    issue_id=state.issue_id,
                    instrument_id=terms.instrument_id,
                    record_date=str(terms.record_date),
                    payment_date=str(terms.payment_date),
                    policy=self._paid_rights_policy,
                    stage=stage,
                    registered_quantity=state.registered_quantity,
                    whole_share_quota=full_allocation.quantity,
                    subscription_price=float(terms.subscription_price),
                    paid_cash=allocation.cost
                    if allocated or stage is PaidRightsStage.PAID
                    else 0.0,
                    allotted_quantity=allocation.quantity if allocated else 0,
                    allocation_date=str(terms.ex_date) if allocated else None,
                    sellable_on=str(terms.sellable_on)
                    if listed and allocated
                    else None,
                    source_snapshot_ids=tuple(
                        source
                        for declared, source in terms.issuer_sources
                        if declared <= day
                    ),
                    forfeited_quantity=forfeited,
                )
            )
        return tuple(decisions)

    def _scale_frozen_shares(self, conversion: ShareConversion) -> None:
        """Rescale pending settlement quantities to the converted share scale."""
        by_date = self._frozen_quantities.get(conversion.instrument_id)
        if not by_date:
            return
        scaled = {
            settle_date: conversion.converted(quantity)
            for settle_date, quantity in by_date.items()
        }
        # 逐桶 floor 与账户 quantity/available 各自 floor 的差额可能错位
        # （floor 只会少解锁），份额会被永久锁死。晨间解冻先于折算，桶非空
        # 意味着 settlement_cycle >= 2，现有声明均为 0/1。
        # shortcut: 错位即 fail-closed；出现真实 cycle>=2 声明时改为按账户
        # 差额用最大余数分配各桶。
        position = self._account.get_view().positions.get(conversion.instrument_id)
        frozen = (
            position.quantity - position.available_quantity
            if position is not None
            else 0
        )
        if sum(scaled.values()) != frozen:
            raise ValueError(
                "frozen settlement quantities inconsistent after conversion: "
                + f"{conversion.identity} (buckets {sum(scaled.values())}, "
                + f"account {frozen})"
            )
        self._frozen_quantities[conversion.instrument_id] = {
            settle_date: quantity
            for settle_date, quantity in scaled.items()
            if quantity > 0
        }

    def get_order_book(self) -> OrderBookReadOnly:
        """获取订单簿只读快照。"""
        return self._order_book.readonly_view()

    def execution_gaps(self) -> tuple[OrderExecutionGap, ...] | None:
        """Return this execution segment's observed no-fill attempts."""
        return tuple(self._order_gaps) if self._order_gaps is not None else None

    def get_settlement_state_snapshot(self) -> BacktestSettlementStateSnapshot:
        """获取 settlement/frozen queue checkpoint 快照。"""
        return BacktestSettlementStateSnapshot.from_frozen_quantities(
            self._frozen_quantities,
            tuple(
                self._paid_rights_state[key] for key in sorted(self._paid_rights_state)
            ),
        )

    def restore_settlement_state(
        self,
        snapshot: BacktestSettlementStateSnapshot,
    ) -> None:
        """从 checkpoint 恢复 settlement/frozen queue 状态。"""
        restored: dict[InstrumentId, dict[str, int]] = {}
        for frozen in snapshot.frozen_quantities:
            if frozen.quantity <= 0:
                continue
            by_date = restored.setdefault(frozen.instrument_id, {})
            by_date[frozen.settle_date] = (
                by_date.get(frozen.settle_date, 0) + frozen.quantity
            )
        paid: dict[str, PaidRightsCheckpoint] = {}
        reserved = 0.0
        for state in snapshot.paid_rights:
            terms = self._paid_rights.get(state.issue_id)
            if terms is None or state.issue_id in paid or state.registered_quantity < 0:
                raise ValueError(f"invalid paid rights checkpoint: {state.issue_id}")
            if state.stage in (PaidRightsStage.PAID, PaidRightsStage.ALLOCATED):
                allocation = terms.allocation(
                    state.registered_quantity,
                    max_shares=state.subscribed_quantity,
                )
                if allocation.quantity <= 0 or self._paid_rights_policy not in (
                    PaidRightsPolicy.SUBSCRIBE,
                    PaidRightsPolicy.SUBSCRIBE_AFFORDABLE,
                ):
                    raise ValueError(
                        f"invalid paid rights subscription: {state.issue_id}"
                    )
                if state.stage is PaidRightsStage.PAID:
                    reserved += allocation.cost
            if (
                state.stage is PaidRightsStage.DECLINED
                and self._paid_rights_policy
                not in (
                    PaidRightsPolicy.DECLINE,
                    PaidRightsPolicy.SUBSCRIBE_AFFORDABLE,
                )
            ):
                raise ValueError(f"invalid paid rights decline: {state.issue_id}")
            paid[state.issue_id] = state
        if reserved > self._account.get_view().cash.frozen + 1e-9:
            raise ValueError("paid rights checkpoint lacks reserved cash")
        self._frozen_quantities = restored
        self._paid_rights_state = paid

    def snapshot_fill_counter(self) -> int:
        """Capture the monotonic fill ID counter for checkpointing."""
        return self._fill_counter

    def restore_fill_counter(self, counter: int) -> None:
        """Restore the monotonic fill ID counter from a verified checkpoint."""
        if type(counter) is not int or counter < 0:
            msg = "brokerage fill counter must be a non-negative integer"
            raise ValueError(msg)
        self._fill_counter = counter

    def place_order(self, order: Order) -> OrderTicket:
        """提交订单，返回 OrderTicket (SUBMITTED)。"""
        return self._order_book.submit(order)

    def cancel_order(self, order_id: str) -> bool:
        """撤销订单。终态不可撤销。"""
        try:
            self._order_book.cancel(ClientOrderId(value=order_id))
            return True
        except (KeyError, OrderStateError):
            return False

    def process_pending(
        self,
        process_input: ProcessInput,
    ) -> tuple[FillEvent, ...]:
        """处理所有待成交订单。"""
        step_time = process_input.step_time
        trade_date = process_input.trade_date
        bars = process_input.bars
        events: list[FillEvent] = []

        self.settle(trade_date)

        for ticket in self._order_book.get_pending():
            fill = self._process_single_ticket(
                ticket,
                bars,
                trade_date,
                step_time,
                funded_buys_only=process_input.funded_buys_only,
            )
            if fill is not None:
                events.append(fill)

        self._account.mark_to_market(
            {iid: market.close for iid, market in bars.items()}
        )
        self._account.close_dividend_day(trade_date)
        for terms in self._paid_rights.values():
            if str(terms.record_date) == trade_date:
                position = self._account.positions.get(terms.instrument_id)
                self._paid_rights_state.setdefault(
                    terms.identity,
                    PaidRightsCheckpoint(
                        terms.identity, position.quantity if position else 0
                    ),
                )
        return tuple(events)

    def _process_single_ticket(
        self,
        ticket: OrderTicket,
        bars: dict[InstrumentId, MarketSnapshot],
        trade_date: str,
        step_time: datetime,
        *,
        funded_buys_only: bool = False,
    ) -> FillEvent | None:
        """
        处理单个待成交订单，返回成交事件或 None。

        封装了规则获取、可执行性检查、滑点计算、成交尝试、
        成交后处理的完整流程。
        """
        iid = ticket.order.instrument_id
        market = bars.get(iid)
        if market is None:
            self._record_execution_gap(
                ticket, trade_date, "missing_market_snapshot", True
            )
            return None

        # 获取三层规则
        definition, trading_rule, fee_schedule = self._rules_getter(
            iid,
            trade_date,
        )

        # 可执行性检查（结算 + 卖出可用份额）
        position = self._account.positions.get(iid)
        if not _is_order_executable(
            ticket,
            position,
            self._model.settlement_model,
            iid,
            trade_date,
            trading_rule,
        ):
            return None

        # Retryable partial fills must model only the still-open quantity.  The
        # immutable ticket retains the original order for cumulative accounting.
        remaining_order = ticket.order.with_quantity(ticket.leaves_quantity)

        # Compute slippage
        slippage = self._model.slippage_model.estimate(
            remaining_order,
            market,
            definition,
        )

        # The minimum applies to the original submission, not a residual fill.
        reason = (
            minimum_order_rejection(
                ticket.order,
                trading_rule,
                position_quantity=position.quantity if position else 0,
            )
            if ticket.filled_quantity == 0
            else None
        )
        reason = (
            market.execution_gap
            or reason
            or daily_buy_rejection(
                remaining_order,
                trading_rule,
                bought_quantity=position.quantity
                - position.available_quantity
                - self._account.get_view().dividends.unlisted_shares(iid)
                if position
                else 0,
                pending_quantity=0,
            )
        )
        outcome = (
            NoFill(reason=reason, can_retry=False)
            if reason
            else self._model.fill_model.try_fill(
                remaining_order, market, definition, trading_rule
            )
        )

        if isinstance(outcome, Filled):
            filled_or_none, outcome = self._finalize_filled_ticket(
                ticket,
                outcome,
                _FillAttemptContext(
                    market=market,
                    trade_date=trade_date,
                    step_time=step_time,
                    rules=(definition, trading_rule, fee_schedule),
                    slippage=slippage,
                    funded_buys_only=funded_buys_only,
                ),
            )
            if filled_or_none is not None:
                return filled_or_none

        if isinstance(outcome, NoFill):
            self._record_execution_gap(
                ticket, trade_date, outcome.reason, outcome.can_retry
            )
            if not outcome.can_retry:
                self._retire(ticket, outcome.reason, step_time)
        # can_retry=True: 保持 SUBMITTED, 下 step 再试

        return None

    def _finalize_filled_ticket(
        self,
        ticket: OrderTicket,
        outcome: Filled,
        ctx: _FillAttemptContext,
    ) -> tuple[FillEvent | None, Filled | NoFill]:
        definition, trading_rule, fee_schedule = ctx.rules
        remaining_order = ticket.order.with_quantity(ticket.leaves_quantity)
        model_qty = _model_quantity(ticket, outcome)
        effective_slippage = (
            self._model.slippage_model.estimate(
                remaining_order.with_quantity(model_qty),
                ctx.market,
                definition,
            )
            if model_qty < remaining_order.quantity
            else ctx.slippage
        )
        fill_price, paid_slippage = self._fill_price(
            ticket.order,
            outcome.fill_event.fill_price,
            effective_slippage,
            definition,
            ctx.market,
        )
        fill_qty = model_qty
        if ctx.funded_buys_only and ticket.order.direction == OrderSide.BUY:
            fill_qty = self._funded_buy_quantity(
                ticket,
                model_qty,
                fill_price,
                definition,
                trading_rule,
                fee_schedule,
            )
            if 0 < fill_qty < model_qty:
                trimmed_slippage = self._model.slippage_model.estimate(
                    remaining_order.with_quantity(fill_qty),
                    ctx.market,
                    definition,
                )
                fill_price, paid_slippage = self._fill_price(
                    ticket.order,
                    outcome.fill_event.fill_price,
                    trimmed_slippage,
                    definition,
                    ctx.market,
                )
        if fill_qty <= 0:
            return None, NoFill(reason=_INSUFFICIENT_CASH, can_retry=False)
        fill_event = self._build_fill_event(
            ticket, fill_qty, fill_price, paid_slippage, ctx.step_time, fee_schedule
        )
        if self._sell_would_overdraft_cash(
            ticket.order.direction, fill_qty, fill_price, fill_event.fee
        ):
            return None, NoFill(
                reason="sell_fee_exceeds_proceeds_negative_cash",
                can_retry=False,
            )
        settle_date = self._model.settlement_model.settle_date(
            ctx.trade_date,
            trading_rule,
        )
        self._apply_fill(ticket, fill_event, settle_date)
        if fill_qty < model_qty:
            self._record_execution_gap(
                ticket, ctx.trade_date, _INSUFFICIENT_CASH, False
            )
            self._order_book.cancel(ticket.order.client_id)
        return fill_event, outcome

    def _sell_would_overdraft_cash(
        self,
        direction: OrderSide,
        fill_qty: int,
        fill_price: float,
        fee: float,
    ) -> bool:
        if direction != OrderSide.SELL:
            return False
        gross = fill_qty * fill_price
        return fee > gross and (self._account.cash.available + gross - fee < 0.0)

    def _retire(self, ticket: OrderTicket, reason: str, step_time: datetime) -> None:
        """不可重试的未成交：从未成交的订单作废，已有成交的撤销余量。"""
        if ticket.filled_quantity > 0:
            # 状态机不允许从部分成交作废；原因留在执行缺口里。
            self._order_book.cancel(ticket.order.client_id)
            return
        order_evt = OrderEvent(
            client_id=ticket.order.client_id,
            trigger=OrderTrigger.INVALIDATE,
            status=OrderStatus.INVALID,
            message=reason,
            timestamp=step_time,
        )
        self._order_book.update(ticket.with_invalid(order_evt), event=order_evt)

    def _record_execution_gap(
        self, ticket: OrderTicket, trade_date: str, reason: str, can_retry: bool
    ) -> None:
        if self._order_gaps is None:
            return
        target_qty = float(
            ticket.leaves_quantity
            if ticket.leaves_quantity > 0
            else ticket.order.quantity
        )
        self._order_gaps.append(
            OrderExecutionGap(
                trade_date,
                ticket.order.client_id.value,
                ticket.order.instrument_id,
                reason,
                can_retry,
                side="sell" if ticket.order.direction == OrderSide.SELL else "buy",
                target_quantity=target_qty,
            )
        )

    # -- internals ----------------------------------------------------------

    def _fill_price(
        self,
        order: Order,
        base_price: float,
        slippage: float,
        definition: InstrumentDefinition,
        market: MarketSnapshot,
    ) -> tuple[float, float]:
        """
        基准成交价加滑点，取整到最小变动价位并受涨跌停与限价约束。

        返回 (成交价, 实际滑点)。
        """
        fill_price = round_to_tick(base_price + slippage, definition.tick_size)
        if market.limit_up is not None:
            fill_price = min(fill_price, market.limit_up)
        if market.limit_down is not None:
            fill_price = max(fill_price, market.limit_down)
        if order.price is not None and (
            order.order_type == OrderType.LIMIT
            or (
                normalize_board(definition.board_segment) == "bse"
                and order.order_type == OrderType.MARKET
            )
        ):
            fill_price = (
                min(fill_price, order.price)
                if order.direction == OrderSide.BUY
                else max(fill_price, order.price)
            )
        return fill_price, fill_price - base_price

    def _build_fill_event(
        self,
        ticket: OrderTicket,
        fill_qty: int,
        fill_price: float,
        slippage: float,
        step_time: datetime,
        fee_schedule: FeeSchedule,
    ) -> FillEvent:
        """按最终的成交数量与成交价构建 FillEvent，补全所有字段。"""
        order = ticket.order
        cumulative = ticket.filled_quantity + fill_qty
        self._fill_counter += 1
        fee = self._model.fee_model.calculate(
            order,
            fill_price,
            fill_qty,
            fee_schedule,
        )

        return FillEvent(
            fill_id=f"fill-{self._fill_counter}",
            order_id=order.order_id,
            instrument_id=order.instrument_id,
            direction=order.direction,
            filled_quantity=fill_qty,
            fill_price=fill_price,
            fee=fee,
            slippage=slippage,
            event_time=step_time,
            cumulative_quantity=cumulative,
            leaves_quantity=order.quantity - cumulative,
        )

    def _funded_buy_quantity(
        self,
        ticket: OrderTicket,
        quantity: int,
        fill_price: float,
        definition: InstrumentDefinition,
        trading_rule: TradingRuleSet,
        fee_schedule: FeeSchedule,
    ) -> int:
        """
        成交价下可用资金（含费用）买得起的数量，不足最小申报量记 0。

        模型量本身买得起时原样成交：成交量上限可以不是整手，部分成交的余量
        照旧等待。资金不够才向下取整手。最小申报量只约束资金截断出的首次成交，
        与 minimum_order_rejection 的口径一致。
        """
        order = ticket.order
        return affordable_buy_quantity(
            quantity,
            fill_price,
            self._account.get_view().cash.available,
            lambda shares: (
                shares * fill_price
                + self._model.fee_model.calculate(
                    order.with_quantity(shares), fill_price, shares, fee_schedule
                )
            ),
            definition.lot_size,
            truncated_minimum=(
                trading_rule.min_order_quantity if ticket.filled_quantity == 0 else 0
            ),
        )

    def _apply_fill(
        self,
        ticket: OrderTicket,
        fill: FillEvent,
        settle_date: str,
    ) -> None:
        """成交后更新 OrderTicket + Account 仓位/现金。"""
        order = ticket.order
        # FSM 单一状态来源: transition() 决定 FILLED / PARTIALLY_FILLED
        new_status = transition(
            ticket.status,
            OrderTrigger.FILL,
            fill_qty=fill.filled_quantity,
            leaves_qty=ticket.leaves_quantity,
        )
        order_evt = OrderEvent(
            client_id=order.client_id,
            trigger=OrderTrigger.FILL,
            status=new_status,
            fill_price=fill.fill_price,
            fill_quantity=fill.filled_quantity,
            fee=fill.fee,
            timestamp=fill.event_time,
        )
        updated_ticket = ticket.with_fill(
            quantity=fill.filled_quantity,
            price=fill.fill_price,
            event=order_evt,
        )
        # 入账先于订单簿 FILLED 落笔：模型层拒绝（#681 裸卖/超卖）时
        # 抛错在任何簿记变更之前，不留下"已成交未入账"的幻影票
        # （#684 批B correctness F2）。
        self._account.apply_fill(fill, settle_date, on_frozen=self._register_frozen)
        self._order_book.update(updated_ticket, event=order_evt)

    def _register_frozen(
        self,
        instrument_id: InstrumentId,
        settle_date: str,
        quantity: int,
    ) -> None:
        """
        注册冻结份额 — settle_date 到期后通过 _thaw_frozen 解冻。

        T+0 (settle_date == current_trade_date) 时直接增加 available_quantity。
        """
        if settle_date <= self._current_trade_date:
            # T+0 交收: 当日即解冻, 直接增加 available_quantity
            self._account.thaw_position(instrument_id, quantity)
            return

        frozen_for_iid = self._frozen_quantities.setdefault(instrument_id, {})
        frozen_for_iid[settle_date] = frozen_for_iid.get(settle_date, 0) + quantity

    def _thaw_frozen(self, trade_date: str) -> None:
        """解冻 settle_date <= trade_date 的份额, 加回 available_quantity。"""
        for iid, date_qty_map in list(self._frozen_quantities.items()):
            pos = self._account.positions.get(iid)
            if pos is None:
                # 仓位已清空, 移除残留冻结记录
                del self._frozen_quantities[iid]
                continue

            thaw_total = 0
            expired_dates: list[str] = []
            for settle_date, qty in date_qty_map.items():
                if settle_date <= trade_date:
                    thaw_total += qty
                    expired_dates.append(settle_date)

            if thaw_total > 0:
                for d in expired_dates:
                    del date_qty_map[d]
                if not date_qty_map:
                    del self._frozen_quantities[iid]
                self._account.thaw_position(iid, thaw_total)
