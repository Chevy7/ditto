"""Stage A4B tests: joint-cash netting, CB double-low, GC001, and futures hedge."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_backtest.joint_portfolio_netting import (
    JointBarQuote,
    JointCashBacktestConfig,
    JointCorporateAction,
    JointMarketData,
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
from ditto_kernel.microstructure import resolve_instrument_microstructure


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
    assert res.netting_efficiency_ratio > 0.70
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


@pytest.mark.unit
def test_joint_cash_staggered_rebalance_carries_forward_resting_sleeve() -> None:
    """Monthly sleeve stays invested on dates when only a weekly sleeve rebalances."""
    dates = ["2026-06-01", "2026-06-02", "2026-06-03"]
    prices_by_date = {
        "2026-06-01": {101: 10.0, 202: 20.0},
        "2026-06-02": {101: 11.0, 202: 20.0},  # +10% on monthly sleeve asset 101
        "2026-06-03": {101: 12.1, 202: 20.0},  # +10% again on 101
    }
    # Monthly sleeve s_month submits target ONLY on day 1; weekly sleeve s_week
    # updates on days 1, 2, 3. s_month must NOT be liquidated on day 2!
    sleeve_targets_by_date = {
        "2026-06-01": {"s_month": {101: 1.0}, "s_week": {202: 1.0}},
        "2026-06-02": {"s_week": {202: 1.0}},
        "2026-06-03": {"s_week": {202: 1.0}},
    }
    res = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s_month": 0.5, "s_week": 0.5},
        sleeve_targets_by_date=sleeve_targets_by_date,
        prices_by_date=prices_by_date,
        config=JointCashBacktestConfig(
            initial_cash_cny=1_000_000.0,
            commission_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
        ),
    )
    # Holding 50% in 101 (+21% over 2d) and 50% in flat 202 yields ~+10.5% NAV.
    # If s_month were liquidated on day 2, day-3 gain would be lost (~1.05 NAV).
    assert res.netted_nav_series[-1][1] > 1.095
    assert res.net_turnover < 1.15


@pytest.mark.unit
def test_gc001_sse_t_plus_1_thursday_3_day_and_friday_1_day_occupancy() -> None:
    """SSE T+1 GC001: Thursday earns 3 days (Fri-Sun), Friday earns 1 day (Mon)."""
    # 2026-06-04 is Thursday, 2026-06-05 is Friday, 2026-06-08 is Monday.
    res = simulate_joint_cash_multi_strategy(
        dates=["2026-06-04", "2026-06-05", "2026-06-08"],
        member_weights={"s1": 1.0},
        sleeve_targets_by_date={},
        prices_by_date={},
        config=JointCashBacktestConfig(
            initial_cash_cny=365_000.0,
            gc001=Gc001RepoConfig(
                enabled=True,
                default_annual_rate=0.0,
                commission_rate=0.0,
            ),
        ),
        gc001_rates_by_date={"2026-06-04": 0.06, "2026-06-05": 0.02},
    )
    # 300,000 eligible principal (3x 100k lots):
    # Thu 6% * 3 / 365 * 300,000 = 147.9452...; Fri 2% * 1 / 365 * 300,000 = 16.4383...
    expected = (300_000.0 * 0.06 * 3.0 / 365.0) + (300_000.0 * 0.02 * 1.0 / 365.0)
    assert res.gc001_repo_income_cny == pytest.approx(expected, rel=1e-4)


@pytest.mark.unit
def test_futures_hedge_reports_negative_realized_hedged_beta_honestly() -> None:
    """Over-hedged portfolio with negative covariance reports negative hedged Beta."""
    rng = np.random.default_rng(7)
    n_days = 70
    start = date(2025, 3, 3)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(n_days)]
    spot_rets = rng.normal(loc=0.0, scale=0.015, size=n_days)
    # Regime shift: high Beta (1.5) in first 35 days so rolling hedge shorts ~1.5x,
    # then portfolio goes flat (0.0 Beta) -> over-hedged -> negative realized Beta!
    port_rets = np.where(np.arange(n_days) < 35, 1.5 * spot_rets, 0.0)

    spot_px = 5000.0
    nav = 1.0
    unhedged_nav: list[tuple[str, float]] = []
    futures_bars: dict[str, FuturesBarPoint] = {}
    for i, d in enumerate(dates):
        if i > 0:
            spot_px *= 1.0 + float(spot_rets[i])
            nav *= 1.0 + float(port_rets[i])
        unhedged_nav.append((d, nav))
        futures_bars[d] = FuturesBarPoint(
            trade_date=d,
            contract_code="IC2506.CFX",
            futures_close=spot_px,
            spot_close=spot_px,
        )

    hedge = simulate_beta_neutral_futures_hedge(
        unhedged_nav_series=unhedged_nav,
        futures_bars=futures_bars,
        config=FuturesHedgeConfig(product="IC", target_beta=0.0, lookback_days=20),
        initial_capital_cny=1_000_000.0,
    )
    assert hedge.realized_hedged_beta < -0.10


@pytest.mark.unit
@pytest.mark.pit
def test_joint_cash_causal_risk_parity_and_no_future_leak() -> None:
    """Causal 60d risk_parity/inverse_vol tilts to low-vol sleeve without look-ahead."""
    start = date(2025, 1, 2)
    dates = [(start + timedelta(days=i)).isoformat() for i in range(40)]
    rng = np.random.default_rng(123)

    # Asset 101 (low vol: ~0.3%/day) vs Asset 102 (high vol: ~3.5%/day)
    p1 = 10.0
    p2 = 10.0
    prices_clean: dict[str, dict[int, float]] = {}
    prices_tampered: dict[str, dict[int, float]] = {}
    for i, d in enumerate(dates):
        if i > 0:
            p1 *= 1.0 + float(rng.normal(0.0002, 0.003))
            p2 *= 1.0 + float(rng.normal(0.0002, 0.035))
        prices_clean[d] = {101: p1, 102: p2}
        # Tamper future prices AFTER day 25 wildly
        prices_tampered[d] = (
            {101: p1, 102: p2} if i <= 25 else {101: p1 * 5.0, 102: p2 * 0.2}
        )

    targets = {
        d: {"s_low": {101: 0.9}, "s_high": {102: 0.9}}
        for i, d in enumerate(dates)
        if i in {0, 10, 20, 25, 30}
    }

    res_eq = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s_low": 0.5, "s_high": 0.5},
        sleeve_targets_by_date=targets,
        prices_by_date=prices_clean,
        config=JointCashBacktestConfig(
            weighting_mode="fixed",
            rebalance_sync_mode="unified",
            commission_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
        ),
    )
    res_rp = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s_low": 0.5, "s_high": 0.5},
        sleeve_targets_by_date=targets,
        prices_by_date=prices_clean,
        config=JointCashBacktestConfig(
            weighting_mode="risk_parity",
            rebalance_sync_mode="unified",
            commission_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
        ),
    )
    res_iv = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s_low": 0.5, "s_high": 0.5},
        sleeve_targets_by_date=targets,
        prices_by_date=prices_clean,
        config=JointCashBacktestConfig(
            weighting_mode="inverse_vol",
            rebalance_sync_mode="unified",
            commission_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
        ),
    )
    assert res_eq.member_weights["s_low"] == pytest.approx(0.5)
    assert res_rp.member_weights["s_low"] > 0.70
    assert res_iv.member_weights["s_low"] > 0.70

    # PIT future-sentinel: NAV through day 25 is bit-identical despite future tamper
    res_tampered = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s_low": 0.5, "s_high": 0.5},
        sleeve_targets_by_date=targets,
        prices_by_date=prices_tampered,
        config=JointCashBacktestConfig(
            weighting_mode="risk_parity",
            rebalance_sync_mode="unified",
            commission_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
        ),
    )
    assert res_rp.netted_nav_series[:26] == res_tampered.netted_nav_series[:26]


@pytest.mark.unit
def test_joint_cash_unadjusted_microstructure_and_etf_zero_stamp() -> None:
    """Verify STAR 200+1, ETF 0% stamp, limit-up/down, suspension, and dividends."""
    # 1. ETF 0% stamp duty vs Stock 0.05% stamp duty on identical buy+sell round trip
    dates = ["2025-06-02", "2025-06-03", "2025-06-04"]
    prices = {d: {1001: 10.0} for d in dates}
    targets = {
        "2025-06-02": {"s1": {1001: 0.9}},
        "2025-06-03": {"s1": {}},
    }
    stock_res = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s1": 1.0},
        sleeve_targets_by_date=targets,
        prices_by_date=prices,
        config=JointCashBacktestConfig(
            initial_cash_cny=100_000.0,
            commission_rate=0.0,
            min_commission_cny=0.0,
            transfer_fee_rate=0.0,
            slippage_bps=0.0,
            market_data=JointMarketData(
                microstructures={
                    1001: resolve_instrument_microstructure(asset_class="stock")
                }
            ),
        ),
    )
    etf_res = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s1": 1.0},
        sleeve_targets_by_date=targets,
        prices_by_date=prices,
        config=JointCashBacktestConfig(
            initial_cash_cny=100_000.0,
            commission_rate=0.0,
            min_commission_cny=0.0,
            transfer_fee_rate=0.0,
            slippage_bps=0.0,
            market_data=JointMarketData(
                microstructures={
                    1001: resolve_instrument_microstructure(asset_class="etf")
                }
            ),
        ),
    )
    # 90,000 CNY sell: stock pays 0.05% = 45 CNY stamp duty, ETF pays 0.0 CNY!
    assert stock_res.netted_total_cost_cny == pytest.approx(45.0)
    assert etf_res.netted_total_cost_cny == pytest.approx(0.0)

    # 2. STAR 200+1 rounding + limit-up buy block + suspension defer + cash dividend
    star_micro = resolve_instrument_microstructure(asset_class="stock", board="star")
    bars = {
        "2025-06-02": {
            # Limit-up on day 1 -> buy blocked!
            688001: JointBarQuote(
                open=110.0, close=110.0, up_limit=110.0, down_limit=90.0
            ),
        },
        "2025-06-03": {
            # Tradable on day 2: 25,000 * 0.99 / 100 = 247 shares (STAR 200+1!)
            688001: JointBarQuote(
                open=100.0, close=100.0, up_limit=120.0, down_limit=80.0
            ),
        },
        "2025-06-04": {
            # Suspended on day 3 while target exits -> sell deferred; receives dividend!
            688001: JointBarQuote(open=100.0, close=100.0, is_suspended=True),
        },
    }
    res_micro = simulate_joint_cash_multi_strategy(
        dates=["2025-06-02", "2025-06-03", "2025-06-04"],
        member_weights={"s1": 1.0},
        sleeve_targets_by_date={
            "2025-06-02": {"s1": {688001: 0.99}},
            "2025-06-03": {"s1": {688001: 0.99}},
            "2025-06-04": {"s1": {}},
        },
        prices_by_date={},
        config=JointCashBacktestConfig(
            initial_cash_cny=25_000.0,
            commission_rate=0.0,
            min_commission_cny=0.0,
            transfer_fee_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
            market_data=JointMarketData(
                bars_by_date=bars,
                microstructures={688001: star_micro},
                corporate_actions_by_date={
                    "2025-06-04": [
                        JointCorporateAction(
                            instrument_id=688001,
                            ex_date="2025-06-04",
                            cash_div_per_share=1.0,
                        )
                    ]
                },
            ),
        ),
    )
    assert res_micro.blocked_limit_order_count >= 1
    assert res_micro.deferred_suspended_order_count >= 1
    # 247 shares * 1.0 CNY/share = 247.0 CNY cash dividend (proves STAR 200+1 buy!)
    assert res_micro.cash_dividends_cny == pytest.approx(247.0)


@pytest.mark.unit
def test_joint_cash_futures_margin_gc001_margin_call_and_roll_basis() -> None:
    """CFFEX margin lock cuts free cash/GC001, flags margin calls & roll basis."""
    dates = ["2025-06-02", "2025-06-03", "2025-06-04", "2025-06-05", "2025-06-06"]
    prices = {d: {1001: 10.0} for d in dates}
    # 80% equity weight leaves ~32% total cash (~17% free after 15% margin)
    targets = {"2025-06-02": {"s1": {1001: 0.80}}}
    # IC (mult=200): 1 contract @ 5000 = 1,000,000 notional -> 150,000 margin (15%).
    # Day 3 (06-04): is_roll_day=True with basis jump from -2 to -45.
    # Day 5 (06-06): futures surge causes MTM loss breaching maintenance margin!
    fut_bars = {
        "2025-06-02": FuturesBarPoint(
            trade_date="2025-06-02",
            contract_code="IC2506.CFX",
            futures_close=4998.0,
            spot_close=5000.0,
            basis=-2.0,
            is_roll_day=False,
        ),
        "2025-06-03": FuturesBarPoint(
            trade_date="2025-06-03",
            contract_code="IC2506.CFX",
            futures_close=4998.0,
            spot_close=5000.0,
            basis=-2.0,
            is_roll_day=False,
        ),
        "2025-06-04": FuturesBarPoint(
            trade_date="2025-06-04",
            contract_code="IC2509.CFX",
            futures_close=4955.0,
            spot_close=5000.0,
            pre_settle=4955.0,
            basis=-45.0,
            is_roll_day=True,
        ),
        "2025-06-05": FuturesBarPoint(
            trade_date="2025-06-05",
            contract_code="IC2509.CFX",
            futures_close=4955.0,
            spot_close=5000.0,
            basis=-45.0,
            is_roll_day=False,
        ),
        "2025-06-06": FuturesBarPoint(
            trade_date="2025-06-06",
            contract_code="IC2509.CFX",
            futures_close=6500.0,
            spot_close=6500.0,
            basis=0.0,
            is_roll_day=False,
        ),
    }
    gc001 = Gc001RepoConfig(
        enabled=True, default_annual_rate=0.0365, commission_rate=0.0
    )
    unhedged = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s1": 1.0},
        sleeve_targets_by_date=targets,
        prices_by_date=prices,
        config=JointCashBacktestConfig(
            initial_cash_cny=1_000_000.0,
            commission_rate=0.0,
            min_commission_cny=0.0,
            transfer_fee_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
            gc001=gc001,
        ),
    )
    hedged = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s1": 1.0},
        sleeve_targets_by_date=targets,
        prices_by_date=prices,
        futures_bars=fut_bars,
        config=JointCashBacktestConfig(
            initial_cash_cny=1_000_000.0,
            commission_rate=0.0,
            min_commission_cny=0.0,
            transfer_fee_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
            gc001=gc001,
            futures_hedge=FuturesHedgeConfig(
                product="IC",
                target_beta=0.0,
                margin_ratio=0.15,
                maintenance_margin_ratio=0.10,
                contract_multiplier=200.0,
            ),
        ),
    )
    assert hedged.peak_locked_futures_margin_cny >= 149_000.0
    assert hedged.gc001_repo_income_cny < unhedged.gc001_repo_income_cny
    assert hedged.futures_roll_count == 1
    # Basis jump (-2 -> -45) = 43 pts * 200 = 8,600 CNY isolated in roll_basis_spread
    assert hedged.futures_roll_basis_spread_cny >= 8_600.0
    assert hedged.futures_roll_cost_cny > 0.0
    assert len(hedged.margin_call_events) >= 1
    assert hedged.margin_call_events[0].trade_date == "2025-06-06"
    assert hedged.margin_call_events[0].contract_count >= 1
    assert hedged.margin_call_events[0].shortfall_cny > 0.0


@pytest.mark.unit
@pytest.mark.pit
def test_joint_cash_pit_open_sizing_suspension_retry_and_missing_bar() -> None:
    """Open sizing never peeks at EOD close; deferred exits retry on resumption."""
    # Day 1: buy 101 @ open 10.0; afternoon rally to 20.0 must not change day-1 shares!
    # Day 2: exit 101 (suspended) & buy 102 (missing bar -> zero ghost fill).
    # Day 3: no new signal, 101 resumes -> deferred exit retries automatically!
    bars_base = {
        "2025-06-02": {
            101: JointBarQuote(open=10.0, close=10.0),
            102: JointBarQuote(open=10.0, close=10.0),
        },
        "2025-06-03": {101: JointBarQuote(open=10.0, close=10.0, is_suspended=True)},
        "2025-06-04": {101: JointBarQuote(open=12.0, close=12.0)},
    }
    bars_rally = {
        "2025-06-02": {
            101: JointBarQuote(open=10.0, close=20.0),
            102: JointBarQuote(open=10.0, close=10.0),
        },
        "2025-06-03": {101: JointBarQuote(open=10.0, close=20.0, is_suspended=True)},
        "2025-06-04": {101: JointBarQuote(open=12.0, close=12.0)},
    }
    cfg_base = JointCashBacktestConfig(
        initial_cash_cny=100_000.0,
        commission_rate=0.0,
        min_commission_cny=0.0,
        transfer_fee_rate=0.0,
        slippage_bps=0.0,
        stamp_duty_override=0.0,
        market_data=JointMarketData(bars_by_date=bars_base),
    )
    cfg_rally = JointCashBacktestConfig(
        initial_cash_cny=100_000.0,
        commission_rate=0.0,
        min_commission_cny=0.0,
        transfer_fee_rate=0.0,
        slippage_bps=0.0,
        stamp_duty_override=0.0,
        market_data=JointMarketData(bars_by_date=bars_rally),
    )
    targets = {
        "2025-06-02": {"s1": {101: 0.5}},
        "2025-06-03": {
            "s1": {102: 0.5}
        },  # exit 101 (suspended), buy 102 (missing bar!)
    }
    res_base = simulate_joint_cash_multi_strategy(
        dates=["2025-06-02", "2025-06-03", "2025-06-04"],
        member_weights={"s1": 1.0},
        sleeve_targets_by_date=targets,
        prices_by_date={},
        config=cfg_base,
    )
    res_rally = simulate_joint_cash_multi_strategy(
        dates=["2025-06-02", "2025-06-03", "2025-06-04"],
        member_weights={"s1": 1.0},
        sleeve_targets_by_date=targets,
        prices_by_date={},
        config=cfg_rally,
    )
    # 5,000 shares bought Day 1 @ 10.0 in BOTH runs -> exited Day 3 @ 12.0 (+10k CNY)
    assert res_base.deferred_suspended_order_count >= 2
    assert res_base.netted_nav_series[-1][1] == pytest.approx(1.10)
    assert res_rally.netted_nav_series[-1][1] == pytest.approx(1.10)


@pytest.mark.unit
def test_joint_cash_limit_down_bse_t0_etf_and_cash_constrained_buy() -> None:
    """Cover limit-down sell block, BSE 100+1, T+0 ETF, and fee-aware buy cap."""
    bse_micro = resolve_instrument_microstructure(asset_class="stock", board="bse")
    etf_t0 = resolve_instrument_microstructure(
        asset_class="etf", etf_category="bond_etf"
    )
    bars = {
        "2025-06-02": {
            830001: JointBarQuote(open=10.0, close=10.0, up_limit=13.0, down_limit=7.0),
            511010: JointBarQuote(open=100.0, close=100.0),
        },
        "2025-06-03": {
            830001: JointBarQuote(open=7.0, close=7.0, up_limit=13.0, down_limit=7.0),
            511010: JointBarQuote(open=100.0, close=100.0),
        },
        "2025-06-04": {
            830001: JointBarQuote(open=8.0, close=8.0, up_limit=10.4, down_limit=5.6),
            511010: JointBarQuote(open=100.0, close=100.0),
        },
    }
    res = simulate_joint_cash_multi_strategy(
        dates=["2025-06-02", "2025-06-03", "2025-06-04"],
        member_weights={"s1": 1.0},
        sleeve_targets_by_date={
            # 100% target triggers cash-constrained _affordable_buy under commission!
            "2025-06-02": {"s1": {830001: 0.99, 511010: 0.05}},
            # Day 2: 830001 is limit-down -> sell blocked; retries on Day 3!
            "2025-06-03": {"s1": {}},
        },
        prices_by_date={},
        config=JointCashBacktestConfig(
            initial_cash_cny=10_000.0,
            commission_rate=0.001,
            min_commission_cny=5.0,
            slippage_bps=10.0,
            market_data=JointMarketData(
                bars_by_date=bars,
                microstructures={830001: bse_micro, 511010: etf_t0},
            ),
        ),
    )
    assert res.blocked_limit_order_count >= 1
    assert res.netted_order_count >= 2


@pytest.mark.unit
def test_joint_cash_futures_cash_close_no_presettle_roll_and_gc001_before_div() -> None:
    """Verify futures close to 0 on cash, roll without pre_settle & GC001 order."""
    # Day 1: 100% stock 1001; Day 2: roll without pre_settle + ex-date cash dividend;
    # Day 3: go 100% cash -> futures short contracts must close back to 0!
    dates = ["2025-06-02", "2025-06-03", "2025-06-04", "2025-06-05"]
    prices = {d: {1001: 10.0} for d in dates}
    fut_bars = {
        "2025-06-02": FuturesBarPoint(
            trade_date="2025-06-02",
            contract_code="IC2506.CFX",
            futures_close=5000.0,
            spot_close=5000.0,
            basis=0.0,
        ),
        "2025-06-03": FuturesBarPoint(
            trade_date="2025-06-03",
            contract_code="IC2509.CFX",
            futures_close=4980.0,
            spot_close=5000.0,
            basis=-20.0,
            is_roll_day=True,
        ),
        "2025-06-04": FuturesBarPoint(
            trade_date="2025-06-04",
            contract_code="IC2509.CFX",
            futures_close=5000.0,
            spot_close=5000.0,
        ),
        "2025-06-05": FuturesBarPoint(
            trade_date="2025-06-05",
            contract_code="IC2509.CFX",
            futures_close=6000.0,  # +20% surge on Day 4 while portfolio is 100% cash!
            spot_close=6000.0,
        ),
    }
    res = simulate_joint_cash_multi_strategy(
        dates=dates,
        member_weights={"s1": 1.0},
        sleeve_targets_by_date={
            "2025-06-02": {"s1": {1001: 0.70}},
            "2025-06-04": {"s1": {}},  # go 100% cash!
        },
        prices_by_date=prices,
        futures_bars=fut_bars,
        config=JointCashBacktestConfig(
            initial_cash_cny=1_000_000.0,
            commission_rate=0.0,
            min_commission_cny=0.0,
            transfer_fee_rate=0.0,
            slippage_bps=0.0,
            stamp_duty_override=0.0,
            gc001=Gc001RepoConfig(
                enabled=True, default_annual_rate=0.0365, commission_rate=0.0
            ),
            futures_hedge=FuturesHedgeConfig(
                product="IC",
                target_beta=0.0,
                margin_ratio=0.15,
                maintenance_margin_ratio=0.10,
                contract_multiplier=200.0,
            ),
            market_data=JointMarketData(
                corporate_actions_by_date={
                    "2025-06-03": [
                        JointCorporateAction(
                            instrument_id=1001,
                            ex_date="2025-06-03",
                            cash_div_per_share=2.0,
                        )
                    ]
                }
            ),
        ),
    )
    assert res.futures_roll_count == 1
    assert res.futures_roll_basis_spread_cny == pytest.approx(4_000.0)
    # Day 4 futures surged +20%, yet NAV stayed flat because short closed to 0 on Day 3!
    assert abs(res.netted_nav_series[-1][1] - res.netted_nav_series[-2][1]) < 0.005
    # Verify standalone multi_asset roll with explicit pre_settle as well
    standalone = simulate_beta_neutral_futures_hedge(
        unhedged_nav_series=[(d, 1.0) for d in dates],
        futures_bars={
            **fut_bars,
            "2025-06-03": FuturesBarPoint(
                trade_date="2025-06-03",
                contract_code="IC2509.CFX",
                futures_close=4980.0,
                spot_close=5000.0,
                pre_settle=4980.0,
                is_roll_day=True,
            ),
        },
        config=FuturesHedgeConfig(product="IC", target_beta=0.0),
        initial_capital_cny=1_000_000.0,
    )
    assert standalone.roll_count == 1
