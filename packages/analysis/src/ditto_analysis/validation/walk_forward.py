"""Flexible Walk-Forward splitter with chronological Purge & Embargo."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

import numpy as np

__all__ = [
    "WalkForwardFoldMetrics",
    "WalkForwardSplit",
    "WalkForwardSummary",
    "WalkForwardVerificationStatus",
    "build_walk_forward_splits",
    "summarize_walk_forward",
]

type WalkForwardVerificationStatus = Literal["verified", "insufficient_window"]

_TRADING_DAYS_PER_YEAR = 244
_MIN_RETURNS = 2
_ZERO_TOL = 1e-12


@dataclass(frozen=True, slots=True)
class WalkForwardSplit:
    """One chronological Walk-Forward train/test split with Purge & Embargo bounds."""

    fold_index: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    purged_days: int
    embargo_days: int
    train_indices: tuple[int, ...]
    test_indices: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class WalkForwardFoldMetrics:
    """In-sample vs out-of-sample metrics for a single Walk-Forward fold."""

    fold_index: int
    train_start: str
    train_end: str
    test_start: str
    test_end: str
    in_sample_sharpe: float
    out_of_sample_sharpe: float
    out_of_sample_annual_return_pct: float
    out_of_sample_max_drawdown_pct: float
    best_params: Mapping[str, float | int | str]


@dataclass(frozen=True, slots=True)
class WalkForwardSummary:
    """Aggregated out-of-sample Walk-Forward verification summary."""

    folds: tuple[WalkForwardFoldMetrics, ...]
    oos_sharpe_mean: float
    oos_sharpe_median: float
    oos_positive_fold_ratio: float
    is_oos_sharpe_ratio: float
    combined_oos_return_pct: float
    combined_oos_sharpe: float
    verification_status: WalkForwardVerificationStatus = "verified"
    required_min_days: int | None = None
    observed_days: int | None = None


def build_walk_forward_splits(
    dates: Sequence[str],
    *,
    train_days: int,
    test_days: int,
    step_days: int | None = None,
    purge_days: int = 5,
    embargo_days: int = 5,
    expanding: bool = False,
) -> tuple[WalkForwardSplit, ...]:
    """
    Generate rolling or expanding Walk-Forward splits with Purge & Embargo.

    Supports arbitrary short/long horizons (including 2-3y ETF/STAR/BSE windows)
    with no 96-month or 37-month hard floor.

    Chronological layout for fold ``k``:
      - Raw training block ends at ``raw_train_end`` (exclusive).
      - ``purge_days`` immediately preceding ``test_start`` are dropped from
        training so labels whose forward horizon overlaps the test boundary
        cannot leak into parameter selection.
      - Test block runs ``[test_start, test_end)``.
      - ``embargo_days`` records the post-test buffer applied when evaluating
        subsequent rolling boundaries.
    """
    if train_days < 1:
        raise ValueError("train_days must be >= 1")
    if test_days < 1:
        raise ValueError("test_days must be >= 1")
    if purge_days < 0:
        raise ValueError("purge_days must be >= 0")
    if embargo_days < 0:
        raise ValueError("embargo_days must be >= 0")

    step = test_days if step_days is None else step_days
    if step < 1:
        raise ValueError("step_days must be >= 1")

    n = len(dates)
    effective_train = train_days - purge_days
    if effective_train < 1:
        raise ValueError("train_days must exceed purge_days by at least 1 day")

    splits: list[WalkForwardSplit] = []
    fold_idx = 0
    cursor = 0
    while True:
        raw_train_start = 0 if expanding else cursor
        raw_train_end = cursor + train_days
        test_start_idx = raw_train_end
        test_end_idx = test_start_idx + test_days
        if test_end_idx > n:
            break

        train_end_idx = raw_train_end - purge_days
        if train_end_idx <= raw_train_start:
            break

        train_idxs = tuple(range(raw_train_start, train_end_idx))
        test_idxs = tuple(range(test_start_idx, test_end_idx))
        splits.append(
            WalkForwardSplit(
                fold_index=fold_idx,
                train_start=dates[train_idxs[0]],
                train_end=dates[train_idxs[-1]],
                test_start=dates[test_idxs[0]],
                test_end=dates[test_idxs[-1]],
                purged_days=purge_days,
                embargo_days=embargo_days,
                train_indices=train_idxs,
                test_indices=test_idxs,
            )
        )
        fold_idx += 1
        cursor += step + embargo_days

    return tuple(splits)


def summarize_walk_forward(
    folds: Sequence[WalkForwardFoldMetrics],
    *,
    combined_oos_daily_returns: Sequence[float] = (),
    periods_per_year: int = _TRADING_DAYS_PER_YEAR,
    required_min_days: int | None = None,
    observed_days: int | None = None,
) -> WalkForwardSummary:
    """Aggregate fold-level IS/OOS metrics and stitched OOS daily returns."""
    fold_tuple = tuple(folds)
    if not fold_tuple:
        return WalkForwardSummary(
            folds=(),
            oos_sharpe_mean=0.0,
            oos_sharpe_median=0.0,
            oos_positive_fold_ratio=0.0,
            is_oos_sharpe_ratio=0.0,
            combined_oos_return_pct=0.0,
            combined_oos_sharpe=0.0,
            verification_status="insufficient_window",
            required_min_days=required_min_days,
            observed_days=observed_days,
        )

    is_arr = np.array([f.in_sample_sharpe for f in fold_tuple], dtype=np.float64)
    oos_arr = np.array([f.out_of_sample_sharpe for f in fold_tuple], dtype=np.float64)
    is_mean = float(np.mean(is_arr))
    oos_mean = float(np.mean(oos_arr))
    oos_median = float(np.median(oos_arr))
    pos_ratio = float(np.mean(oos_arr > 0.0))
    ratio = oos_mean / is_mean if abs(is_mean) > _ZERO_TOL else 0.0

    combined_ret_pct = 0.0
    combined_sharpe = 0.0
    if combined_oos_daily_returns:
        rets = np.asarray(combined_oos_daily_returns, dtype=np.float64)
        rets = rets[np.isfinite(rets)]
        if rets.size > 0:
            combined_ret_pct = float((np.prod(1.0 + rets) - 1.0) * 100.0)
        if rets.size >= _MIN_RETURNS:
            std = float(np.std(rets, ddof=1))
            if std > _ZERO_TOL:
                combined_sharpe = float(
                    math.sqrt(periods_per_year) * float(np.mean(rets)) / std
                )

    return WalkForwardSummary(
        folds=fold_tuple,
        oos_sharpe_mean=oos_mean,
        oos_sharpe_median=oos_median,
        oos_positive_fold_ratio=pos_ratio,
        is_oos_sharpe_ratio=ratio,
        combined_oos_return_pct=combined_ret_pct,
        combined_oos_sharpe=combined_sharpe,
        verification_status="verified",
        required_min_days=required_min_days,
        observed_days=observed_days,
    )
