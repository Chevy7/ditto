"""BuyingPowerCheck 单元测试。"""

from __future__ import annotations

from dataclasses import replace
from types import MappingProxyType
from unittest.mock import MagicMock

import pytest
from ditto_execution.orders.ids import ClientOrderId
from ditto_execution.orders.model import Order
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide, OrderType
from ditto_kernel.trading import MarketSnapshot, SizingPriceField, SizingReference
from ditto_portfolio.accounting import AccountView, BuyingPowerModel, CashBook
from ditto_risk.pre_trade import BuyingPowerCheck, Decision, PreTradeContext

IID = InstrumentId(1)

ORDER = Order(
    client_id=ClientOrderId("o1"),
    instrument_id=IID,
    order_type=OrderType.MARKET,
    direction=OrderSide.BUY,
    quantity=100,
)
ORDER_10K: Order = replace(ORDER, quantity=10_000)


def _ctx(
    buying_power: float = 10_000.0,
    *,
    close: float = 10.0,
    sizing_reference: SizingReference | None = None,
    sizing_price_field: SizingPriceField = "close",
) -> PreTradeContext:
    bp = MagicMock(spec=BuyingPowerModel)
    bp.available_buying_power.return_value = buying_power
    account_view = AccountView(
        positions=MappingProxyType({}),
        cash=CashBook(available=50_000.0, settled=50_000.0, frozen=0.0),
        total_value=100_000.0,
        nav=100_000.0,
        exposure=0.0,
    )
    return PreTradeContext(
        account_view=account_view,
        rules={},
        market_snapshots={
            IID: MarketSnapshot(
                trade_date="2026-01-02",
                instrument_id=IID,
                open=10.0,
                high=10.0,
                low=10.0,
                close=close,
                prev_close=10.0,
                volume=1_000_000.0,
                amount=10_000_000.0,
                sizing_reference=sizing_reference,
            ),
        },
        buying_power_model=bp,
        sizing_price_field=sizing_price_field,
    )


class TestBuyingPowerCheck:
    def setup_method(self) -> None:
        self.check = BuyingPowerCheck()

    def test_sell_accepted(self) -> None:
        """卖出不需要购买力，始终通过。"""
        order = Order(
            client_id=ClientOrderId("o1"),
            instrument_id=IID,
            order_type=OrderType.MARKET,
            direction=OrderSide.SELL,
            quantity=100,
        )
        result = self.check.check_order(order, _ctx())
        assert result.decision == Decision.ACCEPT

    def test_sufficient_power(self) -> None:
        """购买力充足时通过。"""
        # cost = 100 * 10 = 1000, buying_power = 10000
        result = self.check.check_order(ORDER, _ctx(buying_power=10_000.0))
        assert result.decision == Decision.ACCEPT

    def test_insufficient_power(self) -> None:
        """购买力不足时拒绝。"""
        # cost = 100 * 10 = 1000, buying_power = 500
        result = self.check.check_order(ORDER, _ctx(buying_power=500.0))
        assert result.decision == Decision.REJECT
        assert result.reason is not None
        assert "buying_power" in result.reason

    def test_exact_power(self) -> None:
        """购买力恰好等于成本时通过。"""
        result = self.check.check_order(ORDER, _ctx(buying_power=1000.0))
        assert result.decision == Decision.ACCEPT


@pytest.mark.pit
class TestBuyingPowerSizingPrice:
    """盘前资金校验的估值价：与计划器同一个提交前可见的参考价。"""

    _REFERENCE = SizingReference(price=10.0, known_on="2026-01-02")

    @pytest.mark.parametrize("execution_close", [9.5, 10.5])
    def test_reference_does_not_see_the_execution_close(
        self, execution_close: float
    ) -> None:
        """10,000 股按参考价 10 元需 100,000 元，恰好够；执行日收盘不参与。"""
        result = BuyingPowerCheck().check_order(
            ORDER_10K,
            _ctx(
                buying_power=100_000.0,
                close=execution_close,
                sizing_reference=self._REFERENCE,
                sizing_price_field="sizing_reference",
            ),
        )
        assert result.decision == Decision.ACCEPT

    def test_close_remains_the_default(self) -> None:
        """引擎 0.1.0 的行为不变：按执行日收盘 10.5 元需 105,000 元，拒单。"""
        result = BuyingPowerCheck().check_order(
            ORDER_10K,
            _ctx(buying_power=100_000.0, close=10.5),
        )
        assert result.decision == Decision.REJECT
        assert result.triggered_checks == ("buying_power",)

    def test_missing_reference_is_not_free(self) -> None:
        """没有事前参考价时无从估值，不按零成本放行。"""
        result = BuyingPowerCheck().check_order(
            ORDER_10K,
            _ctx(buying_power=100_000.0, sizing_price_field="sizing_reference"),
        )
        assert result.decision == Decision.REJECT
        assert result.triggered_checks == ("buying_power",)
