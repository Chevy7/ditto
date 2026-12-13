"""Data models for Track 1 vectorized backtest and 2D parameter plateau sweep."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
import numpy.typing as npt

from ditto_backtest._constants import TRADING_DAYS_PER_YEAR

__all__ = [
    "TRADING_DAYS_PER_YEAR",
    "ParameterAxis",
    "ParameterSweepCell",
    "ParameterSweepResult",
    "PriceMode",
    "RebalanceFreq",
    "VectorizedBacktestConfig",
    "VectorizedBacktestResult",
    "VectorizedMarketPanel",
]

# TRADING_DAYS_PER_YEAR imported from ditto_backtest._constants (244)

type PriceMode = Literal["next_open", "next_vwap", "close"]
type RebalanceFreq = Literal["daily", "weekly", "monthly"]
type FloatArray2D = npt.NDArray[np.float64]
type BoolArray2D = npt.NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class VectorizedMarketPanel:
    """Preloaded ``[T x N]`` contiguous NumPy matrices for Track 1 backtesting."""

    dates: tuple[str, ...]
    instrument_ids: tuple[int, ...]
    open: FloatArray2D
    close: FloatArray2D
    vwap: FloatArray2D
    is_suspended: BoolArray2D
    is_one_word_limit: BoolArray2D
    is_limit_up: BoolArray2D
    is_limit_down: BoolArray2D
    adv_20d: FloatArray2D
    volatility_20d: FloatArray2D

    def __post_init__(self) -> None:
        """Validate all panel matrices share shape ``(len(dates), len(ids))``."""
        t_len = len(self.dates)
        n_len = len(self.instrument_ids)
        expected = (t_len, n_len)
        for field_name in (
            "open",
            "close",
            "vwap",
            "is_suspended",
            "is_one_word_limit",
            "is_limit_up",
            "is_limit_down",
            "adv_20d",
            "volatility_20d",
        ):
            arr = getattr(self, field_name)
            if arr.shape != expected:
                msg = (
                    f"VectorizedMarketPanel.{field_name} shape {arr.shape} "
                    f"does not match expected {expected}"
                )
                raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class VectorizedBacktestConfig:
    """Execution, rebalance, cost, and impact assumptions for Track 1."""

    initial_cash: float = 1_000_000.0
    rebalance_freq: RebalanceFreq = "weekly"
    rebalance_interval_days: int | None = None
    price_mode: PriceMode = "next_open"
    top_k: int = 20
    exit_rank: int | None = None
    weight_scheme: Literal["equal", "score_weighted"] = "equal"
    commission_rate: float = 0.0003
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    is_etf: bool = False
    base_slippage_bps: float = 2.0
    impact_model: Literal["none", "square_root"] = "square_root"
    impact_y: float = 0.25
    max_adv_participation: float = 0.05
    enforce_t_plus_1: bool = True
    signal_lag: int = 1
    lot_size: int = 0


@dataclass(frozen=True, slots=True)
class VectorizedBacktestResult:
    """Compact Track 1 backtest metrics and daily NAV/return arrays."""

    dates: tuple[str, ...]
    nav: tuple[float, ...]
    daily_returns: tuple[float, ...]
    total_return: float
    annual_return: float
    annual_volatility: float
    sharpe: float
    max_drawdown: float
    calmar: float
    total_turnover: float
    total_fees: float
    total_slippage: float
    cost_drag_pct: float
    blocked_buys: int
    blocked_sells: int
    adv_capped_orders: int
    elapsed_ms: float


@dataclass(frozen=True, slots=True)
class ParameterAxis:
    """One axis of a 2D parameter robustness sweep."""

    name: str
    values: tuple[float | int, ...]


@dataclass(frozen=True, slots=True)
class ParameterSweepCell:
    """Single cell result in a 2D parameter plateau heatmap."""

    x_index: int
    y_index: int
    x_value: float | int
    y_value: float | int
    sharpe: float
    annual_return: float
    max_drawdown: float
    calmar: float
    total_turnover: float
    nav_preview: tuple[float, ...]
    daily_returns: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class ParameterSweepResult:
    """Complete 2D parameter plateau sweep output."""

    x_axis: ParameterAxis
    y_axis: ParameterAxis
    cells: tuple[ParameterSweepCell, ...]
    plateau_smoothness_score: float
    best_cell: ParameterSweepCell | None
    trial_count: int
    trial_sharpes: tuple[float, ...]
    elapsed_ms: float
