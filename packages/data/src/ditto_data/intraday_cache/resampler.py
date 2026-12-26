"""Lossless A-share Polars 5m bar resampler and read-only QFQ adjustment."""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime
from typing import Final
from zoneinfo import ZoneInfo

import polars as pl

from ditto_data.errors import AdjustmentFactorMissingError
from ditto_data.intraday_cache.protocols import (
    AFTERNOON_CLOSE_MIN,
    AFTERNOON_OPEN_MIN,
    BARS_5M_SCHEMA,
    BASE_PERIOD_MINUTES,
    MORNING_CLOSE_MIN,
    MORNING_OPEN_MIN,
    IntradayPeriod,
    session_atoms,
)

__all__ = [
    "PERIOD_MINUTES",
    "apply_qfq_adjustment",
    "resample_5m_bars",
]

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
PERIOD_MINUTES: Final[dict[IntradayPeriod, int]] = {
    "5m": 5,
    "15m": 15,
    "30m": 30,
    "60m": 60,
    "120m": 120,
}


def _empty_bars(include_complete: bool) -> pl.DataFrame:
    schema = dict(BARS_5M_SCHEMA)
    if include_complete:
        schema["is_complete"] = pl.Boolean()
    return pl.DataFrame(schema=schema)


def resample_5m_bars(
    bars_5m: pl.DataFrame,
    period: IntradayPeriod,
    *,
    now_cst: datetime | None = None,
) -> pl.DataFrame:
    """
    Losslessly aggregate A-share 5m bars into 5m/15m/30m/60m/120m session buckets.

    Respects the split morning (09:30-11:30, 120m) and afternoon (13:00-15:00, 120m)
    sessions so bucket right-endpoints align exactly with exchange bars (e.g. 60m ->
    10:30, 11:30, 14:00, 15:00; 120m -> 11:30, 15:00).
    """
    if period not in PERIOD_MINUTES:
        raise ValueError(f"Unsupported intraday period: {period!r}")
    has_complete = "is_complete" in bars_5m.columns
    if bars_5m.is_empty():
        return _empty_bars(has_complete)

    period_mins = PERIOD_MINUTES[period]
    ordered = session_atoms(bars_5m).sort("bar_end")
    if period_mins == BASE_PERIOD_MINUTES:
        if has_complete and now_cst is not None:
            cutoff = _to_cst(now_cst)
            return ordered.with_columns(
                (pl.col("is_complete") & (pl.col("bar_end") <= cutoff)).alias(
                    "is_complete"
                )
            )
        return ordered

    minute_of_day = pl.col("bar_end").dt.hour().cast(pl.Int32) * 60 + pl.col(
        "bar_end"
    ).dt.minute().cast(pl.Int32)
    bucket_end_min = (
        pl.when(
            (minute_of_day > MORNING_OPEN_MIN) & (minute_of_day <= MORNING_CLOSE_MIN)
        )
        .then(
            MORNING_OPEN_MIN
            + (((minute_of_day - MORNING_OPEN_MIN - 1) // period_mins) + 1)
            * period_mins
        )
        .when(
            (minute_of_day > AFTERNOON_OPEN_MIN)
            & (minute_of_day <= AFTERNOON_CLOSE_MIN)
        )
        .then(
            AFTERNOON_OPEN_MIN
            + (((minute_of_day - AFTERNOON_OPEN_MIN - 1) // period_mins) + 1)
            * period_mins
        )
        .otherwise(None)
    )
    tagged = ordered.with_columns(bucket_end_min.alias("_bucket_end_min")).filter(
        pl.col("_bucket_end_min").is_not_null()
    )
    if tagged.is_empty():
        return _empty_bars(has_complete)

    agg_exprs: list[pl.Expr] = [
        pl.col("open").first().alias("open"),
        pl.col("high").max().alias("high"),
        pl.col("low").min().alias("low"),
        pl.col("close").last().alias("close"),
        pl.col("volume").sum().alias("volume"),
        pl.col("amount").sum().alias("amount"),
    ]
    if has_complete:
        agg_exprs.append(
            (
                pl.col("is_complete").fill_null(False).all()
                & (pl.len() == period_mins // BASE_PERIOD_MINUTES)
                & (pl.col("bar_end").n_unique() == period_mins // BASE_PERIOD_MINUTES)
            ).alias("is_complete")
        )

    grouped = (
        tagged.group_by(["trade_date", "_bucket_end_min"], maintain_order=True)
        .agg(agg_exprs)
        .with_columns(
            pl.datetime(
                pl.col("trade_date").dt.year(),
                pl.col("trade_date").dt.month(),
                pl.col("trade_date").dt.day(),
                pl.col("_bucket_end_min") // 60,
                pl.col("_bucket_end_min") % 60,
                0,
                time_unit="us",
                time_zone="Asia/Shanghai",
            ).alias("bar_end")
        )
        .drop("_bucket_end_min")
        .sort("bar_end")
    )
    if has_complete and now_cst is not None:
        cutoff = _to_cst(now_cst)
        grouped = grouped.with_columns(
            (pl.col("is_complete") & (pl.col("bar_end") <= cutoff)).alias("is_complete")
        )
    ordered_cols = list(BARS_5M_SCHEMA) + (["is_complete"] if has_complete else [])
    return grouped.select(ordered_cols)


def apply_qfq_adjustment(
    bars: pl.DataFrame,
    adj_factors: Mapping[date, float],
    *,
    anchor_date: date | None = None,
) -> pl.DataFrame:
    """Apply fail-closed forward adjustment (QFQ) using Tier-1 lake ``adj_factor``."""
    if bars.is_empty():
        return bars
    trade_dates: list[date] = sorted(set(bars.get_column("trade_date").to_list()))
    anchor_day = anchor_date if anchor_date is not None else trade_dates[-1]
    anchor_factor = _resolve_anchor_factor(adj_factors, anchor_day)
    factor_rows: list[dict[str, object]] = []
    missing_days: list[str] = []
    for day in trade_dates:
        raw = adj_factors.get(day)
        if raw is None or not math.isfinite(raw) or raw <= 0.0:
            missing_days.append(day.isoformat())
        else:
            factor_rows.append({"trade_date": day, "_qfq_ratio": raw / anchor_factor})
    if missing_days:
        raise AdjustmentFactorMissingError(
            "adj_factor missing or non-positive for intraday QFQ trade_date(s): "
            + f"{missing_days[:5]}"
        )
    ratio_df = pl.DataFrame(
        factor_rows,
        schema={"trade_date": pl.Date(), "_qfq_ratio": pl.Float64()},
    )
    return (
        bars.join(ratio_df, on="trade_date", how="left")
        .with_columns(
            (pl.col("open") * pl.col("_qfq_ratio")).alias("open"),
            (pl.col("high") * pl.col("_qfq_ratio")).alias("high"),
            (pl.col("low") * pl.col("_qfq_ratio")).alias("low"),
            (pl.col("close") * pl.col("_qfq_ratio")).alias("close"),
        )
        .drop("_qfq_ratio")
    )


def _resolve_anchor_factor(
    adj_factors: Mapping[date, float],
    anchor_day: date,
) -> float:
    direct = adj_factors.get(anchor_day)
    if direct is not None and math.isfinite(direct) and direct > 0.0:
        return float(direct)
    candidates = [
        (day, val)
        for day, val in adj_factors.items()
        if day <= anchor_day and math.isfinite(val) and val > 0.0
    ]
    if not candidates:
        raise AdjustmentFactorMissingError(
            "No valid anchor adj_factor available on or before "
            + anchor_day.isoformat()
        )
    candidates.sort(key=lambda item: item[0])
    return float(candidates[-1][1])


def _to_cst(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_SHANGHAI_TZ)
    return dt.astimezone(_SHANGHAI_TZ)
