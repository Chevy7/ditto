"""Stage A4B tests: joint-cash netting, CB double-low, GC001, and futures hedge."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_backtest.joint_portfolio_netting import (
    JointCashBacktestConfig,
    historical_a_share_stamp_duty_rate,
    simulate_joint_cash_multi_strategy,
)
from ditto_backtest.multi_asset import (
    FuturesBarPoint,
    FuturesHedgeConfig,
    Gc001RepoConfig,
    compute_convertible_bond_metrics,
    compute_gc001_daily_repo_income,
    screen_double_low_convertible_bonds,
    simulate_beta_neutral_futures_hedge,
)


@pytest.mark.unit
def test_joint_cash_multi_strategy_netting_realizes_turnover_and_cost_savings() -> None:
    """Opposing buys/sells across sleeves cancel inside one cash pool and boost NAV."""
    dates = ["2023-08-24", "2023-08-25", "2023-08-28", "2023-08-29", "2023-08-30"]
    assert historical_a_share_stamp_duty_rate("2023-08-25") == pytest.approx(0.001)
    assert historical_a_share_stamp_duty_rate("2023-08-28") == pytest.approx(0.0005)

    # Flat prices isolate pure execution friction & stamp-duty netting savings
    prices_by_date = {d: {101: 20.0, 102: 25.0} for d in dates}
    # Day 1: S1 holds 101, S2 holds 102 -> net 50%/50%
    # Day 2 (pre-2023-08-28): S1 swaps 101->102 while S2 swaps 102->101!
    # Net portfolio target is STILL 50% 101 / 50% 102 -> ZERO net trades on Day 2!
    # Day 3 (post-2023-08-28): reverse again -> ZERO net trades on Day 3!
    sleeve_targets_by_date = {
        "2023-08-24": {"s1": {101: 0.90}, "s2": {102: 0.90}},
        "2023-08-25": {"s1": {102: 0.90}, "s2": {101: 0.90}},
        "2023-08-28": {"s1": {101: 0.90}, "s2": {102: 0.90}},
        "2023-08-29": {"s1": {102: 0.90}, "s2": {101: 0.90}},
    }

    res = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s1": 0.5, "s2": 0.5},
        sleeve_targets_by_date=sleeve_targets_by_date,
        prices_by_date=prices_by_date,
        config=JointCashBacktestConfig(
            initial_cash_cny=1_000_000.0,
            commission_rate=0.00025,
            slippage_bps=5.0,
            use_historical_stamp_duty=True,
        ),
    )

    assert res.gross_turnover > res.net_turnover
    assert res.netting_efficiency_pct > 70.0
    assert res.netted_order_count < res.unnetted_order_count
    assert res.realized_netting_savings_cny > 3_000.0
    assert res.netted_total_cost_cny < res.unnetted_total_cost_cny
    assert res.netted_nav_series[-1][1] > res.unnetted_nav_series[-1][1]
    assert res.netting_alpha_bps > 30.0


@pytest.mark.unit
@pytest.mark.pit
def test_convertible_bond_double_low_and_causal_call_trigger_pit() -> None:
    """Compute exact double-low, rolling 15/30 call warning, and PIT truncation."""
    start = date(2025, 3, 3)
    days = [start + timedelta(days=i) for i in range(25)]

    rows: list[dict[str, object]] = []
    for idx, td in enumerate(days):
        # CB_SAFE: bond=108, underlying=10, conv=10 -> val=100, prem=8%, dl=116
        rows.append(
            {
                "ts_code": "110001.SH",
                "trade_date": td,
                "bond_price": 108.0,
                "underlying_close": 10.0,
                "convert_price": 10.0,
                "has_announced_call": False,
            }
        )
        # CB_CALL: underlying >= 13.5 (>= 130% of 10.0) every day -> CRITICAL at day 15!
        rows.append(
            {
                "ts_code": "110002.SH",
                "trade_date": td,
                "bond_price": 102.0,  # artificially cheap double-low but call risk!
                "underlying_close": 13.5,
                "convert_price": 10.0,
                "has_announced_call": False,
            }
        )
        # CB_ANNOUNCED: explicit call announcement
        rows.append(
            {
                "ts_code": "110003.SH",
                "trade_date": td,
                "bond_price": 105.0,
                "underlying_close": 11.0,
                "convert_price": 10.0,
                "has_announced_call": idx >= 5,
            }
        )
    frame = pl.DataFrame(rows)
    metrics = compute_convertible_bond_metrics(frame)

    safe_row = metrics.filter(
        (pl.col("ts_code") == "110001.SH") & (pl.col("trade_date") == days[18])
    ).row(0, named=True)
    assert safe_row["conv_value"] == pytest.approx(100.0)
    assert safe_row["conv_premium_rate"] == pytest.approx(0.08)
    assert safe_row["double_low"] == pytest.approx(116.0)
    assert safe_row["call_warning_level"] == "SAFE"

    # CB_CALL: day 9 (10th day) -> WARNING, day 14 (15th day) -> CRITICAL
    call_warn = metrics.filter(
        (pl.col("ts_code") == "110002.SH") & (pl.col("trade_date") == days[9])
    ).row(0, named=True)
    assert call_warn["call_trigger_days_30d"] == 10
    assert call_warn["call_warning_level"] == "WARNING"

    call_crit = metrics.filter(
        (pl.col("ts_code") == "110002.SH") & (pl.col("trade_date") == days[14])
    ).row(0, named=True)
    assert call_crit["call_trigger_days_30d"] == 15
    assert call_crit["call_warning_level"] == "CRITICAL"

    # PIT screening at day 18 excludes CRITICAL (110002) and ANNOUNCED (110003)
    screened = screen_double_low_convertible_bonds(
        frame,
        as_of_date=days[18],
        exclude_call_risk=True,
    )
    assert screened["ts_code"].to_list() == ["110001.SH"]
    assert screened["trade_date"].max() == days[18]


@pytest.mark.unit
def test_gc001_repo_lot_floor_weekend_accrual_and_joint_pool_credit() -> None:
    """Verify SSE 100k lot floor, Thu 3-day weekend accrual, and pool integration."""
    cfg = Gc001RepoConfig(enabled=True, default_annual_rate=0.0365)
    # Below 100k minimum -> 0
    zero_inc = compute_gc001_daily_repo_income(
        99_999.0, prev_day_annual_rate=0.0365, config=cfg
    )
    assert zero_inc == 0.0
    # 250k -> invests 200k; 1 day @ 3.65% = 20 CNY gross - 2 CNY comm = 18 CNY net
    inc_1d = compute_gc001_daily_repo_income(
        250_000.0, prev_day_annual_rate=0.0365, calendar_days_held=1, config=cfg
    )
    assert inc_1d == pytest.approx(18.0)
    # Thursday->Monday (3 calendar days): 60 CNY gross - 2 CNY comm = 58 CNY net
    inc_3d = compute_gc001_daily_repo_income(
        250_000.0, prev_day_annual_rate=0.0365, calendar_days_held=3, config=cfg
    )
    assert inc_3d == pytest.approx(58.0)

    # Joint-cash portfolio holding 100% idle cash across Thu->Mon earns GC001 income
    res = simulate_joint_cash_multi_strategy(
        dates=["2025-05-08", "2025-05-09", "2025-05-12"],
        member_weights={"s1": 1.0},
        sleeve_targets_by_date={},
        prices_by_date={},
        config=JointCashBacktestConfig(
            initial_cash_cny=500_000.0,
            gc001=Gc001RepoConfig(enabled=True, default_annual_rate=0.0365),
        ),
        gc001_rates_by_date={"2025-05-08": 0.0365, "2025-05-09": 0.0365},
    )
    # 2025-05-08->09 (1d: 50-5=45) + 2025-05-09->12 (3d: 150-5=145) = 190 CNY
    assert res.gc001_repo_income_cny == pytest.approx(190.0)
    assert res.netted_nav_series[-1][1] == pytest.approx(500_190.0 / 500_000.0)


@pytest.mark.unit
def test_index_futures_beta_neutral_hedge_reduces_beta_and_tracks_rolls() -> None:
    """Causal rolling Beta hedge with IC futures neutralizes Beta & tracks rolls."""
    rng = np.random.default_rng(42)
    n_days = 90
    start = date(2025, 1, 2)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(n_days)]

    spot_rets = rng.normal(loc=-0.0005, scale=0.015, size=n_days)
    alpha_rets = np.full(n_days, 0.0008) + rng.normal(0.0, 0.002, size=n_days)
    port_rets = 1.05 * spot_rets + alpha_rets

    spot_px = 5000.0
    fut_px = 4980.0
    nav = 1.0
    unhedged_nav: list[tuple[str, float]] = []
    futures_bars: dict[str, FuturesBarPoint] = {}
    for i, d in enumerate(dates):
        if i > 0:
            spot_px *= 1.0 + float(spot_rets[i])
            fut_px *= 1.0 + float(spot_rets[i]) + 0.00005  # mild basis carry
            nav *= 1.0 + float(port_rets[i])
        contract = "IC2503.CFX" if i < 45 else "IC2506.CFX"
        unhedged_nav.append((d, nav))
        futures_bars[d] = FuturesBarPoint(
            trade_date=d,
            contract_code=contract,
            futures_close=fut_px,
            spot_close=spot_px,
        )

    hedge = simulate_beta_neutral_futures_hedge(
        unhedged_nav_series=unhedged_nav,
        futures_bars=futures_bars,
        config=FuturesHedgeConfig(product="IC", target_beta=0.0, lookback_days=30),
        initial_capital_cny=1_000_000.0,
    )
    assert hedge.roll_count == 1
    assert hedge.total_roll_and_fee_cost_cny > 0.0
    assert hedge.realized_unhedged_beta > 0.85
    assert abs(hedge.realized_hedged_beta) < 0.25
    assert math.isfinite(hedge.hedged_sharpe)
    assert hedge.hedged_max_drawdown > -0.15
