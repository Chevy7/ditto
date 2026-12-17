"""Standalone CSCV Probability of Backtest Overfitting (Bailey et al. 2017)."""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

__all__ = ["CscvPboResult", "compute_cscv_pbo"]

_TRADING_DAYS_PER_YEAR = 244
_MIN_PARTITIONS = 4
_MIN_TRIALS = 2
_ZERO_TOL = 1e-12


@dataclass(frozen=True, slots=True)
class CscvPboResult:
    """Combinatorially Symmetric Cross-Validation (CSCV) overfitting estimate."""

    pbo: float
    logit_mean: float
    logit_median: float
    oos_rank_mean: float
    oos_sharpe_mean: float
    is_oos_rank_corr: float
    n_partitions: int
    n_combinations: int
    n_trials: int
    degradation_slope: float


def _sharpe_columns(
    matrix: npt.NDArray[np.float64],
    sqrt_ppy: float,
) -> npt.NDArray[np.float64]:
    """Compute column-wise annualized arithmetic Sharpe for ``(T, M)`` matrix."""
    means = np.mean(matrix, axis=0)
    stds = np.std(matrix, axis=0, ddof=1)
    safe = np.where(stds > _ZERO_TOL, stds, 1.0)
    return np.where(stds > _ZERO_TOL, sqrt_ppy * means / safe, 0.0)


def _select_combinations(
    n_partitions: int,
    max_combinations: int,
    *,
    seed: int = 42,
) -> list[tuple[int, ...]]:
    half = n_partitions // 2
    total = math.comb(n_partitions, half)
    if total <= max_combinations:
        return list(itertools.combinations(range(n_partitions), half))
    # Deterministic seeded uniform sampling without lexicographical bias
    rng = np.random.default_rng(seed)
    chosen_indices = {
        int(i) for i in rng.choice(total, size=max_combinations, replace=False)
    }
    selected: list[tuple[int, ...]] = []
    for idx, combo in enumerate(itertools.combinations(range(n_partitions), half)):
        if idx in chosen_indices:
            selected.append(combo)
            if len(selected) >= max_combinations:
                break
    return selected


def _average_ranks(vec: npt.NDArray[np.float64]) -> npt.NDArray[np.float64]:
    """Compute average tie-aware ranks in pure NumPy."""
    n = vec.size
    order = np.argsort(vec, kind="mergesort")
    sorted_v = vec[order]
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and abs(float(sorted_v[j] - sorted_v[i])) <= _ZERO_TOL:
            j += 1
        avg_r = 0.5 * (i + j - 1) + 1.0
        ranks[order[i:j]] = avg_r
        i = j
    return ranks


def _rank_corr_and_slope(
    is_vec: npt.NDArray[np.float64],
    oos_vec: npt.NDArray[np.float64],
) -> tuple[float, float]:
    """Compute Spearman rank correlation and OLS degradation slope."""
    is_var = float(np.var(is_vec))
    if is_var <= _ZERO_TOL:
        return 0.0, 0.0
    cov = float(np.mean((is_vec - np.mean(is_vec)) * (oos_vec - np.mean(oos_vec))))
    slope = cov / is_var

    r_is = _average_ranks(is_vec)
    r_oos = _average_ranks(oos_vec)
    r_is_var = float(np.var(r_is))
    r_oos_var = float(np.var(r_oos))
    if r_is_var <= _ZERO_TOL or r_oos_var <= _ZERO_TOL:
        return 0.0, slope
    r_cov = float(np.mean((r_is - np.mean(r_is)) * (r_oos - np.mean(r_oos))))
    spearman = r_cov / math.sqrt(r_is_var * r_oos_var)
    return float(max(-1.0, min(1.0, spearman))), slope


def _validate_cscv_inputs(
    trial_returns: Sequence[Sequence[float]] | npt.NDArray[np.float64],
    n_partitions: int,
) -> tuple[npt.NDArray[np.float64], int, int]:
    mat = np.asarray(trial_returns, dtype=np.float64)
    if mat.ndim != _MIN_TRIALS:
        raise ValueError("trial_returns must be a 2D array of shape (T, M)")
    t_len, m_trials = mat.shape
    if m_trials < _MIN_TRIALS:
        raise ValueError("CSCV PBO requires at least 2 trial columns")
    if n_partitions < _MIN_PARTITIONS or n_partitions % 2 != 0:
        raise ValueError("n_partitions must be an even integer >= 4")
    if t_len < n_partitions * 2:
        raise ValueError(
            f"trial_returns needs at least {n_partitions * 2} observations "
            + f"for {n_partitions} partitions"
        )
    return np.where(np.isfinite(mat), mat, 0.0), t_len, m_trials


def compute_cscv_pbo(
    trial_returns: Sequence[Sequence[float]] | npt.NDArray[np.float64],
    *,
    n_partitions: int = 8,
    max_combinations: int = 252,
    periods_per_year: int = _TRADING_DAYS_PER_YEAR,
    purge_days: int = 0,
) -> CscvPboResult:
    """
    Compute Probability of Backtest Overfitting (PBO) via CSCV.

    Parameters
    ----------
    trial_returns:
        2D float matrix of shape ``(T, M)`` containing aligned daily returns
        for ``M >= 2`` candidate parameterizations / strategies.
    n_partitions:
        Even number of chronological blocks ``S >= 4`` (default 8 -> 70 splits).
    max_combinations:
        Upper bound on evaluated ``C(S, S/2)`` combinations (default 252).
    periods_per_year:
        Annualization factor (default 244 A-share trading days).
    purge_days:
        Optional boundary purge (days) trimmed from IS blocks adjacent to OOS
        blocks to eliminate serial label leakage across split boundaries.

    """
    if purge_days < 0:
        raise ValueError("purge_days must be >= 0")
    clean, t_len, m_trials = _validate_cscv_inputs(trial_returns, n_partitions)
    block_size = t_len // n_partitions
    trimmed = clean[: block_size * n_partitions]
    blocks = [
        trimmed[i * block_size : (i + 1) * block_size] for i in range(n_partitions)
    ]

    sqrt_ppy = math.sqrt(periods_per_year)
    combos = _select_combinations(n_partitions, max_combinations)
    all_idx = set(range(n_partitions))

    logits: list[float] = []
    rel_ranks: list[float] = []
    chosen_is_sharpes: list[float] = []
    chosen_oos_sharpes: list[float] = []
    overfit_count = 0

    for is_indices in combos:
        oos_set = all_idx - set(is_indices)
        oos_indices = tuple(sorted(oos_set))
        is_parts: list[npt.NDArray[np.float64]] = []
        for b_idx in is_indices:
            blk = blocks[b_idx]
            if purge_days > 0 and blk.shape[0] > _MIN_TRIALS:
                trim_left = purge_days if (b_idx - 1) in oos_set else 0
                trim_right = purge_days if (b_idx + 1) in oos_set else 0
                if trim_left + trim_right < blk.shape[0] - 1:
                    end_s = (
                        blk.shape[0] - trim_right if trim_right > 0 else blk.shape[0]
                    )
                    blk = blk[trim_left:end_s]
            is_parts.append(blk)
        is_sharpes = _sharpe_columns(np.vstack(is_parts), sqrt_ppy)
        oos_sharpes = _sharpe_columns(
            np.vstack([blocks[i] for i in oos_indices]), sqrt_ppy
        )
        best_idx = int(np.argmax(is_sharpes))
        chosen_oos = float(oos_sharpes[best_idx])
        chosen_is_sharpes.append(float(is_sharpes[best_idx]))
        chosen_oos_sharpes.append(chosen_oos)

        # Strictly disjoint partition so trials within tol of chosen_oos are
        # never double-counted in both `less` and `equal` (no relative rtol).
        less = int(np.sum(oos_sharpes < chosen_oos - _ZERO_TOL))
        equal = int(np.sum(np.abs(oos_sharpes - chosen_oos) <= _ZERO_TOL))
        avg_rank = less + 0.5 * (equal + 1)
        omega = max(1e-6, min(1.0 - 1e-6, avg_rank / (m_trials + 1.0)))
        logit = math.log(omega / (1.0 - omega))

        rel_ranks.append(omega)
        logits.append(logit)
        if logit <= 0.0:
            overfit_count += 1

    corr, slope = _rank_corr_and_slope(
        np.asarray(chosen_is_sharpes, dtype=np.float64),
        np.asarray(chosen_oos_sharpes, dtype=np.float64),
    )

    return CscvPboResult(
        pbo=float(overfit_count / len(combos)),
        logit_mean=float(np.mean(logits)),
        logit_median=float(np.median(logits)),
        oos_rank_mean=float(np.mean(rel_ranks)),
        oos_sharpe_mean=float(np.mean(chosen_oos_sharpes)),
        is_oos_rank_corr=float(corr),
        n_partitions=n_partitions,
        n_combinations=len(combos),
        n_trials=m_trials,
        degradation_slope=float(slope),
    )
