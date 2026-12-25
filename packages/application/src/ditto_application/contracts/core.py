"""
App Command Contracts — 跨 CQRS 子模块共享的 Command DTO.

process 和 command 子模块都需要的 Command DTO 统一定义于此，
避免 process → command 的循环依赖。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

import polars as pl
from ditto_kernel.strategy import ImpactModel
from ditto_kernel.trading import (
    DEFAULT_COMMISSION_RATE,
    DEFAULT_MIN_COMMISSION,
    DEFAULT_SLIPPAGE_BPS,
)

REGIME_DEFAULT_LOOKBACK = 60
"""Regime detection minimum lookback days (MomentumIndicator, ts_mean, ts_std)."""

BACKTEST_DATA_BASELINE = "2013-01-01"
"""数据基线(票 local-043): 2013 段纯 lookback、交易基线 2014 起, 窗口起点不得更早."""


@dataclass(frozen=True)
class IngestDateCommand:
    """单日入库命令."""

    dataset: str
    trade_date: date
    force: bool = False


@dataclass(frozen=True)
class CheckDataQualityCommand:
    """数据质量检查命令."""

    df: pl.DataFrame
    dataset: str
    context: dict[str, Any] | None = None


_DEFAULT_STAMP_DUTY_RATE: float = 0.001
"""默认印花税税率(卖出千一) — A 股股票标准."""


@dataclass(frozen=True)
class CostConfig:
    """
    成本模型配置 — A 股标准费率默认值.

    默认值来源于 ditto_kernel.trading 常量（commission_rate, commission_min,
    slippage_bps）及 A 股标准费率（stamp_duty_rate）。
    """

    commission_rate: float = DEFAULT_COMMISSION_RATE
    commission_min: float = DEFAULT_MIN_COMMISSION
    stamp_duty_rate: float = _DEFAULT_STAMP_DUTY_RATE
    slippage_bps: float = DEFAULT_SLIPPAGE_BPS
    impact_model: ImpactModel = ImpactModel.NONE
    impact_y: float | None = None
    max_adv_participation: float | None = None
    price_mode: Literal["close", "next_open", "next_vwap"] | None = None


__all__ = [
    "BACKTEST_DATA_BASELINE",
    "REGIME_DEFAULT_LOOKBACK",
    "CheckDataQualityCommand",
    "CostConfig",
    "IngestDateCommand",
]
