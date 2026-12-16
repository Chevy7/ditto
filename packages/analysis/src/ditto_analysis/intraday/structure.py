"""Pure zero-I/O non-repainting intraday microstructure computations."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Final, Literal

from ditto_analysis.intraday.models import (
    DailyReferenceBar,
    FairValueGap,
    IntradayBar,
    IntradayStructureEvents,
    IntradayTick,
    LiquiditySweep,
    MitigationStatus,
    SessionReferenceLevels,
    SessionVolumeProfile,
    VolumeProfileBin,
    VwapBandPoint,
    WyckoffKind,
    WyckoffVolumeEvent,
)

__all__ = [
    "compute_intraday_vwap_bands",
    "compute_session_reference_levels",
    "compute_session_volume_profile",
    "detect_non_repainting_intraday_events",
]

_ORB15_END_MINUTE: Final = 9 * 60 + 45  # 09:45 CST
_ORB30_END_MINUTE: Final = 10 * 60  # 10:00 CST
_MORNING_OPEN_MINUTE: Final = 9 * 60 + 30  # 09:30 CST
_DEFAULT_VALUE_AREA_PCT: Final = 0.70
_MIN_RVOL_BASELINE_BARS: Final = 5
_MIN_FVG_BARS: Final = 3
_BUY_SIDES: Final[frozenset[str]] = frozenset({"buy", "b", "0"})
_SELL_SIDES: Final[frozenset[str]] = frozenset({"sell", "s", "1"})


@dataclass(frozen=True, slots=True)
class _ConfirmedSwing:
    pivot_time: datetime
    confirmed_time: datetime
    kind: Literal["swing_high", "swing_low"]
    price: float


def _minute_of_day(dt: datetime) -> int:
    return dt.hour * 60 + dt.minute


def _filter_sorted_bars(
    bars: Sequence[IntradayBar],
    *,
    cutoff_time: datetime | None,
) -> list[IntradayBar]:
    ordered = sorted(bars, key=lambda b: b.bar_end)
    if cutoff_time is None:
        return ordered
    return [b for b in ordered if b.bar_end <= cutoff_time]


def compute_session_reference_levels(
    bars: Sequence[IntradayBar],
    prev_day_ohlc: DailyReferenceBar | None = None,
    *,
    cutoff_time: datetime | None = None,
) -> tuple[SessionReferenceLevels, ...]:
    """
    Compute non-repainting PDH/PDL/PDC, ORB-15, and ORB-30 per trading session.

    ORB-15 remains ``None`` until a complete bar at/after ``09:45`` closes;
    ORB-30 remains ``None`` until a complete bar at/after ``10:00`` closes.
    """
    visible = _filter_sorted_bars(bars, cutoff_time=cutoff_time)
    if not visible:
        return ()

    by_day: dict[date, list[IntradayBar]] = {}
    for bar in visible:
        by_day.setdefault(bar.trade_date, []).append(bar)

    results: list[SessionReferenceLevels] = []
    prev_high = prev_day_ohlc.high if prev_day_ohlc is not None else None
    prev_low = prev_day_ohlc.low if prev_day_ohlc is not None else None
    prev_close = prev_day_ohlc.close if prev_day_ohlc is not None else None

    for day in sorted(by_day):
        day_bars = by_day[day]
        orb15_high, orb15_low, orb15_at = _compute_orb(day_bars, _ORB15_END_MINUTE)
        orb30_high, orb30_low, orb30_at = _compute_orb(day_bars, _ORB30_END_MINUTE)
        results.append(
            SessionReferenceLevels(
                trade_date=day,
                pdh=prev_high,
                pdl=prev_low,
                pdc=prev_close,
                orb15_high=orb15_high,
                orb15_low=orb15_low,
                orb15_confirmed_at=orb15_at,
                orb30_high=orb30_high,
                orb30_low=orb30_low,
                orb30_confirmed_at=orb30_at,
            )
        )
        closed_day = [b for b in day_bars if b.is_complete]
        if closed_day:
            prev_high = max(b.high for b in closed_day)
            prev_low = min(b.low for b in closed_day)
            prev_close = closed_day[-1].close

    return tuple(results)


def _compute_orb(
    day_bars: Sequence[IntradayBar],
    target_end_minute: int,
) -> tuple[float | None, float | None, datetime | None]:
    window_bars = [
        b
        for b in day_bars
        if b.is_complete
        and _MORNING_OPEN_MINUTE < _minute_of_day(b.bar_end) <= target_end_minute
    ]
    if not window_bars:
        return None, None, None
    last_bar = window_bars[-1]
    if _minute_of_day(last_bar.bar_end) < target_end_minute:
        return None, None, None
    return (
        max(b.high for b in window_bars),
        min(b.low for b in window_bars),
        last_bar.bar_end,
    )


def compute_intraday_vwap_bands(
    bars: Sequence[IntradayBar],
    *,
    ticks_by_date: Mapping[date, Sequence[IntradayTick]] | None = None,
    cutoff_time: datetime | None = None,
) -> tuple[VwapBandPoint, ...]:
    """
    Compute causal daily-reset ``VWAP ±1σ/2σ`` bands aligned to bar endpoints.

    Uses real session ticks (``caliber='tick_exact'``) for any date supplied in
    ``ticks_by_date``, and bar typical price ``(H+L+C)/3``
    (``caliber='bar_5m_typical'``) otherwise. Accumulators strictly reset on
    every trading-date boundary.
    """
    visible = _filter_sorted_bars(bars, cutoff_time=cutoff_time)
    if not visible:
        return ()

    by_day: dict[date, list[IntradayBar]] = {}
    for bar in visible:
        by_day.setdefault(bar.trade_date, []).append(bar)

    points: list[VwapBandPoint] = []
    for day in sorted(by_day):
        day_bars = by_day[day]
        day_ticks = ticks_by_date.get(day) if ticks_by_date is not None else None
        if day_ticks:
            points.extend(_vwap_points_from_ticks(day_bars, day_ticks))
        else:
            points.extend(_vwap_points_from_bars(day_bars))
    return tuple(points)


def _vwap_points_from_bars(day_bars: Sequence[IntradayBar]) -> list[VwapBandPoint]:
    out: list[VwapBandPoint] = []
    cum_vol = 0.0
    cum_pv = 0.0
    cum_p2v = 0.0
    for bar in day_bars:
        vol = bar.volume if math.isfinite(bar.volume) and bar.volume > 0.0 else 0.0
        tp = (bar.high + bar.low + bar.close) / 3.0
        if vol > 0.0 and math.isfinite(tp):
            cum_vol += vol
            cum_pv += tp * vol
            cum_p2v += tp * tp * vol
        if cum_vol > 0.0:
            vwap = cum_pv / cum_vol
            variance = max(0.0, (cum_p2v / cum_vol) - (vwap * vwap))
            std = math.sqrt(variance)
        else:
            vwap = tp
            std = 0.0
        out.append(
            VwapBandPoint(
                bar_end=bar.bar_end,
                trade_date=bar.trade_date,
                vwap=vwap,
                std=std,
                upper_1s=vwap + std,
                lower_1s=vwap - std,
                upper_2s=vwap + 2.0 * std,
                lower_2s=vwap - 2.0 * std,
                cumulative_volume=cum_vol,
                caliber="bar_5m_typical",
            )
        )
    return out


def _vwap_points_from_ticks(
    day_bars: Sequence[IntradayBar],
    day_ticks: Sequence[IntradayTick],
) -> list[VwapBandPoint]:
    valid_ticks = sorted(
        (
            t
            for t in day_ticks
            if math.isfinite(t.price)
            and t.price > 0.0
            and math.isfinite(t.volume)
            and t.volume > 0.0
        ),
        key=lambda t: (t.time_minutes, t.time_label),
    )
    out: list[VwapBandPoint] = []
    tick_idx = 0
    cum_vol = 0.0
    cum_pv = 0.0
    cum_p2v = 0.0
    for bar in day_bars:
        bar_minute = _minute_of_day(bar.bar_end)
        while (
            tick_idx < len(valid_ticks)
            and valid_ticks[tick_idx].time_minutes <= bar_minute
        ):
            tk = valid_ticks[tick_idx]
            cum_vol += tk.volume
            cum_pv += tk.price * tk.volume
            cum_p2v += tk.price * tk.price * tk.volume
            tick_idx += 1
        if cum_vol > 0.0:
            vwap = cum_pv / cum_vol
            variance = max(0.0, (cum_p2v / cum_vol) - (vwap * vwap))
            std = math.sqrt(variance)
        else:
            vwap = (bar.high + bar.low + bar.close) / 3.0
            std = 0.0
        out.append(
            VwapBandPoint(
                bar_end=bar.bar_end,
                trade_date=bar.trade_date,
                vwap=vwap,
                std=std,
                upper_1s=vwap + std,
                lower_1s=vwap - std,
                upper_2s=vwap + 2.0 * std,
                lower_2s=vwap - 2.0 * std,
                cumulative_volume=cum_vol,
                caliber="tick_exact",
            )
        )
    return out


def compute_session_volume_profile(
    ticks: Sequence[IntradayTick],
    *,
    trade_date: date | None = None,
    num_bins: int = 32,
    value_area_target: float = _DEFAULT_VALUE_AREA_PCT,
) -> SessionVolumeProfile:
    """Compute real-tick equal-width volume profile, 70% Value Area, and exact VWAP."""
    if num_bins < 1:
        raise ValueError("num_bins must be >= 1")
    if not (0.0 < value_area_target <= 1.0):
        raise ValueError("value_area_target must be in (0, 1]")

    valid = [
        t
        for t in ticks
        if math.isfinite(t.price)
        and t.price > 0.0
        and math.isfinite(t.volume)
        and t.volume > 0.0
    ]
    resolved_date = (
        trade_date
        if trade_date is not None
        else (valid[0].trade_date if valid else date.min)
    )
    if not valid:
        return SessionVolumeProfile(
            trade_date=resolved_date,
            num_bins=num_bins,
            total_volume=0.0,
            total_amount=0.0,
            tick_vwap=None,
            vpoc_price=None,
            vah_price=None,
            val_price=None,
            value_area_pct=0.0,
            bins=(),
            tick_count=0,
        )

    total_vol = sum(t.volume for t in valid)
    total_amt = sum(t.price * t.volume for t in valid)
    tick_vwap = total_amt / total_vol
    min_price = min(t.price for t in valid)
    max_price = max(t.price for t in valid)

    if math.isclose(min_price, max_price, rel_tol=0.0, abs_tol=1e-12):
        buy_v, sell_v = _split_buy_sell_volumes(valid)
        only_bin = VolumeProfileBin(
            bin_index=0,
            price_low=min_price,
            price_high=max_price,
            price_mid=min_price,
            total_volume=total_vol,
            buy_volume_est=buy_v,
            sell_volume_est=sell_v,
            volume_share=1.0,
        )
        return SessionVolumeProfile(
            trade_date=resolved_date,
            num_bins=1,
            total_volume=total_vol,
            total_amount=total_amt,
            tick_vwap=tick_vwap,
            vpoc_price=min_price,
            vah_price=max_price,
            val_price=min_price,
            value_area_pct=1.0,
            bins=(only_bin,),
            tick_count=len(valid),
        )

    step = (max_price - min_price) / num_bins
    bin_total = [0.0] * num_bins
    bin_buy = [0.0] * num_bins
    bin_sell = [0.0] * num_bins

    for tk in valid:
        raw_idx = int((tk.price - min_price) / step)
        idx = min(num_bins - 1, max(0, raw_idx))
        bin_total[idx] += tk.volume
        side_norm = tk.side.strip().lower()
        if side_norm in _BUY_SIDES:
            bin_buy[idx] += tk.volume
        elif side_norm in _SELL_SIDES:
            bin_sell[idx] += tk.volume
        else:
            bin_buy[idx] += tk.volume * 0.5
            bin_sell[idx] += tk.volume * 0.5

    bins: list[VolumeProfileBin] = []
    for idx in range(num_bins):
        p_low = min_price + idx * step
        p_high = max_price if idx == num_bins - 1 else min_price + (idx + 1) * step
        bins.append(
            VolumeProfileBin(
                bin_index=idx,
                price_low=p_low,
                price_high=p_high,
                price_mid=(p_low + p_high) * 0.5,
                total_volume=bin_total[idx],
                buy_volume_est=bin_buy[idx],
                sell_volume_est=bin_sell[idx],
                volume_share=bin_total[idx] / total_vol,
            )
        )

    # Deterministic VPOC: highest volume bin; ties broken nearest to tick_vwap.
    vpoc_idx = max(
        range(num_bins),
        key=lambda i: (bin_total[i], -abs(bins[i].price_mid - tick_vwap)),
    )
    val_idx, vah_idx, va_vol = _expand_value_area(
        bin_total,
        vpoc_idx=vpoc_idx,
        target_volume=total_vol * value_area_target,
    )
    return SessionVolumeProfile(
        trade_date=resolved_date,
        num_bins=num_bins,
        total_volume=total_vol,
        total_amount=total_amt,
        tick_vwap=tick_vwap,
        vpoc_price=bins[vpoc_idx].price_mid,
        vah_price=bins[vah_idx].price_high,
        val_price=bins[val_idx].price_low,
        value_area_pct=va_vol / total_vol,
        bins=tuple(bins),
        tick_count=len(valid),
    )


def _split_buy_sell_volumes(ticks: Sequence[IntradayTick]) -> tuple[float, float]:
    buy_v = 0.0
    sell_v = 0.0
    for tk in ticks:
        side_norm = tk.side.strip().lower()
        if side_norm in _BUY_SIDES:
            buy_v += tk.volume
        elif side_norm in _SELL_SIDES:
            sell_v += tk.volume
        else:
            buy_v += tk.volume * 0.5
            sell_v += tk.volume * 0.5
    return buy_v, sell_v


def _expand_value_area(
    volumes: Sequence[float],
    *,
    vpoc_idx: int,
    target_volume: float,
) -> tuple[int, int, float]:
    """Expand 70% Market Profile Value Area greedily by dual-bin side sums."""
    n = len(volumes)
    low_idx = vpoc_idx
    high_idx = vpoc_idx
    accumulated = volumes[vpoc_idx]

    while accumulated < target_volume and (low_idx > 0 or high_idx < n - 1):
        down_span = [i for i in (low_idx - 1, low_idx - 2) if i >= 0]
        up_span = [i for i in (high_idx + 1, high_idx + 2) if i < n]
        down_vol = sum(volumes[i] for i in down_span)
        up_vol = sum(volumes[i] for i in up_span)

        if not down_span:
            high_idx = up_span[-1]
            accumulated += up_vol
        elif not up_span:
            low_idx = down_span[-1]
            accumulated += down_vol
        elif up_vol >= down_vol:
            high_idx = up_span[-1]
            accumulated += up_vol
        else:
            low_idx = down_span[-1]
            accumulated += down_vol

    return low_idx, high_idx, accumulated


def detect_non_repainting_intraday_events(
    bars: Sequence[IntradayBar],
    *,
    cutoff_time: datetime | None = None,
    swing_left: int = 2,
    swing_right: int = 2,
    rvol_window: int = 20,
    rvol_threshold: float = 2.0,
) -> IntradayStructureEvents:
    """
    Detect strictly causal LiquiditySweeps, FairValueGaps, and WyckoffVolumeEvents.

    Every emitted event carries ``confirmed_time <= cutoff_time`` and depends
    exclusively on complete bars at or before ``confirmed_time`` (plus causal
    mitigation up to ``cutoff_time`` for FVG fill tracking).
    """
    visible = [
        b for b in _filter_sorted_bars(bars, cutoff_time=cutoff_time) if b.is_complete
    ]
    if not visible:
        return IntradayStructureEvents(sweeps=(), fvgs=(), wyckoff_events=())

    swings = _detect_confirmed_swings(visible, left=swing_left, right=swing_right)
    sweeps = _detect_liquidity_sweeps(visible, swings)
    fvgs = _detect_fair_value_gaps(visible)
    wyckoff = _detect_wyckoff_events(
        visible,
        rvol_window=rvol_window,
        rvol_threshold=rvol_threshold,
    )
    return IntradayStructureEvents(
        sweeps=tuple(sweeps),
        fvgs=tuple(fvgs),
        wyckoff_events=tuple(wyckoff),
    )


def _detect_confirmed_swings(
    bars: Sequence[IntradayBar],
    *,
    left: int,
    right: int,
) -> list[_ConfirmedSwing]:
    if left < 1 or right < 1 or len(bars) < left + right + 1:
        return []
    swings: list[_ConfirmedSwing] = []
    for idx in range(left, len(bars) - right):
        pivot = bars[idx]
        left_slice = bars[idx - left : idx]
        right_slice = bars[idx + 1 : idx + right + 1]
        confirmed_at = bars[idx + right].bar_end
        if all(pivot.high > b.high for b in left_slice) and all(
            pivot.high >= b.high for b in right_slice
        ):
            swings.append(
                _ConfirmedSwing(
                    pivot_time=pivot.bar_end,
                    confirmed_time=confirmed_at,
                    kind="swing_high",
                    price=pivot.high,
                )
            )
        if all(pivot.low < b.low for b in left_slice) and all(
            pivot.low <= b.low for b in right_slice
        ):
            swings.append(
                _ConfirmedSwing(
                    pivot_time=pivot.bar_end,
                    confirmed_time=confirmed_at,
                    kind="swing_low",
                    price=pivot.low,
                )
            )
    return swings


def _sweep_highs_on_bar(
    bar: IntradayBar,
    active_highs: Sequence[_ConfirmedSwing],
) -> tuple[list[_ConfirmedSwing], list[LiquiditySweep]]:
    remaining: list[_ConfirmedSwing] = []
    found: list[LiquiditySweep] = []
    for sw in active_highs:
        if bar.high > sw.price and bar.close < sw.price:
            found.append(
                LiquiditySweep(
                    event_time=bar.bar_end,
                    confirmed_time=bar.bar_end,
                    direction="bearish",
                    swept_level=sw.price,
                    extreme_price=bar.high,
                    close_price=bar.close,
                    reference_time=sw.pivot_time,
                )
            )
        elif bar.close <= sw.price:
            remaining.append(sw)
    return remaining, found


def _sweep_lows_on_bar(
    bar: IntradayBar,
    active_lows: Sequence[_ConfirmedSwing],
) -> tuple[list[_ConfirmedSwing], list[LiquiditySweep]]:
    remaining: list[_ConfirmedSwing] = []
    found: list[LiquiditySweep] = []
    for sw in active_lows:
        if bar.low < sw.price and bar.close > sw.price:
            found.append(
                LiquiditySweep(
                    event_time=bar.bar_end,
                    confirmed_time=bar.bar_end,
                    direction="bullish",
                    swept_level=sw.price,
                    extreme_price=bar.low,
                    close_price=bar.close,
                    reference_time=sw.pivot_time,
                )
            )
        elif bar.close >= sw.price:
            remaining.append(sw)
    return remaining, found


def _detect_liquidity_sweeps(
    bars: Sequence[IntradayBar],
    swings: Sequence[_ConfirmedSwing],
) -> list[LiquiditySweep]:
    active_highs: list[_ConfirmedSwing] = []
    active_lows: list[_ConfirmedSwing] = []
    swings_by_confirm: dict[datetime, list[_ConfirmedSwing]] = {}
    for sw in swings:
        swings_by_confirm.setdefault(sw.confirmed_time, []).append(sw)

    sweeps: list[LiquiditySweep] = []
    for bar in bars:
        active_highs, hi_sweeps = _sweep_highs_on_bar(bar, active_highs)
        active_lows, lo_sweeps = _sweep_lows_on_bar(bar, active_lows)
        sweeps.extend(hi_sweeps)
        sweeps.extend(lo_sweeps)
        for newly_confirmed in swings_by_confirm.get(bar.bar_end, ()):
            if newly_confirmed.kind == "swing_high":
                active_highs.append(newly_confirmed)
            else:
                active_lows.append(newly_confirmed)
    return sweeps


def _detect_fair_value_gaps(bars: Sequence[IntradayBar]) -> list[FairValueGap]:
    if len(bars) < _MIN_FVG_BARS:
        return []
    fvgs: list[FairValueGap] = []
    for idx in range(2, len(bars)):
        b0 = bars[idx - 2]
        b1 = bars[idx - 1]
        b2 = bars[idx]
        if b2.low > b0.high:
            direction: Literal["bullish", "bearish"] = "bullish"
            low_p, high_p = b0.high, b2.low
        elif b2.high < b0.low:
            direction = "bearish"
            low_p, high_p = b2.high, b0.low
        else:
            continue

        status, mitigated_at = _evaluate_fvg_mitigation(
            bars[idx + 1 :],
            direction=direction,
            low_price=low_p,
            high_price=high_p,
        )
        fvgs.append(
            FairValueGap(
                start_time=b1.bar_end,
                confirmed_time=b2.bar_end,
                direction=direction,
                low_price=low_p,
                high_price=high_p,
                midpoint=(low_p + high_p) * 0.5,
                mitigation_status=status,
                mitigated_at=mitigated_at,
            )
        )
    return fvgs


def _evaluate_fvg_mitigation(
    future_visible_bars: Sequence[IntradayBar],
    *,
    direction: Literal["bullish", "bearish"],
    low_price: float,
    high_price: float,
) -> tuple[MitigationStatus, datetime | None]:
    status: MitigationStatus = "unmitigated"
    mitigated_at: datetime | None = None
    for bar in future_visible_bars:
        if direction == "bullish":
            if bar.low <= low_price:
                return "mitigated", bar.bar_end
            if bar.low < high_price and status == "unmitigated":
                status = "partial"
                mitigated_at = bar.bar_end
        else:
            if bar.high >= high_price:
                return "mitigated", bar.bar_end
            if bar.high > low_price and status == "unmitigated":
                status = "partial"
                mitigated_at = bar.bar_end
    return status, mitigated_at


def _detect_wyckoff_events(
    bars: Sequence[IntradayBar],
    *,
    rvol_window: int,
    rvol_threshold: float,
) -> list[WyckoffVolumeEvent]:
    if rvol_window < 1 or rvol_threshold <= 0.0:
        return []
    min_prior = min(_MIN_RVOL_BASELINE_BARS, rvol_window)
    events: list[WyckoffVolumeEvent] = []
    for idx in range(min_prior, len(bars)):
        prior = bars[max(0, idx - rvol_window) : idx]
        avg_vol = sum(b.volume for b in prior) / len(prior)
        if avg_vol <= 0.0:
            continue
        cur = bars[idx]
        rel_vol = cur.volume / avg_vol
        if rel_vol < rvol_threshold:
            continue
        avg_spread = sum(max(0.0, b.high - b.low) for b in prior) / len(prior)
        cur_spread = max(0.0, cur.high - cur.low)
        spread_ratio = (cur_spread / avg_spread) if avg_spread > 0.0 else 1.0
        kind: WyckoffKind = (
            "climax_expansion" if spread_ratio >= 1.0 else "absorption_narrow"
        )
        direction: Literal["up", "down", "neutral"] = (
            "up"
            if cur.close > cur.open
            else ("down" if cur.close < cur.open else "neutral")
        )
        close_pos = (cur.close - cur.low) / cur_spread if cur_spread > 0.0 else 0.5
        events.append(
            WyckoffVolumeEvent(
                bar_end=cur.bar_end,
                confirmed_time=cur.bar_end,
                kind=kind,
                direction=direction,
                relative_volume=rel_vol,
                spread_ratio=spread_ratio,
                close_position=close_pos,
            )
        )
    return events
