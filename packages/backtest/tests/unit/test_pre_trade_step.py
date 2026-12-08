"""
PreTradeStep 单元测试.
"""

from __future__ import annotations

import math
from dataclasses import replace
from unittest.mock import Mock

import pytest
from ditto_backtest.risk_runtime import BacktestRiskDecision
from ditto_backtest.steps import PreTradeStep, StepContext, TradingStep
from ditto_execution.orders.model import Order
from ditto_execution.reality import SimpleFeeModel
from ditto_execution.reality.ordinary_equity import (
    CashEquityListing,
    stock_rule_history,
)
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import MarketSnapshot, SizingReference
from ditto_portfolio.accounting import CashBook
from ditto_risk.pre_trade import (
    BuyingPowerCheck,
    CompositePreTradeCheck,
    DailyTurnoverPreCheck,
    Decision,
    LotSizeCheck,
)
from packages.backtest.tests.unit._helpers import (
    IID_1,
    IID_2,
    _make_account_view,
    _make_clock,
    _make_ctx,
    _make_execution_plan,
    _make_order,
    _make_slice,
    _make_snapshot,
)

# 0.3.0 按事前参考价定量与估值：行情须带已知参考价 10 元。
_REFERENCED_BAR = {
    IID_1: replace(
        _make_snapshot(IID_1, close=10.0),
        sizing_reference=SizingReference(price=10.0, known_on="2026-03-01"),
    )
}
_CHECKS = CompositePreTradeCheck(checks=(LotSizeCheck(), BuyingPowerCheck()))


def _ctx_with_plan(
    orders: tuple[Order, ...] | None = None,
    *,
    cash: float = 500_000.0,
    bars: dict[InstrumentId, MarketSnapshot] | None = None,
) -> StepContext:
    """调仓日的 StepContext：带行情切片、账户和一份执行计划。"""
    ctx = _make_ctx(bars=bars or {})
    ctx.slice_ = _make_slice()
    ctx.account_view = _make_account_view(CashBook(cash, cash, 0.0))
    ctx.target_portfolio = Mock(name="target_portfolio")
    ctx.execution_plan = _make_execution_plan(orders)
    ctx.rules = {}
    return ctx


class TestPreTradeStep:
    """PreTradeStep: PreTrade 校验 + 订单提交."""

    def test_skips_when_not_rebalance_day(self) -> None:
        """非调仓日跳过 PreTrade。"""
        step = PreTradeStep(
            pre_trade_check=Mock(),
            brokerage=Mock(),
            fee_model=Mock(),
            event_bus=None,
            clock=_make_clock(),
            engine_version="0.1.0",
        )

        ctx = _make_ctx(is_rebalance_day=False)
        result = step.execute(ctx)

        assert result.success is True

    def test_skips_when_no_execution_plan(self) -> None:
        """调仓日但无 execution_plan 时跳过。"""
        step = PreTradeStep(
            pre_trade_check=Mock(),
            brokerage=Mock(),
            fee_model=Mock(),
            event_bus=None,
            clock=_make_clock(),
            engine_version="0.1.0",
        )

        ctx = _make_ctx()
        ctx.execution_plan = None
        result = step.execute(ctx)

        assert result.success is True

    def test_checks_orders_and_places_accepted(self) -> None:
        """校验通过 -> 提交订单 + 追加到 step_orders。"""
        order = _make_order()
        plan = _make_execution_plan(orders=(order,))
        check_result = Mock(
            decision=Decision.ACCEPT,
            resized_quantity=None,
            reason=None,
            triggered_checks=(),
        )
        brokerage = Mock()
        fee_model = Mock(estimate=Mock(return_value=0.0))

        step = PreTradeStep(
            pre_trade_check=Mock(check_order=Mock(return_value=check_result)),
            brokerage=brokerage,
            fee_model=fee_model,
            event_bus=None,
            clock=_make_clock(),
            engine_version="0.1.0",
        )

        ctx = _ctx_with_plan()
        ctx.execution_plan = plan
        step.execute(ctx)

        # 订单被提交
        brokerage.place_order.assert_called_once()
        # step_orders 追加了订单
        assert len(ctx.step_orders) == 1

    def test_rejects_order_without_placement(self) -> None:
        """REJECT -> 不提交订单。"""
        order = _make_order()
        plan = _make_execution_plan(orders=(order,))
        check_result = Mock(
            decision=Decision.REJECT,
            resized_quantity=None,
            reason="test reject",
            triggered_checks=("test",),
        )
        brokerage = Mock()

        step = PreTradeStep(
            pre_trade_check=Mock(check_order=Mock(return_value=check_result)),
            brokerage=brokerage,
            fee_model=Mock(),
            event_bus=None,
            clock=_make_clock(),
            engine_version="0.1.0",
        )

        ctx = _ctx_with_plan()
        ctx.execution_plan = plan
        step.execute(ctx)

        # 订单未被提交
        brokerage.place_order.assert_not_called()
        # step_orders 为空
        assert len(ctx.step_orders) == 0

    def test_resizes_order_and_places(self) -> None:
        """RESIZE -> 用新数量提交订单。"""
        order = _make_order(quantity=150)
        plan = _make_execution_plan(orders=(order,))
        check_result = Mock(
            decision=Decision.RESIZE,
            resized_quantity=100,
            reason="lot_size",
            triggered_checks=("lot_size",),
        )
        brokerage = Mock()
        fee_model = Mock(estimate=Mock(return_value=0.0))

        step = PreTradeStep(
            pre_trade_check=Mock(check_order=Mock(return_value=check_result)),
            brokerage=brokerage,
            fee_model=fee_model,
            event_bus=None,
            clock=_make_clock(),
            engine_version="0.1.0",
        )

        ctx = _ctx_with_plan()
        ctx.execution_plan = plan
        step.execute(ctx)

        # 提交的是 resize 后的订单
        placed_order = brokerage.place_order.call_args[0][0]
        assert placed_order.quantity == 100
        assert len(ctx.step_orders) == 1

    def test_records_pre_trade_decisions_audit(self) -> None:
        """有 audit_collector 时记录 PreTrade 决策。"""
        order = _make_order()
        plan = _make_execution_plan(orders=(order,))
        check_result = Mock(
            decision=Decision.ACCEPT,
            resized_quantity=None,
            reason=None,
            triggered_checks=(),
        )
        fee_model = Mock(estimate=Mock(return_value=0.0))

        step = PreTradeStep(
            pre_trade_check=Mock(check_order=Mock(return_value=check_result)),
            brokerage=Mock(),
            fee_model=fee_model,
            event_bus=None,
            clock=_make_clock(),
            engine_version="0.1.0",
        )

        ctx = _ctx_with_plan()
        ctx.execution_plan = plan
        step.execute(ctx)

        # pre_trade_decisions 被追加
        assert len(ctx.pre_trade_decisions) == 1

    def test_publishes_order_submitted_event(self) -> None:
        """有 event_bus 时发布 OrderSubmitted 事件。"""
        order = _make_order()
        plan = _make_execution_plan(orders=(order,))
        check_result = Mock(
            decision=Decision.ACCEPT,
            resized_quantity=None,
            reason=None,
            triggered_checks=(),
        )
        event_bus = Mock()
        fee_model = Mock(estimate=Mock(return_value=0.0))

        step = PreTradeStep(
            pre_trade_check=Mock(check_order=Mock(return_value=check_result)),
            brokerage=Mock(),
            fee_model=fee_model,
            event_bus=event_bus,
            clock=_make_clock(),
            engine_version="0.1.0",
        )

        ctx = _ctx_with_plan()
        ctx.execution_plan = plan
        step.execute(ctx)

        event_bus.publish.assert_called_once()

    def test_satisfies_trading_step_protocol(self) -> None:
        """PreTradeStep 满足 TradingStep Protocol。"""
        accept_result = Mock(
            decision=Decision.ACCEPT,
            resized_quantity=None,
            reason=None,
            triggered_checks=(),
        )
        step: TradingStep = PreTradeStep(  # type: ignore[assignment]
            pre_trade_check=Mock(check_order=Mock(return_value=accept_result)),
            brokerage=Mock(),
            fee_model=Mock(estimate=Mock(return_value=0.0)),
            event_bus=None,
            clock=_make_clock(),
            engine_version="0.1.0",
        )
        ctx = _ctx_with_plan()
        result = step.execute(ctx)
        assert result.success is True


def test_planner_rejection_reaches_saved_decision_stream() -> None:
    from dataclasses import replace

    from ditto_execution._planner_types import BlockedOrder, BlockSeverity
    from ditto_kernel.identity import InstrumentId
    from ditto_kernel.order import OrderSide

    ctx = _make_ctx()
    ctx.slice_ = _make_slice()
    ctx.account_view = _make_account_view()
    ctx.rules = {}
    ctx.execution_plan = replace(
        _make_execution_plan(),
        orders=(),
        blocked_orders=(
            BlockedOrder(
                InstrumentId(1),
                OrderSide.BUY,
                100,
                "limit_up_no_buy",
                BlockSeverity.DEFER,
            ),
        ),
    )
    step = PreTradeStep(
        pre_trade_check=Mock(),
        brokerage=Mock(),
        fee_model=None,
        event_bus=None,
        clock=_make_clock(),
        engine_version="0.1.0",
    )
    assert step.execute(ctx).success
    assert len(ctx.pre_trade_decisions) == 1
    saved = ctx.pre_trade_decisions[0]
    assert (saved.decision, saved.reason, saved.final_quantity) == (
        "rejected",
        "limit_up_no_buy",
        0,
    )
    assert saved.check_sequence == ("planner", "defer")


def test_dated_minimum_is_rechecked_after_risk_resizes_an_order() -> None:
    from ditto_execution.reality.ordinary_equity import (
        CashEquityListing,
        stock_rule_history,
    )
    from ditto_kernel.identity import InstrumentId

    order = _make_order(instrument_id=InstrumentId(1), quantity=201)
    rules = stock_rule_history(
        CashEquityListing(
            InstrumentId(1), "688001", "stock", "SSE", "2019-07-22", None
        ),
        commission_rate=0.001,
        start="2019-07-22",
        end="2019-07-22",
        trading_days=["2019-07-22"],
    )[-1]
    step = PreTradeStep(
        pre_trade_check=Mock(
            check_order=Mock(
                return_value=Mock(
                    decision=Decision.RESIZE,
                    resized_quantity=199,
                    reason="risk resized",
                    triggered_checks=("risk",),
                )
            )
        ),
        brokerage=Mock(),
        fee_model=Mock(),
        event_bus=None,
        clock=_make_clock(),
        engine_version="0.1.0",
    )
    ctx = _make_ctx()
    ctx.slice_ = _make_slice()
    ctx.account_view = _make_account_view()
    ctx.execution_plan = _make_execution_plan(orders=(order,))
    ctx.rules = {InstrumentId(1): rules}
    step.execute(ctx)
    assert ctx.step_orders == []
    assert ctx.pre_trade_decisions[0].reason == "order_quantity_below_dated_minimum"
    assert ctx.pre_trade_decisions[0].final_quantity == 0


@pytest.mark.parametrize("unlisted", [False, True])
def test_st_submission_cap_includes_unfilled_orders_and_releases_cancellations(
    unlisted,
):
    from dataclasses import replace

    from ditto_execution.orders.book import OrderBook
    from ditto_execution.orders.journal import InMemoryOrderEventJournal
    from ditto_execution.reality.ordinary_equity import (
        CashEquityListing,
        ordinary_equity_rules,
    )
    from ditto_kernel.identity import InstrumentId
    from ditto_portfolio.accounting import CashAccountBuyingPower
    from ditto_risk.pre_trade import PreTradeContext

    iid = InstrumentId(1)
    definition, rule, fee = ordinary_equity_rules(
        CashEquityListing(iid, "000001", "stock", "SZSE", "1991-04-03", None),
        commission_rate=0.0003,
        start="2026-10-08",
        end="2026-10-09",
    )
    book = OrderBook(InMemoryOrderEventJournal())
    pending = _make_order(order_id="pending", instrument_id=iid, quantity=400_000)
    book.submit(pending)
    view = _make_account_view()
    if unlisted:
        from datetime import date

        from ditto_portfolio.accounting.dividends import Distribution, DividendBook
        from ditto_portfolio.accounting.position import Position

        event = Distribution(
            iid,
            date(2026, 10, 7),
            date(2026, 10, 8),
            None,
            0,
            date(2026, 9, 30),
            "source:st-shares",
            share_ratio=0.5,
            listing_date=date(2026, 10, 12),
            share_tax_basis="issuer",
        )
        state, _ = (
            DividendBook.start((event,))
            .close("2026-10-07", {iid: 1_000_000})
            .settle("2026-10-08")
        )
        view = replace(
            view,
            dividends=state,
            positions={
                iid: Position(iid, 1_500_000, 1_000_000, 10 / 1.5, 10_000_000, 0, 0, 0)
            },
        )
    context = PreTradeContext(
        account_view=view,
        rules={iid: (definition, replace(rule, max_daily_buy_quantity=500_000), fee)},
        market_snapshots={},
        buying_power_model=CashAccountBuyingPower(),
        pending_tickets=book.get_pending(),
    )
    order = _make_order(order_id="new", instrument_id=iid, quantity=100_100)
    rejection = PreTradeStep._dated_order_check(order, context)
    assert rejection is not None
    assert rejection.reason == "daily_buy_quantity_exceeds_dated_maximum"
    assert (
        PreTradeStep._dated_order_check(order.with_quantity(100_000), context) is None
    )
    book.cancel(pending.client_id)
    assert (
        PreTradeStep._dated_order_check(
            order, replace(context, pending_tickets=book.get_pending())
        )
        is None
    )
    assert (
        PreTradeStep._dated_order_check(
            order, replace(context, accepted_orders=(pending,), pending_tickets=())
        )
        is not None
    )


class TestSameBatchProceeds:
    """引擎 0.3.0 起：同批次卖单先于买单，整单买不起时缩到买得起的整手。"""

    _ACCEPT = Mock(
        decision=Decision.ACCEPT,
        resized_quantity=None,
        reason=None,
        triggered_checks=(),
    )

    @staticmethod
    def _ctx(orders, *, cash: float = 500_000.0) -> StepContext:
        return _ctx_with_plan(orders, cash=cash, bars=_REFERENCED_BAR)

    @staticmethod
    def _step(
        *, engine_version: str, pre_trade_check=None
    ) -> tuple[PreTradeStep, Mock]:
        brokerage = Mock()
        step = PreTradeStep(
            pre_trade_check=(
                pre_trade_check
                if pre_trade_check is not None
                else Mock(check_order=Mock(return_value=TestSameBatchProceeds._ACCEPT))
            ),
            brokerage=brokerage,
            fee_model=SimpleFeeModel(),
            event_bus=None,
            clock=_make_clock(),
            engine_version=engine_version,
        )
        return step, brokerage

    @pytest.mark.parametrize(
        ("engine_version", "expected"),
        [("0.3.0", ["sell", "buy"]), ("0.2.0", ["buy", "sell"])],
    )
    def test_sells_are_submitted_before_buys_from_0_3_0(
        self, engine_version: str, expected: list[str]
    ) -> None:
        """0.3.0 起卖单排在买单前提交；旧版保持计划里的先后。"""
        buy = _make_order(order_id="buy", quantity=100)
        sell = _make_order(order_id="sell", direction=OrderSide.SELL, quantity=100)
        step, brokerage = self._step(engine_version=engine_version)

        step.execute(self._ctx((buy, sell)))

        submitted = [
            call.args[0].order_id for call in brokerage.place_order.call_args_list
        ]
        assert submitted == expected

    def test_unaffordable_buy_is_resized_to_affordable_lots(self) -> None:
        """差 300 元手续费买不起 100,000 股：缩到 99,900 股后提交并记缩量。"""
        step, brokerage = self._step(
            engine_version="0.3.0",
            pre_trade_check=_CHECKS,
        )

        ctx = self._ctx((_make_order(quantity=100_000),), cash=1_000_000.0)

        step.execute(ctx)

        placed = brokerage.place_order.call_args.args[0]
        (saved,) = ctx.pre_trade_decisions
        assert placed.quantity == 99_900
        assert (saved.decision, saved.original_quantity, saved.final_quantity) == (
            "resized",
            100_000,
            99_900,
        )
        assert saved.check_sequence == ("buying_power",)

    def test_buy_below_one_lot_stays_rejected(self) -> None:
        """一手都买不起：维持资金不足的拒绝，不提交。"""
        step, brokerage = self._step(
            engine_version="0.3.0",
            pre_trade_check=_CHECKS,
        )
        ctx = self._ctx((_make_order(quantity=100),), cash=500.0)

        step.execute(ctx)

        brokerage.place_order.assert_not_called()
        (saved,) = ctx.pre_trade_decisions
        assert (saved.decision, saved.final_quantity) == ("rejected", 0)
        assert str(saved.reason).startswith("buying_power")

    def test_fee_gap_is_still_rejected_for_older_engines(self) -> None:
        """旧版口径不变：差手续费即整单拒绝。"""
        step, brokerage = self._step(
            engine_version="0.2.0",
            pre_trade_check=_CHECKS,
        )
        ctx = self._ctx((_make_order(quantity=100_000),), cash=1_000_000.0)

        step.execute(ctx)

        brokerage.place_order.assert_not_called()
        assert ctx.pre_trade_decisions[0].decision == "rejected"

    @pytest.mark.parametrize(
        ("reference", "cash", "expected"),
        [(10.0, 500_000.0, 49_900), (5.0, 520.0, 100)],
    )
    def test_any_shortfall_is_resized_not_only_the_fee_gap(
        self, reference: float, cash: float, expected: int
    ) -> None:
        """缩量不限于手续费缺口：现金只够一半就买一半，只够一手就买一手。"""
        bars = {
            IID_1: replace(
                _make_snapshot(IID_1, close=reference),
                sizing_reference=SizingReference(
                    price=reference, known_on="2026-03-01"
                ),
            )
        }
        ctx = _ctx_with_plan((_make_order(quantity=100_000),), cash=cash, bars=bars)
        step, brokerage = self._step(engine_version="0.3.0", pre_trade_check=_CHECKS)

        step.execute(ctx)

        assert brokerage.place_order.call_args.args[0].quantity == expected

    def test_resized_order_is_rechecked_by_the_later_rules(self) -> None:
        """缩量后的订单重过盘前规则：换手上限对缩量后的数量同样要成立。"""
        step, brokerage = self._step(
            engine_version="0.3.0",
            pre_trade_check=CompositePreTradeCheck(
                checks=(
                    LotSizeCheck(),
                    BuyingPowerCheck(),
                    DailyTurnoverPreCheck(max_turnover=0.10),
                )
            ),
        )
        ctx = self._ctx((_make_order(quantity=100_000),), cash=1_000_000.0)

        step.execute(ctx)

        brokerage.place_order.assert_not_called()
        (saved,) = ctx.pre_trade_decisions
        assert (saved.decision, saved.check_sequence) == (
            "rejected",
            ("daily_turnover",),
        )

    def test_order_that_only_fits_unrounded_is_not_submitted(self) -> None:
        """整手规则向上取整到 200 股后买不起的 150 股：不是整手的量不提交。"""
        step, brokerage = self._step(engine_version="0.3.0", pre_trade_check=_CHECKS)
        ctx = self._ctx((_make_order(quantity=150),), cash=1_600.0)

        step.execute(ctx)

        brokerage.place_order.assert_not_called()
        (saved,) = ctx.pre_trade_decisions
        assert (saved.decision, saved.final_quantity) == ("rejected", 0)

    def test_sale_at_an_unusable_price_funds_no_buy(self) -> None:
        """卖单的估值价不可用：不计卖出款，买单照旧因资金不足被拒。"""
        sale = replace(
            _make_order("sell", IID_1, OrderSide.SELL, quantity=10_000),
            order_type=OrderType.LIMIT,
            price=math.inf,
        )
        bars = {
            iid: replace(
                _make_snapshot(iid),
                sizing_reference=SizingReference(price=10.0, known_on="2026-03-01"),
            )
            for iid in (IID_1, IID_2)
        }
        ctx = _ctx_with_plan(
            (sale, _make_order("buy", IID_2, quantity=10_000)), cash=0.0, bars=bars
        )
        step, brokerage = self._step(engine_version="0.3.0", pre_trade_check=_CHECKS)

        step.execute(ctx)

        assert [
            call.args[0].order_id for call in brokerage.place_order.call_args_list
        ] == ["sell"]
        (rejected,) = [
            record for record in ctx.pre_trade_decisions if record.order_id == "buy"
        ]
        assert (rejected.decision, rejected.final_quantity) == ("rejected", 0)
        assert str(rejected.reason).startswith("buying_power")

    def test_cash_resize_below_the_dated_minimum_stays_rejected(self) -> None:
        """缩到买得起的量仍不足最低申报量（科创板 200 股）：按申报规则拒绝，不提交。"""
        # 科创板规则要求日历带回看的前五个交易日。
        rules = stock_rule_history(
            CashEquityListing(IID_1, "688001", "stock", "SSE", "2019-07-22", None),
            commission_rate=0.0003,
            start="2026-03-01",
            end="2026-03-01",
            trading_days=[
                "2026-02-16",
                "2026-02-17",
                "2026-02-18",
                "2026-02-19",
                "2026-02-20",
                "2026-03-01",
            ],
        )[-1]
        step, brokerage = self._step(engine_version="0.3.0", pre_trade_check=_CHECKS)
        ctx = self._ctx((_make_order(quantity=1000),), cash=1_500.0)
        ctx.rules = {IID_1: rules}

        step.execute(ctx)

        brokerage.place_order.assert_not_called()
        (saved,) = ctx.pre_trade_decisions
        assert (saved.decision, saved.reason) == (
            "rejected",
            "order_quantity_below_dated_minimum",
        )

    def test_continuous_gate_cannot_grow_a_cash_resized_order_back(self) -> None:
        """连续风控放行量超过交给它的数量：按交给它的量截住，不放大回买不起的原量。"""
        runtime = Mock()
        runtime.pre_trade.return_value = BacktestRiskDecision(
            allow=True, adjusted_order=_make_order(quantity=100_000)
        )
        brokerage = Mock()
        step = PreTradeStep(
            pre_trade_check=_CHECKS,
            brokerage=brokerage,
            fee_model=SimpleFeeModel(),
            event_bus=None,
            clock=_make_clock(),
            risk_runtime=runtime,
            engine_version="0.3.0",
        )
        ctx = self._ctx((_make_order(quantity=100_000),), cash=1_000_000.0)

        step.execute(ctx)

        assert brokerage.place_order.call_args.args[0].quantity == 99_900
        (saved,) = ctx.pre_trade_decisions
        assert (saved.decision, saved.final_quantity) == ("resized", 99_900)
