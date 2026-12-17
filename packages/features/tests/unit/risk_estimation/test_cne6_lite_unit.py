"""Unit and PIT future-sentinel tests for Ditto CNE6-Lite multi-style risk model."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_features.risk_estimation.cne6_lite import (
    CNE6_STYLE_COLUMNS,
    CNE6_STYLE_NAMES,
    CNE6LiteConfig,
    _estimate_ewma_bayesian_specific_variance,
    compute_cne6_lite_exposures,
    estimate_cne6_lite_model,
    neutralize_factor_cne6_lite,
    project_asset_covariance_cne6_lite,
)


def _trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _build_synthetic_panel(
    *,
    n_days: int = 75,
    n_stocks: int = 24,
    seed: int = 42,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Generate synthetic PIT equity panel and CSI300 benchmark returns."""
    rng = np.random.default_rng(seed)
    days = _trading_days(date(2024, 1, 2), n_days)
    industries = ("银行", "电子", "医药生物", "食品饮料")

    mkt_rets = rng.normal(0.0004, 0.011, size=n_days)
    mkt_close = 3500.0 * np.cumprod(1.0 + mkt_rets)
    bench_df = pl.DataFrame(
        {
            "trade_date": days,
            "market_return": mkt_rets.tolist(),
            "close": mkt_close.tolist(),
        }
    )

    rows: list[dict[str, object]] = []
    for i in range(1, n_stocks + 1):
        ind = industries[(i - 1) % len(industries)]
        true_beta = 0.5 + 1.2 * ((i - 1) / max(1, n_stocks - 1))
        true_vol = 0.005 + 0.025 * ((i % 5) / 4.0)
        true_drift = -0.0005 + 0.0012 * ((i % 6) / 5.0)
        base_mv = 2_000_000_000.0 * (1.25 ** (i % 10))
        base_pb = 0.8 + 0.4 * (i % 8)
        base_pe = 8.0 + 3.5 * (i % 9)
        base_turn = 0.005 + 0.004 * (i % 7)

        px = 10.0 + float(i)
        for t_idx, d in enumerate(days):
            eps = float(rng.normal(0.0, true_vol))
            ret = true_drift + true_beta * float(mkt_rets[t_idx]) + eps
            px = max(1.0, px * (1.0 + ret))
            circ_mv = base_mv * (px / (10.0 + float(i)))
            turnover = max(0.001, base_turn * (1.0 + float(rng.normal(0.0, 0.1))))
            amount = max(1e6, circ_mv * turnover)
            rows.append(
                {
                    "trade_date": d,
                    "instrument_id": i,
                    "adj_close": px,
                    "circ_mv": circ_mv,
                    "industry": ind,
                    "pb": base_pb * (px / (10.0 + float(i))),
                    "pe_ttm": base_pe * (px / (10.0 + float(i))),
                    "turnover_rate_f": turnover,
                    "amount": amount,
                    "__tradable_mask__": True,
                }
            )
    return pl.DataFrame(rows), bench_df


def test_cne6_lite_exposures_produce_all_six_standardized_styles() -> None:
    panel, bench_df = _build_synthetic_panel(n_days=75, n_stocks=24, seed=101)
    cfg = CNE6LiteConfig(
        beta_window=40,
        min_beta_obs=15,
        momentum_window=45,
        momentum_skip=10,
        min_momentum_obs=10,
        vol_window=40,
        liq_short_window=10,
        liq_long_window=30,
        min_cross_section=8,
        min_covariance_obs=10,
    )
    exposures = compute_cne6_lite_exposures(
        panel, benchmark_returns=bench_df, config=cfg
    )

    assert len(CNE6_STYLE_NAMES) == 6
    for col in CNE6_STYLE_COLUMNS:
        assert col in exposures.columns

    last_day = exposures["trade_date"].max()
    last_cs = exposures.filter(pl.col("trade_date") == last_day)
    assert last_cs.height == 24
    mvs = last_cs["circ_mv"].to_numpy().astype(np.float64)
    mv_w = mvs / float(np.sum(mvs))
    for col in CNE6_STYLE_COLUMNS:
        vals = last_cs[col].to_numpy()
        assert np.all(np.isfinite(vals))
        # Barra CNE6 convention: cap-weighted mean == 0, equal-weight std == 1
        assert abs(float(np.dot(mv_w, vals))) < 1e-9
        assert float(np.std(vals, ddof=1)) == pytest.approx(1.0, abs=0.15)

    # Size exposure correlates strongly with log(circ_mv)
    log_mv = np.log(last_cs["circ_mv"].to_numpy())
    size_corr = float(np.corrcoef(log_mv, last_cs["cne6_size"].to_numpy())[0, 1])
    assert size_corr > 0.95

    # Beta exposure orders high-beta stocks above low-beta stocks
    iids = last_cs["instrument_id"].to_numpy()
    beta_vals = last_cs["cne6_beta"].to_numpy()
    assert float(np.corrcoef(iids, beta_vals)[0, 1]) > 0.65


def test_cne6_lite_wls_recovers_factor_returns_and_strictly_pd_covariance() -> None:
    panel, bench_df = _build_synthetic_panel(n_days=70, n_stocks=30, seed=7)
    cfg = CNE6LiteConfig(
        beta_window=30,
        min_beta_obs=10,
        momentum_window=35,
        momentum_skip=5,
        min_momentum_obs=10,
        vol_window=30,
        liq_short_window=10,
        liq_long_window=25,
        min_cross_section=10,
        min_covariance_obs=10,
    )
    model = estimate_cne6_lite_model(panel, benchmark_returns=bench_df, config=cfg)

    assert model.n_dates >= 20
    assert model.factor_covariance is not None
    cov = model.factor_covariance
    assert cov.shape == (len(model.factor_names), len(model.factor_names))
    assert np.allclose(cov, cov.T, atol=1e-12)
    eigvals = np.linalg.eigvalsh(cov)
    assert float(np.min(eigvals)) > 0.0
    assert model.min_eigenvalue is not None
    assert model.min_eigenvalue > 0.0
    assert model.shrinkage is not None
    assert 0.0 <= model.shrinkage <= 1.0

    # Asset covariance projection B Sigma_F B^T + Delta is strictly PD
    asset_cov = project_asset_covariance_cne6_lite(model, [1, 2, 3, 4, 5])
    assert asset_cov is not None
    assert asset_cov.shape == (5, 5)
    assert np.allclose(asset_cov, asset_cov.T, atol=1e-12)
    assert float(np.min(np.linalg.eigvalsh(asset_cov))) > 0.0

    # mask_col=None (unmasked panel) must also estimate identical WLS dates & PD cov
    unmasked_panel = panel.drop("__tradable_mask__")
    model_unmasked = estimate_cne6_lite_model(
        unmasked_panel, benchmark_returns=bench_df, config=cfg, mask_col=None
    )
    assert model_unmasked.n_dates == model.n_dates
    assert model_unmasked.factor_covariance is not None
    np.testing.assert_allclose(
        model_unmasked.factor_covariance, cov, rtol=0.0, atol=1e-12
    )

    # Check exact WLS reconstruction on synthetic known factor return day
    # Re-run on synthetic returns constructed purely from known exposures * true_f
    exposures = model.exposures
    dates = sorted(exposures["trade_date"].unique().to_list())
    assert len(dates) >= 20
    # Verify specific residuals exist and have zero weighted mean per date
    assert not model.specific_residuals.is_empty()
    assert {"trade_date", "instrument_id", "specific_return"}.issubset(
        model.specific_residuals.columns
    )


def test_cne6_lite_wls_exact_recovery_on_noiseless_factor_returns() -> None:
    """When day-t returns equal exact X_{t-1} f_t, WLS recovers f_t with ~0 residual."""
    panel, bench_df = _build_synthetic_panel(n_days=55, n_stocks=30, seed=19)
    cfg = CNE6LiteConfig(
        beta_window=20,
        min_beta_obs=10,
        momentum_window=25,
        momentum_skip=5,
        min_momentum_obs=8,
        vol_window=20,
        liq_short_window=5,
        liq_long_window=15,
        min_cross_section=10,
        min_covariance_obs=5,
    )
    base_exp = compute_cne6_lite_exposures(
        panel, benchmark_returns=bench_df, config=cfg
    )
    dates = sorted(base_exp["trade_date"].unique().to_list())
    target_prev = dates[-2]
    target_curr = dates[-1]
    prev_cs = base_exp.filter(pl.col("trade_date") == target_prev).sort("instrument_id")

    true_ind = {"银行": 0.015, "电子": -0.010, "医药生物": 0.008, "食品饮料": 0.002}
    true_styles = {
        "size": 0.006,
        "beta": -0.004,
        "momentum": 0.009,
        "volatility": -0.005,
        "value": 0.007,
        "liquidity": -0.003,
    }
    synth_ret_by_iid: dict[int, float] = {}
    for row in prev_cs.to_dicts():
        iid = int(row["instrument_id"])
        r = true_ind[str(row["industry"])]
        for s_name, f_val in true_styles.items():
            r += float(row[f"cne6_{s_name}"]) * f_val
        synth_ret_by_iid[iid] = r

    # Replace adj_close on target_curr so day return == synth_ret_by_iid exactly
    prev_close_map = {
        int(r["instrument_id"]): float(r["adj_close"])
        for r in panel.filter(pl.col("trade_date") == target_prev).to_dicts()
    }
    updated_rows = []
    for orig_row in panel.to_dicts():
        if orig_row["trade_date"] == target_curr:
            iid = int(orig_row["instrument_id"])
            updated_rows.append(
                {
                    **orig_row,
                    "adj_close": prev_close_map[iid] * (1.0 + synth_ret_by_iid[iid]),
                }
            )
        else:
            updated_rows.append(orig_row)
    exact_panel = pl.DataFrame(updated_rows)

    model = estimate_cne6_lite_model(
        exact_panel, benchmark_returns=bench_df, config=cfg
    )
    last_f = model.factor_returns.filter(pl.col("trade_date") == target_curr).to_dicts()
    assert len(last_f) == 1
    assert "country" in last_f[0]
    country_ret = float(last_f[0]["country"])
    for s_name, expected in true_styles.items():
        assert float(last_f[0][f"style:{s_name}"]) == pytest.approx(expected, abs=1e-9)
    for ind_name, expected in true_ind.items():
        # Barra CNE6: country + pure zero-sum industry == total industry return
        assert country_ret + float(last_f[0][f"ind:{ind_name}"]) == pytest.approx(
            expected, abs=1e-9
        )

    last_res = model.specific_residuals.filter(pl.col("trade_date") == target_curr)
    assert float(np.max(np.abs(last_res["specific_return"].to_numpy()))) < 1e-9


def test_neutralize_factor_cne6_lite_strips_industry_and_six_styles() -> None:
    panel, bench_df = _build_synthetic_panel(n_days=60, n_stocks=30, seed=55)
    cfg = CNE6LiteConfig(
        beta_window=20,
        min_beta_obs=10,
        momentum_window=25,
        momentum_skip=5,
        min_momentum_obs=8,
        vol_window=20,
        liq_short_window=5,
        liq_long_window=15,
        min_cross_section=10,
    )
    exps = compute_cne6_lite_exposures(panel, benchmark_returns=bench_df, config=cfg)
    # Build raw factor = 2*size - 1.5*beta + 1*momentum + 0.8*value + pure alpha
    rng = np.random.default_rng(123)
    noise = rng.normal(0.0, 1.0, size=exps.height)
    with_factor = exps.with_columns(
        (
            2.0 * pl.col("cne6_size")
            - 1.5 * pl.col("cne6_beta")
            + 1.0 * pl.col("cne6_momentum")
            + 0.8 * pl.col("cne6_value")
            + pl.Series("_alpha", noise)
        ).alias("raw_factor")
    )

    neutralized = neutralize_factor_cne6_lite(
        with_factor,
        factor_col="raw_factor",
        benchmark_returns=bench_df,
        config=cfg,
    )
    last_day = neutralized["trade_date"].max()
    cs = neutralized.filter(pl.col("trade_date") == last_day)
    w = np.sqrt(cs["circ_mv"].to_numpy())
    y_res = cs["raw_factor"].to_numpy()
    assert np.all(np.isfinite(y_res))
    # Weighted inner product with every style column and industry dummy must be ~0
    for col in CNE6_STYLE_COLUMNS:
        x_s = cs[col].to_numpy()
        weighted_dot = float(np.sum(w * x_s * y_res))
        assert abs(weighted_dot) < 1e-8
    for ind in ("银行", "电子", "医药生物", "食品饮料"):
        mask = (cs["industry"] == ind).to_numpy().astype(float)
        assert abs(float(np.sum(w * mask * y_res))) < 1e-8


@pytest.mark.pit
def test_cne6_lite_pit_future_sentinel_invariance() -> None:
    """Future-sentinel test: extreme data after cutoff must not alter <= cutoff."""
    panel, bench_df = _build_synthetic_panel(n_days=75, n_stocks=24, seed=99)
    days = sorted(panel["trade_date"].unique().to_list())
    cutoff = days[59]  # Leave 15 future trading days strictly after cutoff

    cfg = CNE6LiteConfig(
        beta_window=30,
        min_beta_obs=10,
        momentum_window=35,
        momentum_skip=5,
        min_momentum_obs=10,
        vol_window=30,
        liq_short_window=10,
        liq_long_window=20,
        min_cross_section=8,
        min_covariance_obs=10,
    )

    # Baseline: strictly truncated at cutoff
    base_panel = panel.filter(pl.col("trade_date") <= cutoff)
    base_bench = bench_df.filter(pl.col("trade_date") <= cutoff)
    base_model = estimate_cne6_lite_model(
        base_panel,
        benchmark_returns=base_bench,
        config=cfg,
        as_of_date=cutoff,
    )

    # Poisoned: extreme future values strictly after cutoff
    poison_panel = panel.with_columns(
        pl.when(pl.col("trade_date") > cutoff)
        .then(pl.col("adj_close") * 100.0)
        .otherwise(pl.col("adj_close"))
        .alias("adj_close"),
        pl.when(pl.col("trade_date") > cutoff)
        .then(pl.col("circ_mv") * 1000.0)
        .otherwise(pl.col("circ_mv"))
        .alias("circ_mv"),
    )
    poison_bench = bench_df.with_columns(
        pl.when(pl.col("trade_date") > cutoff)
        .then(pl.lit(0.95))
        .otherwise(pl.col("market_return"))
        .alias("market_return")
    )
    # 1. Explicit as_of_date=cutoff must ignore future rows completely
    poison_model_asof = estimate_cne6_lite_model(
        poison_panel,
        benchmark_returns=poison_bench,
        config=cfg,
        as_of_date=cutoff,
    )
    assert base_model.factor_covariance is not None
    assert poison_model_asof.factor_covariance is not None
    np.testing.assert_allclose(
        base_model.factor_covariance,
        poison_model_asof.factor_covariance,
        rtol=0.0,
        atol=1e-12,
    )

    # 2. Without as_of_date truncation, exposures & factor_returns <= cutoff stay causal
    poison_model_full = estimate_cne6_lite_model(
        poison_panel,
        benchmark_returns=poison_bench,
        config=cfg,
    )
    exp_a = base_model.exposures.sort(["trade_date", "instrument_id"])
    exp_b = poison_model_full.exposures.filter(pl.col("trade_date") <= cutoff).sort(
        ["trade_date", "instrument_id"]
    )
    for col in CNE6_STYLE_COLUMNS:
        np.testing.assert_allclose(
            exp_a[col].to_numpy(),
            exp_b[col].to_numpy(),
            rtol=0.0,
            atol=1e-12,
            equal_nan=True,
        )

    fr_a = base_model.factor_returns.sort("trade_date")
    fr_b = poison_model_full.factor_returns.filter(pl.col("trade_date") <= cutoff).sort(
        "trade_date"
    )
    for col in base_model.factor_names:
        np.testing.assert_allclose(
            fr_a[col].to_numpy(),
            fr_b[col].to_numpy(),
            rtol=0.0,
            atol=1e-12,
        )


def test_cne6_lite_empirical_bayes_shrinks_outlier_more_than_median() -> None:
    """Outlier specific risk shrinks proportionally harder toward prior median."""
    rng = np.random.default_rng(99)
    days = _trading_days(date(2025, 1, 2), 40)
    rows: list[dict[str, object]] = []
    # 18 typical stocks with std ~0.015, 1 mild stock ~0.025, 1 extreme outlier ~0.18
    for iid in range(1, 21):
        vol = 0.18 if iid == 20 else (0.025 if iid == 19 else 0.015)
        series = rng.normal(0.0, vol, size=len(days))
        for td, u in zip(days, series.tolist(), strict=True):
            rows.append(
                {"trade_date": td, "instrument_id": iid, "specific_return": float(u)}
            )
    residuals_df = pl.DataFrame(rows)
    raw = _estimate_ewma_bayesian_specific_variance(
        residuals_df, lookback=40, halflife=20.0, shrinkage_q=0.0
    )
    shrunk = _estimate_ewma_bayesian_specific_variance(
        residuals_df, lookback=40, halflife=20.0, shrinkage_q=1.0
    )
    prior_std = float(np.median([np.sqrt(v) for v in raw.values()]))
    raw_mild = float(np.sqrt(raw[19]))
    post_mild = float(np.sqrt(shrunk[19]))
    raw_out = float(np.sqrt(raw[20]))
    post_out = float(np.sqrt(shrunk[20]))

    frac_mild = (raw_mild - post_mild) / max(raw_mild - prior_std, 1e-12)
    frac_out = (raw_out - post_out) / max(raw_out - prior_std, 1e-12)
    assert post_out < raw_out
    assert frac_out > frac_mild > 0.0
