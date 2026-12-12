"""
SlippageModel — 滑点模型协议 + 固定基点 + 成交额占比 + 校准平方根冲击模型.

Phase 3 升级 (R6 三层分离签名):
  estimate(order, market, definition) -> float
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal, Protocol

from ditto_execution.orders.model import Order as _Order
from ditto_kernel.order import OrderSide as _OrderSide
from ditto_kernel.trading import InstrumentDefinition as _InstrumentDefinition
from ditto_kernel.trading import MarketSnapshot as _MarketSnapshot

__all__ = [
    "ExecutionPriceMode",
    "FixedBpsSlippage",
    "SlippageModel",
    "SquareRootImpactSlippage",
    "VolumeShareSlippage",
    "resolve_execution_price",
]

type ExecutionPriceMode = Literal["close", "next_open", "next_vwap"]

_BPS_DIVISOR = 10_000.0


def resolve_execution_price(
    market: _MarketSnapshot,
    price_mode: ExecutionPriceMode = "close",
) -> float:
    """Resolve base execution price for close / next_open / next_vwap modes."""
    if price_mode == "next_open":
        if math.isfinite(market.open) and market.open > 0:
            return market.open
        return market.close
    if price_mode == "next_vwap":
        candidate: float | None = None
        if market.vwap is not None and math.isfinite(market.vwap) and market.vwap > 0:
            candidate = market.vwap
        elif (
            math.isfinite(market.amount)
            and math.isfinite(market.volume)
            and market.volume > 0
            and market.amount > 0
        ):
            candidate = market.amount / market.volume
        if candidate is not None and math.isfinite(candidate) and candidate > 0:
            if (
                math.isfinite(market.low)
                and math.isfinite(market.high)
                and market.low > 0
                and market.low <= market.high
            ):
                return max(market.low, min(market.high, candidate))
            return candidate
        return market.close
    return market.close


class SlippageModel(Protocol):
    """滑点模型协议。"""

    def estimate(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
    ) -> float:
        """估算滑点金额 (含符号)。BUY 为正, SELL 为负。"""
        ...


@dataclass(frozen=True)
class FixedBpsSlippage:
    """固定基点滑点: ``slippage = exec_price * bps / 10_000``."""

    bps: float = 2.0
    price_mode: ExecutionPriceMode = "close"

    def estimate(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
    ) -> float:
        """估算滑点金额 (含符号)。"""
        del definition
        exec_price = resolve_execution_price(market, self.price_mode)
        amount = exec_price * self.bps / _BPS_DIVISOR
        if order.direction == _OrderSide.BUY:
            return amount
        return -amount


@dataclass(frozen=True)
class VolumeShareSlippage:
    """按成交额占比递增的滑点模型 (支持 adv_20d 或 avg_volume_20d * price)."""

    base_bps: float = 2.0
    impact_factor: float = 0.5
    price_mode: ExecutionPriceMode = "close"

    def estimate(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
    ) -> float:
        """估算滑点金额 (含符号)。"""
        del definition
        exec_price = resolve_execution_price(market, self.price_mode)
        trade_amount = abs(exec_price * order.quantity)

        avg_daily_amount = 0.0
        if (
            market.adv_20d is not None
            and math.isfinite(market.adv_20d)
            and market.adv_20d > 0
        ):
            avg_daily_amount = market.adv_20d
        elif market.avg_volume_20d is not None and market.avg_volume_20d > 0:
            avg_daily_amount = market.avg_volume_20d * exec_price

        if avg_daily_amount > 0:
            share = trade_amount / avg_daily_amount
            bps = self.base_bps + self.impact_factor * share
        else:
            bps = self.base_bps

        amount = exec_price * bps / _BPS_DIVISOR
        if order.direction == _OrderSide.BUY:
            return amount
        return -amount


@dataclass(frozen=True)
class SquareRootImpactSlippage:
    """
    校准后的平方根市场冲击滑点模型 (ADR 0009 / ADR 0021).

    ``slippage_bps = base_bps + Y * sigma_20d_bps * sqrt(Q_amount / ADV_20d)``
    ``slippage_amount = exec_price * slippage_bps / 10_000``
    """

    base_bps: float = 2.0
    impact_y: float = 0.25
    price_mode: ExecutionPriceMode = "close"
    default_volatility_20d: float = 0.02

    def estimate(
        self,
        order: _Order,
        market: _MarketSnapshot,
        definition: _InstrumentDefinition,
    ) -> float:
        """估算平方根市场冲击滑点金额 (含符号)。"""
        del definition
        exec_price = resolve_execution_price(market, self.price_mode)
        if not math.isfinite(exec_price) or exec_price <= 0:
            return 0.0

        order_amount = abs(exec_price * order.quantity)
        adv = 0.0
        if (
            market.adv_20d is not None
            and math.isfinite(market.adv_20d)
            and market.adv_20d > 0
        ):
            adv = market.adv_20d
        elif market.avg_volume_20d is not None and market.avg_volume_20d > 0:
            adv = market.avg_volume_20d * exec_price

        vol_20d = (
            market.volatility_20d
            if (
                market.volatility_20d is not None
                and math.isfinite(market.volatility_20d)
                and market.volatility_20d > 0
            )
            else self.default_volatility_20d
        )
        sigma_bps = vol_20d * _BPS_DIVISOR

        if adv > 0 and order_amount > 0 and self.impact_y > 0:
            bps = self.base_bps + self.impact_y * sigma_bps * math.sqrt(
                order_amount / adv
            )
        else:
            bps = self.base_bps

        amount = exec_price * bps / _BPS_DIVISOR
        if order.direction == _OrderSide.BUY:
            return amount
        return -amount
