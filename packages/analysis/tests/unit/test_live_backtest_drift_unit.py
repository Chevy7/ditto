"""Unit tests for Stage N4C Live/Paper vs Backtest daily drift decomposition."""

from __future__ import annotations

from datetime import date

from ditto_analysis.review_cockpit.alpha_waterfall import (
    DataRevisionLogInput,
    DriftBlockedOrder,
    DriftDailyNavInput,
    DriftTradeFill,
    LiveBacktestDriftInput,
    compute_live_backtest_drift,
)


def test_live_backtest_drift_zero_when_identical() -> None:
    """Identical Paper and Backtest NAVs & fills yield exact zero drift."""
    navs = (
        DriftDailyNavInput(
            trade_date=date(2025, 1, 2),
            paper_nav=100_000.0,
            backtest_nav=100_000.0,
            paper_daily_return=0.0,
            backtest_daily_return=0.0,
        ),
        DriftDailyNavInput(
            trade_date=date(2025, 1, 3),
            paper_nav=102_000.0,
            backtest_nav=102_000.0,
            paper_daily_return=0.02,
            backtest_daily_return=0.02,
        ),
    )
    fills = (
        DriftTradeFill(
            trade_date=date(2025, 1, 2),
            instrument_id=1,
            ts_code="600519.SH",
            side="buy",
            quantity=5000.0,
            price=10.0,
        ),
    )
    report = compute_live_backtest_drift(
        LiveBacktestDriftInput(
            daily_navs=navs,
            paper_fills=fills,
            backtest_fills=fills,
        )
    )
    assert report.aligned_days == 2
    assert abs(report.total_cumulative_drift) < 1e-12
    assert abs(report.data_revision_drift) < 1e-12
    assert abs(report.fill_price_spread_drift) < 1e-12
    assert abs(report.missed_fill_drift) < 1e-12
    assert abs(report.unexplained_residual) < 1e-12
    assert abs(report.identity_error) < 1e-12
    assert report.dominant_cause == "aligned"


def test_live_backtest_drift_attributes_injected_fill_price_spread() -> None:
    """Paying +2% worse buy price on 50% weight yields exact -1% fill spread drift."""
    # Day 1: Backtest buys 5000 @ 10.00 (50% of 100k), Close=10.00 -> NAV 100,000.
    # Paper buys 5000 @ 10.20 (51,000 CNY), Close=10.00 -> NAV 99,000 (-1.0% ret).
    navs = (
        DriftDailyNavInput(
            trade_date=date(2025, 1, 2),
            paper_nav=99_000.0,
            backtest_nav=100_000.0,
            paper_daily_return=-0.01,
            backtest_daily_return=0.0,
        ),
        DriftDailyNavInput(
            trade_date=date(2025, 1, 3),
            paper_nav=104_000.0,  # +5000 stock gain on 99,000 -> +5.0505%
            backtest_nav=105_000.0,  # +5000 stock gain on 100,000 -> +5.0000%
            paper_daily_return=5_000.0 / 99_000.0,
            backtest_daily_return=0.05,
        ),
    )
    bt_fills = (
        DriftTradeFill(
            trade_date=date(2025, 1, 2),
            instrument_id=1,
            ts_code="600519.SH",
            side="buy",
            quantity=5000.0,
            price=10.0,
        ),
    )
    paper_fills = (
        DriftTradeFill(
            trade_date=date(2025, 1, 2),
            instrument_id=1,
            ts_code="600519.SH",
            side="buy",
            quantity=5000.0,
            price=10.20,
        ),
    )
    report = compute_live_backtest_drift(
        LiveBacktestDriftInput(
            daily_navs=navs,
            paper_fills=paper_fills,
            backtest_fills=bt_fills,
            initial_nav=100_000.0,
        )
    )

    assert abs(report.identity_error) < 1e-9
    # Day 1 fill price spread is exact -1.0%: (10.00 - 10.20) * 5000 / 100_000 = -0.01
    day1 = report.daily_points[0]
    assert abs(day1.fill_price_spread_drift - (-0.01)) < 1e-9
    assert abs(day1.unexplained_residual) < 1e-9
    assert day1.has_fill_spread is True
    assert report.dominant_cause == "fill_price_spread"
    assert abs(report.fill_price_spread_drift - (-0.01)) < 1e-3
    assert any(m.cause == "fill_price_spread" for m in report.trade_mismatches)


def test_live_backtest_drift_attributes_halt_limit_missed_fill() -> None:
    """Missed buy due to halt/limit-up attributes exact next-day +10% miss drift."""
    # Day 1: Backtest buys 5000 @ 10.00 (50% of 100k). Paper blocked (limit-up).
    # Day 2: Stock rallies +10% (10.00 -> 11.00). Backtest +5%, Paper 0% -> -5% drift!
    navs = (
        DriftDailyNavInput(
            trade_date=date(2025, 1, 2),
            paper_nav=100_000.0,
            backtest_nav=100_000.0,
            paper_daily_return=0.0,
            backtest_daily_return=0.0,
        ),
        DriftDailyNavInput(
            trade_date=date(2025, 1, 3),
            paper_nav=100_000.0,
            backtest_nav=105_000.0,
            paper_daily_return=0.0,
            backtest_daily_return=0.05,
        ),
    )
    bt_fills = (
        DriftTradeFill(
            trade_date=date(2025, 1, 2),
            instrument_id=1,
            ts_code="600519.SH",
            side="buy",
            quantity=5000.0,
            price=10.0,
        ),
    )
    blocked = (
        DriftBlockedOrder(
            trade_date=date(2025, 1, 2),
            instrument_id=1,
            ts_code="600519.SH",
            side="buy",
            target_quantity=5000.0,
            reason="limit_up_blocked",
            is_halt_or_limit=True,
        ),
    )
    close_prices = {
        (date(2025, 1, 2), 1): 10.0,
        (date(2025, 1, 3), 1): 11.0,
    }
    report = compute_live_backtest_drift(
        LiveBacktestDriftInput(
            daily_navs=navs,
            paper_fills=(),
            backtest_fills=bt_fills,
            blocked_orders=blocked,
            close_prices=close_prices,
            initial_nav=100_000.0,
        )
    )

    assert abs(report.identity_error) < 1e-9
    day2 = report.daily_points[1]
    assert abs(day2.missed_fill_drift - (-0.05)) < 1e-9
    assert abs(day2.unexplained_residual) < 1e-9
    assert abs(report.missed_fill_drift - (-0.05)) < 1e-9
    assert report.dominant_cause == "missed_fill_halt_limit"
    assert any(m.cause == "missed_fill_halt_limit" for m in report.trade_mismatches)


def test_live_backtest_drift_attributes_upstream_data_revision() -> None:
    """Days overlapping historical_drift_log attribute shift to data_revision."""
    navs = (
        DriftDailyNavInput(
            trade_date=date(2025, 1, 2),
            paper_nav=100_000.0,
            backtest_nav=100_000.0,
            paper_daily_return=0.0,
            backtest_daily_return=0.0,
        ),
        DriftDailyNavInput(
            trade_date=date(2025, 1, 3),
            paper_nav=101_000.0,
            backtest_nav=103_000.0,
            paper_daily_return=0.01,
            backtest_daily_return=0.03,
        ),
    )
    revisions = (
        DataRevisionLogInput(
            drift_id=7,
            dataset_key="equity_daily",
            partition_key="2025",
            business_date_min=date(2025, 1, 3),
            business_date_max=date(2025, 1, 3),
            rows_added=0,
            rows_removed=0,
            rows_modified=12,
            sample_keys=("600519.SH|2025-01-03",),
            recorded_at="2025-01-05T10:00:00+00:00",
        ),
    )
    report = compute_live_backtest_drift(
        LiveBacktestDriftInput(
            daily_navs=navs,
            paper_fills=(),
            backtest_fills=(),
            revision_events=revisions,
            initial_nav=100_000.0,
        )
    )

    assert abs(report.identity_error) < 1e-9
    day2 = report.daily_points[1]
    assert day2.has_data_revision is True
    # D4 honesty invariant: revision overlap is flagged without fabricating a
    # numerical revision delta by swallowing unexplained residual.
    assert abs(day2.data_revision_drift) < 1e-9
    assert abs(day2.unexplained_residual - (-0.02)) < 1e-9
    assert abs(report.data_revision_drift) < 1e-9
    assert abs(report.unexplained_residual - (-0.02)) < 1e-9
    assert report.dominant_cause == "unexplained_residual"
    assert len(report.revision_events) == 1
