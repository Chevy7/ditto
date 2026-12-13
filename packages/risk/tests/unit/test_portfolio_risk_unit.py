"""Unit tests for live portfolio risk concentration, exposures, cap buckets & VaR."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from ditto_risk.portfolio_risk import (
    PositionRiskInput,
    classify_market_cap_cny,
    compute_exposure_bars,
    compute_portfolio_concentration,
    compute_portfolio_tail_risk,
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
    assert conc.top1_weight_pct == pytest.approx(75.0)
    assert conc.top3_weight_pct == pytest.approx(100.0)
    assert conc.hhi == pytest.approx(0.75**2 + 0.25**2, abs=1e-6)

    ind_bars, cap_bars = compute_exposure_bars(positions, total_equity=400_000.0)
    assert ind_bars[0].label == "银行"
    assert ind_bars[0].weight_pct == pytest.approx(75.0)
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
    assert tail.max_drawdown_pct == pytest.approx(0.0)
    assert tail.annualized_volatility_pct == pytest.approx(0.0)
    assert tail.var_95_daily_pct == pytest.approx(0.0)
