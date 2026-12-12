"""
FillModel — 成交模型协议 + 简单实现 + A 股实现 (含成交价模式、一字板与 ADV 上限).

Phase 3 升级 (R6 三层分离签名):
  try_fill(order, market, definition, trading_rule) -> FillOutcome
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ditto_execution.fills import Filled, FillOutcome, NoFill
from ditto_execution.orders.model import Order as _Order
from ditto_execution.reality.order import order_rule_rejection
from ditto_kernel.order import OrderSide as _OrderSide
from ditto_kernel.order import OrderType as _OrderType
from ditto_kernel.trading import InstrumentDefinition as _InstrumentDefinition
from ditto_kernel.trading import MarketSnapshot as _MarketSnapshot
from ditto_kernel.trading import TradingRuleSet as _TradingRuleSet
from ditto_portfolio.accounting import FillEvent as _FillEvent

from ditto_backtest.simulation.slippage import (
    ExecutionPriceMode,
    resolve_execution_price,
)

__all__ = [
    "AShareFillModel",
    "ClosingAuctionFillModel",
    "FillModel",
    "SimpleFillModel",
]


class FillModel(Protocol):
    """成交模型协议 -- 接收订单和市场数据，返回成交结果。"""

    def try_fill(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
        trading_rule: _TradingRuleSet,
    ) -> FillOutcome:
        """尝试成交。"""
        ...


class SimpleFillModel:
    """简单成交模型 — fallback + 测试用."""

    def __init__(self, *, price_mode: ExecutionPriceMode = "close") -> None:
        self._price_mode: ExecutionPriceMode = price_mode

    def try_fill(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
        trading_rule: _TradingRuleSet,
    ) -> FillOutcome:
        """尝试成交。"""
        exec_price = resolve_execution_price(market, self._price_mode)
        if definition.board_segment == "beijing" and (
            reason := order_rule_rejection(
                order,
                trading_rule,
                board=definition.board_segment,
                reference_price=exec_price,
            )
        ):
            return NoFill(reason=reason, can_retry=False)
        if order.order_type in (_OrderType.MARKET, _OrderType.LIMIT):
            return _fill_market_or_limit(
                order,
                market,
                definition=definition,
                price_mode=self._price_mode,
            )
        return NoFill(reason="unsupported_order_type", can_retry=False)


@dataclass(frozen=True)
class ClosingAuctionFillModel:
    """收盘集合竞价成交模型."""

    participation_rate_threshold: float = 0.05

    def try_fill(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
        trading_rule: _TradingRuleSet,
    ) -> FillOutcome:
        """尝试收盘集合竞价成交。"""
        del definition, trading_rule
        avg_vol = market.avg_volume_20d

        if avg_vol is None or avg_vol <= 0:
            return _make_filled(order, market.close)

        max_acceptable = avg_vol * self.participation_rate_threshold
        if order.quantity <= max_acceptable:
            return _make_filled(order, market.close)

        filled_qty = max(0, int(order.quantity * max_acceptable / order.quantity))
        if filled_qty == 0:
            return NoFill(reason="insufficient_auction", can_retry=False)

        return _make_filled(order, market.close, filled_qty=filled_qty)


class AShareFillModel:
    """
    A 股完整成交模型 — 涨跌停/一字板/停牌/成交价模式/ADV 参与率上限/集合竞价.

    支持 ``close`` / ``next_open`` / ``next_vwap`` 三种市价单执行口径,
    显式区分一字涨跌停与盘中涨跌停, 并支持按日均成交额 ``ADV_20d`` 参与率上限截断
    (主板 100 股取整、科创板 200 股最低手数约束)。
    """

    def __init__(
        self,
        auction_model: ClosingAuctionFillModel | None = None,
        participation_rate: float = 0.0,
        *,
        price_mode: ExecutionPriceMode = "close",
        max_adv_participation: float = 0.0,
    ) -> None:
        self._auction = auction_model or ClosingAuctionFillModel()
        self._participation_rate = participation_rate
        self._price_mode: ExecutionPriceMode = price_mode
        self._max_adv_participation = max(0.0, max_adv_participation)

    @property
    def participation_rate(self) -> float:
        """连续竞价日成交量参与率; 0 表示不限流。"""
        return self._participation_rate

    @property
    def price_mode(self) -> ExecutionPriceMode:
        """市价单执行价格模式: close / next_open / next_vwap。"""
        return self._price_mode

    @property
    def max_adv_participation(self) -> float:
        """单日最大 ADV_20d 成交额参与率上限; 0 表示不限流。"""
        return self._max_adv_participation

    def try_fill(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
        trading_rule: _TradingRuleSet,
    ) -> FillOutcome:
        """A 股规则矩阵成交。"""
        outcome = self._evaluate(order, market, definition, trading_rule)
        if outcome is not None:
            return outcome
        return NoFill(reason="unsupported_order_type", can_retry=False)

    def _evaluate(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
        trading_rule: _TradingRuleSet,
    ) -> FillOutcome | None:
        exec_price = resolve_execution_price(market, self._price_mode)
        if reason := order_rule_rejection(
            order,
            trading_rule,
            board=definition.board_segment,
            reference_price=exec_price,
        ):
            return NoFill(reason=reason, can_retry=False)

        if market.is_suspended or market.volume <= 0:
            return NoFill(
                reason="suspended" if market.is_suspended else "zero_volume",
                can_retry=True,
            )

        limit_reject = _check_price_limit_rejection(
            order=order,
            market=market,
            exec_price=exec_price,
        )
        if limit_reject is not None:
            return limit_reject

        if order.order_type == _OrderType.MARKET_ON_CLOSE:
            return self._auction.try_fill(order, market, definition, trading_rule)

        if order.order_type in (_OrderType.MARKET, _OrderType.LIMIT):
            return _fill_market_or_limit(
                order,
                market,
                definition=definition,
                participation_rate=self._participation_rate,
                price_mode=self._price_mode,
                max_adv_participation=self._max_adv_participation,
            )
        return None


def _is_one_word_bar(market: _MarketSnapshot) -> bool:
    if market.is_one_word_limit:
        return True
    return (
        math.isfinite(market.high)
        and math.isfinite(market.low)
        and market.high > 0
        and math.isclose(market.high, market.low, rel_tol=1e-9, abs_tol=1e-9)
        and (
            (market.limit_up is not None and market.close >= market.limit_up)
            or (market.limit_down is not None and market.close <= market.limit_down)
        )
    )


def _check_price_limit_rejection(
    *,
    order: _Order,
    market: _MarketSnapshot,
    exec_price: float,
) -> NoFill | None:
    """Check one-word limit first (blocks all modes), then execution-price limit."""
    one_word = _is_one_word_bar(market)
    if one_word:
        if (
            market.limit_up is not None
            and market.close >= market.limit_up
            and order.direction == _OrderSide.BUY
        ):
            return NoFill(reason="one_word_limit_up_no_buy", can_retry=True)
        if (
            market.limit_down is not None
            and market.close <= market.limit_down
            and order.direction == _OrderSide.SELL
        ):
            return NoFill(reason="one_word_limit_down_no_sell", can_retry=True)

    at_limit_up = market.limit_up is not None and exec_price >= market.limit_up
    at_limit_down = market.limit_down is not None and exec_price <= market.limit_down
    if at_limit_up and order.direction == _OrderSide.BUY:
        return NoFill(reason="limit_up_no_buy", can_retry=True)
    if at_limit_down and order.direction == _OrderSide.SELL:
        return NoFill(reason="limit_down_no_sell", can_retry=True)
    return None


def _fill_market_or_limit(
    order: _Order,
    market: _MarketSnapshot,
    *,
    definition: _InstrumentDefinition | None = None,
    participation_rate: float = 0.0,
    price_mode: ExecutionPriceMode = "close",
    max_adv_participation: float = 0.0,
) -> FillOutcome:
    """MARKET / LIMIT 通用成交逻辑。"""
    if order.order_type == _OrderType.MARKET:
        fill_price = resolve_execution_price(market, price_mode)
        return _make_volume_checked_filled(
            order,
            market,
            fill_price,
            definition=definition,
            participation_rate=participation_rate,
            max_adv_participation=max_adv_participation,
        )

    limit_price = order.price
    if limit_price is None or not (market.low <= limit_price <= market.high):
        return NoFill(reason="price_out_of_range", can_retry=False)
    return _make_volume_checked_filled(
        order,
        market,
        limit_price,
        definition=definition,
        participation_rate=participation_rate,
        max_adv_participation=max_adv_participation,
    )


def _round_down_to_board_lot(
    qty: int,
    definition: _InstrumentDefinition | None,
    *,
    is_buy: bool,
) -> int:
    if qty <= 0 or definition is None:
        return max(0, qty)
    if definition.board_segment == "star":
        min_star_lot = 200
        if is_buy and qty < min_star_lot:
            return 0
        return qty
    lot = max(1, definition.lot_size)
    if is_buy or qty >= lot:
        return (qty // lot) * lot
    return qty


def _make_volume_checked_filled(
    order: _Order,
    market: _MarketSnapshot,
    fill_price: float,
    *,
    definition: _InstrumentDefinition | None = None,
    participation_rate: float = 0.0,
    max_adv_participation: float = 0.0,
) -> FillOutcome:
    filled_qty = _volume_limited_quantity(
        order.quantity,
        market.volume,
        participation_rate,
    )
    if max_adv_participation > 0.0 and fill_price > 0.0:
        adv = 0.0
        if (
            market.adv_20d is not None
            and math.isfinite(market.adv_20d)
            and market.adv_20d > 0
        ):
            adv = market.adv_20d
        elif market.avg_volume_20d is not None and market.avg_volume_20d > 0:
            adv = market.avg_volume_20d * fill_price
        if adv > 0.0:
            raw_cap = int((adv * max_adv_participation) / fill_price)
            lot_cap = _round_down_to_board_lot(
                raw_cap,
                definition,
                is_buy=order.direction == _OrderSide.BUY,
            )
            if lot_cap < filled_qty:
                filled_qty = lot_cap
                if filled_qty <= 0:
                    return NoFill(reason="adv_participation_cap", can_retry=True)

    if filled_qty <= 0:
        return NoFill(reason="volume_constraint", can_retry=True)
    return _make_filled(order, fill_price, filled_qty=filled_qty)


def _volume_limited_quantity(
    order_quantity: int,
    volume: float,
    participation_rate: float,
) -> int:
    if participation_rate <= 0:
        return order_quantity
    capped_quantity = int(max(0.0, volume) * participation_rate)
    return min(order_quantity, capped_quantity)


def _make_filled(
    order: _Order,
    fill_price: float,
    filled_qty: int | None = None,
) -> Filled:
    """构造 Filled 占位 -- FillEvent 字段由 Brokerage 补全。"""
    qty = filled_qty if filled_qty is not None else order.quantity
    fill_event = _FillEvent(
        fill_id="",
        order_id=order.order_id,
        instrument_id=order.instrument_id,
        direction=order.direction,
        filled_quantity=qty,
        fill_price=fill_price,
        fee=0.0,
        slippage=0.0,
        event_time=datetime.min,
        cumulative_quantity=0,
        leaves_quantity=order.quantity - qty,
    )
    return Filled(fill_event=fill_event)
