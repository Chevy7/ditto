"""Unit tests for live portfolio risk concentration, exposures, cap buckets & VaR."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from ditto_risk.portfolio_risk import (
    AccountEquityPoint,
    PositionRiskInput,
    classify_market_cap_cny,
    compute_exposure_bars,
    compute_portfolio_concentration,
    compute_portfolio_tail_risk,
    compute_realized_account_max_drawdown,
)


def test_classify_market_cap_cny_uses_rmb_yuan_lake_v2_units() -> None:
    """Lake v2 stores total_mv in RMB yuan (1 亿元 = 1e8 CNY), not 万元."""
    assert classify_market_cap_cny(60_000_000_000.0) == "大盘 (>=500亿)"  # 600亿
    assert classify_market_cap_cny(20_000_000_000.0) == "中盘 (100-500亿)"  # 200亿
    assert classify_market_cap_cny(5_000_000_000.0) == "小盘 (<100亿)"  # 50亿
    assert classify_market_cap_cny(500_000_000.0) == "小盘 (<100亿)"  # 5亿 micro-cap
    assert classify_market_cap_cny(0.0) == "未分类市值"
    assert classify_market_cap_cny(float("nan")) == "未分类市值"


def test_concentration_and_exposure_bars_exact_math() -> None:
    positions = (
        PositionRiskInput(
            instrument_id=1,
            market_value=300_000.0,
            industry="银行",
            market_cap_bucket="大盘 (>=500亿)",
        ),
        PositionRiskInput(
            instrument_id=2,
            market_value=100_000.0,
            industry="电子",
            market_cap_bucket="中盘 (100-500亿)",
        ),
    )
    conc = compute_portfolio_concentration(positions, total_equity=400_000.0)
    assert conc.position_count == 2
    assert conc.top1_weight == pytest.approx(0.75)
    assert conc.top3_weight == pytest.approx(1.0)
    assert conc.hhi == pytest.approx(0.75**2 + 0.25**2, abs=1e-6)

    ind_bars, cap_bars = compute_exposure_bars(positions, total_equity=400_000.0)
    assert ind_bars[0].label == "银行"
    assert ind_bars[0].weight == pytest.approx(0.75)
    assert cap_bars[0].label == "大盘 (>=500亿)"


def test_portfolio_tail_risk_split_adjusted_and_zero_close_guarded() -> None:
    """Split-adjusted constant wealth yields 0% drawdown; zero close produces no NaN."""
    base = date(2026, 1, 5)
    # 2-for-1 split on day 3: raw close 20 -> 10 while adj_factor 1 -> 2 => adj_close=20
    adj_series = {
        1: [
            (base + timedelta(days=0), 20.0),
            (base + timedelta(days=1), 20.0),
            (base + timedelta(days=2), 20.0),
            (base + timedelta(days=3), 0.0),  # Corrupt zero close skipped fail-safe
            (base + timedelta(days=4), 20.0),
        ]
    }
    tail = compute_portfolio_tail_risk(
        weights_by_instrument={1: 1.0},
        adjusted_closes_by_instrument=adj_series,
    )
    assert tail.max_drawdown_rate == pytest.approx(0.0)
    assert tail.annualized_volatility_rate == pytest.approx(0.0)
    assert tail.var_95_daily_rate == pytest.approx(0.0)
    assert tail.sample_days == 2


def test_portfolio_tail_risk_returns_none_when_empty_or_short_history() -> None:
    """Empty positions or <2 return observations must return None (never 0.0)."""
    base = date(2026, 1, 5)
    empty = compute_portfolio_tail_risk(
        weights_by_instrument={},
        adjusted_closes_by_instrument={},
    )
    assert empty.max_drawdown_rate is None
    assert empty.annualized_volatility_rate is None
    assert empty.var_95_daily_rate is None
    assert empty.sample_days == 0

    # Two price bars => only 1 daily return (<2) => insufficient history
    short = compute_portfolio_tail_risk(
        weights_by_instrument={1: 1.0},
        adjusted_closes_by_instrument={
            1: [(base, 10.0), (base + timedelta(days=1), 10.5)]
        },
    )
    assert short.max_drawdown_rate is None
    assert short.annualized_volatility_rate is None
    assert short.var_95_daily_rate is None
    assert short.sample_days == 1


def test_realized_account_max_drawdown_flow_adjusted_and_honest_none() -> None:
    """Realized drawdown ignores pure external flows and returns None for <2 points."""
    d0 = date(2026, 1, 5)
    d1 = date(2026, 1, 6)
    d2 = date(2026, 1, 7)
    d3 = date(2026, 1, 8)
    d4 = date(2026, 1, 9)

    single = compute_realized_account_max_drawdown(
        [
            AccountEquityPoint(
                trade_date=d0, total_equity=100_000.0, net_external_flow=100_000.0
            )
        ]
    )
    assert single.max_drawdown_rate is None
    assert single.peak_date is None
    assert single.trough_date is None
    assert single.observation_days == 1

    # Pure deposit +50k then withdrawal -80k (< 20 days -> honest None).
    pure_short = compute_realized_account_max_drawdown(
        [
            AccountEquityPoint(
                trade_date=d0, total_equity=100_000.0, net_external_flow=100_000.0
            ),
            AccountEquityPoint(
                trade_date=d1, total_equity=150_000.0, net_external_flow=50_000.0
            ),
            AccountEquityPoint(
                trade_date=d2, total_equity=70_000.0, net_external_flow=-80_000.0
            ),
        ]
    )
    assert pure_short.max_drawdown_rate is None
    assert pure_short.observation_days == 3

    # Pad to >= 20 observations -> flow-adjusted drawdown is 0.0%.
    from datetime import timedelta

    pure_flows = compute_realized_account_max_drawdown(
        [
            AccountEquityPoint(
                trade_date=d0, total_equity=100_000.0, net_external_flow=100_000.0
            ),
            AccountEquityPoint(
                trade_date=d1, total_equity=150_000.0, net_external_flow=50_000.0
            ),
            AccountEquityPoint(
                trade_date=d2, total_equity=70_000.0, net_external_flow=-80_000.0
            ),
            *[
                AccountEquityPoint(
                    trade_date=d2 + timedelta(days=i), total_equity=70_000.0
                )
                for i in range(1, 18)
            ],
        ]
    )
    assert pure_flows.max_drawdown_rate == pytest.approx(0.0)
    assert pure_flows.observation_days == 20

    # Real market trajectory: 100k -> 120k (+20%) -> 90k (-25% from peak)
    # -> +50k deposit on flat market (140k) -> 154k (+10%), padded to 20 points.
    real_curve = compute_realized_account_max_drawdown(
        [
            AccountEquityPoint(
                trade_date=d0, total_equity=100_000.0, net_external_flow=100_000.0
            ),
            AccountEquityPoint(trade_date=d1, total_equity=120_000.0),
            AccountEquityPoint(trade_date=d2, total_equity=90_000.0),
            AccountEquityPoint(
                trade_date=d3, total_equity=140_000.0, net_external_flow=50_000.0
            ),
            AccountEquityPoint(trade_date=d4, total_equity=154_000.0),
            *[
                AccountEquityPoint(
                    trade_date=d4 + timedelta(days=i), total_equity=154_000.0
                )
                for i in range(1, 16)
            ],
        ]
    )
    assert real_curve.max_drawdown_rate == pytest.approx(-0.25)
    assert real_curve.peak_date == d1
    assert real_curve.trough_date == d2
    assert real_curve.observation_days == 20


def test_tail_honours_last_120_return_dates_and_complete_holdings() -> None:
    start = date(2025, 1, 1)
    days = [start + timedelta(days=i) for i in range(140)]
    # The only loss lies outside the requested window.
    prices = [(day, 200.0 if i < 19 else 100.0) for i, day in enumerate(days)]
    for window in (2, 119, 120):
        result = compute_portfolio_tail_risk(
            weights_by_instrument={1: 1.0},
            adjusted_closes_by_instrument={1: prices},
            window_days=window,
        )
        assert result.sample_days == window
        assert result.daily_return_rates == (0.0,) * window
        assert result.max_drawdown_rate == result.var_95_daily_rate == 0.0
        assert result.return_skewness is None
    missing = compute_portfolio_tail_risk(
        weights_by_instrument={1: 0.25, 2: 0.5},
        adjusted_closes_by_instrument={1: prices, 2: prices[:-1]},
    )
    assert missing.sample_days == 119
    unknown = compute_portfolio_tail_risk(
        weights_by_instrument={1: 0.25, 2: 0.5},
        adjusted_closes_by_instrument={1: prices},
    )
    assert unknown.sample_days == 0
    assert unknown.max_drawdown_rate is None


@pytest.mark.parametrize("count", [1, 2, 3, 4, 19, 20, 119, 120, 121])
def test_tail_independent_availability(count: int) -> None:
    series = [
        (date(2025, 1, 1) + timedelta(days=i), 20.0 + i % 3) for i in range(count + 1)
    ]
    tail = compute_portfolio_tail_risk(
        weights_by_instrument={1: 1.0},
        adjusted_closes_by_instrument={1: series},
    )
    assert tail.sample_days == min(count, 120)
    assert (tail.var_95_daily_rate is not None) == (count >= 2)
    assert (tail.return_skewness is not None) == (count >= 4)
    assert (tail.cornish_fisher_var_95_rate is not None) == (count >= 20)
