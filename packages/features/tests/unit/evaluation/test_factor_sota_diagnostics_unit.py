"""Unit tests for Fama-MacBeth Newey-West HAC & SOTA practical diagnostics."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_features.evaluation.metrics.fama_macbeth import fama_macbeth
from ditto_features.evaluation.practical_diagnostics import (
    PracticalDiagnosticsConfig,
    compute_practical_factor_diagnostics,
)


def _trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def test_fama_macbeth_newey_west_hac_matches_worked_formula_and_penalizes_ar1() -> None:
    """Bartlett-kernel NW HAC stderr matches exact formula and exceeds IID on AR(1)."""
    # Build 40 dates x 35 stocks with exact noiseless per-date slope beta_t
    # where beta_t follows a strong positive AR(1) process (phi = 0.8).
    n_dates = 40
    n_stocks = 35
    days = _trading_days(date(2024, 1, 2), n_dates)

    rng = np.random.default_rng(314)
    slopes = np.zeros(n_dates, dtype=np.float64)
    slopes[0] = 0.012
    for t in range(1, n_dates):
        slopes[t] = 0.002 + 0.8 * slopes[t - 1] + float(rng.normal(0.0, 0.004))

    f_rows: list[dict[str, object]] = []
    r_rows: list[dict[str, object]] = []
    for t, d in enumerate(days):
        x = np.linspace(-2.0, 2.0, n_stocks)
        y = 0.001 + slopes[t] * x
        for i in range(n_stocks):
            f_rows.append(
                {"trade_date": d, "instrument_id": i + 1, "value": float(x[i])}
            )
            r_rows.append(
                {"trade_date": d, "instrument_id": i + 1, "forward_return": float(y[i])}
            )
    factor_df = pl.DataFrame(f_rows)
    return_df = pl.DataFrame(r_rows)

    res_iid = fama_macbeth(factor_df, return_df, min_cross_section=20)
    res_lag0 = fama_macbeth(factor_df, return_df, min_cross_section=20, nw_lags=0)
    res_nw = fama_macbeth(factor_df, return_df, min_cross_section=20, nw_lags=4)

    # Lag 0 must equal IID identically
    assert res_lag0.exposure_stderr == pytest.approx(res_iid.exposure_stderr, abs=1e-12)
    assert res_lag0.exposure_t_stat == pytest.approx(res_iid.exposure_t_stat, abs=1e-12)

    # Independent hand-calculated Bartlett-kernel Newey-West variance for L = 4
    mean_b = float(np.mean(slopes))
    e = slopes - mean_b
    gamma_0 = float(np.dot(e, e)) / n_dates
    v_nw = gamma_0
    for lag in range(1, 5):
        weight = 1.0 - lag / 5.0
        gamma_j = float(np.dot(e[lag:], e[:-lag])) / n_dates
        v_nw += 2.0 * weight * gamma_j
    expected_se = math.sqrt(v_nw * (n_dates / (n_dates - 1)) / n_dates)
    expected_t = mean_b / expected_se

    assert res_nw.factor_exposure == pytest.approx(mean_b, abs=1e-12)
    assert res_nw.exposure_stderr == pytest.approx(expected_se, abs=1e-12)
    assert res_nw.exposure_t_stat == pytest.approx(expected_t, abs=1e-12)
    assert res_nw.exposure_stderr > res_iid.exposure_stderr
    assert abs(res_nw.exposure_t_stat) < abs(res_iid.exposure_t_stat)

    with pytest.raises(ValueError, match="nw_lags"):
        fama_macbeth(factor_df, return_df, min_cross_section=20, nw_lags=-1)


def test_practical_diagnostics_surfaces_fama_macbeth_and_annual_ic_matrix() -> None:
    """Multi-year panel produces Fama-MacBeth NW, annual IC matrix & regime meta."""
    # Span across late 2023 into early 2024 (60 trading days)
    days = _trading_days(date(2023, 11, 15), 60)
    n_stocks = 15
    rng = np.random.default_rng(88)

    rows: list[dict[str, object]] = []
    for i in range(1, n_stocks + 1):
        px = 10.0 + float(i)
        # Positive alpha in 2023, weaker/negative in 2024 so years differ clearly
        for d in days:
            f_val = float(i) / n_stocks + float(rng.normal(0.0, 0.1))
            alpha_sign = 0.002 if d.year == 2023 else -0.001
            ret = alpha_sign * f_val + float(rng.normal(0.0, 0.006))
            px = max(1.0, px * (1.0 + ret))
            rows.append(
                {
                    "trade_date": d,
                    "instrument_id": i,
                    "adj_close": px,
                    "factor_value": f_val,
                    "__tradable_mask__": True,
                }
            )
    panel = pl.DataFrame(rows)

    cfg = PracticalDiagnosticsConfig(
        holding_period=5, n_quantiles=3, min_cross_section=5
    )
    diag_fb = compute_practical_factor_diagnostics(panel, config=cfg)

    assert diag_fb.fama_macbeth is not None
    assert diag_fb.fama_macbeth.periods > 20
    assert math.isfinite(diag_fb.fama_macbeth.mean_slope)
    assert math.isfinite(diag_fb.fama_macbeth.nw_t_stat)
    assert 0.0 <= diag_fb.fama_macbeth.p_value <= 1.0
    assert diag_fb.fama_macbeth.nw_lags >= 4  # holding_period - 1

    years = [row.year for row in diag_fb.annual_ic_matrix]
    assert years == [2023, 2024]
    by_year = {row.year: row for row in diag_fb.annual_ic_matrix}
    assert by_year[2023].days > 0
    assert by_year[2024].days > 0
    assert by_year[2023].days + by_year[2024].days == diag_fb.n_dates
    assert 0.0 <= by_year[2023].hit_rate <= 1.0
    assert 0.0 <= by_year[2024].hit_rate <= 1.0
    assert by_year[2023].mean_ic > by_year[2024].mean_ic

    # Fallback disclosure when regime_series is None
    assert diag_fb.regime_source == "return_20d_fallback"
    assert diag_fb.regime_fallback_reason is not None

    # Real macro regime series disclosure when supplied
    macro_regimes = pl.DataFrame(
        {
            "trade_date": days,
            "regime": ["erp_high" if d.year == 2023 else "erp_low" for d in days],
        }
    )
    cfg_macro = PracticalDiagnosticsConfig(
        holding_period=5,
        n_quantiles=3,
        min_cross_section=5,
        regime_dimension="erp",
    )
    diag_macro = compute_practical_factor_diagnostics(
        panel,
        config=cfg_macro,
        regime_series=macro_regimes,
    )
    assert diag_macro.regime_source == "macro_quadrant"
    assert diag_macro.regime_dimension == "erp"
    assert diag_macro.regime_fallback_reason is None
    assert {p.regime for p in diag_macro.regime_ic} == {"erp_high", "erp_low"}


def test_empty_panel_without_factor_column_returns_empty_diagnostics() -> None:
    """Empty panel before DSL evaluation must fail-soft with empty diagnostics."""
    empty_panel = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "trade_date": pl.Date,
            "close": pl.Float64,
        }
    )
    diag = compute_practical_factor_diagnostics(empty_panel)
    assert diag.n_dates == 0
    assert diag.latest_date is None
    assert diag.top_holdings == ()
    assert diag.bottom_holdings == ()
