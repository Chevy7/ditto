"""Unit tests for pure zero-I/O intraday microstructure calculations."""

from __future__ import annotations

import math
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from ditto_analysis.intraday.models import (
    DailyReferenceBar,
    IntradayBar,
    IntradayTick,
)
from ditto_analysis.intraday.structure import (
    compute_intraday_vwap_bands,
    compute_session_reference_levels,
    compute_session_volume_profile,
    detect_non_repainting_intraday_events,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _bar(
    day: date,
    hh: int,
    mm: int,
    o: float,
    h: float,
    low: float,
    c: float,
    v: float = 1000.0,
    *,
    is_complete: bool = True,
) -> IntradayBar:
    return IntradayBar(
        bar_end=datetime(day.year, day.month, day.day, hh, mm, 0, tzinfo=SHANGHAI),
        trade_date=day,
        open=o,
        high=h,
        low=low,
        close=c,
        volume=v,
        amount=((h + low + c) / 3.0) * v,
        is_complete=is_complete,
    )


def _tick(
    day: date,
    time_label: str,
    price: float,
    volume: float,
    side: str = "neutral",
) -> IntradayTick:
    hh, mm = (int(part) for part in time_label.split(":")[:2])
    return IntradayTick(
        trade_date=day,
        time_label=time_label,
        time_minutes=hh * 60 + mm,
        price=price,
        volume=volume,
        amount=price * volume,
        side=side,
    )


def test_session_reference_levels_non_repainting_pdh_pdl_pdc_and_orb() -> None:
    d1 = date(2026, 12, 10)
    d2 = date(2026, 12, 11)
    prev_daily = DailyReferenceBar(
        trade_date=date(2026, 12, 9),
        open=9.5,
        high=10.5,
        low=9.2,
        close=10.0,
    )
    bars = [
        # Day 1 bars
        _bar(d1, 9, 35, 10.0, 10.2, 9.9, 10.1),
        _bar(d1, 9, 40, 10.1, 10.4, 10.0, 10.3),
        _bar(d1, 9, 45, 10.3, 10.35, 9.8, 10.2),  # ORB-15 closes here: H=10.4, L=9.8
        _bar(d1, 9, 50, 10.2, 10.6, 10.1, 10.5),
        _bar(d1, 9, 55, 10.5, 10.7, 10.4, 10.6),
        _bar(d1, 10, 0, 10.6, 10.8, 9.7, 10.5),  # ORB-30 closes here: H=10.8, L=9.7
        _bar(d1, 15, 0, 10.5, 11.0, 10.2, 10.9),  # Day 1 close=10.9, H=11.0, L=9.7
        # Day 2 early bars (before 09:45 completes)
        _bar(d2, 9, 35, 11.0, 11.2, 10.9, 11.1),
        _bar(d2, 9, 40, 11.1, 11.3, 11.0, 11.2),
    ]

    # Truncated before Day 1 ORB-15 completes (09:40) -> ORB-15/30 MUST be None
    early = compute_session_reference_levels(
        bars,
        prev_day_ohlc=prev_daily,
        cutoff_time=datetime(2026, 12, 10, 9, 40, tzinfo=SHANGHAI),
    )
    assert len(early) == 1
    assert early[0].trade_date == d1
    assert (early[0].pdh, early[0].pdl, early[0].pdc) == (10.5, 9.2, 10.0)
    assert early[0].orb15_high is None
    assert early[0].orb15_low is None
    assert early[0].orb30_high is None

    # Full run: Day 1 has both ORB-15 and ORB-30; Day 2 gets PDH/PDL/PDC from Day 1
    # and Day 2 ORB-15 remains None because 09:45 hasn't closed yet.
    levels = compute_session_reference_levels(bars, prev_day_ohlc=prev_daily)
    assert len(levels) == 2

    lvl1, lvl2 = levels
    assert (lvl1.orb15_high, lvl1.orb15_low) == (10.4, 9.8)
    assert lvl1.orb15_confirmed_at == datetime(2026, 12, 10, 9, 45, tzinfo=SHANGHAI)
    assert (lvl1.orb30_high, lvl1.orb30_low) == (10.8, 9.7)
    assert lvl1.orb30_confirmed_at == datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)

    assert (lvl2.pdh, lvl2.pdl, lvl2.pdc) == (11.0, 9.7, 10.9)
    assert lvl2.orb15_high is None
    assert lvl2.orb30_high is None


def test_intraday_vwap_bands_reset_daily_and_match_hand_calculation() -> None:
    d1 = date(2026, 12, 10)
    d2 = date(2026, 12, 11)
    # Use flat bars where typical price == close for exact hand math
    bars = [
        _bar(d1, 9, 35, 10.0, 10.0, 10.0, 10.0, v=100.0),
        _bar(d1, 9, 40, 12.0, 12.0, 12.0, 12.0, v=300.0),
        _bar(d2, 9, 35, 20.0, 20.0, 20.0, 20.0, v=500.0),
    ]
    bands = compute_intraday_vwap_bands(bars)
    assert len(bands) == 3

    # Bar 0: single price 10.0 -> vwap=10.0, std=0.0
    assert bands[0].caliber == "bar_5m_typical"
    assert bands[0].vwap == pytest.approx(10.0)
    assert bands[0].std == pytest.approx(0.0)

    # Bar 1: weighted mean = (10*100 + 12*300)/400 = 11.5
    # weighted var = (100*(10-11.5)^2 + 300*(12-11.5)^2)/400 = (225 + 75)/400 = 0.75
    expected_std = math.sqrt(0.75)
    assert bands[1].vwap == pytest.approx(11.5)
    assert bands[1].std == pytest.approx(expected_std)
    assert bands[1].upper_1s == pytest.approx(11.5 + expected_std)
    assert bands[1].lower_1s == pytest.approx(11.5 - expected_std)
    assert bands[1].upper_2s == pytest.approx(11.5 + 2.0 * expected_std)
    assert bands[1].lower_2s == pytest.approx(11.5 - 2.0 * expected_std)

    # Day 2 MUST reset cleanly: vwap=20.0, std=0.0 (no bleed from Day 1!)
    assert bands[2].trade_date == d2
    assert bands[2].vwap == pytest.approx(20.0)
    assert bands[2].std == pytest.approx(0.0)

    # Tick-exact caliber when real ticks are supplied for Day 1
    ticks = [
        _tick(d1, "09:31", 10.0, 100.0, "buy"),
        _tick(d1, "09:34", 11.0, 100.0, "sell"),
        _tick(d1, "09:39", 13.0, 200.0, "buy"),
    ]
    tick_bands = compute_intraday_vwap_bands(bars[:2], ticks_by_date={d1: ticks})
    assert tick_bands[0].caliber == "tick_exact"
    assert tick_bands[0].vwap == pytest.approx(10.5)
    # Up to 09:40: (10*100 + 11*100 + 13*200) / 400 = 4700 / 400 = 11.75
    assert tick_bands[1].vwap == pytest.approx(11.75)


def test_session_volume_profile_32_bins_70pct_value_area_and_exact_vwap() -> None:
    d1 = date(2026, 12, 11)
    # Build concentrated distribution around 10.50 spanning [10.00, 11.00]
    ticks = [
        _tick(d1, "09:30", 10.00, 100.0, "sell"),
        _tick(d1, "09:35", 10.25, 300.0, "sell"),
        _tick(d1, "09:40", 10.45, 800.0, "buy"),
        _tick(d1, "09:45", 10.50, 2000.0, "buy"),
        _tick(d1, "09:50", 10.52, 1800.0, "buy"),
        _tick(d1, "10:00", 10.60, 700.0, "sell"),
        _tick(d1, "10:15", 10.80, 200.0, "neutral"),
        _tick(d1, "10:30", 11.00, 100.0, "buy"),
    ]
    profile = compute_session_volume_profile(ticks, trade_date=d1, num_bins=32)

    assert profile.trade_date == d1
    assert profile.num_bins == 32
    assert len(profile.bins) == 32
    assert profile.tick_count == len(ticks)

    expected_vol = sum(t.volume for t in ticks)
    expected_amt = sum(t.price * t.volume for t in ticks)
    expected_vwap = expected_amt / expected_vol
    assert profile.total_volume == pytest.approx(expected_vol)
    assert profile.total_amount == pytest.approx(expected_amt)
    assert profile.tick_vwap == pytest.approx(expected_vwap)
    assert sum(b.total_volume for b in profile.bins) == pytest.approx(expected_vol)
    # Neutral tick splits 50/50 between buy and sell estimates
    assert sum(b.buy_volume_est + b.sell_volume_est for b in profile.bins) == (
        pytest.approx(expected_vol)
    )

    assert profile.val_price is not None
    assert profile.vpoc_price is not None
    assert profile.vah_price is not None
    assert profile.val_price <= profile.vpoc_price <= profile.vah_price
    assert profile.value_area_pct >= 0.70
    # VPOC must land in the bin covering 10.50-10.52 (highest volume cluster)
    assert 10.48 <= profile.vpoc_price <= 10.55

    # Degenerate flat single-price session
    flat = compute_session_volume_profile(
        [_tick(d1, "09:30", 12.34, 500.0, "buy")],
        trade_date=d1,
        num_bins=32,
    )
    assert flat.vpoc_price == pytest.approx(12.34)
    assert flat.val_price == pytest.approx(12.34)
    assert flat.vah_price == pytest.approx(12.34)
    assert flat.tick_vwap == pytest.approx(12.34)
    assert flat.value_area_pct == pytest.approx(1.0)


def test_non_repainting_structures_zero_leak_when_truncated_at_replay_index() -> None:
    d1 = date(2026, 12, 11)
    # Construct deterministic bar sequence containing:
    # - Confirmed swing high around bar 3 (high=10.80, confirmed at bar 5 = 10:00)
    # - Bearish liquidity sweep at bar 7 (high=10.90 > 10.80, close=10.70 < 10.80)
    # - Bullish FVG confirmed at bar 10 (bar8.high=10.80 < bar10.low=11.00)
    # - Later partial fill at bar 11 (low=10.90) & full mitigation at bar 12 (low=10.75)
    # - Wyckoff climax_expansion volume spike at bar 9 (rel_vol >= 2.0, wide spread)
    # - Wyckoff absorption_narrow volume spike at bar 13 (rel_vol >= 2.0, narrow spread)
    raw_specs = [
        (9, 35, 10.0, 10.2, 9.9, 10.1, 100.0),  # 0
        (9, 40, 10.1, 10.3, 10.0, 10.2, 100.0),  # 1
        (9, 45, 10.2, 10.5, 10.1, 10.4, 100.0),  # 2
        (9, 50, 10.4, 10.8, 10.3, 10.6, 100.0),  # 3 <- swing high 10.80
        (9, 55, 10.6, 10.7, 10.4, 10.5, 100.0),  # 4
        (10, 0, 10.5, 10.6, 10.3, 10.4, 100.0),  # 5 <- swing high confirmed here
        (10, 5, 10.4, 10.6, 10.3, 10.5, 100.0),  # 6
        (10, 10, 10.5, 10.9, 10.4, 10.7, 120.0),  # 7 <- bearish sweep of 10.80
        (10, 15, 10.7, 10.8, 10.6, 10.75, 100.0),  # 8 <- FVG bar0 (high=10.8)
        (10, 20, 10.75, 11.4, 10.75, 11.35, 400.0),  # 9 <- Wyckoff climax_expansion
        (
            10,
            25,
            11.35,
            11.5,
            11.0,
            11.4,
            110.0,
        ),  # 10 <- Bullish FVG [10.8, 11.0] confirmed
        (10, 30, 11.4, 11.45, 10.9, 11.1, 100.0),  # 11 <- FVG partial fill
        (10, 35, 11.1, 11.15, 10.75, 10.95, 100.0),  # 12 <- FVG full mitigation
        (10, 40, 10.95, 11.02, 10.94, 10.98, 450.0),  # 13 <- Wyckoff absorption_narrow
    ]
    bars = [_bar(d1, *spec) for spec in raw_specs]

    full = detect_non_repainting_intraday_events(bars)
    assert len(full.sweeps) >= 1
    sweep = full.sweeps[0]
    assert sweep.direction == "bearish"
    assert sweep.swept_level == pytest.approx(10.8)
    assert sweep.confirmed_time == bars[7].bar_end

    bull_fvgs = [f for f in full.fvgs if f.direction == "bullish"]
    assert len(bull_fvgs) >= 1
    fvg = bull_fvgs[0]
    assert (fvg.low_price, fvg.high_price) == (pytest.approx(10.8), pytest.approx(11.0))
    assert fvg.confirmed_time == bars[10].bar_end
    assert fvg.mitigation_status == "mitigated"
    assert fvg.mitigated_at == bars[12].bar_end

    wyckoff_kinds = {e.kind for e in full.wyckoff_events}
    assert "climax_expansion" in wyckoff_kinds
    assert "absorption_narrow" in wyckoff_kinds

    # Replay non-repainting proof: for EVERY prefix k, running on truncated bars[:k+1]
    # MUST match running on full bars with cutoff_time=bars[k].bar_end, and NEVER
    # leak future mitigation or future confirmations!
    for k in range(len(bars)):
        cutoff = bars[k].bar_end
        truncated = detect_non_repainting_intraday_events(bars[: k + 1])
        cut_full = detect_non_repainting_intraday_events(bars, cutoff_time=cutoff)
        assert truncated == cut_full
        assert all(s.confirmed_time <= cutoff for s in truncated.sweeps)
        assert all(f.confirmed_time <= cutoff for f in truncated.fvgs)
        assert all(
            f.mitigated_at is None or f.mitigated_at <= cutoff for f in truncated.fvgs
        )
        assert all(w.confirmed_time <= cutoff for w in truncated.wyckoff_events)

    # At bar 10 (FVG just confirmed), FVG MUST be unmitigated (no future leak).
    at_10 = detect_non_repainting_intraday_events(bars[:11])
    at_10_fvg = next(f for f in at_10.fvgs if f.confirmed_time == bars[10].bar_end)
    assert at_10_fvg.mitigation_status == "unmitigated"
    assert at_10_fvg.mitigated_at is None

    # At bar 11, FVG MUST be partial (no leak from bar 12's full mitigation)
    at_11 = detect_non_repainting_intraday_events(bars[:12])
    at_11_fvg = next(f for f in at_11.fvgs if f.confirmed_time == bars[10].bar_end)
    assert at_11_fvg.mitigation_status == "partial"
    assert at_11_fvg.mitigated_at == bars[11].bar_end
