"""PIT next-session target-weight scheduling helpers for StrategySpec backtests."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import numpy.typing as npt
from ditto_backtest.vectorized.engine import (
    compute_causal_regime,
    select_rebalance_mask,
)
from ditto_backtest.vectorized.models import (
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)

_MIN_TARGET_WEIGHT = 1e-9
_APRIL_MONTH_STR = "04"


def select_pit_signal_rows(
    dates: tuple[str, ...],
    *,
    start_iso: str,
    cutoff_iso: str,
    cfg: VectorizedBacktestConfig,
    rebalance_dates_override: frozenset[str] | None,
) -> tuple[npt.NDArray[np.bool_], dict[int, str]]:
    """Map each in-window rebalance execution date to its prior-session signal row."""
    t_len = len(dates)
    in_window = [
        idx for idx, d_iso in enumerate(dates) if start_iso <= d_iso <= cutoff_iso
    ]
    active = np.zeros(t_len, dtype=np.bool_)
    if not in_window:
        return active, {}
    win_dates = tuple(dates[i] for i in in_window)
    if rebalance_dates_override is not None:
        win_rebal = np.asarray(
            [d in rebalance_dates_override for d in win_dates], dtype=np.bool_
        )
    else:
        win_rebal = select_rebalance_mask(
            win_dates,
            cfg.rebalance_freq,
            interval_days=cfg.rebalance_interval_days,
            weekday_offset=cfg.rebalance_weekday_offset,
        )
    exec_for_sig: dict[int, str] = {}
    for local_i, panel_idx in enumerate(in_window):
        if bool(win_rebal[local_i]) and panel_idx > 0:
            sig_idx = panel_idx - 1
            active[sig_idx] = True
            exec_for_sig[sig_idx] = dates[panel_idx]
    return active, exec_for_sig


def format_pit_weight_schedule(
    *,
    vec_panel: VectorizedMarketPanel,
    weights_mat: npt.NDArray[np.float64],
    exec_for_sig: Mapping[int, str],
    cfg: VectorizedBacktestConfig,
) -> dict[str, dict[int, float]]:
    """Apply causal regime gates and format per-execution-date target weight maps."""
    def_col: int | None = None
    if cfg.defensive_asset_instrument_id is not None:
        try:
            def_col = vec_panel.instrument_ids.index(cfg.defensive_asset_instrument_id)
        except ValueError:
            def_col = None
    regime = compute_causal_regime(vec_panel, cfg, exclude_col=def_col)
    targets: dict[str, dict[int, float]] = {}
    for sig_idx in sorted(exec_for_sig):
        exec_iso = exec_for_sig[sig_idx]
        row_w = weights_mat[sig_idx].copy()
        is_off = (
            cfg.macro_regime_filter == "defensive_cash"
            or (
                cfg.macro_regime_filter == "risk_on_only"
                and bool(regime.macro_risk_off[sig_idx])
            )
            or (cfg.april_small_cap_empty and exec_iso[5:7] == _APRIL_MONTH_STR)
            or (
                cfg.benchmark_ma_window is not None
                and bool(regime.bench_below_ma[sig_idx])
            )
            or (
                cfg.breadth_min_ratio is not None
                and np.isfinite(regime.breadth_ratio[sig_idx])
                and float(regime.breadth_ratio[sig_idx]) < cfg.breadth_min_ratio
            )
        )
        if is_off:
            row_w[:] = 0.0
            if def_col is not None:
                row_w[def_col] = max(0.0, 1.0 - cfg.cash_target)
        targets[exec_iso] = {
            int(vec_panel.instrument_ids[c]): float(w)
            for c, w in enumerate(row_w.tolist())
            if np.isfinite(w) and float(w) > _MIN_TARGET_WEIGHT
        }
    return targets
