"""Standalone Deflated Sharpe Ratio (Bailey & Lopez de Prado 2014) using 244 days."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist

import numpy as np
import numpy.typing as npt

__all__ = [
    "DeflatedSharpeResult",
    "compute_deflated_sharpe",
    "estimate_effective_trials",
    "expected_max_sharpe_under_null",
]

_TRADING_DAYS_PER_YEAR = 244
_EULER_MASCHERONI = 0.5772156649015329
_MIN_OBS = 3
_MIN_TRIAL_SAMPLES = 2
_ZERO_TOL = 1e-12
_STD_NORMAL = NormalDist(0.0, 1.0)


@dataclass(frozen=True, slots=True)
class DeflatedSharpeResult:
    """Deflated Sharpe Ratio diagnostic detached from promotion gates."""

    observed_sharpe: float
    expected_max_sharpe: float
    sharpe_std_error: float
    deflated_sharpe_prob: float
    n_trials: int
    n_observations: int
    skewness: float
    excess_kurtosis: float
    is_statistically_significant: bool


def estimate_effective_trials(
    trial_returns: Sequence[Sequence[float]] | npt.NDArray[np.float64],
) -> float:
    """
    Estimate effective number of independent trials ``N_eff`` for correlated sweeps.

    Uses mean pairwise correlation ``N_eff = 1 + (M - 1) * (1 - rho_bar)``
    where ``rho_bar = max(0, mean_offdiag(corr(R)))``, bounded in ``[1, M]``.
    """
    mat = np.asarray(trial_returns, dtype=np.float64)
    if mat.ndim != _MIN_TRIAL_SAMPLES or mat.shape[1] <= 1 or mat.shape[0] < _MIN_OBS:
        return float(max(1, mat.shape[1] if mat.ndim == _MIN_TRIAL_SAMPLES else 1))
    m_trials = mat.shape[1]
    clean = np.where(np.isfinite(mat), mat, 0.0)
    stds = np.std(clean, axis=0, ddof=1)
    valid_cols = stds > _ZERO_TOL
    if int(np.count_nonzero(valid_cols)) <= 1:
        return 1.0
    sub = clean[:, valid_cols]
    corr = np.corrcoef(sub, rowvar=False)
    corr = np.where(np.isfinite(corr), corr, 0.0)
    k = corr.shape[0]
    off_sum = float(np.sum(corr) - np.trace(corr))
    mean_rho = max(0.0, min(1.0, off_sum / float(k * (k - 1))))
    n_eff = 1.0 + float(m_trials - 1) * (1.0 - mean_rho)
    return float(max(1.0, min(float(m_trials), n_eff)))


def expected_max_sharpe_under_null(
    n_trials: float,
    *,
    sharpe_variance: float,
) -> float:
    """
    Compute expected maximum Sharpe ratio under the zero-alpha null hypothesis.

    Uses the False Strategy Theorem approximation (Bailey & Lopez de Prado 2014):
    ``E[max SR] = sqrt(V) * ((1 - gamma) * Phi^-1(1 - 1/N)
                             + gamma * Phi^-1(1 - 1/(N * e)))``.
    """
    if n_trials <= 1.0 or sharpe_variance <= _ZERO_TOL:
        return 0.0
    p1 = max(1e-12, min(1.0 - 1e-12, 1.0 - 1.0 / float(n_trials)))
    p2 = max(1e-12, min(1.0 - 1e-12, 1.0 - 1.0 / (float(n_trials) * math.e)))
    z1 = _STD_NORMAL.inv_cdf(p1)
    z2 = _STD_NORMAL.inv_cdf(p2)
    return float(
        math.sqrt(sharpe_variance)
        * ((1.0 - _EULER_MASCHERONI) * z1 + _EULER_MASCHERONI * z2)
    )


def compute_deflated_sharpe(
    daily_returns: Sequence[float] | npt.NDArray[np.float64],
    *,
    n_trials: int = 1,
    effective_n_trials: float | None = None,
    benchmark_sharpe: float = 0.0,
    trial_sharpes: Sequence[float] | npt.NDArray[np.float64] = (),
    periods_per_year: int = _TRADING_DAYS_PER_YEAR,
    significance_level: float = 0.95,
) -> DeflatedSharpeResult:
    """
    Compute Deflated Sharpe Ratio probability in ``[0, 1]`` for A-share daily returns.

    Parameters
    ----------
    daily_returns:
        Daily return sequence (decimal, e.g. 0.01 for +1%).
    n_trials:
        Total cumulative trial count across this strategy family (must be >= 1).
    effective_n_trials:
        Optional effective independent trial count ``N_eff`` for correlated
        parameter sweeps (defaults to ``n_trials`` when ``None``).
    benchmark_sharpe:
        Annualized benchmark Sharpe when ``n_trials == 1`` (default 0.0).
    trial_sharpes:
        Optional historical annualized Sharpe samples across trials to estimate
        cross-trial variance ``V[{SR_k}]`` accurately.
    periods_per_year:
        Annualization factor (default 244 A-share trading days).
    significance_level:
        Threshold for ``is_statistically_significant`` (default 0.95).

    """
    if n_trials < 1:
        raise ValueError("n_trials must be >= 1")
    if periods_per_year < 1:
        raise ValueError("periods_per_year must be >= 1")

    arr = np.asarray(daily_returns, dtype=np.float64)
    arr = arr[np.isfinite(arr)]
    n_obs = int(arr.size)
    if n_obs < _MIN_OBS:
        return DeflatedSharpeResult(
            observed_sharpe=0.0,
            expected_max_sharpe=benchmark_sharpe,
            sharpe_std_error=0.0,
            deflated_sharpe_prob=0.5,
            n_trials=n_trials,
            n_observations=n_obs,
            skewness=0.0,
            excess_kurtosis=0.0,
            is_statistically_significant=False,
        )

    mean_r = float(np.mean(arr))
    std_r = float(np.std(arr, ddof=1))
    if std_r <= _ZERO_TOL:
        return DeflatedSharpeResult(
            observed_sharpe=0.0,
            expected_max_sharpe=benchmark_sharpe,
            sharpe_std_error=0.0,
            deflated_sharpe_prob=0.5,
            n_trials=n_trials,
            n_observations=n_obs,
            skewness=0.0,
            excess_kurtosis=0.0,
            is_statistically_significant=False,
        )

    sqrt_ppy = math.sqrt(periods_per_year)
    sr_daily = mean_r / std_r
    sr_ann = sr_daily * sqrt_ppy

    centered = arr - mean_r
    m2 = float(np.mean(centered**2))
    m3 = float(np.mean(centered**3))
    m4 = float(np.mean(centered**4))
    skew = m3 / (m2**1.5) if m2 > _ZERO_TOL else 0.0
    raw_kurt = m4 / (m2**2) if m2 > _ZERO_TOL else 3.0
    excess_kurt = raw_kurt - 3.0

    # Variance of per-period Sharpe across trials (supports correlated N_eff)
    eff_n = (
        max(1.0, float(effective_n_trials))
        if effective_n_trials is not None and math.isfinite(effective_n_trials)
        else float(n_trials)
    )
    clean_trials = [float(s) for s in trial_sharpes if math.isfinite(s)]
    if eff_n > 1.0:
        if len(clean_trials) >= _MIN_TRIAL_SAMPLES:
            daily_trials = np.asarray(clean_trials, dtype=np.float64) / sqrt_ppy
            var_sr_daily = max(float(np.var(daily_trials, ddof=1)), 1.0 / n_obs)
        else:
            # Asymptotic null variance of a daily Sharpe estimate is 1 / T
            var_sr_daily = 1.0 / n_obs
        sr_star_daily = expected_max_sharpe_under_null(
            eff_n,
            sharpe_variance=var_sr_daily,
        )
        sr_star_daily = max(sr_star_daily, benchmark_sharpe / sqrt_ppy)
    else:
        sr_star_daily = benchmark_sharpe / sqrt_ppy

    sr_star_ann = sr_star_daily * sqrt_ppy

    # Non-normality adjusted variance of SR_hat (Lo 2002 / Mertens 2002 / B&LdP 2014)
    denom_var = (
        1.0 - skew * sr_daily + ((raw_kurt - 1.0) / 4.0) * (sr_daily**2)
    ) / max(1, n_obs - 1)
    se_daily = math.sqrt(max(denom_var, _ZERO_TOL))
    z_score = (sr_daily - sr_star_daily) / se_daily
    dsr_prob = float(_STD_NORMAL.cdf(z_score))

    return DeflatedSharpeResult(
        observed_sharpe=float(sr_ann),
        expected_max_sharpe=float(sr_star_ann),
        sharpe_std_error=float(se_daily * sqrt_ppy),
        deflated_sharpe_prob=dsr_prob,
        n_trials=n_trials,
        n_observations=n_obs,
        skewness=float(skew),
        excess_kurtosis=float(excess_kurt),
        is_statistically_significant=dsr_prob >= significance_level,
    )
