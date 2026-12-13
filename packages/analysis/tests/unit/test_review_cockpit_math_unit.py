"""Hand-calculated truth and PIT-safety unit tests for Review Cockpit math engine."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from ditto_analysis.review_cockpit import (
    BrinsonBucketInput,
    BrinsonPeriodInput,
    CalendarFillInput,
    CalendarPlanInput,
    CalendarReviewInput,
    ContributionInput,
    FactorDailyIcPoint,
    OhlcBar,
    OverrideTradeInput,
    SegmentReturnInput,
    TimingTradeInput,
    TradeReplayInput,
    VetoSignalInput,
    compute_brinson_attribution,
    compute_execution_alpha_waterfall,
    compute_factor_ic_health,
    compute_pnl_discipline_calendar,
    compute_relative_volume,
    compute_segment_returns,
    compute_tag_expectancy,
    compute_top_contributors,
    compute_trade_replay_metrics,
    detect_ict_fvg,
    detect_swing_points,
)


def test_brinson_fachler_single_and_multi_period_carino_hand_calculated() -> None:
    # Single period hand-calculated ground truth:
    # Portfolio: Tech 60% (+10%), Bank 30% (+2%), Cash 10% (0%) => R_p = 0.066
    # Benchmark: Tech 40% (+8%), Bank 60% (+4%), Cash 0% (0%)   => R_b = 0.056
    # Excess = 0.010
    # Allocation A_i = (w_p - w_b) * (r_b - R_b):
    #   Tech: (0.6 - 0.4) * (0.08 - 0.056) = +0.0048
    #   Bank: (0.3 - 0.6) * (0.04 - 0.056) = +0.0048
    #   Cash: (0.1 - 0.0) * (0.00 - 0.056) = -0.0056  => total A = +0.0040
    # Selection S_i = w_b * (r_p - r_b):
    #   Tech: 0.4 * (0.10 - 0.08) = +0.0080
    #   Bank: 0.6 * (0.02 - 0.04) = -0.0120
    #   Cash: 0.0                 =  0.0000           => total S = -0.0040
    # Interaction I_i = (w_p - w_b) * (r_p - r_b):
    #   Tech: 0.2 * 0.02 = +0.0040
    #   Bank: -0.3 * -0.02 = +0.0060
    #   Cash: 0.1 * 0.0 = 0.0000                      => total I = +0.0100
    # Sum A + S + I = 0.0040 - 0.0040 + 0.0100 = 0.0100 == R_p - R_b!
    p1 = BrinsonPeriodInput(
        period_label="2026-W49",
        portfolio=(
            BrinsonBucketInput("电子", 0.60, 0.10),
            BrinsonBucketInput("银行", 0.30, 0.02),
            # 10% residual auto-allocated to explicit Cash bucket!
        ),
        benchmark=(
            BrinsonBucketInput("电子", 0.40, 0.08),
            BrinsonBucketInput("银行", 0.60, 0.04),
        ),
    )
    rep1 = compute_brinson_attribution([p1])
    assert rep1.portfolio_return == pytest.approx(0.066, abs=1e-12)
    assert rep1.benchmark_return == pytest.approx(0.056, abs=1e-12)
    assert rep1.excess_return == pytest.approx(0.010, abs=1e-12)
    assert rep1.total_allocation == pytest.approx(0.0040, abs=1e-12)
    assert rep1.total_selection == pytest.approx(-0.0040, abs=1e-12)
    assert rep1.total_interaction == pytest.approx(0.0100, abs=1e-12)
    assert rep1.residual_error <= 1e-10
    assert any(b.bucket == "Cash" for b in rep1.buckets)

    # Multi-period Carino linking must still close sum(A+S+I) == R_P - R_B within 1e-10
    p2 = BrinsonPeriodInput(
        period_label="2026-W50",
        portfolio=(
            BrinsonBucketInput("电子", 0.50, -0.03),
            BrinsonBucketInput("银行", 0.40, 0.05),
            BrinsonBucketInput("Cash", 0.10, 0.00),
        ),
        benchmark=(
            BrinsonBucketInput("电子", 0.45, -0.02),
            BrinsonBucketInput("银行", 0.55, 0.03),
        ),
    )
    rep2 = compute_brinson_attribution([p1, p2])
    expected_rp = (1.066 * (1.0 + 0.50 * (-0.03) + 0.40 * 0.05)) - 1.0
    expected_rb = (1.056 * (1.0 + 0.45 * (-0.02) + 0.55 * 0.03)) - 1.0
    assert rep2.portfolio_return == pytest.approx(expected_rp, abs=1e-12)
    assert rep2.benchmark_return == pytest.approx(expected_rb, abs=1e-12)
    assert (
        rep2.total_allocation + rep2.total_selection + rep2.total_interaction
        == pytest.approx(expected_rp - expected_rb, abs=1e-10)
    )
    assert rep2.residual_error <= 1e-10

    top = compute_top_contributors(
        [
            ContributionInput(1, "600519.SH", "茅台", "食品饮料", 5000.0, 0.025),
            ContributionInput(2, "000001.SZ", "平安", "银行", -2000.0, -0.010),
        ],
        top_n=1,
    )
    assert len(top) == 1
    assert top[0].instrument_id == 1
    assert top[0].contribution_bps == pytest.approx(250.0)

    segs = compute_segment_returns(
        [
            SegmentReturnInput("Risk-On", "macro_regime", 0.02, 0.01),
            SegmentReturnInput("Risk-On", "macro_regime", 0.03, 0.01),
        ]
    )
    assert segs[0].compounded_return == pytest.approx(1.02 * 1.03 - 1.0)


def test_execution_alpha_waterfall_four_leg_identity_hand_calculated() -> None:
    # Model = +5.0%, Paper = +4.2% => delta_friction = -0.8%
    # Manual = +5.4% => total gap Manual - Model = +0.4%
    # Timing: BUY 1000 @ 9.80 vs Paper 10.00 on 100k NAV => +200/100k = +0.2%
    # Veto: BUY 10% fell -10% (10 -> 9) vs 0% cash => 0.10 * (0 - (-0.10)) = +1.0%
    # Override & Exit closes remainder: +0.4% - (-0.8%) - (+0.2%) - (+1.0%) = 0.0%
    wf = compute_execution_alpha_waterfall(
        model_return=0.050,
        paper_return=0.042,
        manual_return=0.054,
        timing_trades=[
            TimingTradeInput(
                trade_id="t-1",
                instrument_id=1,
                direction="buy",
                paper_reference_price=10.0,
                manual_fill_price=9.8,
                quantity=1000.0,
                portfolio_nav_basis=100_000.0,
            )
        ],
        vetoed_signals=[
            VetoSignalInput(
                veto_id="v-1",
                signal_id="sig-1",
                instrument_id=2,
                direction="buy",
                signal_weight=0.10,
                reference_price=10.0,
                period_end_price=9.0,
                cash_return=0.0,
            )
        ],
        override_trades=[
            OverrideTradeInput(
                trade_id="t-disc",
                kind="discretionary",
                estimated_return_impact=-0.001,
            ),
            OverrideTradeInput(
                trade_id="t-early",
                kind="early_exit",
                estimated_return_impact=0.001,
            ),
        ],
    )
    assert wf.delta_friction == pytest.approx(-0.008, abs=1e-12)
    assert wf.delta_timing == pytest.approx(0.002, abs=1e-12)
    assert wf.delta_veto == pytest.approx(0.010, abs=1e-12)
    assert wf.delta_override_exit == pytest.approx(0.0, abs=1e-12)
    assert wf.identity_error <= 1e-10
    assert wf.legs[1].linked_trade_ids == ("t-1",)
    assert wf.legs[2].linked_veto_ids == ("v-1",)


def test_trade_replay_mae_mfe_and_exact_1r_tag_expectancy() -> None:
    d1, d2, d3, d4 = (
        date(2026, 11, 2),
        date(2026, 11, 3),
        date(2026, 11, 4),
        date(2026, 11, 5),
    )
    bars = [
        OhlcBar(d1, 10.0, 10.4, 9.6, 10.2, 1_000),
        OhlcBar(d2, 10.2, 11.5, 9.5, 11.0, 1_500),
        OhlcBar(d3, 11.0, 12.0, 10.8, 11.2, 2_000),
        # Future sentinel bar after exit_date (extreme high/low must be ignored!)
        OhlcBar(d4, 11.2, 99.0, 1.0, 50.0, 9_999),
    ]
    # Trade 1 (risk_1r=500): entry 10, qty 1000, exit 11, fees 10 => +990 => +1.98R
    # Bars [d1, d3]: low=9.5 => MAE -5% (-1.0R); high=12.0 => MFE +20% (+4.0R)
    t1 = compute_trade_replay_metrics(
        TradeReplayInput(
            trade_id="t1",
            instrument_id=1,
            ts_code="000001.SZ",
            name="平安银行",
            entry_date=d1,
            entry_price=10.0,
            exit_date=d3,
            exit_price=11.0,
            quantity=1000.0,
            fees=10.0,
            tax=0.0,
            risk_1r=500.0,
            tags=("ICT_FVG", "PA_BOS_Retest"),
        ),
        bars,
        as_of_date=d4,
    )
    assert t1.mae_pct == pytest.approx(-0.05)
    assert t1.mfe_pct == pytest.approx(0.20)
    assert t1.mae_r == pytest.approx(-1.0)
    assert t1.mfe_r == pytest.approx(4.0)
    assert t1.realized_r == pytest.approx(990.0 / 500.0)

    # Trade 2 WITHOUT risk_1r and SAME tag "ICT_FVG": must NOT dilute expectancy_r.
    t2 = compute_trade_replay_metrics(
        TradeReplayInput(
            trade_id="t2",
            instrument_id=1,
            ts_code="000001.SZ",
            name="平安银行",
            entry_date=d1,
            entry_price=10.0,
            exit_date=d2,
            exit_price=9.5,
            quantity=1000.0,
            risk_1r=None,
            tags=("ICT_FVG",),
        ),
        bars,
        as_of_date=d4,
    )
    assert t2.realized_r is None

    # Trade 3 WITH risk_1r = 500, losing -0.5R (-250 net)
    t3 = compute_trade_replay_metrics(
        TradeReplayInput(
            trade_id="t3",
            instrument_id=1,
            ts_code="000001.SZ",
            name="平安银行",
            entry_date=d1,
            entry_price=10.0,
            exit_date=d2,
            exit_price=9.75,
            quantity=1000.0,
            risk_1r=500.0,
            tags=("ICT_FVG", "违纪_追高"),
        ),
        bars,
        as_of_date=d4,
    )
    assert t3.realized_r == pytest.approx(-0.5)

    rows = {r.tag: r for r in compute_tag_expectancy([t1, t2, t3])}
    fvg = rows["ICT_FVG"]
    assert fvg.trade_count == 3
    assert fvg.r_sample_count == 2  # t2 excluded from 1R denominator!
    assert fvg.expectancy_r == pytest.approx((1.98 - 0.5) / 2.0)
    assert rows["违纪_追高"].is_discipline_violation is True


@pytest.mark.pit
def test_pa_ict_overlays_and_factor_health_pit_future_sentinel() -> None:
    base = date(2026, 10, 1)
    # 7 bars: Swing High at idx 2 (day 3) confirms ONLY at idx 4 (day 5), right=2.
    # Bullish FVG formed by bars (2, 3, 4) -> confirmed strictly on bar 4 (day 5).
    bars = [
        OhlcBar(base + timedelta(days=0), 10.0, 10.2, 9.8, 10.0, 100.0),
        OhlcBar(base + timedelta(days=1), 10.0, 10.5, 9.9, 10.4, 100.0),
        OhlcBar(
            base + timedelta(days=2), 10.4, 11.0, 10.1, 10.8, 200.0
        ),  # peak high=11.0
        OhlcBar(base + timedelta(days=3), 10.8, 10.9, 10.4, 10.5, 150.0),
        OhlcBar(
            base + timedelta(days=4), 11.2, 11.6, 11.2, 11.5, 300.0
        ),  # low=11.2 > bar2.high=11.0 => FVG!
        # Future sentinel bar at day 6 with extreme volume & prices
        OhlcBar(base + timedelta(days=5), 50.0, 99.0, 1.0, 50.0, 999_999.0),
    ]
    cutoff_d4 = base + timedelta(days=3)
    cutoff_d5 = base + timedelta(days=4)

    # At day 4: neither the swing high at day 3 nor the FVG at day 5 is confirmed yet!
    assert detect_swing_points(bars, as_of_date=cutoff_d4, left=2, right=2) == ()
    assert detect_ict_fvg(bars, as_of_date=cutoff_d4) == ()

    # At day 5: FVG confirmed on day 5, and future sentinel on day 6 has ZERO effect!
    fvgs_with_future = detect_ict_fvg(bars, as_of_date=cutoff_d5)
    fvgs_without_future = detect_ict_fvg(bars[:-1], as_of_date=cutoff_d5)
    assert fvgs_with_future == fvgs_without_future
    assert len(fvgs_with_future) == 1
    assert fvgs_with_future[0].kind == "bullish"
    assert fvgs_with_future[0].confirmed_date == cutoff_d5

    # Rel volume on day 5 uses bars 0..3 (mean 137.5), never day 5 or future day 6.
    rvol_with_future = compute_relative_volume(bars, as_of_date=cutoff_d5, window=20)
    rvol_without_future = compute_relative_volume(
        bars[:-1], as_of_date=cutoff_d5, window=20
    )
    assert rvol_with_future == rvol_without_future
    assert rvol_with_future[-1].baseline_avg_volume == pytest.approx(137.5)
    assert rvol_with_future[-1].relative_volume == pytest.approx(300.0 / 137.5)

    # Factor IC health light: strictly excludes future IC after as_of_date
    ic_points = [
        FactorDailyIcPoint(base + timedelta(days=i), 0.06 if i < 200 else 0.01)
        for i in range(260)
    ]
    cutoff_ic = base + timedelta(days=255)
    sentinel_ic = [
        *ic_points,
        FactorDailyIcPoint(base + timedelta(days=256), -99.0),
    ]
    h1 = compute_factor_ic_health(
        strategy_id="s1", factor_name="mom", daily_ic=ic_points, as_of_date=cutoff_ic
    )
    h2 = compute_factor_ic_health(
        strategy_id="s1", factor_name="mom", daily_ic=sentinel_ic, as_of_date=cutoff_ic
    )
    assert h1 == h2
    assert h1.status == "degrading"

    # Calendar heatmap aggregation
    cells = compute_pnl_discipline_calendar(
        fills=[
            CalendarFillInput(d1 := base, 500.0, 500.0, ("ICT_FVG", "违纪_追高")),
            CalendarFillInput(d1, -100.0, -100.0, ("PA_BOS_Retest",)),
        ],
        plans=[CalendarPlanInput(d1, "plan-1")],
        reviews=[CalendarReviewInput(d1, True)],
    )
    assert len(cells) == 1
    assert cells[0].realized_pnl == pytest.approx(400.0)
    assert cells[0].fill_count == 2
    assert cells[0].structure_tag_count == 2
    assert cells[0].discipline_violation_count == 1
    assert cells[0].plan_count == 1
    assert cells[0].has_review_note is True


@pytest.mark.pit
def test_trade_replay_does_not_leak_future_exit_price_past_as_of_date() -> None:
    """When trade.exit_date > as_of_date, future exit_price must not leak."""
    d1, d2, d3 = date(2026, 3, 2), date(2026, 3, 5), date(2026, 3, 10)
    bars = [
        OhlcBar(d1, 10.0, 10.4, 9.8, 10.2, 100.0),
        OhlcBar(d2, 10.2, 10.5, 9.9, 10.3, 100.0),
        OhlcBar(d3, 18.0, 21.0, 17.0, 20.0, 500.0),
    ]
    res_a = compute_trade_replay_metrics(
        TradeReplayInput(
            trade_id="t-fut",
            instrument_id=1,
            ts_code="000001.SZ",
            name="平安银行",
            entry_date=d1,
            entry_price=10.0,
            exit_date=d3,
            exit_price=20.0,
            quantity=1000.0,
            fees=5.0,
            tax=10.0,
            risk_1r=500.0,
        ),
        bars,
        as_of_date=d2,
    )
    res_b = compute_trade_replay_metrics(
        TradeReplayInput(
            trade_id="t-fut",
            instrument_id=1,
            ts_code="000001.SZ",
            name="平安银行",
            entry_date=d1,
            entry_price=10.0,
            exit_date=d3,
            exit_price=50.0,  # Mutated future exit price
            quantity=1000.0,
            fees=5.0,
            tax=25.0,
            risk_1r=500.0,
        ),
        bars,
        as_of_date=d2,
    )
    assert res_a == res_b
    assert res_a.is_closed is False
    assert res_a.exit_date is None
    assert res_a.exit_price == pytest.approx(10.3)
    assert res_a.mfe_price == pytest.approx(10.5)
    assert res_a.mae_price == pytest.approx(9.8)
    assert res_a.net_pnl == pytest.approx((10.3 - 10.0) * 1000.0 - 5.0)
