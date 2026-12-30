"""Data cleaning guards and L1 price-scale self-calibration for eltdx payloads."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from statistics import median
from typing import Final, Literal
from zoneinfo import ZoneInfo

import polars as pl

from ditto_data.errors import DataValidationError
from ditto_data.intraday_cache.protocols import (
    BARS_5M_SCHEMA,
    TICKS_SCHEMA,
    align_5m_session_ends,
    session_atoms,
)

__all__ = [
    "SHANGHAI_TZ",
    "bar_measure",
    "bar_volume_shares",
    "calibrate_etf_price_scale",
    "clean_trade_batch_to_df",
    "empty_5m_bars_df",
    "empty_ticks_df",
    "from_eltdx_symbol",
    "normalize_and_split_5m_bars",
    "to_eltdx_symbol",
]

SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
_ELTDX_SOURCE: Final = "eltdx"
_TS_CODE_RE: Final = re.compile(r"^(\d{6})\.(SH|SZ|BJ)$", re.IGNORECASE)
_TDX_CODE_RE: Final = re.compile(r"^(sh|sz|bj)(\d{6})$", re.IGNORECASE)
_ETF_10X_RATIO_MIN: Final = 8.0
_ETF_10X_RATIO_MAX: Final = 12.5
_POST_CALIBRATION_RATIO_MIN: Final = 0.5
_POST_CALIBRATION_RATIO_MAX: Final = 2.0
_CLOSE_MINUTES: Final = 15 * 60
_BAR_5M_DURATION: Final = timedelta(minutes=5)
_LOTS_TO_SHARES: Final = 100.0
_TICK_COLUMNS: Final = (
    "time_label",
    "time_minutes",
    "price",
    "volume",
    "order_count",
    "status_raw",
    "side",
    "event_kind",
)


def empty_5m_bars_df() -> pl.DataFrame:
    """Return an empty Polars frame conforming strictly to ``BARS_5M_SCHEMA``."""
    return pl.DataFrame(schema=BARS_5M_SCHEMA)


def empty_ticks_df() -> pl.DataFrame:
    """Return an empty Polars frame conforming strictly to ``TICKS_SCHEMA``."""
    return pl.DataFrame(schema=TICKS_SCHEMA)


def to_eltdx_symbol(symbol: str) -> str:
    """Convert canonical ``000001.SZ`` / ``510300.SH`` / ``920002.BJ`` to eltdx code."""
    cleaned = symbol.strip()
    if match := _TS_CODE_RE.fullmatch(cleaned):
        return f"{match.group(2).lower()}{match.group(1)}"
    if match := _TDX_CODE_RE.fullmatch(cleaned):
        return f"{match.group(1).lower()}{match.group(2)}"
    raise DataValidationError(
        f"Invalid A-share/ETF symbol for eltdx: {symbol!r}",
        source=_ELTDX_SOURCE,
        field="symbol",
    )


def from_eltdx_symbol(full_code: str) -> str:
    """Convert eltdx ``sz000001`` / ``sh510300`` / ``bj920002`` to canonical symbol."""
    cleaned = full_code.strip()
    if match := _TDX_CODE_RE.fullmatch(cleaned):
        return f"{match.group(2)}.{match.group(1).upper()}"
    if match := _TS_CODE_RE.fullmatch(cleaned):
        return f"{match.group(1)}.{match.group(2).upper()}"
    raise DataValidationError(
        f"Invalid eltdx full_code: {full_code!r}",
        source=_ELTDX_SOURCE,
        field="full_code",
    )


def calibrate_etf_price_scale(
    prices: Sequence[float],
    *,
    asset_class: str,
    ref_price: float | None,
    symbol: str = "",
) -> tuple[float, bool]:
    """
    Self-calibrate L1 ETF 10x scale payloads and fail closed on out-of-bounds ratios.

    Handles both ``eltdx==3.3.8`` 10x ETF ticks/auction payloads and future 1.0x fixed
    payloads seamlessly. Raises ``DataValidationError`` if the post-calibration median
    ratio falls outside ``[0.5, 2.0]``.
    """
    valid_prices = [float(p) for p in prices if math.isfinite(p) and p > 0.0]
    if ref_price is not None and (not math.isfinite(ref_price) or ref_price <= 0.0):
        raise DataValidationError(
            f"Invalid ref_price {ref_price!r} for {symbol or 'unknown'}",
            source=_ELTDX_SOURCE,
            field="ref_price",
        )
    if not valid_prices or ref_price is None:
        return 1.0, False

    med = float(median(valid_prices))
    raw_ratio = med / ref_price
    is_etf = asset_class.strip().lower() == "etf"
    if is_etf and _ETF_10X_RATIO_MIN <= raw_ratio <= _ETF_10X_RATIO_MAX:
        scale, was_scaled = 0.1, True
    else:
        scale, was_scaled = 1.0, False

    post_ratio = raw_ratio * scale
    if not (_POST_CALIBRATION_RATIO_MIN <= post_ratio <= _POST_CALIBRATION_RATIO_MAX):
        raise DataValidationError(
            f"L1 price scale calibration failed for {symbol or 'unknown'}: "
            + f"median={med:.4f}, ref={ref_price:.4f}, post_ratio={post_ratio:.4f} "
            + f"outside [{_POST_CALIBRATION_RATIO_MIN}, {_POST_CALIBRATION_RATIO_MAX}]",
            source=_ELTDX_SOURCE,
            field="price",
            details={
                "symbol": symbol,
                "asset_class": asset_class,
                "median_price": med,
                "ref_price": ref_price,
                "scale_applied": scale,
                "post_ratio": post_ratio,
            },
        )
    return scale, was_scaled


def _as_float(value: object) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return 0.0


def _as_int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        return int(value)
    return 0


def _to_shanghai_dt(raw: datetime) -> datetime:
    if raw.tzinfo is None:
        return raw.replace(tzinfo=SHANGHAI_TZ)
    return raw.astimezone(SHANGHAI_TZ)


def bar_measure(value: object) -> float | None:
    """Require finite numbers in the eltdx bar feed, including literal zeros."""
    if not isinstance(value, int | float) or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def bar_volume_shares(bar: object) -> float | None:
    """Preserve wire units, including odd shares lost by a rounded lot count."""
    wire = getattr(bar, "volume_wire_value", None)
    if wire is not None:
        return bar_measure(wire)
    lots = bar_measure(getattr(bar, "volume_lots", None))
    return bar_measure(lots * _LOTS_TO_SHARES) if lots is not None else None


def normalize_and_split_5m_bars(
    bars: Sequence[object],
    *,
    now_cst: datetime,
    bar_time: Literal["end", "start"] = "end",
) -> tuple[pl.DataFrame, pl.DataFrame | None]:
    """Normalize raw eltdx 5m bars to shares/CNY bar-end timestamps and split."""
    if bar_time not in ("end", "start"):
        raise DataValidationError(
            f"Unsupported bar_time convention: {bar_time!r}",
            source=_ELTDX_SOURCE,
            field="bar_time",
        )
    shift = _BAR_5M_DURATION if bar_time == "start" else timedelta(0)
    cutoff = _to_shanghai_dt(now_cst)
    # Pages overlap. Select the last observation before validation, otherwise a
    # bad correction can silently resurrect the earlier, apparently complete bar.
    latest: dict[datetime, object] = {}
    for bar in bars:
        raw_time = getattr(bar, "time", None)
        if isinstance(raw_time, datetime):
            latest[_to_shanghai_dt(raw_time) + shift] = bar

    rows: list[dict[str, object]] = []
    for bar_end, bar in latest.items():
        vol_shares = bar_volume_shares(bar)
        amt = bar_measure(getattr(bar, "amount", None))
        if vol_shares is None or vol_shares <= 0.0 or amt is None or amt < 0.0:
            continue
        o = bar_measure(getattr(bar, "open", None))
        h = bar_measure(getattr(bar, "high", None))
        low_px = bar_measure(getattr(bar, "low", None))
        c = bar_measure(getattr(bar, "close", None))
        if not all(v is not None and v > 0.0 for v in (o, h, low_px, c)):
            continue
        rows.append(
            {
                "bar_end": bar_end,
                "trade_date": bar_end.date(),
                "open": o,
                "high": h,
                "low": low_px,
                "close": c,
                "volume": vol_shares,
                "amount": amt,
            }
        )
    if not rows:
        return empty_5m_bars_df(), None

    frame = pl.DataFrame(rows, schema=BARS_5M_SCHEMA).sort("bar_end")
    if bar_time == "end":
        frame = align_5m_session_ends(frame, one_feed=True)
    frame = session_atoms(frame)
    closed = frame.filter(pl.col("bar_end") <= cutoff)
    in_flight = frame.filter(pl.col("bar_end") > cutoff)
    return closed, (in_flight if in_flight.height > 0 else None)


def _extract_tick_columns(
    batch_or_columns: object,
) -> Mapping[str, Sequence[object]]:
    if isinstance(batch_or_columns, Mapping):
        return batch_or_columns
    to_columns = getattr(batch_or_columns, "to_columns", None)
    if callable(to_columns):
        result = to_columns(_TICK_COLUMNS)
        if isinstance(result, Mapping):
            return result
    raise DataValidationError(
        "Unsupported tick batch payload; expected TradeBatch or column mapping",
        source=_ELTDX_SOURCE,
        field="ticks",
    )


def clean_trade_batch_to_df(
    batch_or_columns: object,
    *,
    trade_date: date,
    asset_class: str = "stock",
    ref_price: float | None = None,
    symbol: str = "",
) -> tuple[pl.DataFrame, float]:
    """Clean eltdx TradeBatch, strip status_5 / >15:00 / snapshots, scale ETFs."""
    cols = _extract_tick_columns(batch_or_columns)
    labels = cols.get("time_label", ())
    minutes = cols.get("time_minutes", ())
    prices = cols.get("price", ())
    volumes = cols.get("volume", ())
    order_counts = cols.get("order_count", ())
    statuses = cols.get("status_raw", ())
    sides = cols.get("side", ())
    event_kinds = cols.get("event_kind", ())

    kept_rows: list[tuple[str, int, float, float, str, int]] = []
    for idx in range(len(labels)):
        label = str(labels[idx]).strip()
        minute_val = _as_int(minutes[idx])
        status_val = _as_int(statuses[idx]) if idx < len(statuses) else 0
        side_val = str(sides[idx]) if idx < len(sides) else "neutral"
        kind_val = str(event_kinds[idx]) if idx < len(event_kinds) else "trade"
        if (
            side_val == "status_5"
            or status_val in {5, 8}
            or kind_val == "auction_snapshot"
            or label > "15:00"
            or minute_val > _CLOSE_MINUTES
        ):
            continue
        px = _as_float(prices[idx])
        vol_lots = _as_float(volumes[idx])
        if not (
            math.isfinite(px)
            and px > 0.0
            and math.isfinite(vol_lots)
            and vol_lots > 0.0
        ):
            continue
        ord_cnt = _as_int(order_counts[idx]) if idx < len(order_counts) else 0
        kept_rows.append((label, minute_val, px, vol_lots, side_val, ord_cnt))

    if not kept_rows:
        return empty_ticks_df(), 1.0

    scale, _was_scaled = calibrate_etf_price_scale(
        [row[2] for row in kept_rows],
        asset_class=asset_class,
        ref_price=ref_price,
        symbol=symbol,
    )
    records = [
        {
            "trade_date": trade_date,
            "time_label": label,
            "time_minutes": minute_val,
            "price": px * scale,
            "volume": vol_lots * _LOTS_TO_SHARES,
            "amount": (px * scale) * (vol_lots * _LOTS_TO_SHARES),
            "side": side_val,
            "order_count": ord_cnt,
        }
        for label, minute_val, px, vol_lots, side_val, ord_cnt in kept_rows
    ]
    return pl.DataFrame(records, schema=TICKS_SCHEMA), scale
