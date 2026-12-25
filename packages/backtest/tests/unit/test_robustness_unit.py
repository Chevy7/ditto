"""Unit tests for Stage N4C backtest robustness stress 3-pack."""

from __future__ import annotations

from datetime import date, timedelta
from itertools import pairwise

import numpy as np
import pytest
from ditto_backtest.robustness import (
    DEFAULT_COST_MULTIPLIERS,
    interpolate_breakeven_multiplier,
    run_block_bootstrap,
    run_cost_sensitivity,
    run_rebalance_timing_sensitivity,
)
from ditto_backtest.vectorized.engine import select_rebalance_mask
from ditto_backtest.vectorized.models import (
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)


def _synthetic_panel(
    n_days: int = 80, n_assets: int = 6
) -> tuple[VectorizedMarketPanel, np.ndarray]:
    """Build deterministic multi-asset panel with rotating signals and clean trends."""
    days: list[str] = []
    cur = date(2024, 1, 2)
    while len(days) < n_days:
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur += timedelta(days=1)

    rng = np.random.default_rng(12345)
    t_len = len(days)
    close = np.zeros((t_len, n_assets), dtype=np.float64)
    open_p = np.zeros((t_len, n_assets), dtype=np.float64)
    signals = np.zeros((t_len, n_assets), dtype=np.float64)

    # Create mild positive alpha correlated with oscillating signals so turnover is real
    for j in range(n_assets):
        px = 10.0 + j * 2.0
        for t in range(t_len):
            phase = np.sin(2.0 * np.pi * (t / 15.0) + j * 0.9)
            signals[t, j] = phase
            # Next-day drift lightly aligns with prior signal -> realistic alpha
            prev_sig = signals[t - 1, j] if t > 0 else 0.0
            daily_ret = 0.0022 * prev_sig + float(rng.normal(0.0004, 0.008))
            open_p[t, j] = px * (1.0 + 0.3 * daily_ret)
            px = max(1.0, px * (1.0 + daily_ret))
            close[t, j] = px

    panel = VectorizedMarketPanel(
        dates=tuple(days),
        instrument_ids=tuple(range(1, n_assets + 1)),
        open=open_p,
        close=close,
        vwap=(open_p + close) * 0.5,
        is_suspended=np.zeros((t_len, n_assets), dtype=np.bool_),
        is_one_word_limit=np.zeros((t_len, n_assets), dtype=np.bool_),
        is_limit_up=np.zeros((t_len, n_assets), dtype=np.bool_),
        is_limit_down=np.zeros((t_len, n_assets), dtype=np.bool_),
        adv_20d=np.full((t_len, n_assets), 5e7, dtype=np.float64),
        volatility_20d=np.full((t_len, n_assets), 0.02, dtype=np.float64),
    )
    return panel, signals


def test_block_bootstrap_deterministic_seed_and_quantile_monotonicity() -> None:
    """Block Bootstrap with same seed is bit-reproducible and quantile-monotonic."""
    rng = np.random.default_rng(7)
    # AR(1) autocorrelated returns with volatility clustering
    rets = np.zeros(260, dtype=np.float64)
    for t in range(1, 260):
        rets[t] = 0.45 * rets[t - 1] + float(rng.normal(0.0006, 0.014))

    res_a = run_block_bootstrap(rets.tolist(), block_size=10, n_samples=1000, seed=42)
    res_b = run_block_bootstrap(rets.tolist(), block_size=10, n_samples=1000, seed=42)
    res_c = run_block_bootstrap(rets.tolist(), block_size=10, n_samples=1000, seed=99)

    assert res_a == res_b
    assert res_a.max_drawdown_rate.p95 != res_c.max_drawdown_rate.p95
    assert res_a.n_samples == 1000
    assert res_a.block_size == 10
    assert res_a.effective_block_size == 10
    assert res_a.seed == 42

    # Drawdown depth magnitude quantiles: 0 <= p05 <= p50 <= p95 <= p99
    dd = res_a.max_drawdown_rate
    assert 0.0 <= dd.p05 <= dd.p50 <= dd.p95 <= dd.p99

    # Terminal return & NAV quantiles: p01 <= p05 <= p50 <= p95 <= p99
    tr = res_a.terminal_return_rate
    assert tr.p01 <= tr.p05 <= tr.p50 <= tr.p95 <= tr.p99
    tn = res_a.terminal_nav
    assert tn.p01 <= tn.p05 <= tn.p50 <= tn.p95 <= tn.p99
    assert 0.0 <= res_a.prob_loss <= 1.0


def test_block_bootstrap_preserves_autocorrelation_better_than_iid() -> None:
    """10d blocks preserve positive AR(1) autocorrelation better than block_size=1."""
    rng = np.random.default_rng(2025)
    rets = np.zeros(400, dtype=np.float64)
    for t in range(1, 400):
        rets[t] = 0.65 * rets[t - 1] + float(rng.normal(0.0, 0.01))

    block_res = run_block_bootstrap(
        rets.tolist(), block_size=10, n_samples=500, seed=42
    )
    iid_res = run_block_bootstrap(rets.tolist(), block_size=1, n_samples=500, seed=42)

    assert block_res.observed_lag1_autocorr > 0.4
    assert (
        block_res.bootstrap_mean_lag1_autocorr
        > iid_res.bootstrap_mean_lag1_autocorr + 0.25
    )
    assert block_res.bootstrap_mean_lag1_autocorr > 0.35


def test_block_bootstrap_rejects_invalid_inputs() -> None:
    """Invalid sample counts, block sizes, or <2 returns fail closed."""
    with pytest.raises(ValueError, match="at least 2"):
        run_block_bootstrap([0.01], block_size=10, n_samples=100, seed=42)
    with pytest.raises(ValueError, match="block_size"):
        run_block_bootstrap([0.01, -0.01, 0.02], block_size=0, n_samples=100, seed=42)
    with pytest.raises(ValueError, match="n_samples"):
        run_block_bootstrap([0.01, -0.01, 0.02], block_size=2, n_samples=0, seed=42)


def test_interpolate_breakeven_multiplier_exact_linear_crossing() -> None:
    """Verify linear interpolation of breakeven multiple against worked hand example."""
    # At 1.0x -> +6.0%, at 2.0x -> +2.0%, at 3.0x -> -2.0% => exact zero at 2.5x
    val, status = interpolate_breakeven_multiplier(
        [(1.0, 6.0), (1.5, 4.0), (2.0, 2.0), (3.0, -2.0)]
    )
    assert status == "interpolated"
    assert val is not None
    assert abs(val - 2.5) < 1e-9

    # Already negative at baseline 1.0x
    val_neg, status_neg = interpolate_breakeven_multiplier([(1.0, -1.0), (2.0, -3.0)])
    assert val_neg is None
    assert status_neg == "already_negative"

    # Still positive at 3.0x: (2.0, 4.0) -> (3.0, 2.0) extrapolates to 4.0x
    val_ext, status_ext = interpolate_breakeven_multiplier(
        [(1.0, 6.0), (2.0, 4.0), (3.0, 2.0)]
    )
    assert status_ext == "extrapolated"
    assert val_ext is not None
    assert abs(val_ext - 4.0) < 1e-9


def test_cost_sensitivity_curve_monotonically_decays_with_cost_multipliers() -> None:
    """Higher cost multipliers degrade net return and compute breakeven."""
    panel, signals = _synthetic_panel(n_days=90, n_assets=6)
    cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="weekly",
        top_k=2,
        base_slippage_bps=15.0,
        impact_model="square_root",
        impact_y=0.5,
    )
    out = run_cost_sensitivity(panel, signals=signals, base_config=cfg)

    assert tuple(p.multiplier for p in out.points) == DEFAULT_COST_MULTIPLIERS
    returns = [p.total_return_rate for p in out.points]
    # Higher slippage & impact strictly reduces (or equals if zero turnover) net return
    for prev_r, next_r in pairwise(returns):
        assert next_r <= prev_r + 1e-9
    # Slippage cost strictly increases with multiplier
    slips = [p.total_slippage for p in out.points]
    assert slips[-1] > slips[0]
    assert out.breakeven_status in (
        "interpolated",
        "extrapolated",
        "already_negative",
        "insensitive",
    )


def test_rebalance_timing_sensitivity_five_weekday_slots_and_holiday_fallback() -> None:
    """5 weekday slots shift weekly execution dates cleanly including holiday weeks."""
    # Build dates skipping Monday 2024-01-01 (New Year holiday) so week 1 starts Tuesday
    dates = (
        "2024-01-02",  # Tue (w1)
        "2024-01-03",  # Wed (w1)
        "2024-01-04",  # Thu (w1)
        "2024-01-05",  # Fri (w1)
        "2024-01-08",  # Mon (w2)
        "2024-01-09",  # Tue (w2)
        "2024-01-10",  # Wed (w2)
        "2024-01-11",  # Thu (w2)
        # Skip Fri 2024-01-12 to test Friday fallback to Thu
    )
    mon_mask = select_rebalance_mask(dates, "weekly", weekday_offset=0)
    wed_mask = select_rebalance_mask(dates, "weekly", weekday_offset=2)
    fri_mask = select_rebalance_mask(dates, "weekly", weekday_offset=4)

    # Mon slot picks Tue in holiday week 1, Mon in full week 2
    assert [dates[i] for i in np.flatnonzero(mon_mask)] == ["2024-01-02", "2024-01-08"]
    # Wed slot picks Wed in both weeks
    assert [dates[i] for i in np.flatnonzero(wed_mask)] == ["2024-01-03", "2024-01-10"]
    # Fri slot picks Fri in week 1, falls back to Thu in week 2 when Fri is holiday
    assert [dates[i] for i in np.flatnonzero(fri_mask)] == ["2024-01-05", "2024-01-11"]

    panel, signals = _synthetic_panel(n_days=90, n_assets=6)
    cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="weekly",
        top_k=2,
    )
    out = run_rebalance_timing_sensitivity(panel, signals=signals, base_config=cfg)

    assert len(out.slots) == 5
    assert [s.slot_index for s in out.slots] == [0, 1, 2, 3, 4]
    assert [s.weekday_label for s in out.slots] == [
        "周一",
        "周二",
        "周三",
        "周四",
        "周五",
    ]
    sharpes = [s.sharpe for s in out.slots]
    assert abs(out.sharpe_range - (max(sharpes) - min(sharpes))) < 1e-9
    assert out.sharpe_std >= 0.0
    assert out.robustness_grade in ("robust", "moderate", "luck_sensitive")
    assert all(s.rebalance_count > 0 for s in out.slots)
