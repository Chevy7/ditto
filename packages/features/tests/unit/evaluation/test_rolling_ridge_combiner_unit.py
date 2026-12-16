"""Unit and PIT zero-lookahead tests for pure NumPy Walk-Forward Rolling Ridge."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_features.evaluation.practical_diagnostics import (
    RollingRidgeConfig,
    combine_factors_with_drop_one,
    combine_factors_with_rolling_ridge,
)


def _trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _build_ridge_fixture(
    *,
    n_days: int = 95,
    n_stocks: int = 20,
    seed: int = 2026,
) -> tuple[pl.DataFrame, pl.DataFrame, list[date]]:
    rng = np.random.default_rng(seed)
    days = _trading_days(date(2024, 1, 2), n_days)
    f_rows: list[dict[str, object]] = []
    r_rows: list[dict[str, object]] = []
    for d in days:
        sig = rng.normal(0.0, 1.0, size=n_stocks)
        weak = rng.normal(0.0, 1.0, size=n_stocks)
        noise = rng.normal(0.0, 1.0, size=n_stocks)
        fwd = 0.025 * sig + 0.008 * weak + rng.normal(0.0, 0.015, size=n_stocks)
        for i in range(n_stocks):
            f_rows.append(
                {
                    "trade_date": d,
                    "instrument_id": i + 1,
                    "signal_strong": float(sig[i]),
                    "signal_weak": float(weak[i]),
                    "pure_noise": float(noise[i]),
                }
            )
            r_rows.append(
                {
                    "trade_date": d,
                    "instrument_id": i + 1,
                    "forward_return": float(fwd[i]),
                }
            )
    return pl.DataFrame(f_rows), pl.DataFrame(r_rows), days


def test_rolling_ridge_recovers_weights_deterministically_and_runs_drop_one() -> None:
    wide, fwd, _days = _build_ridge_fixture(n_days=95, n_stocks=20, seed=42)
    names = ("signal_strong", "signal_weak", "pure_noise")
    ridge_cfg = RollingRidgeConfig(train_window=40, rebalance_step=15)

    res1 = combine_factors_with_rolling_ridge(
        wide,
        fwd,
        factor_names=names,
        holding_period=5,
        n_quantiles=4,
        ridge_config=ridge_cfg,
    )
    res2 = combine_factors_with_rolling_ridge(
        wide,
        fwd,
        factor_names=names,
        holding_period=5,
        n_quantiles=4,
        ridge_config=ridge_cfg,
    )
    # Default dispatch via combine_factors_with_drop_one also supports rolling_ridge
    res_default = combine_factors_with_drop_one(
        wide,
        fwd,
        factor_names=names,
        method="rolling_ridge",
        holding_period=5,
        n_quantiles=4,
    )
    assert res_default.method == "rolling_ridge"
    assert len(res_default.rolling_weights) >= 1

    assert res1.method == "rolling_ridge"
    assert len(res1.rolling_weights) >= 3
    assert res1.composite_ic > 0.35

    # Strong signal dominates pure noise in learned weights
    assert res1.weights["signal_strong"] > abs(res1.weights["pure_noise"]) * 2.0
    assert sum(abs(v) for v in res1.weights.values()) == pytest.approx(1.0, abs=1e-9)

    for fold in res1.rolling_weights:
        assert fold.alpha > 0.0
        assert fold.train_start_date <= fold.train_end_date < fold.effective_date
        assert sum(abs(v) for v in fold.weights.values()) == pytest.approx(
            1.0, abs=1e-9
        )

    # Drop-One correctly identifies signal_strong as largest marginal contributor
    drop_by_name = {d.factor_name: d for d in res1.drop_one}
    assert drop_by_name["signal_strong"].delta_ic > 0.15

    # Bit-for-bit deterministic across repeated invocations
    assert res1.weights == res2.weights
    assert res1.rolling_weights == res2.rolling_weights
    assert res1.composite_ic == res2.composite_ic


@pytest.mark.pit
def test_rolling_ridge_zero_lookahead_future_sentinel_invariance() -> None:
    """Poisoning future dates cannot change earlier folds or predictions."""
    wide, fwd, days = _build_ridge_fixture(n_days=100, n_stocks=20, seed=99)
    names = ("signal_strong", "signal_weak", "pure_noise")
    cutoff = days[74]
    holding_period = 5

    # 1. Truncate strictly at cutoff (null out returns whose label extends past cutoff)
    label_cutoff = days[74 - holding_period]
    wide_trunc = wide.filter(pl.col("trade_date") <= cutoff)
    fwd_trunc = fwd.filter(pl.col("trade_date") <= cutoff).with_columns(
        pl.when(pl.col("trade_date") > label_cutoff)
        .then(pl.lit(float("nan")))
        .otherwise(pl.col("forward_return"))
        .alias("forward_return")
    )

    # 2. Full series with extreme sign-flipped future labels strictly after label_cutoff
    fwd_poisoned = fwd.with_columns(
        pl.when(pl.col("trade_date") > label_cutoff)
        .then(-100.0 * pl.col("forward_return"))
        .otherwise(pl.col("forward_return"))
        .alias("forward_return")
    )

    ridge_cfg = RollingRidgeConfig(train_window=35, rebalance_step=10)
    res_trunc = combine_factors_with_rolling_ridge(
        wide_trunc,
        fwd_trunc,
        factor_names=names,
        holding_period=holding_period,
        n_quantiles=4,
        ridge_config=ridge_cfg,
    )
    res_poison = combine_factors_with_rolling_ridge(
        wide,
        fwd_poisoned,
        factor_names=names,
        holding_period=holding_period,
        n_quantiles=4,
        ridge_config=ridge_cfg,
    )

    folds_a = [
        f for f in res_trunc.rolling_weights if f.effective_date <= cutoff.isoformat()
    ]
    folds_b = [
        f for f in res_poison.rolling_weights if f.effective_date <= cutoff.isoformat()
    ]
    assert len(folds_a) >= 2
    assert folds_a == folds_b

    # Verify strict purge gap >= holding_period on every fold
    date_to_idx = {d.isoformat(): idx for idx, d in enumerate(days)}
    for fold in folds_b:
        eff_i = date_to_idx[fold.effective_date]
        end_i = date_to_idx[fold.train_end_date]
        assert eff_i - end_i >= holding_period

    comp_a = (
        res_trunc.composite_frame.filter(pl.col("trade_date") <= cutoff)
        .sort(["trade_date", "instrument_id"])["composite"]
        .to_numpy()
    )
    comp_b = (
        res_poison.composite_frame.filter(pl.col("trade_date") <= cutoff)
        .sort(["trade_date", "instrument_id"])["composite"]
        .to_numpy()
    )
    np.testing.assert_allclose(comp_a, comp_b, rtol=0.0, atol=1e-12, equal_nan=True)


def test_rolling_ridge_drop_one_k2_aligns_to_exact_oos_window() -> None:
    """Regression (#21): k=2 Drop-One evaluates k=1 on exact post-warmup OOS dates."""
    rng = np.random.default_rng(123)
    n_days = 150
    n_stocks = 24
    start = date(2024, 1, 2)
    days = [start + timedelta(days=i) for i in range(n_days)]
    rows_w: list[dict[str, object]] = []
    rows_r: list[dict[str, object]] = []

    # Warmup+purge dates [0..33]: fac_a has +0.95 correlation with returns.
    # Post-warmup OOS dates [34..149]: fac_a flips to -0.95 correlation with returns.
    # (With train_window=60, min_train=15, holding_period=20 -> first OOS fold at t=34.)
    for t, day in enumerate(days):
        base = rng.normal(0.0, 1.0, size=n_stocks)
        noise_b = rng.normal(0.0, 1.0, size=n_stocks)
        sign = 1.0 if t < 34 else -1.0
        ret = sign * 0.05 * base + 0.005 * rng.normal(0.0, 1.0, size=n_stocks)
        for i in range(n_stocks):
            iid = 1000 + i
            rows_w.append(
                {
                    "trade_date": day,
                    "instrument_id": iid,
                    "fac_a": float(base[i]),
                    "fac_b": float(noise_b[i]),
                }
            )
            rows_r.append(
                {
                    "trade_date": day,
                    "instrument_id": iid,
                    "forward_return": float(ret[i]),
                }
            )
    wide = pl.DataFrame(rows_w)
    fwd = pl.DataFrame(rows_r)

    res = combine_factors_with_rolling_ridge(
        wide,
        fwd,
        factor_names=("fac_a", "fac_b"),
        holding_period=20,
        n_quantiles=4,
        ridge_config=RollingRidgeConfig(train_window=60, rebalance_step=10),
    )
    assert res.rolling_weights[0].effective_date == days[34].isoformat()
    # Dropping fac_b leaves fac_a, whose IC over OOS dates [34..149] is ~ -0.95.
    # If warmup+purge dates [0..33] leaked into without_ic, without_ic would be ~ -0.50!
    drop_b = next(d for d in res.drop_one if d.factor_name == "fac_b")
    assert drop_b.without_ic < -0.85
    assert drop_b.delta_ic == pytest.approx(
        drop_b.full_ic - drop_b.without_ic, abs=1e-12
    )
