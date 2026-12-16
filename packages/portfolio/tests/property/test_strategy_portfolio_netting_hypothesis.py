"""Property & unit tests for StrategyPortfolio weighting, analytics & netting."""

from __future__ import annotations

import math

import numpy as np
import pytest
from ditto_portfolio.strategy_portfolio_netting import (
    compute_portfolio_analytics,
    compute_strategy_member_weights,
    net_strategy_targets,
)
from hypothesis import given, settings
from hypothesis import strategies as st


@settings(max_examples=100, deadline=None)
@given(
    raw_member_weights=st.lists(
        st.floats(min_value=0.05, max_value=1.0, allow_nan=False, allow_infinity=False),
        min_size=2,
        max_size=5,
    ),
    capital=st.floats(
        min_value=100_000.0,
        max_value=50_000_000.0,
        allow_nan=False,
        allow_infinity=False,
    ),
    data=st.data(),
)
def test_netting_exact_weighted_sum_and_turnover_conservation_property(
    raw_member_weights: list[float],
    capital: float,
    data: st.DataObject,
) -> None:
    """Property: net weight == exact weighted sum & gross - net == 2 * sum(offset)."""
    n_strats = len(raw_member_weights)
    total_mw = sum(raw_member_weights)
    member_weights = {
        f"s{i}": raw_member_weights[i] / total_mw for i in range(n_strats)
    }
    symbols = [101, 102, 103, 104]
    cur_map: dict[str, dict[int, float]] = {}
    tgt_map: dict[str, dict[int, float]] = {}

    for sid in member_weights:
        c_raw = data.draw(
            st.lists(
                st.floats(
                    min_value=0.0, max_value=0.4, allow_nan=False, allow_infinity=False
                ),
                min_size=len(symbols),
                max_size=len(symbols),
            )
        )
        t_raw = data.draw(
            st.lists(
                st.floats(
                    min_value=0.0, max_value=0.4, allow_nan=False, allow_infinity=False
                ),
                min_size=len(symbols),
                max_size=len(symbols),
            )
        )
        c_sum = sum(c_raw)
        t_sum = sum(t_raw)
        c_scale = 1.0 / c_sum if c_sum > 1.0 else 1.0
        t_scale = 1.0 / t_sum if t_sum > 1.0 else 1.0
        cur_map[sid] = {
            sym: val * c_scale for sym, val in zip(symbols, c_raw, strict=True)
        }
        tgt_map[sid] = {
            sym: val * t_scale for sym, val in zip(symbols, t_raw, strict=True)
        }

    res = net_strategy_targets(
        member_weights=member_weights,
        strategy_target_weights=tgt_map,
        strategy_current_weights=cur_map,
        total_capital_cny=capital,
    )

    # 1) Exact net target weight == sum_s w_s * target_{s, i}
    for sym in symbols:
        expected_net = sum(
            member_weights[sid] * tgt_map[sid].get(sym, 0.0) for sid in member_weights
        )
        actual_net = res.net_target_weights.get(sym, 0.0)
        assert actual_net == pytest.approx(expected_net, abs=1e-12)

    # 2) Turnover conservation: 0 <= net <= gross and gross - net == 2 * sum(offset)
    assert res.net_turnover >= -1e-12
    assert res.gross_turnover + 1e-12 >= res.net_turnover
    total_offset = sum(d.offset_weight for d in res.symbol_details)
    assert res.saved_turnover == pytest.approx(2.0 * total_offset, abs=1e-12)
    assert res.gross_turnover - res.net_turnover == pytest.approx(
        res.saved_turnover, abs=1e-12
    )
    assert res.netting_saved_cny == pytest.approx(
        res.saved_turnover * capital, rel=1e-10, abs=1e-6
    )


def test_exact_offsetting_buy_and_sell_produces_zero_net_turnover() -> None:
    """Equal offsetting buy and sell across strategies produce zero net turnover."""
    res = net_strategy_targets(
        member_weights={"strat-a": 0.5, "strat-b": 0.5},
        strategy_current_weights={
            "strat-a": {101: 0.0, 102: 0.8},
            "strat-b": {101: 0.8, 102: 0.0},
        },
        strategy_target_weights={
            "strat-a": {101: 0.8, 102: 0.0},
            "strat-b": {101: 0.0, 102: 0.8},
        },
        total_capital_cny=1_000_000.0,
    )
    assert res.net_target_weights[101] == pytest.approx(0.4, abs=1e-12)
    assert res.net_target_weights[102] == pytest.approx(0.4, abs=1e-12)
    assert res.gross_turnover == pytest.approx(1.6, abs=1e-12)
    assert res.net_turnover == pytest.approx(0.0, abs=1e-12)
    assert res.saved_turnover == pytest.approx(1.6, abs=1e-12)
    assert res.netting_saved_cny == pytest.approx(1_600_000.0, abs=1e-6)
    assert res.netting_efficiency_pct == pytest.approx(100.0, abs=1e-9)
    for detail in res.symbol_details:
        assert detail.net_delta_weight == pytest.approx(0.0, abs=1e-12)
        assert detail.offset_weight == pytest.approx(0.4, abs=1e-12)


def test_weighting_modes_and_portfolio_analytics() -> None:
    """Verify weighting modes, correlation matrix & combined NAV analytics."""
    rng = np.random.default_rng(42)
    n_days = 60
    dates = [f"2026-01-{d:02d}" for d in range(1, 31)] + [
        f"2026-02-{d:02d}" for d in range(1, 31)
    ]
    # Low-vol strategy s1, high-vol strategy s2, negatively correlated s3
    base = rng.normal(0.0005, 0.006, size=n_days)
    r1 = base.tolist()
    r2 = (rng.normal(0.0008, 0.025, size=n_days)).tolist()
    r3 = (-0.7 * base + rng.normal(0.0004, 0.008, size=n_days)).tolist()
    returns = {"s1": r1, "s2": r2, "s3": r3}

    # Fixed weights
    w_fixed = compute_strategy_member_weights(
        ["s1", "s2", "s3"],
        weighting_mode="fixed",
        fixed_weights={"s1": 0.5, "s2": 0.3, "s3": 0.2},
    )
    assert w_fixed == pytest.approx({"s1": 0.5, "s2": 0.3, "s3": 0.2})

    # Inverse-vol gives lower-vol s1 higher weight than high-vol s2
    w_iv = compute_strategy_member_weights(
        ["s1", "s2", "s3"],
        weighting_mode="inverse_vol",
        return_series=returns,
    )
    assert sum(w_iv.values()) == pytest.approx(1.0, abs=1e-12)
    assert w_iv["s1"] > w_iv["s2"]

    # Risk parity equalizes risk contributions
    w_rp = compute_strategy_member_weights(
        ["s1", "s2", "s3"],
        weighting_mode="risk_parity",
        return_series=returns,
    )
    assert sum(w_rp.values()) == pytest.approx(1.0, abs=1e-12)
    assert w_rp["s1"] > w_rp["s2"]

    # Full analytics
    analytics = compute_portfolio_analytics(
        strategy_ids=["s1", "s2", "s3"],
        weighting_mode="risk_parity",
        aligned_dates=dates,
        return_series=returns,
        rolling_window=20,
    )
    assert analytics.strategy_ids == ("s1", "s2", "s3")
    assert len(analytics.correlation_matrix) == 3
    for i in range(3):
        assert analytics.correlation_matrix[i][i] == pytest.approx(1.0, abs=1e-12)
        for j in range(3):
            assert analytics.correlation_matrix[i][j] == pytest.approx(
                analytics.correlation_matrix[j][i], abs=1e-12
            )
            assert -1.0 <= analytics.correlation_matrix[i][j] <= 1.0
    # s1 and s3 are negatively correlated
    assert analytics.correlation_matrix[0][2] < -0.2
    assert len(analytics.rolling_correlations) > 0
    assert len(analytics.combined.nav_series) == n_days
    assert math.isfinite(analytics.combined.sharpe)
    # Negatively correlated strategies achieve diversification ratio > 1.0
    assert analytics.combined.diversification_ratio > 1.0
