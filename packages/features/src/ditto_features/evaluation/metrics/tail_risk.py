"""Tail risk metrics and Grinold-Kahn IR."""

from __future__ import annotations

import math

import polars as pl

from ditto_features.evaluation.report import TailRiskMetrics

from ._math import MIN_TAIL_OBSERVATIONS, scalar_to_float

__all__ = [
    "grinold_kahn_ir",
    "tail_risk_metrics",
]


# ---------------------------------------------------------------------------
# Tail risk metrics
# ---------------------------------------------------------------------------


def tail_risk_metrics(ls_daily: pl.Series) -> TailRiskMetrics:
    """
    Compute tail risk statistics from a daily long-short returns series.

    Args:
        ls_daily: Daily long-short returns as a Polars Series.

    Returns:
        A :class:`~ditto_features.evaluation.report.TailRiskMetrics` instance.
        Returns all zeros if the series is empty or has fewer than 2 elements.

    """
    n = len(ls_daily)
    if n < MIN_TAIL_OBSERVATIONS:
        return TailRiskMetrics(
            cvar_95=0.0,
            cvar_99=0.0,
            skewness=0.0,
            kurtosis=0.0,
            max_single_day_loss=scalar_to_float(ls_daily.min()) if n == 1 else 0.0,
        )

    sorted_vals = ls_daily.sort()

    # CVaR 95%: mean of worst 5%.
    cutoff_95 = max(1, math.ceil(n * 0.05))
    worst_95 = sorted_vals.slice(0, cutoff_95)
    cvar_95 = scalar_to_float(worst_95.mean())

    # CVaR 99%: mean of worst 1%.
    cutoff_99 = max(1, math.ceil(n * 0.01))
    worst_99 = sorted_vals.slice(0, cutoff_99)
    cvar_99 = scalar_to_float(worst_99.mean())

    # Skewness and excess kurtosis (Polars kurtosis defaults to fisher=True,
    # which already returns excess kurtosis relative to normal = 0.0).
    skewness = scalar_to_float(ls_daily.skew())
    kurtosis = scalar_to_float(ls_daily.kurtosis(fisher=True))

    # Max single day loss.
    max_single_day_loss = scalar_to_float(ls_daily.min())

    return TailRiskMetrics(
        cvar_95=cvar_95,
        cvar_99=cvar_99,
        skewness=skewness,
        kurtosis=kurtosis,
        max_single_day_loss=max_single_day_loss,
    )


# ---------------------------------------------------------------------------
# Grinold-Kahn IR
# ---------------------------------------------------------------------------


def grinold_kahn_ir(
    mean_ic: float,
    ic_std: float,
    ic_autocorr_lag1: float,
    breadth: float,
    rebalance_freq: int = 5,
    periods_per_year: int = 244,
) -> float:
    """
    Compute annualized Grinold-Kahn Information Ratio using the Fundamental Law.

    ``IR = mean_ic * sqrt(BR_effective)``

    where ``breadth`` is the annualized number of independent decision bets per
    year and ``BR_effective`` applies AR(1) serial-correlation adjustment across
    the ``rebalance_freq`` holding interval:

    ``rho_eff = rho ** rebalance_freq``
    ``BR_effective = breadth * (1 - rho_eff) / (1 + rho_eff)``

    Positive IC autocorrelation strictly shrinks effective breadth; ``mean_ic``
    (not ``mean_ic / ic_std``) enters the Fundamental Law.
    """
    _ = (ic_std, periods_per_year)
    if breadth <= 0 or rebalance_freq <= 0:
        return 0.0

    rho = max(-0.999, min(0.999, float(ic_autocorr_lag1)))
    rho_eff = rho**rebalance_freq
    br_effective = breadth * (1.0 - rho_eff) / (1.0 + rho_eff)
    if br_effective <= 0:
        return 0.0

    return mean_ic * math.sqrt(br_effective)
