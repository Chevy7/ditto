"""StrategyV3 Block 4 adapter over CVXPYPortfolioOptimizer with turnover penalty."""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass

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
    "solve_turnover_penalized_weights",
]

_DEFAULT_TURNOVER_LAMBDA = 0.001
_ALPHA_SCALE = 0.005
_ZERO_TOL = 1e-12
_VOL_FLOOR = 1e-6
_MATRIX_NDIM = 2
_MIN_COV_OBS = 5
_FALLBACK_DAILY_VAR = 0.0004


@dataclass(frozen=True, slots=True)
class TurnoverOptimizationInput:
    """Inputs for single-rebalance CVXPY turnover-penalized allocation."""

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


@dataclass(frozen=True, slots=True)
class TurnoverOptimizationOutput:
    """Solved long-only weights plus solver provenance."""

    weights: tuple[float, ...]
    used_cvxpy: bool
    solver: str
    solver_status: str
    failure_code: str | None = None


def estimate_causal_covariance(
    close_window: npt.NDArray[np.float64],
    fallback_vol: npt.NDArray[np.float64] | None = None,
) -> npt.NDArray[np.float64]:
    """Estimate strictly causal positive-definite daily return covariance."""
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
    if close_window.shape[0] < _MIN_COV_OBS + 1:
        return diag_fallback
    prev = close_window[:-1]
    curr = close_window[1:]
    valid = np.isfinite(prev) & np.isfinite(curr) & (prev > _ZERO_TOL)
    if int(np.count_nonzero(np.any(valid, axis=1))) < _MIN_COV_OBS:
        return diag_fallback
    rets = np.where(valid, (curr - prev) / np.where(valid, prev, 1.0), 0.0)
    cov = np.atleast_2d(np.cov(rets, rowvar=False)).astype(np.float64)
    cov = np.where(np.isfinite(cov), cov, 0.0)
    # Symmetrize & add tiny ridge to guarantee strict positive definiteness.
    cov = 0.5 * (cov + cov.T) + np.eye(n, dtype=np.float64) * 1e-6
    return cov


def _normalized_expected_returns(scores: tuple[float, ...]) -> tuple[float, ...]:
    arr = np.asarray(scores, dtype=np.float64)
    finite = np.isfinite(arr)
    if not np.any(finite):
        return tuple(0.0 for _ in scores)
    vals = np.where(finite, arr, float(np.mean(arr[finite])))
    std = float(np.std(vals))
    if std <= _ZERO_TOL:
        return tuple(0.0 for _ in scores)
    z = (vals - float(np.mean(vals))) / std
    return tuple(float(v * _ALPHA_SCALE) for v in z)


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
    eff_min_weight = max(0.0, float(inp.min_weight))
    if (
        eff_min_weight > inp.max_single_weight
        or (n * eff_min_weight) > effective_investable + _ZERO_TOL
    ):
        eff_min_weight = 0.0
    elif eff_min_weight > 0.0 and norm_industries is not None and industry_caps:
        ind_counts = Counter(norm_industries)
        cap_map = dict(industry_caps)
        if any(
            count * eff_min_weight > cap_map.get(ind, 1.0) + _ZERO_TOL
            for ind, count in ind_counts.items()
        ):
            eff_min_weight = 0.0

    policy = PortfolioConstructionPolicy(
        policy_id="strategy-v3-turnover-mvo",
        version=1,
        method=OptimizationMethod.MVO,
        execution_mode="enforced",
        turnover_penalty_bps=lam * 10_000.0,
        cash_target=eff_cash_target,
        max_weight=min(1.0, float(inp.max_single_weight)),
        min_weight=eff_min_weight,
        industry_caps=industry_caps,
    )
    cov = np.asarray(inp.covariance, dtype=np.float64)
    if cov.shape != (n, n):
        cov = np.eye(n, dtype=np.float64) * _FALLBACK_DAILY_VAR
    expected = _normalized_expected_returns(inp.scores)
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
        covariance=cov,
        scenario_returns=None,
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
