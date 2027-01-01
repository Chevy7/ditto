"""Trade-level MAE/MFE/exact-1R metrics and PIT-safe PA/ICT/Smart-Money overlays."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

__all__ = [
    "IctFvgZone",
    "OhlcBar",
    "RelativeVolumePoint",
    "SwingPoint",
    "TradeReplayInput",
    "TradeReplayMetrics",
    "compute_relative_volume",
    "compute_trade_replay_metrics",
    "detect_ict_fvg",
    "detect_swing_points",
]


@dataclass(frozen=True, slots=True)
class OhlcBar:
    """One daily (or weekly) OHLCV bar for trade replay and PA/ICT overlays."""

    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class TradeReplayInput:
    """One round-trip (or open mark-to-market) trade for MAE/MFE & 1R evaluation."""

    trade_id: str
    instrument_id: int
    ticker: str
    name: str
    entry_date: date
    entry_price: float
    exit_date: date | None
    exit_price: float
    quantity: float
    fees: float = 0.0
    tax: float = 0.0
    risk_1r: float | None = None
    planned_entry: float | None = None
    planned_stop: float | None = None
    planned_target: float | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    attachment_refs: tuple[str, ...] = ()
    note: str = ""
    mtm_valuation_complete: bool = True
    mtm_quote_date: date | None = None
    mtm_reference_price: float | None = None
    mtm_reference_quote_date: date | None = None


@dataclass(frozen=True, slots=True)
class TradeReplayMetrics:
    """Trade-level PnL, MAE/MFE (%), and exact 1R-normalized multiples."""

    trade_id: str
    instrument_id: int
    ticker: str
    name: str
    entry_date: date
    exit_date: date | None
    is_closed: bool
    entry_price: float
    exit_price: float | None
    quantity: float
    net_pnl: float | None
    return_rate: float | None
    mae_price: float | None
    mfe_price: float | None
    mae_rate: float | None
    mfe_rate: float | None
    risk_1r: float | None
    mae_r: float | None
    mfe_r: float | None
    realized_r: float | None
    planned_stop: float | None
    planned_target: float | None
    tags: tuple[str, ...]
    signal_id: str | None
    attachment_refs: tuple[str, ...]
    note: str = ""
    mtm_valuation_complete: bool = True
    mtm_quote_date: date | None = None
    mtm_reference_price: float | None = None
    mtm_reference_quote_date: date | None = None


@dataclass(frozen=True, slots=True)
class SwingPoint:
    """PIT-safe Swing High / Low confirmed strictly after right-side bars close."""

    trade_date: date
    confirmed_date: date
    kind: Literal["swing_high", "swing_low"]
    price: float


@dataclass(frozen=True, slots=True)
class IctFvgZone:
    """ICT Fair Value Gap confirmed strictly after the 3rd candle closes."""

    start_date: date
    confirmed_date: date
    kind: Literal["bullish", "bearish"]
    low_price: float
    high_price: float


@dataclass(frozen=True, slots=True)
class RelativeVolumePoint:
    """Relative volume strictly using strictly-preceding trading days as baseline."""

    trade_date: date
    volume: float
    baseline_avg_volume: float | None
    relative_volume: float | None


def _resolve_exit_mark(
    trade: TradeReplayInput,
    holding_bars: Sequence[OhlcBar],
    *,
    is_closed: bool,
    cutoff: date,
) -> tuple[bool, float | None, date | None, float | None, date | None]:
    ref_price = trade.mtm_reference_price
    ref_date = trade.mtm_reference_quote_date
    if is_closed:
        return True, trade.exit_price, trade.exit_date, ref_price, ref_date
    if not trade.mtm_valuation_complete:
        if ref_price is None and holding_bars:
            ref_price = holding_bars[-1].close
            ref_date = holding_bars[-1].trade_date
        return False, None, None, ref_price, ref_date
    if trade.mtm_quote_date is not None:
        return True, trade.exit_price, trade.mtm_quote_date, ref_price, ref_date
    if holding_bars and holding_bars[-1].trade_date == cutoff:
        return True, holding_bars[-1].close, cutoff, ref_price, ref_date
    # Never silently fall back to a stale bar or entry_price on an open lot.
    if ref_price is None and holding_bars:
        ref_price = holding_bars[-1].close
        ref_date = holding_bars[-1].trade_date
    return False, None, None, ref_price, ref_date


def compute_trade_replay_metrics(
    trade: TradeReplayInput,
    bars: Sequence[OhlcBar],
    *,
    as_of_date: date,
) -> TradeReplayMetrics:
    """
    Compute exact MAE/MFE and 1R multiples for a long A-share/ETF trade.

    Strictly truncates ``bars`` to ``trade.entry_date <= bar.trade_date <= cutoff``
    where ``cutoff = min(trade.exit_date or as_of_date, as_of_date)`` (PIT-safe).
    ``mae_r``, ``mfe_r``, and ``realized_r`` are emitted strictly when
    ``trade.risk_1r is not None and trade.risk_1r > 0``.
    """
    if trade.entry_price <= 0.0 or trade.quantity <= 0.0:
        raise ValueError(f"invalid entry_price or quantity on trade {trade.trade_id}")
    is_closed = trade.exit_date is not None and trade.exit_date <= as_of_date
    cutoff = (
        trade.exit_date if (is_closed and trade.exit_date is not None) else as_of_date
    )
    holding_bars = sorted(
        (b for b in bars if trade.entry_date <= b.trade_date <= cutoff),
        key=lambda b: b.trade_date,
    )
    # PIT invariant: when trade.exit_date > as_of_date, never leak future exit_price!
    effective_exit_date = trade.exit_date if is_closed else None
    (
        mtm_valuation_complete,
        effective_exit_price,
        mtm_quote_date,
        mtm_reference_price,
        mtm_reference_quote_date,
    ) = _resolve_exit_mark(trade, holding_bars, is_closed=is_closed, cutoff=cutoff)

    has_bars = len(holding_bars) > 0
    if has_bars:
        price_points = [trade.entry_price, *(b.low for b in holding_bars)]
        high_points = [trade.entry_price, *(b.high for b in holding_bars)]
        if effective_exit_price is not None:
            price_points.append(effective_exit_price)
            high_points.append(effective_exit_price)
        min_low = min(price_points)
        max_high = max(high_points)
        mae_price: float | None = min(min_low, trade.entry_price)
        mfe_price: float | None = max(max_high, trade.entry_price)
        mae_rate: float | None = (mae_price - trade.entry_price) / trade.entry_price
        mfe_rate: float | None = (mfe_price - trade.entry_price) / trade.entry_price
    else:
        mae_price = None
        mfe_price = None
        mae_rate = None
        mfe_rate = None

    effective_tax = trade.tax if is_closed else 0.0
    cost_basis = trade.entry_price * trade.quantity + trade.fees
    if effective_exit_price is not None:
        gross_pnl = (effective_exit_price - trade.entry_price) * trade.quantity
        net_pnl: float | None = gross_pnl - trade.fees - effective_tax
        return_rate: float | None = net_pnl / cost_basis if cost_basis > 0.0 else 0.0
    else:
        net_pnl = None
        return_rate = None

    valid_1r = (
        trade.risk_1r if (trade.risk_1r is not None and trade.risk_1r > 0.0) else None
    )
    if valid_1r is not None:
        mae_r: float | None = (
            ((mae_price - trade.entry_price) * trade.quantity) / valid_1r
            if mae_price is not None
            else None
        )
        mfe_r: float | None = (
            ((mfe_price - trade.entry_price) * trade.quantity) / valid_1r
            if mfe_price is not None
            else None
        )
        realized_r: float | None = (net_pnl / valid_1r) if net_pnl is not None else None
    else:
        mae_r = None
        mfe_r = None
        realized_r = None

    return TradeReplayMetrics(
        trade_id=trade.trade_id,
        instrument_id=trade.instrument_id,
        ticker=trade.ticker,
        name=trade.name,
        entry_date=trade.entry_date,
        exit_date=effective_exit_date,
        is_closed=is_closed,
        entry_price=trade.entry_price,
        exit_price=effective_exit_price,
        quantity=trade.quantity,
        net_pnl=net_pnl,
        return_rate=return_rate,
        mae_price=mae_price,
        mfe_price=mfe_price,
        mae_rate=mae_rate,
        mfe_rate=mfe_rate,
        risk_1r=valid_1r,
        mae_r=mae_r,
        mfe_r=mfe_r,
        realized_r=realized_r,
        planned_stop=trade.planned_stop,
        planned_target=trade.planned_target,
        tags=trade.tags,
        signal_id=trade.signal_id,
        attachment_refs=trade.attachment_refs,
        note=trade.note,
        mtm_valuation_complete=mtm_valuation_complete,
        mtm_quote_date=mtm_quote_date,
        mtm_reference_price=mtm_reference_price,
        mtm_reference_quote_date=mtm_reference_quote_date,
    )


def detect_swing_points(
    bars: Sequence[OhlcBar],
    *,
    as_of_date: date,
    left: int = 2,
    right: int = 2,
) -> tuple[SwingPoint, ...]:
    """
    Detect PIT-safe Swing High / Swing Low pivots.

    A pivot at index ``i`` requires ``right`` subsequent closed bars to confirm,
    so ``confirmed_date = visible[i + right].trade_date <= as_of_date``.
    """
    if left < 1 or right < 1:
        raise ValueError("left and right fractal windows must be >= 1")
    visible = sorted(
        (b for b in bars if b.trade_date <= as_of_date),
        key=lambda b: b.trade_date,
    )
    n = len(visible)
    if n < left + right + 1:
        return ()

    points: list[SwingPoint] = []
    for i in range(left, n - right):
        window = visible[i - left : i + right + 1]
        cur = visible[i]
        confirm_date = visible[i + right].trade_date
        max_h = max(b.high for b in window)
        min_l = min(b.low for b in window)
        # Strictly higher than at least one neighbor (avoid flat plateau noise)
        if cur.high == max_h and any(b.high < cur.high for b in window):
            points.append(
                SwingPoint(
                    trade_date=cur.trade_date,
                    confirmed_date=confirm_date,
                    kind="swing_high",
                    price=cur.high,
                )
            )
        if cur.low == min_l and any(b.low > cur.low for b in window):
            points.append(
                SwingPoint(
                    trade_date=cur.trade_date,
                    confirmed_date=confirm_date,
                    kind="swing_low",
                    price=cur.low,
                )
            )
    return tuple(points)


_FVG_MIN_BARS = 3


def detect_ict_fvg(
    bars: Sequence[OhlcBar],
    *,
    as_of_date: date,
) -> tuple[IctFvgZone, ...]:
    """
    Detect 3-candle ICT Fair Value Gaps confirmed after candle 3 closes.

    - Bullish FVG: ``bars[i].low > bars[i-2].high`` -> ``[b0.high, b2.low]``
    - Bearish FVG: ``bars[i].high < bars[i-2].low`` -> ``[b2.high, b0.low]``
    """
    visible = sorted(
        (b for b in bars if b.trade_date <= as_of_date),
        key=lambda b: b.trade_date,
    )
    if len(visible) < _FVG_MIN_BARS:
        return ()
    zones: list[IctFvgZone] = []
    for i in range(2, len(visible)):
        b0 = visible[i - 2]
        b2 = visible[i]
        if b2.low > b0.high:
            zones.append(
                IctFvgZone(
                    start_date=b0.trade_date,
                    confirmed_date=b2.trade_date,
                    kind="bullish",
                    low_price=b0.high,
                    high_price=b2.low,
                )
            )
        elif b2.high < b0.low:
            zones.append(
                IctFvgZone(
                    start_date=b0.trade_date,
                    confirmed_date=b2.trade_date,
                    kind="bearish",
                    low_price=b2.high,
                    high_price=b0.low,
                )
            )
    return tuple(zones)


def compute_relative_volume(
    bars: Sequence[OhlcBar],
    *,
    as_of_date: date,
    window: int = 20,
) -> tuple[RelativeVolumePoint, ...]:
    """
    Compute PIT-safe relative volume against strictly preceding trading days.

    Baseline for bar ``t`` uses ``[max(0, t - window), t - 1]`` (never bar ``t``
    or any bar after ``as_of_date``).
    """
    if window < 1:
        raise ValueError("relative volume window must be >= 1")
    visible = sorted(
        (b for b in bars if b.trade_date <= as_of_date),
        key=lambda b: b.trade_date,
    )
    out: list[RelativeVolumePoint] = []
    for idx, bar in enumerate(visible):
        if idx == 0:
            out.append(
                RelativeVolumePoint(
                    trade_date=bar.trade_date,
                    volume=bar.volume,
                    baseline_avg_volume=None,
                    relative_volume=None,
                )
            )
            continue
        start = max(0, idx - window)
        prior_vols = [visible[j].volume for j in range(start, idx)]
        avg_vol = sum(prior_vols) / float(len(prior_vols))
        rel = (bar.volume / avg_vol) if avg_vol > 0.0 else None
        out.append(
            RelativeVolumePoint(
                trade_date=bar.trade_date,
                volume=bar.volume,
                baseline_avg_volume=avg_vol,
                relative_volume=rel,
            )
        )
    return tuple(out)
