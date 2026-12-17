"""StrategyV3 Block 4 adapter over CVXPYPortfolioOptimizer with turnover penalty."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from typing import Literal

import numpy as np
import numpy.typing as npt
from ditto_kernel.identity import InstrumentId

from ditto_portfolio.rebalancing.optimization_models import (
    OptimizationMethod,
    PortfolioConstructionPolicy,
    PortfolioOptimizationRequest,
)
from ditto_portfolio.rebalancing.optimizer import CVXPYPortfolioOptimizer

__all__ = [
    "TurnoverOptimizationInput",
    "TurnoverOptimizationOutput",
    "estimate_causal_covariance",
    "extract_causal_return_scenarios",
    "solve_turnover_penalized_weights",
]

_DEFAULT_TURNOVER_LAMBDA = 0.001
_DEFAULT_ALPHA_IC = 0.08
_DEFAULT_HORIZON_DAYS = 20
_ZERO_TOL = 1e-12
_VOL_FLOOR = 1e-6
_MATRIX_NDIM = 2
_MIN_COV_OBS = 5
_FALLBACK_DAILY_VAR = 0.0004


@dataclass(frozen=True, slots=True)
class TurnoverOptimizationInput:
    """Inputs for single-rebalance CVXPY portfolio allocation."""

    instrument_ids: tuple[int, ...]
    scores: tuple[float, ...]
    covariance: npt.NDArray[np.float64]
    current_weights: tuple[float, ...]
    industries: tuple[str | None, ...] | None = None
    cash_target: float = 0.0
    max_single_weight: float = 0.25
    min_weight: float = 0.0
    turnover_penalty_lambda: float | None = None
    max_industry_weight: float | None = None
    source_snapshot_id: str = "strategy-v3:cvxpy"
    method: Literal["mvo", "historical_cvar", "risk_parity"] = "mvo"
    scenario_returns: npt.NDArray[np.float64] | None = None
    alpha_ic: float = _DEFAULT_ALPHA_IC
    horizon_days: int = _DEFAULT_HORIZON_DAYS


@dataclass(frozen=True, slots=True)
class TurnoverOptimizationOutput:
    """Solved long-only weights plus solver provenance."""

    weights: tuple[float, ...]
    used_cvxpy: bool
    solver: str
    solver_status: str
    failure_code: str | None = None


def extract_causal_return_scenarios(
    close_window: npt.NDArray[np.float64],
) -> npt.NDArray[np.float64] | None:
    """Extract strictly causal ``(T_ret, N)`` daily return matrix from prices."""
    if close_window.ndim != _MATRIX_NDIM or close_window.shape[1] == 0:
        return None
    if close_window.shape[0] < _MIN_COV_OBS + 1:
        return None
    prev = close_window[:-1]
    curr = close_window[1:]
    valid = np.isfinite(prev) & np.isfinite(curr) & (prev > _ZERO_TOL)
    if int(np.count_nonzero(np.any(valid, axis=1))) < _MIN_COV_OBS:
        return None
    rets = np.where(valid, (curr - prev) / np.where(valid, prev, 1.0), 0.0)
    return np.ascontiguousarray(rets, dtype=np.float64)


def _ledoit_wolf_diag_shrinkage(
    rets: npt.NDArray[np.float64],
) -> npt.NDArray[np.float64]:
    """Shrink sample covariance analytically toward diagonal variance target."""
    t_obs, n = rets.shape
    centered = rets - np.mean(rets, axis=0, keepdims=True)
    sample = (centered.T @ centered) / float(max(1, t_obs - 1))
    sample = 0.5 * (sample + sample.T)
    target = np.diag(np.diag(sample))
    if t_obs <= 1 or n <= 1:
        return target + np.eye(n, dtype=np.float64) * 1e-6
    # Ledoit-Wolf (2004) analytical shrinkage intensity toward diagonal
    diff = sample - target
    delta_norm_sq = float(np.sum(diff * diff))
    if delta_norm_sq <= _ZERO_TOL:
        return sample + np.eye(n, dtype=np.float64) * 1e-6
    x2 = centered * centered
    # Sample variance of entries of centered.T @ centered / t_obs
    emp_cov_t = (centered.T @ centered) / float(t_obs)
    pi_mat = (x2.T @ x2) / float(t_obs) - emp_cov_t * emp_cov_t
    pi_sum = float(np.sum(pi_mat) - np.trace(pi_mat))
    shrinkage = max(0.0, min(1.0, (pi_sum / float(t_obs)) / delta_norm_sq))
    shrunk = (1.0 - shrinkage) * sample + shrinkage * target
    shrunk = 0.5 * (shrunk + shrunk.T)
    eigvals, eigvecs = np.linalg.eigh(shrunk)
    eigvals = np.maximum(eigvals, 1e-6)
    repaired = (eigvecs * eigvals) @ eigvecs.T
    return 0.5 * (repaired + repaired.T)


def estimate_causal_covariance(
    close_window: npt.NDArray[np.float64],
    fallback_vol: npt.NDArray[np.float64] | None = None,
) -> npt.NDArray[np.float64]:
    """Estimate strictly causal positive-definite Ledoit-Wolf shrunk covariance."""
    n = close_window.shape[1] if close_window.ndim == _MATRIX_NDIM else 0
    if n == 0:
        return np.zeros((0, 0), dtype=np.float64)
    if fallback_vol is not None and fallback_vol.size == n:
        safe_vol = np.where(
            np.isfinite(fallback_vol) & (fallback_vol > _VOL_FLOOR), fallback_vol, 0.02
        )
        diag_fallback = np.diag(safe_vol**2).astype(np.float64)
    else:
        diag_fallback = np.eye(n, dtype=np.float64) * _FALLBACK_DAILY_VAR
    rets = extract_causal_return_scenarios(close_window)
    if rets is None:
        return diag_fallback
    cov = _ledoit_wolf_diag_shrinkage(rets)
    cov = np.where(np.isfinite(cov), cov, 0.0)
    return cov


def _normalized_expected_returns(
    scores: tuple[float, ...],
    covariance: npt.NDArray[np.float64],
    *,
    alpha_ic: float = _DEFAULT_ALPHA_IC,
    horizon_days: int = _DEFAULT_HORIZON_DAYS,
) -> tuple[float, ...]:
    """Calibrate z-scores via Grinold-Kahn: alpha_i = IC * sigma_i * sqrt(H) * z_i."""
    arr = np.asarray(scores, dtype=np.float64)
    finite = np.isfinite(arr)
    if not np.any(finite):
        return tuple(0.0 for _ in scores)
    vals = np.where(finite, arr, float(np.mean(arr[finite])))
    std = float(np.std(vals))
    if std <= _ZERO_TOL:
        return tuple(0.0 for _ in scores)
    z = (vals - float(np.mean(vals))) / std
    diag_var = (
        np.diag(covariance) if covariance.shape == (len(scores), len(scores)) else None
    )
    if diag_var is not None:
        sigmas = np.sqrt(
            np.maximum(
                np.where(np.isfinite(diag_var), diag_var, _FALLBACK_DAILY_VAR), 1e-8
            )
        )
    else:
        sigmas = np.full(len(scores), math.sqrt(_FALLBACK_DAILY_VAR), dtype=np.float64)
    ic_scale = (
        max(0.0, float(alpha_ic)) if math.isfinite(alpha_ic) else _DEFAULT_ALPHA_IC
    )
    h_mult = math.sqrt(float(max(1, horizon_days)))
    return tuple(
        float(ic_scale * sigmas[i] * h_mult * z[i]) for i in range(len(scores))
    )


def _effective_investable_and_caps(
    inp: TurnoverOptimizationInput,
) -> tuple[float, tuple[str, ...] | None, tuple[tuple[str, float], ...]]:
    n = len(inp.instrument_ids)
    investable = max(0.0, 1.0 - float(inp.cash_target))
    max_single = min(1.0, max(_ZERO_TOL, float(inp.max_single_weight)))
    capacity = min(investable, n * max_single)

    if inp.max_industry_weight is None or inp.industries is None:
        return capacity, None, ()

    norm_industries = tuple(
        (str(ind).strip() if ind is not None and str(ind).strip() else "Unclassified")
        for ind in inp.industries
    )
    cap_val = min(1.0, max(_ZERO_TOL, float(inp.max_industry_weight)))
    counts = Counter(norm_industries)
    industry_capacity = sum(
        min(count * max_single, cap_val) for count in counts.values()
    )
    capacity = min(capacity, industry_capacity)
    industry_caps = tuple((ind, cap_val) for ind in sorted(counts))
    return capacity, norm_industries, industry_caps


def _fallback_constrained_weights(
    inp: TurnoverOptimizationInput,
    effective_investable: float,
    norm_industries: tuple[str, ...] | None,
) -> tuple[float, ...]:
    n = len(inp.instrument_ids)
    if n == 0 or effective_investable <= _ZERO_TOL:
        return tuple(0.0 for _ in range(n))
    max_single = min(1.0, max(_ZERO_TOL, float(inp.max_single_weight)))
    w = np.full(n, effective_investable / float(n), dtype=np.float64)
    w = np.minimum(w, max_single)
    if inp.max_industry_weight is not None and norm_industries is not None:
        cap = float(inp.max_industry_weight)
        by_ind: dict[str, list[int]] = {}
        for idx, ind in enumerate(norm_industries):
            by_ind.setdefault(ind, []).append(idx)
        for idxs in by_ind.values():
            ind_sum = float(np.sum(w[idxs]))
            if ind_sum > cap + _ZERO_TOL:
                w[idxs] *= cap / ind_sum
    return tuple(float(v) for v in w)


def _resolve_min_weight(
    inp: TurnoverOptimizationInput,
    *,
    n: int,
    effective_investable: float,
    norm_industries: tuple[str, ...] | None,
    industry_caps: tuple[tuple[str, float], ...],
) -> float:
    eff_min_weight = max(0.0, float(inp.min_weight))
    if (
        eff_min_weight > inp.max_single_weight
        or (n * eff_min_weight) > effective_investable + _ZERO_TOL
    ):
        return 0.0
    if eff_min_weight > 0.0 and norm_industries is not None and industry_caps:
        ind_counts = Counter(norm_industries)
        cap_map = dict(industry_caps)
        if any(
            count * eff_min_weight > cap_map.get(ind, 1.0) + _ZERO_TOL
            for ind, count in ind_counts.items()
        ):
            return 0.0
    return eff_min_weight


def _resolve_opt_method_and_scenarios(
    inp: TurnoverOptimizationInput,
    *,
    n: int,
) -> tuple[OptimizationMethod, npt.NDArray[np.float64] | None]:
    if inp.method == "historical_cvar":
        if (
            inp.scenario_returns is not None
            and inp.scenario_returns.ndim == _MATRIX_NDIM
            and inp.scenario_returns.shape[0] >= _MIN_COV_OBS
            and inp.scenario_returns.shape[1] == n
        ):
            return (
                OptimizationMethod.HISTORICAL_CVAR,
                np.ascontiguousarray(inp.scenario_returns, dtype=np.float64),
            )
        return OptimizationMethod.MVO, None
    if inp.method == "risk_parity":
        return OptimizationMethod.RISK_PARITY, None
    return OptimizationMethod.MVO, None


def solve_turnover_penalized_weights(
    inp: TurnoverOptimizationInput,
    *,
    optimizer: CVXPYPortfolioOptimizer | None = None,
) -> TurnoverOptimizationOutput:
    """Solve turnover-penalized MVO via CVXPYPortfolioOptimizer with hard caps."""
    n = len(inp.instrument_ids)
    if n == 0:
        return TurnoverOptimizationOutput(
            weights=(),
            used_cvxpy=True,
            solver="OSQP",
            solver_status="empty",
        )
    effective_investable, norm_industries, industry_caps = (
        _effective_investable_and_caps(inp)
    )
    if effective_investable <= _ZERO_TOL:
        return TurnoverOptimizationOutput(
            weights=tuple(0.0 for _ in range(n)),
            used_cvxpy=True,
            solver="OSQP",
            solver_status="zero_investable",
        )

    lam = (
        _DEFAULT_TURNOVER_LAMBDA
        if inp.turnover_penalty_lambda is None
        else max(0.0, float(inp.turnover_penalty_lambda))
    )
    eff_cash_target = max(0.0, min(1.0 - 1e-9, 1.0 - effective_investable))
    eff_min_weight = _resolve_min_weight(
        inp,
        n=n,
        effective_investable=effective_investable,
        norm_industries=norm_industries,
        industry_caps=industry_caps,
    )
    opt_method, scen_ret = _resolve_opt_method_and_scenarios(inp, n=n)

    policy = PortfolioConstructionPolicy(
        policy_id=f"strategy-v3-{opt_method.value}",
        version=1,
        method=opt_method,
        execution_mode="enforced",
        min_observations=(
            min(60, int(scen_ret.shape[0])) if scen_ret is not None else _MIN_COV_OBS
        ),
        turnover_penalty_bps=lam * 10_000.0,
        cash_target=eff_cash_target,
        max_weight=min(1.0, float(inp.max_single_weight)),
        min_weight=eff_min_weight,
        industry_caps=industry_caps,
    )
    cov = np.asarray(inp.covariance, dtype=np.float64)
    if cov.shape != (n, n):
        cov = np.eye(n, dtype=np.float64) * _FALLBACK_DAILY_VAR
    expected = _normalized_expected_returns(
        inp.scores, cov, alpha_ic=inp.alpha_ic, horizon_days=inp.horizon_days
    )
    horizon_scale = float(max(1, inp.horizon_days))
    opt_cov = cov * horizon_scale if opt_method is OptimizationMethod.MVO else cov
    candidate_w = tuple(effective_investable / float(n) for _ in range(n))
    current_w = tuple(
        max(0.0, float(w)) if math.isfinite(float(w)) else 0.0
        for w in inp.current_weights
    )
    if len(current_w) != n:
        current_w = tuple(0.0 for _ in range(n))

    req = PortfolioOptimizationRequest(
        policy=policy,
        instrument_ids=tuple(InstrumentId(int(i)) for i in inp.instrument_ids),
        covariance=opt_cov,
        scenario_returns=scen_ret,
        candidate_weights=candidate_w,
        current_weights=current_w,
        source_snapshot_ids=(inp.source_snapshot_id,),
        expected_returns=expected,
        industries=norm_industries,
    )
    solver = optimizer if optimizer is not None else CVXPYPortfolioOptimizer()
    result = solver.optimize(req)
    if result.success and len(result.weights) == n:
        return TurnoverOptimizationOutput(
            weights=result.weights,
            used_cvxpy=True,
            solver=result.solver,
            solver_status=result.solver_status,
        )

    fallback = _fallback_constrained_weights(inp, effective_investable, norm_industries)
    return TurnoverOptimizationOutput(
        weights=fallback,
        used_cvxpy=False,
        solver=result.solver,
        solver_status=result.solver_status,
        failure_code=result.failure_code,
    )
