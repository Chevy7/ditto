"""Unit tests for N4A 120d correlation matrix, 10% ADV liquidity & covariance VaR."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pytest
from ditto_risk.portfolio_risk import (
    PositionLiquidityInput,
    ScenarioCovarianceRiskSummary,
    compute_holdings_correlation_matrix,
    compute_liquidity_days_to_liquidate,
    compute_portfolio_tail_risk,
    compute_scenario_covariance_risk,
)
from ditto_risk.return_observations import estimate_benchmark_betas


def _trading_days(start: date, count: int) -> list[date]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def test_holdings_correlation_matrix_120d_symmetry_top3_and_insufficient_overlap() -> (
    None
):
    days = _trading_days(date(2024, 1, 2), 60)
    rng = np.random.default_rng(7)
    base_r = rng.normal(0.001, 0.015, size=len(days) - 1)
    # Stock 1 & 2 nearly perfectly correlated; Stock 3 negatively correlated;
    # Stock 4 independent; Stock 5 has only 2 price bars (1 return < min_overlap=5)
    r1 = base_r
    r2 = 0.98 * base_r + rng.normal(0.0, 0.001, size=len(base_r))
    r3 = -0.95 * base_r + rng.normal(0.0, 0.002, size=len(base_r))
    r4 = rng.normal(0.0, 0.012, size=len(base_r))

    def _to_prices(rets: np.ndarray) -> list[tuple[date, float]]:
        px = 10.0
        out = [(days[0], px)]
        for d, r in zip(days[1:], rets, strict=True):
            px *= 1.0 + float(r)
            out.append((d, px))
        return out

    series = {
        1: _to_prices(r1),
        2: _to_prices(r2),
        3: _to_prices(r3),
        4: _to_prices(r4),
        5: [(days[-2], 10.0), (days[-1], 10.2)],
    }
    instruments = (
        (1, "600001.SH", "Alpha"),
        (2, "600002.SH", "Beta"),
        (3, "600003.SH", "Gamma"),
        (4, "600004.SH", "Delta"),
        (5, "600005.SH", "Thin"),
    )
    res = compute_holdings_correlation_matrix(
        instruments=instruments,
        adjusted_closes_by_instrument=series,
        window_days=120,
        top_pairs_limit=3,
        min_overlap_days=5,
    )

    assert res.window_days == 120
    assert res.sample_days == len(days) - 1
    assert res.symbols == (
        "600001.SH",
        "600002.SH",
        "600003.SH",
        "600004.SH",
        "600005.SH",
    )
    assert len(res.matrix) == 5
    for i in range(5):
        assert res.matrix[i][i] == (pytest.approx(1.0) if i < 4 else None)
        for j in range(5):
            assert res.matrix[i][j] == res.matrix[j][i]

    assert res.matrix[0][1] is not None
    assert res.matrix[0][1] > 0.95
    assert res.matrix[0][2] is not None
    assert res.matrix[0][2] < -0.90
    # Insufficient overlap for stock 5 returns honest None
    assert res.matrix[0][4] is None

    # Top-3 highest positive correlation pairs led by (1, 2)
    assert len(res.top_pairs) == 3
    assert res.top_pairs[0].instrument_id_a == 1
    assert res.top_pairs[0].instrument_id_b == 2
    assert res.top_pairs[0].correlation > 0.95
    assert (
        res.top_pairs[0].correlation
        >= res.top_pairs[1].correlation
        >= res.top_pairs[2].correlation
    )


def test_liquidity_days_to_liquidate_exact_10pct_adv_and_industry_aggregation() -> None:
    positions = (
        # 500k / (0.10 * 1,000,000) = 5.0 days -> critical
        PositionLiquidityInput(
            instrument_id=1,
            symbol="600001.SH",
            name="SmallCapA",
            industry="电子",
            position_value=500_000.0,
            adv_20_cny=1_000_000.0,
        ),
        # 300k / (0.10 * 1,500,000) = 2.0 days -> elevated
        PositionLiquidityInput(
            instrument_id=2,
            symbol="600002.SH",
            name="MidCapB",
            industry="电子",
            position_value=300_000.0,
            adv_20_cny=1_500_000.0,
        ),
        # 200k / (0.10 * 20,000,000) = 0.1 days -> ok
        PositionLiquidityInput(
            instrument_id=3,
            symbol="600003.SH",
            name="LargeBank",
            industry="银行",
            position_value=200_000.0,
            adv_20_cny=20_000_000.0,
        ),
        # Missing ADV -> honest None, status=missing_adv
        PositionLiquidityInput(
            instrument_id=4,
            symbol="510999.SH",
            name="ColdETF",
            industry="ETF",
            position_value=100_000.0,
            adv_20_cny=None,
        ),
    )
    summary = compute_liquidity_days_to_liquidate(positions, participation_rate=0.10)

    assert summary.participation_rate == pytest.approx(0.10)
    assert summary.adv_window_days == 20
    assert summary.portfolio_max_days == pytest.approx(5.0, abs=1e-4)
    # Weighted avg across finite holdings:
    # (500k*5.0 + 300k*2.0 + 200k*0.1) / 1,000,000 = 3.12
    assert summary.portfolio_weighted_avg_days == pytest.approx(3.12, abs=1e-4)

    by_id = {h.instrument_id: h for h in summary.holdings}
    assert by_id[1].days_to_liquidate == pytest.approx(5.0, abs=1e-4)
    assert by_id[1].status == "critical"
    assert by_id[2].days_to_liquidate == pytest.approx(2.0, abs=1e-4)
    assert by_id[2].status == "elevated"
    assert by_id[3].days_to_liquidate == pytest.approx(0.1, abs=1e-4)
    assert by_id[3].status == "ok"
    assert by_id[4].days_to_liquidate is None
    assert by_id[4].status == "missing_adv"

    by_ind = {item.industry: item for item in summary.by_industry}
    # Electronics: (500k*5.0 + 300k*2.0) / 800k = 3.875, max=5.0
    assert by_ind["电子"].position_count == 2
    assert by_ind["电子"].weighted_avg_days == pytest.approx(3.875, abs=1e-4)
    assert by_ind["电子"].max_days == pytest.approx(5.0, abs=1e-4)
    assert by_ind["银行"].max_days == pytest.approx(0.1, abs=1e-4)
    assert by_ind["ETF"].weighted_avg_days is None
    assert by_ind["ETF"].max_days is None


def test_scenario_covariance_risk_var95_diversification_and_3tier_stress_shocks() -> (
    None
):
    # Two uncorrelated assets each with 2% daily vol (var = 0.0004)
    cov = np.array([[0.0004, 0.0], [0.0, 0.0004]], dtype=np.float64)
    z95 = 1.6448536269514722

    # 1. Single-asset 100% weight -> daily vol = 2%, VaR95 = -z95 * 2%
    single = compute_scenario_covariance_risk(
        weights=[1.0, 0.0],
        covariance=cov,
        total_equity=1_000_000.0,
        asset_betas=[1.2, 0.8],
    )
    assert single.daily_volatility_rate == pytest.approx(0.02, abs=1e-6)
    assert single.annualized_volatility_rate == pytest.approx(
        0.02 * math.sqrt(244.0), abs=1e-4
    )
    assert single.var_95_daily_rate == pytest.approx(-z95 * 0.02, abs=1e-4)
    assert single.portfolio_beta == pytest.approx(1.2, abs=1e-4)
    assert len(single.stress_shocks) == 3
    # -10% market shock * beta 1.2 = -12% return = -120,000 CNY
    mid_shock = single.stress_shocks[1]
    assert mid_shock.market_shock_rate == pytest.approx(-0.10)
    assert mid_shock.estimated_return_rate == pytest.approx(-0.12, abs=1e-4)
    assert mid_shock.estimated_pnl_cny == pytest.approx(-120_000.0, abs=1.0)

    # 2. Equal-weight 50/50 diversified -> daily vol = 2% / sqrt(2) = 1.4142%
    diversified = compute_scenario_covariance_risk(
        weights=[0.5, 0.5],
        covariance=cov,
        total_equity=1_000_000.0,
        asset_betas=[1.2, 0.8],
    )
    assert diversified.daily_volatility_rate == pytest.approx(
        0.02 / math.sqrt(2.0), abs=1e-6
    )
    assert abs(diversified.var_95_daily_rate) < abs(single.var_95_daily_rate)

    # 3. 50% cash cushion -> gross 50%, cash 50%, stress shocks halved
    half_cash = compute_scenario_covariance_risk(
        weights=[0.5, 0.0],
        covariance=cov,
        total_equity=1_000_000.0,
        asset_betas=[1.2, 0.8],
    )
    assert half_cash.gross_exposure_ratio == pytest.approx(0.50, abs=1e-6)
    assert half_cash.cash_weight == pytest.approx(0.50, abs=1e-6)
    assert half_cash.stress_shocks[1].estimated_return_rate == pytest.approx(
        -0.06, abs=1e-4
    )


def test_unavailable_benchmark_does_not_invent_beta_or_stress() -> None:
    def evaluate(weights: list[float]) -> ScenarioCovarianceRiskSummary:
        return compute_scenario_covariance_risk(
            weights=weights,
            covariance=np.eye(2) * 0.001,
            total_equity=100_000,
            asset_betas=[None, 0.0],
        )

    missing = evaluate([0.1, 0.2])
    assert missing.var_95_daily_rate < 0
    assert missing.portfolio_beta is None
    assert not missing.stress_shocks
    flat = evaluate([0.0, 0.2])
    assert flat.portfolio_beta == 0.0
    assert len(flat.stress_shocks) == 3


def test_overlapping_correlation_windows_and_missing_price() -> None:
    dates = _trading_days(date(2025, 1, 1), 140)
    prices = [(d, 50.0 + (i % 5)) for i, d in enumerate(dates)]
    corr = compute_holdings_correlation_matrix(
        instruments=((1, "A", "A"), (2, "B", "B")),
        adjusted_closes_by_instrument={1: prices[:-19], 2: prices[19:]},
        window_days=120,
    )
    assert corr.sample_days == 120
    assert corr.top_pairs[0].overlap_days == 101
    assert corr.top_pairs[0].correlation == 1.0


@pytest.mark.parametrize("count", [9, 10, 19, 20, 21])
def test_benchmark_overlap_and_bounded_window(count: int) -> None:
    dates = _trading_days(date(2024, 1, 1), count + 1)
    series = [(d, 10.0 + i % 4) for i, d in enumerate(dates)]

    def check(benchmark: list[tuple[date, float]]) -> None:
        (sample,) = estimate_benchmark_betas(
            instrument_ids=[1], closes={1: series}, benchmark=benchmark, window_days=20
        )
        assert sample.min_days == 10
        if not benchmark:
            assert sample.overlap_days == 0
            assert sample.reason == "missing_benchmark"
            assert sample.value is None
        elif count < 10:
            assert sample.reason == "insufficient_overlap"
            assert sample.value is None
        elif len({px for _, px in benchmark}) == 1:
            assert sample.reason == "flat_benchmark"
            assert sample.value is None
        else:
            assert sample.overlap_days == min(20, count)
            assert sample.reason is None
            assert sample.value == pytest.approx(1.0)

    check([])
    check([(day, 42.0) for day in dates])
    check(series)


@pytest.mark.parametrize(("gap", "n"), [(60, 118), (122, 119), (0, 120)])
def test_session_window_does_not_bridge_a_missing_market_day(gap: int, n: int) -> None:
    days = _trading_days(date(2026, 1, 1), 123)
    prices = [(d, 100.0 + i % 5) for i, d in enumerate(days) if i != gap]
    tail = compute_portfolio_tail_risk(
        weights_by_instrument={1: 1.0},
        adjusted_closes_by_instrument={1: prices},
        window_days=120,
        sessions=days,
    )
    assert tail.sample_days == n
    corr = compute_holdings_correlation_matrix(
        instruments=((1, "A", "A"), (2, "B", "B")),
        adjusted_closes_by_instrument={1: prices, 2: prices},
        window_days=120,
        sessions=days,
    )
    assert corr.overlap_days[1][0] == n
    assert corr.top_pairs[0].overlap_days == n
    beta = estimate_benchmark_betas(
        instrument_ids=[1],
        closes={1: prices},
        benchmark=prices,
        window_days=120,
        sessions=days,
    )
    assert beta[0].overlap_days == n


def test_each_pair_reports_its_sample_even_if_flat_or_outside_top_three() -> None:
    days = _trading_days(date(2026, 1, 1), 121)
    price = [(d, 100.0 + i % 3) for i, d in enumerate(days)]
    matrix = compute_holdings_correlation_matrix(
        instruments=tuple((i, str(i), str(i)) for i in range(7)),
        adjusted_closes_by_instrument={
            0: price,
            1: price,
            2: price,
            3: price,
            4: price[-5:],
            5: price[-6:],
            6: [(d, 2.0) for d in days],
        },
        sessions=days,
    )
    assert matrix.overlap_days[0] == (120, 120, 120, 120, 4, 5, 120)
    assert matrix.matrix[0][4] is None
    assert matrix.matrix[0][5] == pytest.approx(1.0)
    assert matrix.matrix[0][6] is None
    assert matrix.matrix[6][6] is None
    assert len(matrix.top_pairs) == 3
