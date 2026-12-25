"""Unit tests for Backtest first-divergence-day separation & 4-item cost breakdown."""

from __future__ import annotations

import pytest
from ditto_analysis.research.backtest_divergence import (
    DailyHoldingImpactInput,
    NavPointInput,
    TradeCostInput,
    analyze_backtest_divergence,
)


@pytest.mark.unit
def test_first_divergence_day_strictly_separates_same_day_from_post_5d_impact() -> None:
    """Divergence day D0 is NEVER mixed into post_5d_impact_contributors."""
    baseline_nav = (
        NavPointInput("2026-10-08", 1.000),
        NavPointInput("2026-10-09", 1.010),  # +1.00%
        NavPointInput("2026-10-12", 1.000),  # -0.990099%  <- D0 divergence!
        NavPointInput("2026-10-13", 0.990),  # -1.00%
        NavPointInput("2026-10-14", 0.990),  #  0.00%
        NavPointInput("2026-10-15", 0.990),  #  0.00%
        NavPointInput("2026-10-16", 0.990),  #  0.00%
        NavPointInput("2026-10-19", 0.990),  #  0.00% (day +5 after D0)
        NavPointInput("2026-10-20", 0.990),  #  0.00% (day +6, outside 5d window!)
    )
    variant_nav = (
        NavPointInput("2026-10-08", 1.000),
        NavPointInput("2026-10-09", 1.010),  # identical on day 2
        NavPointInput("2026-10-12", 1.020),  # +0.990099% -> diff = +1.980198 pp on D0
        NavPointInput("2026-10-13", 1.0404),  # +2.00% -> +3.00 pp post-day 1
        NavPointInput("2026-10-14", 1.0404),
        NavPointInput("2026-10-15", 1.0404),
        NavPointInput("2026-10-16", 1.0404),
        NavPointInput("2026-10-19", 1.0404),
        NavPointInput("2026-10-20", 1.1000),  # outside 5d window
    )
    impacts = (
        # On D0 itself -> MUST be excluded from post_5d_impact_contributors!
        DailyHoldingImpactInput(
            trade_date="2026-10-12",
            instrument_id=603501,
            symbol="603501.SH",
            name="Will Semi",
            return_impact_pp=1.98,
        ),
        # On D0 + 1 -> MUST be included!
        DailyHoldingImpactInput(
            trade_date="2026-10-13",
            instrument_id=688981,
            symbol="688981.SH",
            name="SMIC",
            return_impact_pp=2.40,
        ),
        # On D0 + 6 -> outside 5d window, MUST be excluded!
        DailyHoldingImpactInput(
            trade_date="2026-10-20",
            instrument_id=300750,
            symbol="300750.SZ",
            name="CATL",
            return_impact_pp=5.50,
        ),
    )
    base_trades = (
        TradeCostInput(
            trade_date="2026-10-12",
            instrument_id=603501,
            symbol="603501.SH",
            direction="sell",
            quantity=1000,
            price=100.0,
            pnl=-500.0,
            commission=30.0,
            stamp_duty=50.0,
            transfer_fee=1.0,
            slippage=20.0,
        ),
    )
    var_trades = (
        TradeCostInput(
            trade_date="2026-10-12",
            instrument_id=603501,
            symbol="603501.SH",
            direction="sell",
            quantity=500,
            price=100.0,
            pnl=100.0,
            commission=15.0,
            stamp_duty=25.0,
            transfer_fee=0.5,
            slippage=10.0,
        ),
    )

    res = analyze_backtest_divergence(
        baseline_nav=baseline_nav,
        variant_nav=variant_nav,
        baseline_trades=base_trades,
        variant_trades=var_trades,
        holding_impacts=impacts,
        significance_threshold_pp=0.15,
        post_window_days=5,
    )

    assert res.is_coincident is False
    assert res.first_divergence_date == "2026-10-12"
    assert res.same_day_return_diff_pp == pytest.approx(1.980198, abs=1e-4)
    assert res.post_5d_window_dates == (
        "2026-10-13",
        "2026-10-14",
        "2026-10-15",
        "2026-10-16",
        "2026-10-19",
    )
    assert "2026-10-12" not in res.post_5d_window_dates
    assert "2026-10-20" not in res.post_5d_window_dates

    # Excludes divergence day (603501 on D0) and day+6 (300750 on 2026-10-20).
    assert len(res.post_5d_impact_contributors) == 1
    assert res.post_5d_impact_contributors[0].instrument_id == 688981
    assert res.post_5d_impact_contributors[0].impact_pp == pytest.approx(2.40)
    assert res.post_5d_impact_contributors[0].includes_divergence_day is False

    # Exact 4-item cost breakdown (commission, stamp_duty, transfer_fee, slippage).
    assert res.cost_breakdown.baseline.commission == pytest.approx(30.0)
    assert res.cost_breakdown.baseline.stamp_duty == pytest.approx(50.0)
    assert res.cost_breakdown.baseline.transfer_fee == pytest.approx(1.0)
    assert res.cost_breakdown.baseline.slippage == pytest.approx(20.0)
    assert res.cost_breakdown.baseline.total_cost == pytest.approx(101.0)
    assert res.cost_breakdown.variant.total_cost == pytest.approx(50.5)
    assert res.cost_breakdown.delta.commission == pytest.approx(-15.0)
    assert res.cost_breakdown.delta.stamp_duty == pytest.approx(-25.0)
    assert res.cost_breakdown.delta.transfer_fee == pytest.approx(-0.5)
    assert res.cost_breakdown.delta.slippage == pytest.approx(-10.0)


@pytest.mark.unit
def test_identical_nav_curves_report_coincident_with_no_divergence_day() -> None:
    """Identical NAV curves return is_coincident=True and first_divergence_date=None."""
    curve = (
        NavPointInput("2026-10-08", 1.00),
        NavPointInput("2026-10-09", 1.02),
        NavPointInput("2026-10-12", 1.01),
    )
    res = analyze_backtest_divergence(baseline_nav=curve, variant_nav=curve)
    assert res.is_coincident is True
    assert res.comparison_status == "coincident"
    assert res.first_divergence_date is None
    assert res.same_day_return_diff_pp is None
    assert res.post_5d_cumulative_diff_pp is None
    assert res.post_window_observed_days == 0
    assert res.post_5d_impact_contributors == ()


@pytest.mark.unit
def test_divergence_incomparable_no_overlap_and_internal_gap() -> None:
    """0 points, 1 point, or internal missing trading day -> incomparable_no_overlap."""
    empty = analyze_backtest_divergence(baseline_nav=(), variant_nav=())
    assert empty.comparison_status == "incomparable_no_overlap"
    assert empty.is_coincident is False
    assert empty.same_day_return_diff_pp is None
    assert empty.post_5d_cumulative_diff_pp is None

    one_pt = analyze_backtest_divergence(
        baseline_nav=(NavPointInput("2026-10-08", 1.00),),
        variant_nav=(NavPointInput("2026-10-08", 1.00),),
    )
    assert one_pt.comparison_status == "incomparable_no_overlap"
    assert one_pt.common_date_count == 1
    assert one_pt.same_day_return_diff_pp is None

    gapped = analyze_backtest_divergence(
        baseline_nav=(
            NavPointInput("2026-10-08", 1.00),
            NavPointInput("2026-10-12", 1.02),
        ),
        variant_nav=(
            NavPointInput("2026-10-08", 1.00),
            NavPointInput("2026-10-12", 1.03),
        ),
        expected_trading_days=("2026-10-08", "2026-10-09", "2026-10-12"),
    )
    assert gapped.comparison_status == "incomparable_no_overlap"
    assert gapped.missing_trading_days == ("2026-10-09",)
    assert gapped.same_day_return_diff_pp is None
    assert gapped.post_5d_cumulative_diff_pp is None
    assert gapped.aligned_series == ()


@pytest.mark.unit
def test_divergence_validation_threshold_zero_symmetry_and_short_window() -> None:
    """Cover negative threshold, bad NAV, threshold=0, symmetry, and short window."""
    with pytest.raises(ValueError, match="significance_threshold_pp"):
        analyze_backtest_divergence(
            baseline_nav=(), variant_nav=(), significance_threshold_pp=-0.01
        )
    with pytest.raises(ValueError, match="duplicate trade_date"):
        analyze_backtest_divergence(
            baseline_nav=(
                NavPointInput("2026-10-08", 1.0),
                NavPointInput("2026-10-08", 1.01),
            ),
            variant_nav=(NavPointInput("2026-10-08", 1.0),),
        )
    with pytest.raises(ValueError, match="non-positive"):
        analyze_backtest_divergence(
            baseline_nav=(NavPointInput("2026-10-08", 0.0),),
            variant_nav=(NavPointInput("2026-10-08", 1.0),),
        )

    eq = (
        NavPointInput("2026-10-08", 1.0),
        NavPointInput("2026-10-09", 1.01),
    )
    zero_eq = analyze_backtest_divergence(
        baseline_nav=eq, variant_nav=eq, significance_threshold_pp=0.0
    )
    assert zero_eq.comparison_status == "coincident"
    assert zero_eq.same_day_return_diff_pp is None

    # Short post-window (2 days < 5): post_5d_cumulative_diff_pp must be None
    base = (
        NavPointInput("2026-10-08", 1.00),
        NavPointInput("2026-10-09", 1.00),
        NavPointInput("2026-10-12", 1.00),
        NavPointInput("2026-10-13", 1.00),
    )
    var = (
        NavPointInput("2026-10-08", 1.00),
        NavPointInput("2026-10-09", 1.02),  # D0
        NavPointInput("2026-10-12", 1.03),
        NavPointInput("2026-10-13", 1.04),
    )
    fwd = analyze_backtest_divergence(
        baseline_nav=base, variant_nav=var, post_window_days=5
    )
    rev = analyze_backtest_divergence(
        baseline_nav=var, variant_nav=base, post_window_days=5
    )
    assert fwd.comparison_status == "divergent_short_window"
    assert fwd.post_window_observed_days == 2
    assert fwd.post_5d_cumulative_diff_pp is None
    assert fwd.same_day_return_diff_pp is not None
    assert rev.first_divergence_date == fwd.first_divergence_date
    assert rev.comparison_status == fwd.comparison_status
    assert rev.same_day_return_diff_pp == pytest.approx(-fwd.same_day_return_diff_pp)
