"""LotSizeCheck 单元测试。"""

from __future__ import annotations

from types import MappingProxyType
from unittest.mock import MagicMock

from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.model import Order
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_MIN_COMMISSION,
    FeeSchedule,
    InstrumentDefinition,
    InstrumentRules,
    MarketSnapshot,
    TradingRuleSet,
)
from ditto_portfolio.accounting import AccountView, BuyingPowerModel, CashBook
from ditto_risk.pre_trade import Decision, LotSizeCheck, PreTradeContext

IID = InstrumentId(1)


def _rules(lot_size: int = 100) -> InstrumentRules:
    return (
        InstrumentDefinition(
            instrument_id=IID,
            asset_class="etf",
            exchange="XSHG",
            currency="CNY",
            tick_size=0.001,
            lot_size=lot_size,
            multiplier=1.0,
            board_segment="main",
            lifecycle_state="normal",
        ),
        TradingRuleSet(
            instrument_id=IID,
            as_of_date="2026-01-02",
            settlement_cycle=1,
            fund_settlement_cycle=1,
            price_limit_pct=0.10,
            order_types_supported=("market",),
            call_auction_sessions=("open",),
        ),
        FeeSchedule(
            instrument_id=IID,
            as_of_date="2026-01-02",
            commission_rate=DEFAULT_COMMISSION_RATE,
            min_commission=DEFAULT_MIN_COMMISSION,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
        ),
    )


def _ctx(rules: dict[InstrumentId, InstrumentRules] | None = None) -> PreTradeContext:
    return PreTradeContext(
        account_view=AccountView(
            positions=MappingProxyType({}),
            cash=CashBook(available=50_000.0, settled=50_000.0, frozen=0.0),
            total_value=100_000.0,
            nav=100_000.0,
            exposure=0.0,
        ),
        rules=rules or {IID: _rules(lot_size=100)},
        market_snapshots={
            IID: MarketSnapshot(
                trade_date="2026-01-02",
                instrument_id=IID,
                open=10.0,
                high=10.0,
                low=10.0,
                close=10.0,
                prev_close=10.0,
                volume=1_000_000.0,
                amount=10_000_000.0,
            ),
        },
        buying_power_model=MagicMock(spec=BuyingPowerModel),
    )


def _order(direction: OrderSide, quantity: int = 100) -> Order:
    return Order(
        client_id=ClientOrderId("o1"),
        instrument_id=IID,
        order_type=OrderType.MARKET,
        direction=direction,
        quantity=quantity,
    )


class TestLotSizeCheck:
    def setup_method(self) -> None:
        self.check = LotSizeCheck()

    def test_sell_accepted(self) -> None:
        """卖出始终通过。"""
        result = self.check.check_order(_order(OrderSide.SELL), _ctx())
        assert result.decision == Decision.ACCEPT

    def test_zero_lot_size_accepted(self) -> None:
        """lot_size <= 0 时直接通过。"""
        result = self.check.check_order(
            _order(OrderSide.BUY, quantity=50),
            _ctx(rules={IID: _rules(lot_size=0)}),
        )
        assert result.decision == Decision.ACCEPT

    def test_valid_lot_multiple(self) -> None:
        """数量是 lot_size 整数倍时通过。"""
        result = self.check.check_order(
            _order(OrderSide.BUY, quantity=200),
            _ctx(),
        )
        assert result.decision == Decision.ACCEPT

    def test_invalid_lot_resized(self) -> None:
        """数量不是 lot_size 整数倍时 RESIZE。"""
        result = self.check.check_order(
            _order(OrderSide.BUY, quantity=150),
            _ctx(rules={IID: _rules(lot_size=100)}),
        )
        assert result.decision == Decision.RESIZE
        assert result.resized_quantity == 200

    def test_resize_rounds_up(self) -> None:
        """RESIZE 向上取整到下一个 lot_size 整数倍。"""
        result = self.check.check_order(
            _order(OrderSide.BUY, quantity=1),
            _ctx(rules={IID: _rules(lot_size=100)}),
        )
        assert result.decision == Decision.RESIZE
        assert result.resized_quantity == 100

    def test_star_below_200_resized_and_201_accepted(self) -> None:
        """STAR 规则 (200+1): <200 拦截修正至 200, 201 合法通过。"""
        base_def, base_rule, base_fee = _rules(lot_size=1)
        from dataclasses import replace

        star_rules = (
            replace(base_def, board_segment="star", lot_size=1),
            replace(base_rule, min_order_quantity=200),
            base_fee,
        )
        below = self.check.check_order(
            _order(OrderSide.BUY, quantity=199),
            _ctx(rules={IID: star_rules}),
        )
        assert below.decision == Decision.RESIZE
        assert below.resized_quantity == 200

        ok = self.check.check_order(
            _order(OrderSide.BUY, quantity=201),
            _ctx(rules={IID: star_rules}),
        )
        assert ok.decision == Decision.ACCEPT

    def test_zero_quantity_resized_to_lot(self) -> None:
        """数量为 0 时 resize 到 lot_size。"""
        result = self.check.check_order(
            _order(OrderSide.BUY, quantity=0),
            _ctx(rules={IID: _rules(lot_size=100)}),
        )
        assert result.decision == Decision.RESIZE
        assert result.resized_quantity == 100

    def test_bse_below_100_resized_and_101_accepted(self) -> None:
        """北交所规则 (100+1): <100 拦截修正至 100, 101 合法通过。"""
        base_def, base_rule, base_fee = _rules(lot_size=1)
        from dataclasses import replace

        bse_rules = (
            replace(base_def, board_segment="bse", lot_size=1),
            replace(base_rule, min_order_quantity=100),
            base_fee,
        )
        below = self.check.check_order(
            _order(OrderSide.BUY, quantity=99),
            _ctx(rules={IID: bse_rules}),
        )
        assert below.decision == Decision.RESIZE
        assert below.resized_quantity == 100

        ok = self.check.check_order(
            _order(OrderSide.BUY, quantity=101),
            _ctx(rules={IID: bse_rules}),
        )
        assert ok.decision == Decision.ACCEPT
