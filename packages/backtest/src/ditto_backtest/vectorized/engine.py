"""Track 1 vectorized fast-screening engine (<3s 10y full market, <0.5s ETF)."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import date as _date
from typing import Literal

import numpy as np
import numpy.typing as npt
import polars as pl
from ditto_portfolio.rebalancing.turnover_optimizer import (
    TurnoverOptimizationInput,
    estimate_causal_covariance,
    extract_causal_return_scenarios,
    solve_turnover_penalized_weights,
)

from ditto_backtest.vectorized.models import (
    TRADING_DAYS_PER_YEAR,
    AllocationMethod,
    BoolArray2D,
    FloatArray2D,
    PriceMode,
    RebalanceFreq,
    VectorizedBacktestConfig,
    VectorizedBacktestResult,
    VectorizedMarketPanel,
)

__all__ = [
    "VectorizedBacktestEngine",
    "apply_weight_constraints",
    "build_panel_from_dataframe",
    "compute_causal_atr_20",
    "compute_portfolio_realized_vol_annual",
    "compute_risk_parity_weights_np",
    "select_rebalance_mask",
    "signals_to_target_weights",
]

type FloatArray1D = npt.NDArray[np.float64]
type BoolArray1D = npt.NDArray[np.bool_]

_ZERO_TOL = 1e-12
_MIN_VOL_FLOOR = 1e-6
_ISO_MONTH_END = 7
_BPS_DIVISOR = 10_000.0
_WEEKLY_DAYS = 5
_MONTHLY_DAYS = 21
_BREADTH_MA_WINDOW = 20
_BREADTH_MIN_SAMPLES = 5
_RISK_ON_MAX_WINDOW = 60
_RISK_ON_MIN_SAMPLES = 5
_RISK_PARITY_LOOKBACK = 60
_RISK_PARITY_MIN_OBS = 5
_RISK_PARITY_ITERS = 30
_ATR_WINDOW = 20
_ATR_MIN_SAMPLES = 2
_VOL_TARGET_WINDOW = 20
_VOL_TARGET_MIN_OBS = 5


def compute_causal_atr_20(panel: VectorizedMarketPanel) -> FloatArray2D:
    """Compute strictly causal 20-day Average True Range matrix ``[T x N]``."""
    if panel.atr_20 is not None:
        return panel.atr_20
    close = panel.close
    t_len, n_len = close.shape
    if t_len == 0 or n_len == 0:
        return np.zeros((t_len, n_len), dtype=np.float64)
    prev_close = np.full((t_len, n_len), np.nan, dtype=np.float64)
    if t_len > 1:
        prev_close[1:] = close[:-1]
    if panel.high is not None and panel.low is not None:
        hl = np.abs(panel.high - panel.low)
        hc = np.abs(panel.high - prev_close)
        lc = np.abs(panel.low - prev_close)
        tr = np.where(
            np.isfinite(prev_close),
            np.maximum(hl, np.maximum(hc, lc)),
            hl,
        )
    else:
        tr = np.abs(close - prev_close)
    valid = np.isfinite(tr) & (tr >= 0.0)
    cs_v = np.cumsum(np.where(valid, tr, 0.0), axis=0)
    cs_c = np.cumsum(valid.astype(np.int64), axis=0)
    win_sum = cs_v.copy()
    win_cnt = cs_c.copy()
    if t_len > _ATR_WINDOW:
        win_sum[_ATR_WINDOW:] = cs_v[_ATR_WINDOW:] - cs_v[:-_ATR_WINDOW]
        win_cnt[_ATR_WINDOW:] = cs_c[_ATR_WINDOW:] - cs_c[:-_ATR_WINDOW]
    return np.where(
        win_cnt >= _ATR_MIN_SAMPLES,
        win_sum / np.maximum(win_cnt, 1),
        np.nan,
    )


def compute_portfolio_realized_vol_annual(
    panel: VectorizedMarketPanel,
    row_idx: int,
    weights: FloatArray1D,
) -> float:
    """Compute strictly causal annualized realized vol of ``weights`` at ``row_idx``."""
    active = np.flatnonzero(np.isfinite(weights) & (weights > _ZERO_TOL))
    if active.size == 0 or row_idx < 0:
        return 0.0
    w_act = weights[active]
    start = max(0, row_idx - _VOL_TARGET_WINDOW)
    close_win = panel.close[start : row_idx + 1, active]
    if close_win.shape[0] >= _VOL_TARGET_MIN_OBS + 1:
        prev = close_win[:-1]
        curr = close_win[1:]
        valid = np.isfinite(prev) & np.isfinite(curr) & (prev > _ZERO_TOL)
        if int(np.count_nonzero(np.any(valid, axis=1))) >= _VOL_TARGET_MIN_OBS:
            rets = np.where(valid, (curr - prev) / np.where(valid, prev, 1.0), 0.0)
            port_rets = rets @ w_act
            daily_std = float(np.std(port_rets, ddof=1))
            if math.isfinite(daily_std) and daily_std > _ZERO_TOL:
                return daily_std * math.sqrt(TRADING_DAYS_PER_YEAR)
    vols = panel.volatility_20d[row_idx, active]
    safe_v = np.where(np.isfinite(vols) & (vols > _MIN_VOL_FLOOR), vols, 0.02)
    return math.sqrt(float(np.sum((w_act * safe_v) ** 2))) * math.sqrt(
        TRADING_DAYS_PER_YEAR
    )


def _weekly_rebalance_mask(
    dates: tuple[str, ...],
    weekday_offset: int | None = None,
) -> BoolArray1D:
    mask = np.zeros(len(dates), dtype=np.bool_)
    if weekday_offset is None:
        prev_yw: tuple[int, int] | None = None
        try:
            for idx, dt_str in enumerate(dates):
                iso = _date.fromisoformat(dt_str[:10]).isocalendar()
                yw = (iso.year, iso.week)
                if yw != prev_yw:
                    mask[idx] = True
                    prev_yw = yw
        except ValueError:
            mask[::_WEEKLY_DAYS] = True
        return mask

    target_wd = max(0, min(4, int(weekday_offset)))
    groups: list[list[tuple[int, int]]] = []
    prev_group_yw: tuple[int, int] | None = None
    try:
        for idx, dt_str in enumerate(dates):
            parsed = _date.fromisoformat(dt_str[:10])
            iso = parsed.isocalendar()
            yw = (iso.year, iso.week)
            if yw != prev_group_yw:
                groups.append([])
                prev_group_yw = yw
            groups[-1].append((idx, parsed.weekday()))
    except ValueError:
        start = target_wd % _WEEKLY_DAYS
        mask[start::_WEEKLY_DAYS] = True
        return mask

    for grp in groups:
        chosen = next((i for i, wd in grp if wd >= target_wd), grp[-1][0])
        mask[chosen] = True
    return mask


def _monthly_rebalance_mask(
    dates: tuple[str, ...],
    *,
    weekday_offset: int | None = None,
) -> BoolArray1D:
    mask = np.zeros(len(dates), dtype=np.bool_)
    month_groups: list[list[int]] = []
    prev_ym = ""
    for idx, dt_str in enumerate(dates):
        ym = dt_str[:7]
        if ym != prev_ym:
            month_groups.append([])
            prev_ym = ym
        month_groups[-1].append(idx)
    off = 0 if weekday_offset is None else max(0, int(weekday_offset))
    for m_grp in month_groups:
        mask[m_grp[min(off, len(m_grp) - 1)]] = True
    if not mask.any():
        mask[::_MONTHLY_DAYS] = True
    return mask


def select_rebalance_mask(
    dates: tuple[str, ...],
    freq: RebalanceFreq,
    interval_days: int | None = None,
    weekday_offset: int | None = None,
) -> BoolArray1D:
    """Return boolean vector of length ``T`` marking rebalance execution days."""
    t_len = len(dates)
    mask = np.zeros(t_len, dtype=np.bool_)
    if t_len == 0:
        return mask
    if interval_days is not None and interval_days >= 1:
        start = (
            max(0, int(weekday_offset)) % interval_days
            if weekday_offset is not None
            else 0
        )
        mask[start::interval_days] = True
        return mask
    if freq == "daily":
        mask[:] = True
        return mask
    if freq == "weekly":
        return _weekly_rebalance_mask(dates, weekday_offset=weekday_offset)
    return _monthly_rebalance_mask(dates, weekday_offset=weekday_offset)


def _select_buffered_row(
    *,
    finite_idx: npt.NDArray[np.intp],
    vals: FloatArray1D,
    prev_held: set[int],
    k: int,
    k2: int,
) -> tuple[npt.NDArray[np.int64], set[int]]:
    order = np.lexsort((finite_idx, -vals))
    ranked_cols = finite_idx[order]
    rank_by_col = {int(col): r + 1 for r, col in enumerate(ranked_cols.tolist())}
    retained = [
        col
        for col in sorted(prev_held, key=lambda c: (rank_by_col.get(c, 10**9), c))
        if rank_by_col.get(col, 10**9) <= k2
    ]
    retained_set = set(retained)
    open_slots = max(0, k - len(retained))
    entered = [
        int(col_np) for col_np in ranked_cols[:k] if int(col_np) not in retained_set
    ][:open_slots]
    chosen_list = retained + entered
    return np.asarray(chosen_list, dtype=np.int64), set(chosen_list)


def apply_weight_constraints(
    raw_weights: FloatArray1D,
    *,
    investable: float,
    max_single_weight: float = 1.0,
    min_weight: float = 0.0,
) -> tuple[FloatArray1D, int, int]:
    """
    Normalize positive weights to ``investable``, drop below ``min_weight``, cap max.

    Excess above ``max_single_weight`` redistributes proportionally to uncapped
    positions; once all remaining positions sit at the cap, any remaining
    surplus is retained in cash. Returns ``(weights, cap_clips, min_drops)``.
    """
    n = raw_weights.size
    if n == 0 or investable <= _ZERO_TOL:
        return np.zeros(n, dtype=np.float64), 0, 0

    w = np.where(
        np.isfinite(raw_weights) & (raw_weights > _ZERO_TOL), raw_weights, 0.0
    ).astype(np.float64, copy=True)
    total = float(np.sum(w))
    if total <= _ZERO_TOL:
        return np.zeros(n, dtype=np.float64), 0, 0
    w = (w / total) * investable

    min_drops = 0
    if min_weight > _ZERO_TOL:
        below = (w > _ZERO_TOL) & (w < min_weight - _ZERO_TOL)
        min_drops = int(np.count_nonzero(below))
        if min_drops > 0:
            w[below] = 0.0
            rem_sum = float(np.sum(w))
            if rem_sum <= _ZERO_TOL:
                return np.zeros(n, dtype=np.float64), 0, min_drops
            w = (w / rem_sum) * investable

    cap = min(1.0, max(_ZERO_TOL, float(max_single_weight)))
    capped = np.zeros(n, dtype=np.bool_)
    for _ in range(n + 1):
        over = (~capped) & (w > cap + _ZERO_TOL)
        if not np.any(over):
            break
        excess = float(np.sum(w[over] - cap))
        w[over] = cap
        capped |= over
        free = (~capped) & (w > _ZERO_TOL)
        free_sum = float(np.sum(w[free]))
        if free_sum <= _ZERO_TOL:
            break
        w[free] += excess * (w[free] / free_sum)

    cap_clips = int(np.count_nonzero(capped))
    return w, cap_clips, min_drops


def compute_risk_parity_weights_np(
    close_window: FloatArray2D,
    fallback_vol: FloatArray1D,
) -> FloatArray1D:
    """Fast causal NumPy risk-parity weights over trailing closes (K <= 500)."""
    k = fallback_vol.size
    if k <= 1:
        return np.ones(k, dtype=np.float64)
    if close_window.shape[0] < _RISK_PARITY_MIN_OBS + 1:
        inv_v = 1.0 / np.where(
            np.isfinite(fallback_vol) & (fallback_vol > _MIN_VOL_FLOOR),
            fallback_vol,
            0.02,
        )
        return inv_v / float(np.sum(inv_v))

    prev = close_window[:-1]
    curr = close_window[1:]
    valid = np.isfinite(prev) & np.isfinite(curr) & (prev > _ZERO_TOL)
    rets = np.where(valid, (curr - prev) / np.where(valid, prev, 1.0), 0.0)
    if np.count_nonzero(np.any(valid, axis=1)) < _RISK_PARITY_MIN_OBS:
        inv_v = 1.0 / np.where(
            np.isfinite(fallback_vol) & (fallback_vol > _MIN_VOL_FLOOR),
            fallback_vol,
            0.02,
        )
        return inv_v / float(np.sum(inv_v))

    cov = np.atleast_2d(np.cov(rets, rowvar=False)).astype(np.float64)
    cov = np.where(np.isfinite(cov), cov, 0.0)
    cov = cov + np.eye(k, dtype=np.float64) * 1e-6

    w = np.full(k, 1.0 / float(k), dtype=np.float64)
    for _ in range(_RISK_PARITY_ITERS):
        sigma_w = cov @ w
        port_var = float(np.dot(w, sigma_w))
        if port_var <= _ZERO_TOL:
            break
        rc = w * sigma_w
        target = port_var / float(k)
        w = w * np.sqrt(np.maximum(target / np.maximum(rc, _ZERO_TOL), 1e-6))
        w_sum = float(np.sum(w))
        if w_sum <= _ZERO_TOL:
            return np.full(k, 1.0 / float(k), dtype=np.float64)
        w /= w_sum
    return w


def _resolve_allocation_method(
    allocation_method: AllocationMethod | None,
    weight_scheme: str,
) -> AllocationMethod:
    if allocation_method is not None:
        return allocation_method
    if weight_scheme == "score_weighted":
        return "score_weight"
    return "equal_weight"


def _raw_row_weights(
    *,
    panel: VectorizedMarketPanel | None,
    row_idx: int,
    chosen_idx: npt.NDArray[np.intp] | npt.NDArray[np.int64],
    chosen_vals: FloatArray1D,
    method: AllocationMethod,
) -> FloatArray1D:
    take = chosen_idx.size
    if take == 0:
        return np.zeros(0, dtype=np.float64)
    if method == "score_weight":
        min_val = float(chosen_vals.min().item())
        shifted = chosen_vals - min_val + 1e-6
        total = float(shifted.sum().item())
        if total > _ZERO_TOL:
            return shifted / total
        return np.full(take, 1.0 / float(take), dtype=np.float64)
    if method == "inverse_vol" and panel is not None:
        vol = panel.volatility_20d[row_idx, chosen_idx]
        safe_vol = np.where(np.isfinite(vol) & (vol > _MIN_VOL_FLOOR), vol, 0.02)
        inv = 1.0 / safe_vol
        return inv / float(np.sum(inv))
    if method == "risk_parity" and panel is not None:
        start = max(0, row_idx - _RISK_PARITY_LOOKBACK)
        close_win = panel.close[start : row_idx + 1, chosen_idx]
        fallback_vol = panel.volatility_20d[row_idx, chosen_idx]
        return compute_risk_parity_weights_np(close_win, fallback_vol)
    return np.full(take, 1.0 / float(take), dtype=np.float64)


@dataclass(frozen=True, slots=True)
class _TargetWeightSpec:
    top_k: int
    exit_rank: int | None = None
    weight_scheme: str = "equal"
    allocation_method: AllocationMethod | None = None
    cash_target: float = 0.0
    max_single_weight: float = 1.0
    min_weight: float = 0.0
    turnover_penalty_lambda: float | None = None
    max_industry_weight: float | None = None


def _solve_cvxpy_row_weights(
    *,
    panel: VectorizedMarketPanel | None,
    row_idx: int,
    chosen_idx: npt.NDArray[np.intp] | npt.NDArray[np.int64],
    chosen_vals: FloatArray1D,
    prev_full_weights: FloatArray1D,
    spec: _TargetWeightSpec,
) -> FloatArray1D:
    take = chosen_idx.size
    if take == 0:
        return np.zeros(0, dtype=np.float64)
    scenario_returns: FloatArray2D | None = None
    if panel is not None:
        start = max(0, row_idx - _RISK_PARITY_LOOKBACK)
        close_win = panel.close[start : row_idx + 1, chosen_idx]
        fallback_vol = panel.volatility_20d[row_idx, chosen_idx]
        cov = estimate_causal_covariance(close_win, fallback_vol)
        if spec.allocation_method == "cvxpy_cvar":
            scenario_returns = extract_causal_return_scenarios(close_win)
        ids = tuple(int(panel.instrument_ids[int(c)]) for c in chosen_idx.tolist())
        if panel.industries_by_date is not None:
            row_inds = panel.industries_by_date[row_idx]
            industries: tuple[str, ...] | None = tuple(
                row_inds[int(c)] for c in chosen_idx.tolist()
            )
        elif panel.industries is not None:
            industries = tuple(panel.industries[int(c)] for c in chosen_idx.tolist())
        else:
            industries = None
    else:
        cov = np.eye(take, dtype=np.float64) * 0.0004
        ids = tuple(int(c) + 1 for c in chosen_idx.tolist())
        industries = None
    current_w = tuple(float(prev_full_weights[int(c)]) for c in chosen_idx.tolist())
    opt_method: Literal["mvo", "historical_cvar", "risk_parity"] = (
        "historical_cvar"
        if spec.allocation_method == "cvxpy_cvar"
        else ("risk_parity" if spec.allocation_method == "cvxpy_risk_parity" else "mvo")
    )
    solved = solve_turnover_penalized_weights(
        TurnoverOptimizationInput(
            instrument_ids=ids,
            scores=tuple(float(v) for v in chosen_vals.tolist()),
            covariance=cov,
            current_weights=current_w,
            industries=industries,
            cash_target=spec.cash_target,
            max_single_weight=spec.max_single_weight,
            min_weight=spec.min_weight,
            turnover_penalty_lambda=spec.turnover_penalty_lambda,
            max_industry_weight=spec.max_industry_weight,
            method=opt_method,
            scenario_returns=scenario_returns,
        )
    )
    return np.asarray(solved.weights, dtype=np.float64)


def _compute_target_weights_and_counts(
    signals: FloatArray2D,
    spec: _TargetWeightSpec,
    *,
    panel: VectorizedMarketPanel | None = None,
    active_rows: BoolArray1D | None = None,
) -> tuple[FloatArray2D, npt.NDArray[np.int64], npt.NDArray[np.int64]]:
    t_len, n_len = signals.shape
    weights = np.zeros((t_len, n_len), dtype=np.float64)
    row_cap_clips = np.zeros(t_len, dtype=np.int64)
    row_min_drops = np.zeros(t_len, dtype=np.int64)
    if t_len == 0 or n_len == 0 or spec.top_k <= 0:
        return weights, row_cap_clips, row_min_drops

    method = _resolve_allocation_method(spec.allocation_method, spec.weight_scheme)
    investable = max(0.0, 1.0 - float(spec.cash_target))
    k = min(spec.top_k, n_len)
    use_buffer = spec.exit_rank is not None and spec.exit_rank > k
    k2 = min(spec.exit_rank, n_len) if use_buffer and spec.exit_rank is not None else k
    prev_held: set[int] = set()
    prev_weights = np.zeros(n_len, dtype=np.float64)
    row_indices = (
        np.flatnonzero(active_rows) if active_rows is not None else range(t_len)
    )
    for t in row_indices:
        row_idx = int(t)
        row = signals[row_idx]
        finite_idx = np.flatnonzero(np.isfinite(row))
        if finite_idx.size == 0:
            prev_held = set()
            prev_weights = np.zeros(n_len, dtype=np.float64)
            continue
        vals = row[finite_idx]
        if use_buffer:
            chosen_idx, prev_held = _select_buffered_row(
                finite_idx=finite_idx, vals=vals, prev_held=prev_held, k=k, k2=k2
            )
            if chosen_idx.size == 0:
                continue
            chosen_vals = row[chosen_idx]
        else:
            take = min(k, finite_idx.size)
            part = (
                np.argpartition(vals, -take)[-take:]
                if take < finite_idx.size
                else slice(None)
            )
            chosen_idx = finite_idx[part]
            chosen_vals = vals[part]

        if method in {
            "cvxpy_turnover_penalized",
            "cvxpy_cvar",
            "cvxpy_risk_parity",
        }:
            final_w = _solve_cvxpy_row_weights(
                panel=panel,
                row_idx=row_idx,
                chosen_idx=chosen_idx,
                chosen_vals=chosen_vals,
                prev_full_weights=prev_weights,
                spec=spec,
            )
            clips = 0
            drops = 0
        else:
            raw_w = _raw_row_weights(
                panel=panel,
                row_idx=row_idx,
                chosen_idx=chosen_idx,
                chosen_vals=chosen_vals,
                method=method,
            )
            final_w, clips, drops = apply_weight_constraints(
                raw_w,
                investable=investable,
                max_single_weight=spec.max_single_weight,
                min_weight=spec.min_weight,
            )
            if spec.max_industry_weight is not None and chosen_idx.size > 0:
                chosen_inds = _resolve_chosen_industries(panel, row_idx, chosen_idx)
                if chosen_inds is not None:
                    clips += _apply_row_industry_cap(
                        final_w,
                        chosen_inds,
                        float(spec.max_industry_weight),
                    )
        weights[row_idx, chosen_idx] = final_w
        prev_weights = weights[row_idx].copy()
        row_cap_clips[row_idx] = clips
        row_min_drops[row_idx] = drops
    return weights, row_cap_clips, row_min_drops


def _resolve_chosen_industries(
    panel: VectorizedMarketPanel | None,
    row_idx: int,
    chosen_idx: npt.NDArray[np.intp],
) -> tuple[str, ...] | None:
    if panel is None:
        return None
    if panel.industries_by_date is not None:
        row_inds = panel.industries_by_date[row_idx]
        return tuple(row_inds[int(c)] for c in chosen_idx.tolist())
    if panel.industries is not None:
        return tuple(panel.industries[int(c)] for c in chosen_idx.tolist())
    return None


def _apply_row_industry_cap(
    weights_row: FloatArray1D,
    ind_row: tuple[str, ...],
    ind_cap: float,
) -> int:
    """Scale down weights in any SW L1 industry exceeding ``ind_cap`` in-place."""
    ind_totals: dict[str, float] = {}
    for k_i, ind_val in enumerate(ind_row):
        if not ind_val or weights_row[k_i] <= _ZERO_TOL:
            continue
        ind_s = ind_val.strip()
        if ind_s and ind_s != "Unclassified":
            ind_totals[ind_s] = ind_totals.get(ind_s, 0.0) + float(weights_row[k_i])
    clips = 0
    for ind_s, ind_sum in ind_totals.items():
        if ind_sum > ind_cap + _ZERO_TOL:
            scale = ind_cap / ind_sum
            for k_i, ind_val in enumerate(ind_row):
                if ind_val and ind_val.strip() == ind_s:
                    weights_row[k_i] *= scale
                    clips += 1
    return clips


def signals_to_target_weights(
    signals: FloatArray2D,
    *,
    top_k: int,
    exit_rank: int | None = None,
    weight_scheme: str = "equal",
    config: VectorizedBacktestConfig | None = None,
    panel: VectorizedMarketPanel | None = None,
    active_rows: BoolArray1D | None = None,
) -> FloatArray2D:
    """Convert raw ``[T x N]`` signals into non-negative long-only target weights."""
    spec = (
        _TargetWeightSpec(
            top_k=config.top_k,
            exit_rank=config.exit_rank,
            weight_scheme=config.weight_scheme,
            allocation_method=config.allocation_method,
            cash_target=config.cash_target,
            max_single_weight=config.max_single_weight,
            min_weight=config.min_weight,
            turnover_penalty_lambda=config.turnover_penalty_lambda,
            max_industry_weight=config.max_industry_weight,
        )
        if config is not None
        else _TargetWeightSpec(
            top_k=top_k,
            exit_rank=exit_rank,
            weight_scheme=weight_scheme,
        )
    )
    weights, _, _ = _compute_target_weights_and_counts(
        signals,
        spec,
        panel=panel,
        active_rows=active_rows,
    )
    return weights


def _select_execution_prices(
    panel: VectorizedMarketPanel,
    price_mode: PriceMode,
) -> FloatArray2D:
    if price_mode == "next_open":
        return panel.open
    if price_mode == "next_vwap":
        return panel.vwap
    return panel.close


def _slippage_rate_vec(
    abs_notional: FloatArray1D,
    adv_row: FloatArray1D,
    vol_row: FloatArray1D,
    *,
    base_bps: float,
    impact_model: str,
    impact_y: float,
) -> FloatArray1D:
    """Calibrated square-root market impact slippage rate (decimal)."""
    bps = np.full(abs_notional.shape, max(0.0, base_bps), dtype=np.float64)
    if impact_model == "square_root" and impact_y > 0.0:
        valid_adv = np.isfinite(adv_row) & (adv_row > _ZERO_TOL)
        safe_adv = np.where(valid_adv, adv_row, 1.0)
        part = np.where(valid_adv, np.maximum(abs_notional, 0.0) / safe_adv, 0.0)
        sigma_bps = np.where(
            np.isfinite(vol_row) & (vol_row > 0.0),
            vol_row * _BPS_DIVISOR,
            0.0,
        )
        bps = bps + impact_y * sigma_bps * np.sqrt(part)
    return bps / _BPS_DIVISOR


def _compute_metrics(
    nav_arr: FloatArray1D,
    initial_cash: float,
    total_notional: float,
    total_fees: float,
    total_slippage: float,
) -> tuple[float, float, float, float, float, float, float, float, FloatArray1D]:
    t_len = nav_arr.size
    if t_len == 0 or initial_cash <= 0.0:
        empty = np.zeros(0, dtype=np.float64)
        return 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, empty

    prev_nav = np.empty(t_len, dtype=np.float64)
    prev_nav[0] = initial_cash
    if t_len > 1:
        prev_nav[1:] = nav_arr[:-1]
    daily_rets = np.where(prev_nav > _ZERO_TOL, (nav_arr - prev_nav) / prev_nav, 0.0)

    total_ret = float(nav_arr[-1] / initial_cash - 1.0)
    if total_ret > -1.0:
        ann_ret = float(
            (1.0 + total_ret) ** (TRADING_DAYS_PER_YEAR / float(t_len)) - 1.0
        )
    else:
        ann_ret = -1.0

    ann_vol = (
        float(np.std(daily_rets, ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR))
        if t_len > 1
        else 0.0
    )
    mean_ret = float(np.mean(daily_rets))
    std_ret = float(np.std(daily_rets, ddof=1)) if t_len > 1 else 0.0
    sharpe = (
        float(math.sqrt(TRADING_DAYS_PER_YEAR) * mean_ret / std_ret)
        if std_ret > _ZERO_TOL
        else 0.0
    )

    running_max = np.maximum.accumulate(np.maximum(nav_arr, initial_cash))
    drawdowns = np.where(
        running_max > _ZERO_TOL, (nav_arr - running_max) / running_max, 0.0
    )
    max_dd = float(np.min(drawdowns)) if drawdowns.size > 0 else 0.0
    calmar = float(ann_ret / abs(max_dd)) if max_dd < -_ZERO_TOL else 0.0

    avg_nav = float(np.mean(nav_arr))
    total_turnover = float(total_notional / avg_nav) if avg_nav > _ZERO_TOL else 0.0
    cost_drag_pct = float((total_fees + total_slippage) / initial_cash * 100.0)
    return (
        total_ret,
        ann_ret,
        ann_vol,
        sharpe,
        max_dd,
        calmar,
        total_turnover,
        cost_drag_pct,
        daily_rets,
    )


@dataclass(frozen=True, slots=True)
class _DayContext:
    delta_val: FloatArray1D
    exec_p: FloatArray1D
    valid_exec: BoolArray1D
    mtm_exec: FloatArray1D
    adv_row: FloatArray1D
    vol_row: FloatArray1D


@dataclass(frozen=True, slots=True)
class _RegimeSignals:
    breadth_pct: FloatArray1D
    bench_below_ma: BoolArray1D
    macro_risk_off: BoolArray1D


def _resolve_defensive_col(
    panel: VectorizedMarketPanel,
    cfg: VectorizedBacktestConfig,
) -> int | None:
    if cfg.defensive_asset_instrument_id is None:
        return None
    try:
        return panel.instrument_ids.index(int(cfg.defensive_asset_instrument_id))
    except ValueError:
        return None


def _compute_causal_breadth(
    panel: VectorizedMarketPanel,
    cfg: VectorizedBacktestConfig,
    *,
    exclude_col: int | None = None,
) -> FloatArray1D:
    t_len = len(panel.dates)
    if panel.breadth_pct is not None:
        return panel.breadth_pct
    if cfg.breadth_min_pct is None:
        return np.full(t_len, np.nan, dtype=np.float64)
    close = panel.close
    finite = np.isfinite(close) & (close > _ZERO_TOL)
    if exclude_col is not None and 0 <= exclude_col < close.shape[1]:
        finite = finite.copy()
        finite[:, exclude_col] = False
    vals = np.where(finite, close, 0.0)
    cs_val = np.cumsum(vals, axis=0)
    cs_cnt = np.cumsum(finite.astype(np.int64), axis=0)
    win = _BREADTH_MA_WINDOW
    win_sum = cs_val.copy()
    win_cnt = cs_cnt.copy()
    if t_len > win:
        win_sum[win:] = cs_val[win:] - cs_val[:-win]
        win_cnt[win:] = cs_cnt[win:] - cs_cnt[:-win]
    valid_ma = (win_cnt >= _BREADTH_MIN_SAMPLES) & finite & (~panel.is_suspended)
    ma20 = np.where(valid_ma, win_sum / np.maximum(win_cnt, 1), np.nan)
    above = valid_ma & (close > ma20)
    denom = np.sum(valid_ma, axis=1)
    numer = np.sum(above, axis=1)
    return np.where(denom > 0, (numer / np.maximum(denom, 1)) * 100.0, np.nan)


def _rolling_below_ma(
    full_idx: FloatArray1D,
    *,
    window: int,
    min_samples: int,
    prefix_len: int,
) -> BoolArray1D:
    valid = np.isfinite(full_idx) & (full_idx > _ZERO_TOL)
    cs_v = np.cumsum(np.where(valid, full_idx, 0.0))
    cs_c = np.cumsum(valid.astype(np.int64))
    w_sum = cs_v.copy()
    w_cnt = cs_c.copy()
    if full_idx.size > window:
        w_sum[window:] = cs_v[window:] - cs_v[:-window]
        w_cnt[window:] = cs_c[window:] - cs_c[:-window]
    w_ma = np.where(w_cnt >= min_samples, w_sum / np.maximum(w_cnt, 1), np.nan)
    return (valid & np.isfinite(w_ma) & (full_idx < w_ma))[prefix_len:]


def _equal_weight_return_index(
    close: FloatArray2D,
    finite: BoolArray2D,
) -> FloatArray1D:
    """Build a scale-invariant equal-weighted return index (base 1.0)."""
    t_len = close.shape[0]
    if t_len == 0:
        return np.empty(0, dtype=np.float64)
    idx = np.full(t_len, np.nan, dtype=np.float64)
    level = 1.0
    started = False
    for t in range(t_len):
        if t == 0:
            if np.any(finite[0]):
                idx[0] = level
                started = True
            continue
        pair_ok = finite[t] & finite[t - 1]
        if np.any(pair_ok):
            rets = (close[t, pair_ok] - close[t - 1, pair_ok]) / close[t - 1, pair_ok]
            mean_ret = float(np.mean(rets))
            if np.isfinite(mean_ret):
                level *= max(1e-6, 1.0 + mean_ret)
                started = True
        if started and np.any(finite[t]):
            idx[t] = level
    return idx


def _compute_causal_regime(
    panel: VectorizedMarketPanel,
    cfg: VectorizedBacktestConfig,
    *,
    exclude_col: int | None = None,
) -> _RegimeSignals:
    t_len = len(panel.dates)
    breadth = _compute_causal_breadth(panel, cfg, exclude_col=exclude_col)
    bench_below = np.zeros(t_len, dtype=np.bool_)
    macro_off = np.zeros(t_len, dtype=np.bool_)
    need_idx = (
        cfg.benchmark_ma_window is not None or cfg.macro_regime_filter == "risk_on_only"
    )
    if need_idx and t_len > 0:
        if panel.benchmark_close is not None and np.any(
            np.isfinite(panel.benchmark_close) & (panel.benchmark_close > _ZERO_TOL)
        ):
            idx_close = panel.benchmark_close.astype(np.float64, copy=False)
        else:
            close = panel.close
            finite = np.isfinite(close) & (close > _ZERO_TOL)
            if exclude_col is not None and 0 <= exclude_col < close.shape[1]:
                finite = finite.copy()
                finite[:, exclude_col] = False
            idx_close = _equal_weight_return_index(close, finite)
        prefix_len = 0
        if (
            panel.pre_window_index_close is not None
            and panel.pre_window_index_close.size > 0
        ):
            prefix = panel.pre_window_index_close.astype(np.float64, copy=False)
            if panel.benchmark_close is None:
                valid_pre = prefix[np.isfinite(prefix) & (prefix > _ZERO_TOL)]
                if (
                    valid_pre.size > 0
                    and idx_close.size > 0
                    and np.isfinite(idx_close[0])
                ):
                    idx_close = idx_close * (float(valid_pre[-1]) / float(idx_close[0]))
            full_idx = np.concatenate([prefix, idx_close])
            prefix_len = prefix.size
        else:
            full_idx = idx_close
        if cfg.benchmark_ma_window is not None:
            bwin = max(2, int(cfg.benchmark_ma_window))
            bench_below = _rolling_below_ma(
                full_idx, window=bwin, min_samples=bwin, prefix_len=prefix_len
            )
        if cfg.macro_regime_filter == "risk_on_only":
            macro_off = _rolling_below_ma(
                full_idx,
                window=_RISK_ON_MAX_WINDOW,
                min_samples=_RISK_ON_MIN_SAMPLES,
                prefix_len=prefix_len,
            )

    return _RegimeSignals(
        breadth_pct=breadth,
        bench_below_ma=bench_below,
        macro_risk_off=macro_off,
    )


@dataclass(slots=True)
class _SimState:
    shares: FloatArray1D
    bought_today: FloatArray1D
    last_valid_close: FloatArray1D
    peak_close: FloatArray1D
    cash: float
    comm_rate: float
    stamp_rate_vec: FloatArray1D
    transfer_rate_vec: FloatArray1D
    t_plus_1_vec: BoolArray1D
    total_notional: float = 0.0
    total_fees: float = 0.0
    total_slippage: float = 0.0
    blocked_buys: int = 0
    blocked_sells: int = 0
    adv_capped: int = 0
    single_weight_cap_clips: int = 0
    min_weight_drops: int = 0
    breadth_de_risk_days: int = 0
    april_empty_days: int = 0
    benchmark_ma_off_days: int = 0
    macro_defensive_days: int = 0
    trailing_stop_exits: int = 0
    vol_target_de_risk_days: int = 0


def _cap_by_adv(
    order_val: FloatArray1D,
    adv_row: FloatArray1D,
    max_participation: float,
) -> tuple[FloatArray1D, int]:
    if max_participation <= 0.0:
        return order_val, 0
    valid_adv = np.isfinite(adv_row) & (adv_row > _ZERO_TOL)
    cap = np.where(valid_adv, max_participation * adv_row, np.inf)
    capped = int(np.count_nonzero(order_val > cap + _ZERO_TOL))
    return np.minimum(order_val, cap), capped


def _is_april_date(date_str: str) -> bool:
    return len(date_str) >= _ISO_MONTH_END and date_str[5:7] == "04"


def _defensive_weights(
    n_len: int,
    defensive_col: int | None,
    investable: float,
) -> FloatArray1D:
    w = np.zeros(n_len, dtype=np.float64)
    if (
        defensive_col is not None
        and 0 <= defensive_col < n_len
        and investable > _ZERO_TOL
    ):
        w[defensive_col] = investable
    return w


def _init_sim_state(
    panel: VectorizedMarketPanel,
    cfg: VectorizedBacktestConfig,
    n_len: int,
) -> _SimState:
    etf_cols = (
        panel.is_etf_mask.astype(np.bool_, copy=False)
        if panel.is_etf_mask is not None
        else np.full(n_len, bool(cfg.is_etf), dtype=np.bool_)
    )
    t_plus_1_vec = (
        panel.t_plus_1_mask & bool(cfg.enforce_t_plus_1)
        if panel.t_plus_1_mask is not None
        else np.where(etf_cols, False, bool(cfg.enforce_t_plus_1))
    )
    return _SimState(
        shares=np.zeros(n_len, dtype=np.float64),
        bought_today=np.zeros(n_len, dtype=np.float64),
        last_valid_close=np.zeros(n_len, dtype=np.float64),
        peak_close=np.zeros(n_len, dtype=np.float64),
        cash=float(cfg.initial_cash),
        comm_rate=max(0.0, cfg.commission_rate),
        stamp_rate_vec=np.where(etf_cols, 0.0, max(0.0, cfg.stamp_duty_rate)),
        transfer_rate_vec=np.where(etf_cols, 0.0, max(0.0, cfg.transfer_fee_rate)),
        t_plus_1_vec=t_plus_1_vec,
    )


class VectorizedBacktestEngine:
    """Fast vectorized portfolio simulator with A-share/ETF microstructure masks."""

    def run(
        self,
        panel: VectorizedMarketPanel,
        *,
        signals: FloatArray2D | None = None,
        target_weights: FloatArray2D | None = None,
        config: VectorizedBacktestConfig | None = None,
    ) -> VectorizedBacktestResult:
        """Simulate portfolio over ``panel`` using signals or target weights."""
        t0 = time.perf_counter()
        cfg = config if config is not None else VectorizedBacktestConfig()
        t_len = len(panel.dates)
        n_len = len(panel.instrument_ids)
        if t_len == 0 or n_len == 0:
            return VectorizedBacktestResult(
                dates=panel.dates,
                nav=(),
                daily_returns=(),
                total_return=0.0,
                annual_return=0.0,
                annual_volatility=0.0,
                sharpe=0.0,
                max_drawdown=0.0,
                calmar=0.0,
                total_turnover=0.0,
                total_fees=0.0,
                total_slippage=0.0,
                cost_drag_pct=0.0,
                blocked_buys=0,
                blocked_sells=0,
                adv_capped_orders=0,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        rebal_mask = select_rebalance_mask(
            panel.dates,
            cfg.rebalance_freq,
            cfg.rebalance_interval_days,
            weekday_offset=cfg.rebalance_weekday_offset,
        )
        def_col = _resolve_defensive_col(panel, cfg)
        exclude_def = def_col if (def_col is not None and not cfg.is_etf) else None
        weights_mat, row_cap_clips, row_min_drops = self._resolve_weights(
            panel, signals, target_weights, cfg, active_rows=rebal_mask
        )
        regime = _compute_causal_regime(panel, cfg, exclude_col=exclude_def)
        atr_mat = (
            compute_causal_atr_20(panel)
            if cfg.trailing_stop_mode == "atr_multiple"
            else None
        )
        exec_prices = _select_execution_prices(panel, cfg.price_mode)
        investable = max(0.0, 1.0 - float(cfg.cash_target))
        state = _init_sim_state(panel, cfg, n_len)
        nav_arr = np.empty(t_len, dtype=np.float64)

        for t in range(t_len):
            state.bought_today.fill(0.0)
            close_t = panel.close[t]
            valid_close = np.isfinite(close_t) & (close_t > _ZERO_TOL)
            state.last_valid_close = np.where(
                valid_close, close_t, state.last_valid_close
            )

            sig_idx = t - cfg.signal_lag
            stopped = self._check_trailing_stops(
                panel,
                sig_idx,
                state,
                cfg,
                atr_mat=atr_mat,
                defensive_col=def_col,
            )
            non_def_held = state.shares > _ZERO_TOL
            if def_col is not None:
                non_def_held = non_def_held.copy()
                non_def_held[def_col] = False
            april_force_exit = (
                cfg.april_small_cap_empty
                and _is_april_date(panel.dates[t])
                and sig_idx >= 0
                and bool(np.any(non_def_held))
            )

            if sig_idx >= 0 and (rebal_mask[sig_idx] or april_force_exit):
                gated = self._evaluate_regime_gate(
                    exec_date=panel.dates[t],
                    sig_idx=sig_idx,
                    regime=regime,
                    state=state,
                    cfg=cfg,
                )
                if gated:
                    target_w = _defensive_weights(n_len, def_col, investable)
                else:
                    target_w = weights_mat[sig_idx].copy()
                    state.single_weight_cap_clips += int(row_cap_clips[sig_idx])
                    state.min_weight_drops += int(row_min_drops[sig_idx])
                    if stopped is not None and np.any(stopped):
                        target_w[stopped] = 0.0
                        state.trailing_stop_exits += int(np.count_nonzero(stopped))
                    if cfg.target_vol_annual is not None:
                        target_w = self._apply_vol_targeting(
                            panel=panel,
                            sig_idx=sig_idx,
                            target_w=target_w,
                            investable=investable,
                            defensive_col=def_col,
                            state=state,
                            cfg=cfg,
                        )
                self._execute_rebalance_day(
                    panel=panel,
                    t=t,
                    target_w=target_w,
                    exec_p=exec_prices[t],
                    state=state,
                    cfg=cfg,
                )
            elif stopped is not None and np.any(stopped):
                state.trailing_stop_exits += int(np.count_nonzero(stopped))
                self._execute_stop_sells(
                    panel=panel,
                    t=t,
                    stopped=stopped,
                    exec_p=exec_prices[t],
                    state=state,
                    cfg=cfg,
                    defensive_col=def_col,
                )

            held_now = state.shares > _ZERO_TOL
            state.peak_close = np.where(
                held_now,
                np.maximum(
                    state.peak_close,
                    np.where(valid_close, close_t, state.peak_close),
                ),
                0.0,
            )
            mtm_prices = np.where(valid_close, close_t, state.last_valid_close)
            nav_arr[t] = state.cash + float(np.dot(state.shares, mtm_prices))

        (
            total_ret,
            ann_ret,
            ann_vol,
            sharpe,
            max_dd,
            calmar,
            total_turnover,
            cost_drag_pct,
            daily_rets,
        ) = _compute_metrics(
            nav_arr,
            cfg.initial_cash,
            state.total_notional,
            state.total_fees,
            state.total_slippage,
        )
        return VectorizedBacktestResult(
            dates=panel.dates,
            nav=tuple(float(v) for v in nav_arr),
            daily_returns=tuple(float(v) for v in daily_rets),
            total_return=total_ret,
            annual_return=ann_ret,
            annual_volatility=ann_vol,
            sharpe=sharpe,
            max_drawdown=max_dd,
            calmar=calmar,
            total_turnover=total_turnover,
            total_fees=state.total_fees,
            total_slippage=state.total_slippage,
            cost_drag_pct=cost_drag_pct,
            blocked_buys=state.blocked_buys,
            blocked_sells=state.blocked_sells,
            adv_capped_orders=state.adv_capped,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            single_weight_cap_clips=state.single_weight_cap_clips,
            min_weight_drops=state.min_weight_drops,
            breadth_de_risk_days=state.breadth_de_risk_days,
            april_empty_days=state.april_empty_days,
            benchmark_ma_off_days=state.benchmark_ma_off_days,
            macro_defensive_days=state.macro_defensive_days,
            trailing_stop_exits=state.trailing_stop_exits,
            vol_target_de_risk_days=state.vol_target_de_risk_days,
        )

    @staticmethod
    def _evaluate_regime_gate(
        *,
        exec_date: str,
        sig_idx: int,
        regime: _RegimeSignals,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
    ) -> bool:
        if cfg.macro_regime_filter == "defensive_cash":
            state.macro_defensive_days += 1
            return True
        if cfg.macro_regime_filter == "risk_on_only" and bool(
            regime.macro_risk_off[sig_idx]
        ):
            state.macro_defensive_days += 1
            return True
        if cfg.april_small_cap_empty and _is_april_date(exec_date):
            state.april_empty_days += 1
            return True
        if cfg.breadth_min_pct is not None:
            bval = float(regime.breadth_pct[sig_idx])
            if math.isfinite(bval) and bval < cfg.breadth_min_pct:
                state.breadth_de_risk_days += 1
                return True
        if cfg.benchmark_ma_window is not None and bool(regime.bench_below_ma[sig_idx]):
            state.benchmark_ma_off_days += 1
            return True
        return False

    @staticmethod
    def _apply_vol_targeting(
        *,
        panel: VectorizedMarketPanel,
        sig_idx: int,
        target_w: FloatArray1D,
        investable: float,
        defensive_col: int | None,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
    ) -> FloatArray1D:
        if cfg.target_vol_annual is None or cfg.target_vol_annual <= _ZERO_TOL:
            return target_w
        realized_vol = compute_portfolio_realized_vol_annual(panel, sig_idx, target_w)
        if realized_vol <= cfg.target_vol_annual + _ZERO_TOL:
            return target_w
        scale = max(0.0, min(1.0, float(cfg.target_vol_annual) / realized_vol))
        scaled = target_w * scale
        state.vol_target_de_risk_days += 1
        if defensive_col is not None and 0 <= defensive_col < scaled.size:
            freed = max(0.0, investable - float(np.sum(scaled)))
            scaled[defensive_col] += freed
        return scaled

    @staticmethod
    def _check_trailing_stops(
        panel: VectorizedMarketPanel,
        sig_idx: int,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
        *,
        atr_mat: FloatArray2D | None = None,
        defensive_col: int | None = None,
    ) -> BoolArray1D | None:
        mode = cfg.trailing_stop_mode
        if sig_idx < 0 or (mode == "none" and cfg.trailing_stop_pct is None):
            return None
        held = (state.shares > _ZERO_TOL) & (state.peak_close > _ZERO_TOL)
        if defensive_col is not None and 0 <= defensive_col < held.size:
            held = held.copy()
            held[defensive_col] = False
        if not np.any(held):
            return None
        close_sig = panel.close[sig_idx]
        valid_sig = np.isfinite(close_sig) & (close_sig > _ZERO_TOL)
        if mode == "atr_multiple":
            if (
                atr_mat is None
                or cfg.trailing_stop_value is None
                or cfg.trailing_stop_value <= 0.0
            ):
                return None
            atr_row = atr_mat[sig_idx]
            valid_atr = np.isfinite(atr_row) & (atr_row > _ZERO_TOL)
            threshold = state.peak_close - float(cfg.trailing_stop_value) * atr_row
            return held & valid_sig & valid_atr & (close_sig <= threshold + _ZERO_TOL)
        stop_pct = (
            cfg.trailing_stop_value
            if mode == "hwm_pct" and cfg.trailing_stop_value is not None
            else cfg.trailing_stop_pct
        )
        if stop_pct is None:
            return None
        threshold = state.peak_close * (1.0 - float(stop_pct))
        return held & valid_sig & (close_sig <= threshold + _ZERO_TOL)

    def _execute_stop_sells(
        self,
        *,
        panel: VectorizedMarketPanel,
        t: int,
        stopped: BoolArray1D,
        exec_p: FloatArray1D,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
        defensive_col: int | None = None,
    ) -> None:
        valid_exec = np.isfinite(exec_p) & (exec_p > _ZERO_TOL)
        mtm_exec = np.where(valid_exec, exec_p, state.last_valid_close)
        delta_val = np.where(stopped, -state.shares * mtm_exec, 0.0)
        if cfg.price_mode == "next_open":
            blocked_sell = (
                (~valid_exec) | panel.is_suspended[t] | panel.is_one_word_limit[t]
            )
        else:
            blocked_sell = (
                (~valid_exec)
                | panel.is_suspended[t]
                | panel.is_one_word_limit[t]
                | panel.is_limit_down[t]
            )
        want_sell = delta_val < -_ZERO_TOL
        state.blocked_sells += int(np.count_nonzero(want_sell & blocked_sell))
        day = _DayContext(
            delta_val=delta_val,
            exec_p=exec_p,
            valid_exec=valid_exec,
            mtm_exec=mtm_exec,
            adv_row=panel.adv_20d[t],
            vol_row=panel.volatility_20d[t],
        )
        cash_before = state.cash
        self._apply_sells(day, want_sell & (~blocked_sell), state, cfg)
        freed_cash = max(0.0, state.cash - cash_before)
        if (
            defensive_col is not None
            and 0 <= defensive_col < exec_p.size
            and freed_cash > _ZERO_TOL
            and cfg.cash_target < 1.0 - _ZERO_TOL
        ):
            can_buy_def = bool(valid_exec[defensive_col]) and not bool(
                panel.is_suspended[t, defensive_col]
                or panel.is_one_word_limit[t, defensive_col]
                or (
                    cfg.price_mode != "next_open"
                    and panel.is_limit_up[t, defensive_col]
                )
            )
            if can_buy_def:
                buy_delta = np.zeros_like(delta_val)
                buy_delta[defensive_col] = freed_cash * max(
                    0.0, 1.0 - float(cfg.cash_target)
                )
                buy_mask = np.zeros(exec_p.size, dtype=np.bool_)
                buy_mask[defensive_col] = True
                def_day = _DayContext(
                    delta_val=buy_delta,
                    exec_p=exec_p,
                    valid_exec=valid_exec,
                    mtm_exec=mtm_exec,
                    adv_row=panel.adv_20d[t],
                    vol_row=panel.volatility_20d[t],
                )
                self._apply_buys(def_day, buy_mask, state, cfg)

    def _resolve_weights(
        self,
        panel: VectorizedMarketPanel,
        signals: FloatArray2D | None,
        target_weights: FloatArray2D | None,
        cfg: VectorizedBacktestConfig,
        *,
        active_rows: BoolArray1D | None = None,
    ) -> tuple[FloatArray2D, npt.NDArray[np.int64], npt.NDArray[np.int64]]:
        t_len = len(panel.dates)
        zero_counts = np.zeros(t_len, dtype=np.int64)
        if target_weights is not None:
            if target_weights.shape != panel.close.shape:
                msg = (
                    f"target_weights shape {target_weights.shape} "
                    f"does not match panel shape {panel.close.shape}"
                )
                raise ValueError(msg)
            return target_weights, zero_counts, zero_counts.copy()
        if signals is None:
            msg = (
                "VectorizedBacktestEngine.run requires either signals or target_weights"
            )
            raise ValueError(msg)
        if signals.shape != panel.close.shape:
            msg = (
                f"signals shape {signals.shape} "
                f"does not match panel shape {panel.close.shape}"
            )
            raise ValueError(msg)
        return _compute_target_weights_and_counts(
            signals,
            _TargetWeightSpec(
                top_k=cfg.top_k,
                exit_rank=cfg.exit_rank,
                weight_scheme=cfg.weight_scheme,
                allocation_method=cfg.allocation_method,
                cash_target=cfg.cash_target,
                max_single_weight=cfg.max_single_weight,
                min_weight=cfg.min_weight,
                turnover_penalty_lambda=cfg.turnover_penalty_lambda,
                max_industry_weight=cfg.max_industry_weight,
            ),
            panel=panel,
            active_rows=active_rows,
        )

    def _execute_rebalance_day(
        self,
        *,
        panel: VectorizedMarketPanel,
        t: int,
        target_w: FloatArray1D,
        exec_p: FloatArray1D,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
    ) -> None:
        valid_exec = np.isfinite(exec_p) & (exec_p > _ZERO_TOL)
        mtm_exec = np.where(valid_exec, exec_p, state.last_valid_close)
        current_val = state.shares * mtm_exec
        equity = state.cash + float(np.sum(current_val))
        if equity <= _ZERO_TOL:
            return

        target_w = np.where(np.isfinite(target_w), target_w, 0.0)
        if cfg.lot_size > 0:
            lot = float(cfg.lot_size)
            target_shares = np.where(
                valid_exec,
                np.floor((np.maximum(target_w, 0.0) * equity) / (exec_p * lot)) * lot,
                state.shares,
            )
            delta_val = (target_shares - state.shares) * mtm_exec
        else:
            delta_val = np.maximum(target_w, 0.0) * equity - current_val
        # For next_open execution, closing-price limit flags are not yet known at
        # market open; only suspension and one-word limit-locks block the open.
        if cfg.price_mode == "next_open":
            blocked_buy = (
                (~valid_exec) | panel.is_suspended[t] | panel.is_one_word_limit[t]
            )
            blocked_sell = (
                (~valid_exec) | panel.is_suspended[t] | panel.is_one_word_limit[t]
            )
        else:
            blocked_buy = (
                (~valid_exec)
                | panel.is_suspended[t]
                | panel.is_one_word_limit[t]
                | panel.is_limit_up[t]
            )
            blocked_sell = (
                (~valid_exec)
                | panel.is_suspended[t]
                | panel.is_one_word_limit[t]
                | panel.is_limit_down[t]
            )
        want_buy = delta_val > _ZERO_TOL
        want_sell = delta_val < -_ZERO_TOL
        state.blocked_buys += int(np.count_nonzero(want_buy & blocked_buy))
        state.blocked_sells += int(np.count_nonzero(want_sell & blocked_sell))

        day = _DayContext(
            delta_val=delta_val,
            exec_p=exec_p,
            valid_exec=valid_exec,
            mtm_exec=mtm_exec,
            adv_row=panel.adv_20d[t],
            vol_row=panel.volatility_20d[t],
        )
        self._apply_sells(day, want_sell & (~blocked_sell), state, cfg)
        self._apply_buys(day, want_buy & (~blocked_buy), state, cfg)

    def _apply_sells(
        self,
        day: _DayContext,
        sell_mask: BoolArray1D,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
    ) -> None:
        sell_val = np.where(sell_mask, -day.delta_val, 0.0)
        sellable = np.where(
            state.t_plus_1_vec,
            np.maximum(state.shares - state.bought_today, 0.0),
            state.shares,
        )
        sell_val = np.minimum(sell_val, sellable * day.mtm_exec)

        sell_val, capped = _cap_by_adv(sell_val, day.adv_row, cfg.max_adv_participation)
        state.adv_capped += capped

        sell_slip = _slippage_rate_vec(
            sell_val,
            day.adv_row,
            day.vol_row,
            base_bps=cfg.base_slippage_bps,
            impact_model=cfg.impact_model,
            impact_y=cfg.impact_y,
        )
        sell_shares = np.where(
            day.valid_exec & (sell_val > _ZERO_TOL), sell_val / day.exec_p, 0.0
        )
        if cfg.lot_size > 0:
            lot = float(cfg.lot_size)
            sell_shares = np.floor((sell_shares * (1.0 + _ZERO_TOL)) / lot) * lot
        sell_shares = np.minimum(sell_shares, state.shares)
        actual_val = sell_shares * day.exec_p
        fee_rate_vec = state.comm_rate + state.stamp_rate_vec + state.transfer_rate_vec
        # Sell execution price cannot fall below zero: cap sell slippage so net
        # sell proceeds (actual_val - fees - slip_cost) are strictly non-negative.
        capped_sell_slip = np.minimum(sell_slip, np.maximum(0.0, 1.0 - fee_rate_vec))
        fees = float(np.sum(actual_val * fee_rate_vec))
        slip_cost = float(np.sum(actual_val * capped_sell_slip))
        state.shares -= sell_shares
        state.cash += float(np.sum(actual_val)) - fees - slip_cost
        state.total_notional += float(np.sum(actual_val))
        state.total_fees += fees
        state.total_slippage += slip_cost

    def _apply_buys(
        self,
        day: _DayContext,
        buy_mask: BoolArray1D,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
    ) -> None:
        buy_val = np.where(buy_mask, day.delta_val, 0.0)
        buy_val, capped = _cap_by_adv(buy_val, day.adv_row, cfg.max_adv_participation)
        state.adv_capped += capped

        buy_slip = _slippage_rate_vec(
            buy_val,
            day.adv_row,
            day.vol_row,
            base_bps=cfg.base_slippage_bps,
            impact_model=cfg.impact_model,
            impact_y=cfg.impact_y,
        )
        fee_rate_vec = state.comm_rate + state.transfer_rate_vec
        required = float(np.sum(buy_val * (1.0 + fee_rate_vec + buy_slip)))
        if required > state.cash and required > _ZERO_TOL:
            buy_val = buy_val * max(0.0, state.cash / required)
            buy_slip = _slippage_rate_vec(
                buy_val,
                day.adv_row,
                day.vol_row,
                base_bps=cfg.base_slippage_bps,
                impact_model=cfg.impact_model,
                impact_y=cfg.impact_y,
            )

        buy_shares = np.where(
            day.valid_exec & (buy_val > _ZERO_TOL), buy_val / day.exec_p, 0.0
        )
        if cfg.lot_size > 0:
            lot = float(cfg.lot_size)
            buy_shares = np.floor((buy_shares * (1.0 + _ZERO_TOL)) / lot) * lot
        actual_val = buy_shares * day.exec_p
        fees = float(np.sum(actual_val * fee_rate_vec))
        slip_cost = float(np.sum(actual_val * buy_slip))
        outflow = float(np.sum(actual_val)) + fees + slip_cost
        if outflow > state.cash + _ZERO_TOL and outflow > _ZERO_TOL:
            trim = max(0.0, state.cash / outflow)
            buy_shares *= trim
            if cfg.lot_size > 0:
                lot = float(cfg.lot_size)
                buy_shares = np.floor(buy_shares / lot) * lot
            actual_val = buy_shares * day.exec_p
            fees = float(np.sum(actual_val * fee_rate_vec))
            slip_cost = float(np.sum(actual_val * buy_slip))
            outflow = float(np.sum(actual_val)) + fees + slip_cost

        state.shares += buy_shares
        state.bought_today += buy_shares
        state.cash = max(0.0, state.cash - outflow)
        state.total_notional += float(np.sum(actual_val))
        state.total_fees += fees
        state.total_slippage += slip_cost


def build_panel_from_dataframe(
    frame: pl.DataFrame,
    *,
    signal_col: str | None = None,
) -> tuple[VectorizedMarketPanel, FloatArray2D | None]:
    """Pivot a long Polars market panel into contiguous ``[T x N]`` Track 1 matrices."""
    if frame.is_empty():
        empty_f = np.zeros((0, 0), dtype=np.float64)
        empty_b = np.zeros((0, 0), dtype=np.bool_)
        return (
            VectorizedMarketPanel(
                dates=(),
                instrument_ids=(),
                open=empty_f,
                close=empty_f,
                vwap=empty_f,
                is_suspended=empty_b,
                is_one_word_limit=empty_b,
                is_limit_up=empty_b,
                is_limit_down=empty_b,
                adv_20d=empty_f,
                volatility_20d=empty_f,
            ),
            empty_f if signal_col is not None else None,
        )

    ordered = frame.sort(["trade_date", "instrument_id"])
    dates_raw = ordered["trade_date"].unique(maintain_order=True).to_list()
    inst_raw = ordered["instrument_id"].unique().sort().to_list()
    dates = tuple(str(d) for d in dates_raw)
    inst_ids = tuple(int(i) for i in inst_raw)
    date_to_idx = {d: i for i, d in enumerate(dates_raw)}
    inst_to_idx = {inst: j for j, inst in enumerate(inst_raw)}

    t_len = len(dates)
    n_len = len(inst_ids)

    row_t = np.fromiter(
        (date_to_idx[d] for d in ordered["trade_date"].to_list()),
        dtype=np.intp,
        count=ordered.height,
    )
    row_i = np.fromiter(
        (inst_to_idx[i] for i in ordered["instrument_id"].to_list()),
        dtype=np.intp,
        count=ordered.height,
    )

    def _fill_float(
        col_name: str, fallback: FloatArray2D | None = None
    ) -> FloatArray2D:
        out = (
            fallback.copy()
            if fallback is not None
            else np.full((t_len, n_len), np.nan, dtype=np.float64)
        )
        if col_name in ordered.columns:
            vals = (
                ordered[col_name]
                .cast(pl.Float64, strict=False)
                .fill_null(float("nan"))
                .to_numpy()
            )
            out[row_t, row_i] = vals
        return out

    def _fill_bool(col_name: str, default: bool = False) -> BoolArray2D:
        out = np.full((t_len, n_len), default, dtype=np.bool_)
        if col_name in ordered.columns:
            vals = (
                ordered[col_name]
                .cast(pl.Boolean, strict=False)
                .fill_null(default)
                .to_numpy()
            )
            out[row_t, row_i] = vals
        return out

    close_col, open_col, vwap_col, adv_col, high_col, low_col = _resolve_panel_columns(
        ordered.columns
    )
    if "volatility_20d" not in ordered.columns and close_col in ordered.columns:
        ordered = (
            ordered.sort(["instrument_id", "trade_date"])
            .with_columns(
                pl.col(close_col)
                .cast(pl.Float64, strict=False)
                .pct_change()
                .rolling_std(window_size=20, min_samples=2)
                .shift(1)
                .over("instrument_id")
                .fill_null(0.02)
                .alias("volatility_20d")
            )
            .sort(["trade_date", "instrument_id"])
        )

    close_mat = _fill_float(close_col)
    open_mat = _fill_float(open_col, fallback=close_mat)
    vwap_mat = _fill_float(vwap_col, fallback=close_mat)
    high_mat = _fill_float(high_col, fallback=close_mat) if high_col else None
    low_mat = _fill_float(low_col, fallback=close_mat) if low_col else None
    adv_mat = _fill_float(adv_col)
    vol_mat = _fill_float("volatility_20d")
    vol_mat = np.where(np.isfinite(vol_mat), vol_mat, 0.02)
    industries_by_date = _extract_pit_industries_by_date(ordered, dates, inst_ids)
    t_plus_1_mask = _extract_t_plus_1_mask(ordered, inst_ids)

    panel = VectorizedMarketPanel(
        dates=dates,
        instrument_ids=inst_ids,
        open=open_mat,
        close=close_mat,
        vwap=vwap_mat,
        is_suspended=_fill_bool("is_suspended", default=False),
        is_one_word_limit=_fill_bool("is_one_word_limit", default=False),
        is_limit_up=_fill_bool("is_limit_up", default=False),
        is_limit_down=_fill_bool("is_limit_down", default=False),
        adv_20d=adv_mat,
        volatility_20d=vol_mat,
        high=high_mat,
        low=low_mat,
        industries_by_date=industries_by_date,
        t_plus_1_mask=t_plus_1_mask,
    )
    sig_mat = _fill_float(signal_col) if signal_col is not None else None
    return panel, sig_mat


def _resolve_panel_columns(
    columns: list[str],
) -> tuple[str, str, str, str, str | None, str | None]:
    col_set = set(columns)
    close_col = "adj_close" if "adj_close" in col_set else "close"
    if close_col == "adj_close":
        open_col = next(
            (c for c in ("adj_open", "eq.open", "etf.open") if c in col_set), "open"
        )
        vwap_col = next(
            (c for c in ("adj_vwap", "eq.vwap", "etf.vwap") if c in col_set), "vwap"
        )
    else:
        open_col = "open"
        vwap_col = "vwap"
    adv_col = "adv_20d" if "adv_20d" in col_set else "eq.adv_20d"
    high_col = next(
        (c for c in ("eq.high", "etf.high", "market.high", "high") if c in col_set),
        None,
    )
    low_col = next(
        (c for c in ("eq.low", "etf.low", "market.low", "low") if c in col_set), None
    )
    return close_col, open_col, vwap_col, adv_col, high_col, low_col


def _extract_t_plus_1_mask(
    ordered: pl.DataFrame,
    inst_ids: tuple[int, ...],
) -> BoolArray1D | None:
    """Resolve per-instrument T+1 settlement mask from ``settlement_cycle``."""
    if "settlement_cycle" not in ordered.columns or not inst_ids:
        return None
    agg = (
        ordered.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("settlement_cycle").cast(pl.Int64, strict=False),
        )
        .drop_nulls("settlement_cycle")
        .group_by("instrument_id")
        .agg(pl.col("settlement_cycle").last().alias("sc"))
    )
    if agg.is_empty():
        return None
    sc_map = {int(r["instrument_id"]): int(r["sc"]) for r in agg.iter_rows(named=True)}
    return np.asarray([sc_map.get(iid, 1) > 0 for iid in inst_ids], dtype=np.bool_)


def _extract_pit_industries_by_date(
    ordered: pl.DataFrame,
    dates: tuple[str, ...],
    inst_ids: tuple[int, ...],
) -> tuple[tuple[str, ...], ...] | None:
    """Build strictly causal ``(T, N)`` per-date industry matrix (forward-fill only)."""
    ind_col = (
        "industry"
        if "industry" in ordered.columns
        else ("eq.industry" if "eq.industry" in ordered.columns else None)
    )
    if ind_col is None:
        return None
    date_to_idx = {d: i for i, d in enumerate(dates)}
    id_to_idx = {iid: j for j, iid in enumerate(inst_ids)}
    t_len = len(dates)
    n_len = len(inst_ids)
    grid: list[list[str | None]] = [[None] * n_len for _ in range(t_len)]
    for row in ordered.select("trade_date", "instrument_id", ind_col).iter_rows(
        named=True
    ):
        ti = date_to_idx.get(str(row["trade_date"]))
        ci = id_to_idx.get(int(row["instrument_id"]))
        if ti is not None and ci is not None and row[ind_col] is not None:
            raw = str(row[ind_col]).strip()
            if raw:
                grid[ti][ci] = raw

    # Strictly causal forward-fill along time axis: never peeks at future labels!
    last_known = ["Unclassified"] * n_len
    rows_out: list[tuple[str, ...]] = []
    for ti in range(t_len):
        row_vals = grid[ti]
        resolved: list[str] = []
        for ci in range(n_len):
            val = row_vals[ci]
            if val is not None:
                last_known[ci] = val
            resolved.append(last_known[ci])
        rows_out.append(tuple(resolved))
    return tuple(rows_out)
