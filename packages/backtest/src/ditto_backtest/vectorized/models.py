"""Data models for Track 1 vectorized backtest and 2D parameter plateau sweep."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Literal

import numpy as np
import numpy.typing as npt

__all__ = [
    "TRADING_DAYS_PER_YEAR",
    "AllocationMethod",
    "MacroRegimeFilter",
    "ParameterAxis",
    "ParameterSweepCell",
    "ParameterSweepResult",
    "PriceMode",
    "RebalanceFreq",
    "TrailingStopMode",
    "VectorizedBacktestConfig",
    "VectorizedBacktestResult",
    "VectorizedMarketPanel",
]

# A-share annual trading days convention (local-176 / ADR 0021).
TRADING_DAYS_PER_YEAR: Final[int] = 244

type PriceMode = Literal["next_open", "next_vwap", "close"]
type RebalanceFreq = Literal["daily", "weekly", "monthly"]
type AllocationMethod = Literal[
    "equal_weight",
    "inverse_vol",
    "score_weight",
    "risk_parity",
    "cvxpy_turnover_penalized",
    "cvxpy_cvar",
    "cvxpy_risk_parity",
]
type MacroRegimeFilter = Literal["none", "risk_on_only", "defensive_cash"]
type TrailingStopMode = Literal["none", "hwm_pct", "atr_multiple"]
type FloatArray1D = npt.NDArray[np.float64]
type FloatArray2D = npt.NDArray[np.float64]
type BoolArray1D = npt.NDArray[np.bool_]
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
    breadth_ratio: FloatArray1D | None = None
    pre_window_index_close: FloatArray1D | None = None
    high: FloatArray2D | None = None
    low: FloatArray2D | None = None
    atr_20: FloatArray2D | None = None
    industries: tuple[str, ...] | None = None
    industries_by_date: tuple[tuple[str, ...], ...] | None = None
    is_etf_mask: BoolArray1D | None = None
    t_plus_1_mask: BoolArray1D | None = None
    benchmark_close: FloatArray1D | None = None
    is_macro_risk_off: BoolArray1D | None = None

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
        for opt_2d in ("high", "low", "atr_20"):
            arr = getattr(self, opt_2d)
            if arr is not None and arr.shape != expected:
                msg = (
                    f"VectorizedMarketPanel.{opt_2d} shape {arr.shape} "
                    f"does not match expected {expected}"
                )
                raise ValueError(msg)
        if self.breadth_ratio is not None and self.breadth_ratio.shape != (t_len,):
            msg = (
                f"VectorizedMarketPanel.breadth_ratio shape {self.breadth_ratio.shape} "
                f"does not match expected {(t_len,)}"
            )
            raise ValueError(msg)
        self._validate_industries(t_len=t_len, n_len=n_len)
        if self.is_etf_mask is not None and self.is_etf_mask.shape != (n_len,):
            msg = (
                f"VectorizedMarketPanel.is_etf_mask shape {self.is_etf_mask.shape} "
                f"does not match expected {(n_len,)}"
            )
            raise ValueError(msg)
        if self.t_plus_1_mask is not None and self.t_plus_1_mask.shape != (n_len,):
            msg = (
                f"VectorizedMarketPanel.t_plus_1_mask shape {self.t_plus_1_mask.shape} "
                f"does not match expected {(n_len,)}"
            )
            raise ValueError(msg)
        if self.benchmark_close is not None and self.benchmark_close.shape != (t_len,):
            msg = (
                "VectorizedMarketPanel.benchmark_close shape "
                f"{self.benchmark_close.shape} does not match expected {(t_len,)}"
            )
            raise ValueError(msg)
        if self.is_macro_risk_off is not None and self.is_macro_risk_off.shape != (
            t_len,
        ):
            msg = (
                "VectorizedMarketPanel.is_macro_risk_off shape "
                f"{self.is_macro_risk_off.shape} does not match expected {(t_len,)}"
            )
            raise ValueError(msg)

    def _validate_industries(self, *, t_len: int, n_len: int) -> None:
        if self.industries is not None and len(self.industries) != n_len:
            msg = (
                f"VectorizedMarketPanel.industries length {len(self.industries)} "
                f"does not match expected {n_len}"
            )
            raise ValueError(msg)
        if self.industries_by_date is None:
            return
        if len(self.industries_by_date) != t_len:
            msg = (
                "VectorizedMarketPanel.industries_by_date length "
                f"{len(self.industries_by_date)} does not match expected {t_len}"
            )
            raise ValueError(msg)
        for row_inds in self.industries_by_date:
            if len(row_inds) != n_len:
                msg = (
                    "VectorizedMarketPanel.industries_by_date row length "
                    f"{len(row_inds)} does not match expected {n_len}"
                )
                raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class VectorizedBacktestConfig:
    """Execution, rebalance, Block 3/4 overlays, cost, and impact assumptions."""

    initial_cash: float = 1_000_000.0
    rebalance_freq: RebalanceFreq = "weekly"
    rebalance_interval_days: int | None = None
    rebalance_weekday_offset: int | None = None
    price_mode: PriceMode = "next_open"
    top_k: int = 20
    exit_rank: int | None = None
    weight_scheme: Literal["equal", "score_weighted"] = "equal"
    allocation_method: AllocationMethod | None = None
    cash_target: float = 0.0
    max_single_weight: float = 1.0
    min_weight: float = 0.0
    turnover_penalty_lambda: float | None = None
    max_industry_weight: float | None = None
    macro_regime_filter: MacroRegimeFilter = "none"
    breadth_min_ratio: float | None = None
    april_small_cap_empty: bool = False
    benchmark_ma_window: int | None = None
    trailing_stop_rate: float | None = None
    trailing_stop_mode: TrailingStopMode = "none"
    trailing_stop_value: float | None = None
    target_vol_annual: float | None = None
    defensive_asset_instrument_id: int | None = None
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
    cost_drag_rate: float
    blocked_buys: int
    blocked_sells: int
    adv_capped_orders: int
    elapsed_ms: float
    single_weight_cap_clips: int = 0
    min_weight_drops: int = 0
    breadth_de_risk_days: int = 0
    april_empty_days: int = 0
    benchmark_ma_off_days: int = 0
    macro_defensive_days: int = 0
    trailing_stop_exits: int = 0
    vol_target_de_risk_days: int = 0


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
