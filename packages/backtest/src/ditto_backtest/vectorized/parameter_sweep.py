"""2D parameter plateau heatmap over Track 1 vectorized engine (<5s for 5x5)."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import replace

import numpy as np
import numpy.typing as npt

from ditto_backtest.vectorized.engine import VectorizedBacktestEngine
from ditto_backtest.vectorized.models import (
    ParameterAxis,
    ParameterSweepCell,
    ParameterSweepResult,
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)

__all__ = [
    "CONFIG_SWEEP_KEYS",
    "apply_named_param",
    "run_parameter_sweep_2d",
]

CONFIG_SWEEP_KEYS = frozenset(
    {
        "top_k",
        "rebalance_interval_days",
        "rebalance_days",
        "max_adv_participation",
        "base_slippage_bps",
        "impact_y",
    }
)

type FloatArray2D = npt.NDArray[np.float64]
type CellSpecFactory = Callable[
    [float | int, float | int, VectorizedBacktestConfig],
    tuple[VectorizedBacktestConfig, FloatArray2D | None],
]

_MAX_PREVIEW_POINTS = 60
_ZERO_TOL = 1e-12


def _downsample_nav(
    nav: tuple[float, ...], max_points: int = _MAX_PREVIEW_POINTS
) -> tuple[float, ...]:
    if len(nav) <= max_points:
        return nav
    idx = np.linspace(0, len(nav) - 1, num=max_points, dtype=np.intp)
    return tuple(nav[int(i)] for i in idx)


def _compute_plateau_smoothness(
    sharpe_grid: npt.NDArray[np.float64],
) -> float:
    """Measure neighborhood stability in [0, 1] (1 = plateau, 0 = isolated spike)."""
    rows, cols = sharpe_grid.shape
    if rows == 0 or cols == 0:
        return 0.0
    finite = sharpe_grid[np.isfinite(sharpe_grid)]
    if finite.size <= 1:
        return 1.0
    spread = float(np.max(finite) - np.min(finite))
    if spread <= _ZERO_TOL:
        return 1.0

    diffs: list[float] = []
    for r in range(rows):
        for c in range(cols):
            val = float(sharpe_grid[r, c])
            if not math.isfinite(val):
                continue
            if r + 1 < rows and math.isfinite(float(sharpe_grid[r + 1, c])):
                diffs.append(abs(val - float(sharpe_grid[r + 1, c])))
            if c + 1 < cols and math.isfinite(float(sharpe_grid[r, c + 1])):
                diffs.append(abs(val - float(sharpe_grid[r, c + 1])))
    if not diffs:
        return 1.0
    mean_grad = float(np.mean(diffs))
    return float(max(0.0, min(1.0, 1.0 - mean_grad / spread)))


def apply_named_param(
    config: VectorizedBacktestConfig,
    name: str,
    value: float | int,
) -> VectorizedBacktestConfig:
    """Apply a supported scalar sweep axis override to ``VectorizedBacktestConfig``."""
    if name == "top_k":
        return replace(config, top_k=max(1, int(value)))
    if name in {"rebalance_interval_days", "rebalance_days"}:
        return replace(config, rebalance_interval_days=max(1, int(value)))
    if name == "max_adv_participation":
        return replace(config, max_adv_participation=max(0.0, float(value)))
    if name == "base_slippage_bps":
        return replace(config, base_slippage_bps=max(0.0, float(value)))
    if name == "impact_y":
        return replace(config, impact_y=max(0.0, float(value)))
    return config


_apply_named_param = apply_named_param


def run_parameter_sweep_2d(
    panel: VectorizedMarketPanel,
    *,
    x_axis: ParameterAxis,
    y_axis: ParameterAxis,
    base_config: VectorizedBacktestConfig,
    base_signals: FloatArray2D | None = None,
    cell_factory: CellSpecFactory | None = None,
    engine: VectorizedBacktestEngine | None = None,
) -> ParameterSweepResult:
    """Evaluate a 2D parameter grid reusing one preloaded in-memory panel."""
    t0 = time.perf_counter()
    eng = engine if engine is not None else VectorizedBacktestEngine()
    nx = len(x_axis.values)
    ny = len(y_axis.values)
    sharpe_grid = np.full((ny, nx), float("nan"), dtype=np.float64)
    cells: list[ParameterSweepCell] = []
    trial_sharpes: list[float] = []
    best_cell: ParameterSweepCell | None = None

    for y_idx, y_val in enumerate(y_axis.values):
        for x_idx, x_val in enumerate(x_axis.values):
            if cell_factory is not None:
                cell_cfg, cell_signals = cell_factory(x_val, y_val, base_config)
            else:
                cell_cfg = _apply_named_param(
                    _apply_named_param(base_config, x_axis.name, x_val),
                    y_axis.name,
                    y_val,
                )
                cell_signals = base_signals

            res = eng.run(panel, signals=cell_signals, config=cell_cfg)
            sharpe_grid[y_idx, x_idx] = res.sharpe
            trial_sharpes.append(res.sharpe)
            cell = ParameterSweepCell(
                x_index=x_idx,
                y_index=y_idx,
                x_value=x_val,
                y_value=y_val,
                sharpe=res.sharpe,
                annual_return=res.annual_return,
                max_drawdown=res.max_drawdown,
                calmar=res.calmar,
                total_turnover=res.total_turnover,
                nav_preview=_downsample_nav(res.nav),
                daily_returns=res.daily_returns,
            )
            cells.append(cell)
            if best_cell is None or cell.sharpe > best_cell.sharpe:
                best_cell = cell

    smoothness = _compute_plateau_smoothness(sharpe_grid)
    return ParameterSweepResult(
        x_axis=x_axis,
        y_axis=y_axis,
        cells=tuple(cells),
        plateau_smoothness_score=smoothness,
        best_cell=best_cell,
        trial_count=len(cells),
        trial_sharpes=tuple(trial_sharpes),
        elapsed_ms=(time.perf_counter() - t0) * 1000.0,
    )
