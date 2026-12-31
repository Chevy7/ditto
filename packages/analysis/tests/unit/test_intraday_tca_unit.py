"""Unit tests for pure zero-I/O A-share T+1 dual-caliber intraday TCA engine."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from ditto_analysis.intraday.models import IntradayBar
from ditto_analysis.intraday.tca import (
    A_SHARE_SESSION_BUCKETS,
    IntradayTcaTradeInput,
    IntradayTradeMarketData,
    aggregate_period_intraday_tca,
    classify_a_share_session_bucket,
    compute_trade_intraday_tca,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _bar(
    day: date, hh: int, mm: int, low: float, high: float, close: float
) -> IntradayBar:
    return IntradayBar(
        bar_end=datetime(day.year, day.month, day.day, hh, mm, 0, tzinfo=SHANGHAI),
        trade_date=day,
        open=close,
        high=high,
        low=low,
        close=close,
        volume=1000.0,
        amount=close * 1000.0,
    )


def test_single_trade_orthogonal_tca_three_part_identity_and_t0_lockin() -> None:
    d = date(2026, 12, 11)
    # Buy 1,000 shares @ 10.00 when prev_close=10.00, open=10.20, day_vwap=10.50
    # Fees + tax = 50.00 CNY; risk_1r = 500.00 CNY
    # Same-day 5m bars: ignore 09:40 and 10:05 (10:00-10:05 straddles fill 10:02);
    # keep strictly post-fill bars 10:10 (10:05-10:10) and 14:55.
    bars_5m = (
        _bar(
            d, 9, 40, low=9.00, high=10.30, close=10.10
        ),  # strictly before fill 10:02!
        _bar(d, 10, 5, low=9.10, high=10.90, close=10.05),  # straddles fill 10:02!
        _bar(d, 10, 10, low=9.70, high=10.20, close=10.05),  # strictly post-fill!
        _bar(d, 14, 55, low=10.10, high=10.80, close=10.70),
    )
    trade = IntradayTcaTradeInput(
        trade_id="t-buy-1",
        instrument_id=1,
        ticker="000001.SZ",
        name="PingAn",
        trade_date=d,
        side="buy",
        quantity=1000.0,
        fill_price=10.00,
        fees=40.0,
        tax=10.0,
        executed_at="10:02:00",
        risk_1r=500.0,
        realized_r=1.2,
        is_winner=True,
    )
    market = IntradayTradeMarketData(
        prev_close=10.00,
        open_price=10.20,
        day_high=10.80,
        day_low=9.00,
        day_vwap=10.50,
        vwap_caliber="tick_exact",
        val_price=10.10,
        vah_price=10.60,
        bars_5m=bars_5m,
    )

    res = compute_trade_intraday_tca(trade, market)
    assert res.has_exact_timestamp is True
    assert res.session_bucket == "morning_1000_1130"
    assert res.fill_va_position == "below_val"

    # Orthogonal metrics (unified positive = favorable execution alpha):
    # overnight_gap_bps = -1 * (10.20 - 10.00) / 10.00 * 10000 = -200.0 bps
    # timing_vs_open_bps = +1 * (10.20 - 10.00) / 10.20 * 10000 = +196.078431... bps
    # timing_vs_vwap_bps = +1 * (10.50 - 10.00) / 10.50 * 10000 = +476.190476... bps
    assert res.overnight_gap_bps == pytest.approx(-200.0)
    assert res.timing_vs_open_bps == pytest.approx((0.20 / 10.20) * 10_000.0)
    assert res.timing_vs_vwap_bps == pytest.approx((0.50 / 10.50) * 10_000.0)

    # Exact 3-part breakdown: price_diff - fees == net_excess (CNY and bps)
    assert res.price_diff_cny is not None
    assert res.net_excess_cny is not None
    assert res.price_diff_cny == pytest.approx(500.0)
    assert res.fees_cny == pytest.approx(50.0)
    assert res.net_excess_cny == pytest.approx(450.0)
    assert res.price_diff_cny - res.fees_cny == pytest.approx(res.net_excess_cny)
    assert res.price_diff_bps is not None
    assert res.fees_bps is not None
    assert res.net_excess_bps is not None
    assert res.price_diff_bps - res.fees_bps == pytest.approx(res.net_excess_bps)

    # T+0 lock-in 5m MAE/MFE must ONLY use strictly post-fill bars (bar_start >= 10:02)
    # excluding both 09:40 (low=9.00) and straddling 10:05 bar (low=9.10, high=10.90)!
    # min_low = 9.70 -> mae_pct = -0.03, mae_cny = -300 -> mae_r = -300/500 = -0.60
    # max_high = 10.80 -> mfe_pct = +0.08, mfe_cny = +800 -> mfe_r = +800/500 = +1.60
    assert res.t0_lockin_mae_pct == pytest.approx(-0.03)
    assert res.t0_lockin_mfe_pct == pytest.approx(0.08)
    assert res.t0_lockin_mae_r == pytest.approx(-0.60)
    assert res.t0_lockin_mfe_r == pytest.approx(1.60)

    # Sell trade skips T+0 lock-in MAE/MFE, and sign flips favorably above VWAP.
    sell_trade = IntradayTcaTradeInput(
        trade_id="t-sell-1",
        instrument_id=1,
        ticker="000001.SZ",
        name="PingAn",
        trade_date=d,
        side="sell",
        quantity=1000.0,
        fill_price=10.71,  # sold +200 bps above 10.50 VWAP
        fees=21.0,
        tax=0.0,
        executed_at="14:40:00",
    )
    sell_res = compute_trade_intraday_tca(sell_trade, market)
    assert sell_res.session_bucket == "close_1430_1500"
    assert sell_res.timing_vs_vwap_bps == pytest.approx(200.0)
    assert sell_res.price_diff_cny == pytest.approx(210.0)
    assert sell_res.net_excess_cny == pytest.approx(189.0)
    assert sell_res.t0_lockin_mae_pct is None
    assert sell_res.t0_lockin_mfe_pct is None


def test_dual_caliber_ew_vs_vw_missing_executed_at_honesty_bootstrap_and_n20() -> None:
    d = date(2026, 12, 11)
    market_10 = IntradayTradeMarketData(
        prev_close=10.0,
        open_price=10.0,
        day_high=10.5,
        day_low=9.5,
        day_vwap=10.0,
        vwap_caliber="tick_exact",
        bars_5m=(_bar(d, 10, 0, low=9.5, high=10.5, close=10.0),),
    )

    # Trade A: tiny notional (100 shares), +100 bps vs VWAP (fill=9.90), WITH timestamp.
    t_a = compute_trade_intraday_tca(
        IntradayTcaTradeInput(
            trade_id="a",
            instrument_id=1,
            ticker="000001.SZ",
            name="A",
            trade_date=d,
            side="buy",
            quantity=100.0,
            fill_price=9.90,
            fees=0.0,
            executed_at="09:25:00",
        ),
        market_10,
    )
    # Trade B: large notional (9,900 shares), -100 bps vs VWAP, MISSING executed_at.
    t_b = compute_trade_intraday_tca(
        IntradayTcaTradeInput(
            trade_id="b",
            instrument_id=2,
            ticker="000002.SZ",
            name="B",
            trade_date=d,
            side="buy",
            quantity=9900.0,
            fill_price=10.10,
            fees=0.0,
            executed_at=None,
        ),
        market_10,
    )

    # Missing executed_at MUST NOT impute timestamp, bucket, or T+0 lock-in!
    assert t_b.has_exact_timestamp is False
    assert t_b.session_bucket == "missing_timestamp"
    assert t_b.t0_lockin_mae_pct is None

    rep1 = aggregate_period_intraday_tca([t_a, t_b], bootstrap_iters=500, seed=42)
    rep2 = aggregate_period_intraday_tca([t_a, t_b], bootstrap_iters=500, seed=42)

    # Equal-weighted mean = (+100 + -100) / 2 = 0.0 bps
    assert rep1.equal_weighted_vs_vwap_bps == pytest.approx(0.0)
    # Value-weighted mean = (10 - 990) / 100,000 * 10,000 = -98.0 bps!
    assert rep1.value_weighted_vs_vwap_bps == pytest.approx(-98.0)

    # Exact coverage honesty: 1/2
    assert rep1.total_trades == 2
    assert rep1.with_executed_at_count == 1
    assert rep1.missing_executed_at_count == 1
    assert rep1.executed_at_coverage_ratio == pytest.approx(0.5)

    # N < 20 warning MUST be True
    assert rep1.insufficient_sample_warning is True
    assert rep1.insufficient_sample_message == (
        "VWAP 有效样本 2 笔。少于 20 笔时仅供个案复核。"
    )

    # All 5 A-share buckets exist; trade B (missing executed_at) is excluded from all 5.
    assert [b.bucket_key for b in rep1.time_buckets] == [
        k for k, _ in A_SHARE_SESSION_BUCKETS
    ]
    assert sum(b.trade_count for b in rep1.time_buckets) == 1
    assert rep1.time_buckets[0].bucket_key == "auction_0925"
    assert rep1.time_buckets[0].trade_count == 1

    # Deterministic Bootstrap 95% CI
    assert rep1.equal_weighted_vs_vwap_ci95 == rep2.equal_weighted_vs_vwap_ci95
    assert rep1.value_weighted_vs_vwap_ci95 == rep2.value_weighted_vs_vwap_ci95
    assert rep1.equal_weighted_vs_vwap_ci95 is not None
    assert (
        rep1.equal_weighted_vs_vwap_ci95.lower <= rep1.equal_weighted_vs_vwap_ci95.upper
    )

    # Explicit orthogonality note separating Intraday TCA from daily 4/8-step waterfall
    assert "VWAP" in rep1.orthogonality_note
    assert "分笔" in rep1.orthogonality_note
    assert "5 分钟典型价" in rep1.orthogonality_note
    assert "估算" in rep1.orthogonality_note
    assert (
        "waterfall" in rep1.orthogonality_note.lower()
        or "瀑布" in rep1.orthogonality_note
    )

    # N >= 20 clears insufficient_sample_warning
    many = [t_a] * 20
    rep_many = aggregate_period_intraday_tca(many, bootstrap_iters=200, seed=42)
    assert rep_many.insufficient_sample_warning is False
    assert rep_many.insufficient_sample_message is None


def test_classify_all_five_a_share_session_buckets() -> None:
    assert classify_a_share_session_bucket(None) == "missing_timestamp"
    assert classify_a_share_session_bucket("09:25:00") == "auction_0925"
    assert classify_a_share_session_bucket("09:35:00") == "open_0930_1000"
    assert classify_a_share_session_bucket("10:30:00") == "morning_1000_1130"
    assert classify_a_share_session_bucket("13:45:00") == "afternoon_1300_1430"
    assert classify_a_share_session_bucket("14:55:00") == "close_1430_1500"
