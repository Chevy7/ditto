"""Unit tests for CVXPY turnover-penalized StrategyV3 Block 4 weight solver."""

from __future__ import annotations

import numpy as np
import pytest
from ditto_portfolio.rebalancing.turnover_optimizer import (
    TurnoverOptimizationInput,
    solve_turnover_penalized_weights,
)


def _sample_covariance(n: int) -> np.ndarray:
    rng = np.random.default_rng(42)
    a = rng.normal(0.0, 0.015, size=(60, n))
    cov = np.atleast_2d(np.cov(a, rowvar=False)).astype(np.float64)
    return cov + np.eye(n, dtype=np.float64) * 1e-5


def test_cvxpy_turnover_penalty_monotonically_reduces_turnover() -> None:
    """Increasing turnover_penalty_lambda shrinks L1 turnover toward current weights."""
    cov = _sample_covariance(4)
    current = (0.40, 0.35, 0.15, 0.10)
    # Scores strongly favor instruments 3 & 4 (currently underweighted)
    scores = (-1.0, -0.5, 0.8, 1.5)
    ids = (101, 102, 103, 104)

    turnovers: list[float] = []
    for lam in (0.0, 0.005, 0.05):
        out = solve_turnover_penalized_weights(
            TurnoverOptimizationInput(
                instrument_ids=ids,
                scores=scores,
                covariance=cov,
                current_weights=current,
                cash_target=0.0,
                max_single_weight=0.50,
                min_weight=0.0,
                turnover_penalty_lambda=lam,
            )
        )
        assert out.used_cvxpy is True
        assert out.solver == "OSQP"
        assert sum(out.weights) == pytest.approx(1.0, abs=1e-4)
        assert all(0.0 <= w <= 0.50 + 1e-5 for w in out.weights)
        l1 = sum(abs(w - c) for w, c in zip(out.weights, current, strict=True))
        turnovers.append(l1)

    assert turnovers[0] > turnovers[1] > turnovers[2]


def test_cvxpy_turnover_optimizer_enforces_single_and_sw_industry_caps() -> None:
    """Both max_single_weight and max_industry_weight are strictly enforced."""
    cov = _sample_covariance(4)
    # First 3 stocks in same industry "电子" with highest scores; 4th in "银行"
    out = solve_turnover_penalized_weights(
        TurnoverOptimizationInput(
            instrument_ids=(1, 2, 3, 4),
            scores=(3.0, 2.5, 2.0, 0.1),
            covariance=cov,
            current_weights=(0.25, 0.25, 0.25, 0.25),
            industries=("电子", "电子", "电子", "银行"),
            cash_target=0.0,
            max_single_weight=0.45,
            max_industry_weight=0.55,
            turnover_penalty_lambda=0.001,
        )
    )
    assert out.used_cvxpy is True
    elec_w = out.weights[0] + out.weights[1] + out.weights[2]
    bank_w = out.weights[3]
    assert elec_w <= 0.55 + 1e-4
    assert bank_w <= 0.45 + 1e-4
    assert sum(out.weights) == pytest.approx(1.0, abs=1e-4)


def test_cvxpy_turnover_optimizer_clamps_investable_when_industry_cap_binds_total() -> (
    None
):
    """When one capped industry binds total exposure, excess stays in cash."""
    cov = _sample_covariance(2)
    out = solve_turnover_penalized_weights(
        TurnoverOptimizationInput(
            instrument_ids=(1, 2),
            scores=(2.0, 1.0),
            covariance=cov,
            current_weights=(0.0, 0.0),
            industries=("电子", "电子"),
            cash_target=0.0,
            max_single_weight=0.30,
            max_industry_weight=0.40,
            turnover_penalty_lambda=0.002,
        )
    )
    assert out.used_cvxpy is True
    assert sum(out.weights) == pytest.approx(0.40, abs=1e-4)
    assert all(w <= 0.30 + 1e-4 for w in out.weights)
