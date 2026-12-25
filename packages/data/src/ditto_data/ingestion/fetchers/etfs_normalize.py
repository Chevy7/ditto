"""ETF daily bar and NAV/shares normalization helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _next_trading_day_or_weekday,
    _offset_trading_days_or_weekdays,
    _opt_float,
)
from ditto_data.ingestion.fetchers.equities_pit import _load_dividend_ex_dates
from ditto_data.lake.price_limits import (
    PriceLimitDivergence,
    apply_etf_price_limits,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.quality.adj_quarantine import ADJ_STATUS_OK

__all__ = [
    "ETF_NAV_COALESCE_COLUMNS",
    "_ETF_KEYS",
    "_load_existing_etf_nav_overlap",
    "_normalize_etf_bar_daily",
    "_normalize_etf_nav_daily",
]

_ETF_KEYS: Final[list[str]] = ["ts_code", "trade_date"]

ETF_NAV_COALESCE_COLUMNS: Final[tuple[str, ...]] = (
    "unit_nav",
    "accum_nav",
    "fund_shares",
    "share_available_date",
)


def _attach_etf_nav_available_dates(
    frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None,
) -> pl.DataFrame:
    """
    Compute non-null ``available_date`` & ``share_available_date`` for ETF NAVs.

    - Domestic ETF (``nav_lag_days == 0``): day-D NAV publishes evening of D -> visible
      at ``PRE_OPEN(first_trading_day_strictly_after(D))``.
    - QDII ETF (``nav_lag_days > 0``): visible at ``offset_trading_days(D, lag + 1)``,
      clamped upward by ``first_trading_day_strictly_after(nav_ann_date)`` when
      announced later.
    - ``share_available_date``: exchange publishes day-D shares next morning ->
      ``first_trading_day_strictly_after(trade_date)`` when ``fund_shares`` is non-null.
    """
    if frame.is_empty():
        return frame.with_columns(
            pl.lit(None, dtype=pl.Date).alias("available_date"),
            pl.lit(None, dtype=pl.Date).alias("share_available_date"),
        )
    lag_col = (
        pl.col("nav_lag_days").cast(pl.Int64).fill_null(0)
        if "nav_lag_days" in frame.columns
        else pl.lit(0, dtype=pl.Int64)
    )
    ann_col = (
        pl.col("nav_ann_date").cast(pl.Date)
        if "nav_ann_date" in frame.columns
        else pl.lit(None, dtype=pl.Date)
    )
    working = frame.with_columns(
        lag_col.alias("_nav_lag_days"),
        ann_col.alias("_nav_ann_date"),
    )

    pairs = (
        working.select("trade_date", "_nav_lag_days")
        .drop_nulls(subset=["trade_date"])
        .unique()
    )
    lag_rows = [
        {
            "trade_date": row["trade_date"],
            "_nav_lag_days": int(row["_nav_lag_days"]),
            "_lag_avail": _offset_trading_days_or_weekdays(
                reference_store,
                row["trade_date"],
                max(1, int(row["_nav_lag_days"]) + 1),
            ),
            "_share_next_open": _next_trading_day_or_weekday(
                reference_store, row["trade_date"]
            ),
        }
        for row in pairs.to_dicts()
        if isinstance(row["trade_date"], date)
    ]
    lag_lookup = pl.DataFrame(
        lag_rows,
        schema={
            "trade_date": pl.Date,
            "_nav_lag_days": pl.Int64,
            "_lag_avail": pl.Date,
            "_share_next_open": pl.Date,
        },
    )
    working = working.join(lag_lookup, on=["trade_date", "_nav_lag_days"], how="left")

    ann_days = [
        d
        for d in working.get_column("_nav_ann_date").drop_nulls().unique().to_list()
        if isinstance(d, date)
    ]
    if ann_days:
        ann_lookup = pl.DataFrame(
            {
                "_nav_ann_date": ann_days,
                "_ann_avail": [
                    _next_trading_day_or_weekday(reference_store, d) for d in ann_days
                ],
            },
            schema={"_nav_ann_date": pl.Date, "_ann_avail": pl.Date},
        )
        working = working.join(ann_lookup, on="_nav_ann_date", how="left")
    else:
        working = working.with_columns(pl.lit(None, dtype=pl.Date).alias("_ann_avail"))

    return working.with_columns(
        pl.max_horizontal([pl.col("_lag_avail"), pl.col("_ann_avail")])
        .cast(pl.Date)
        .alias("available_date"),
        pl.when(pl.col("fund_shares").is_not_null())
        .then(pl.col("_share_next_open"))
        .otherwise(None)
        .cast(pl.Date)
        .alias("share_available_date"),
    ).drop(
        [
            "_nav_lag_days",
            "_nav_ann_date",
            "_lag_avail",
            "_share_next_open",
            "_ann_avail",
        ]
    )


def _normalize_etf_bar_daily(
    joined: pl.DataFrame,
    *,
    lake_reader: LakePartitionReader | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    """Normalize Wave 1 ``etf_bar_daily`` OHLCV, adj_factor and price limits."""
    if joined.is_empty():
        return empty_lake_frame("etf_bar_daily"), []
    staged = (
        joined.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("ts_code").cast(pl.String).alias("ticker"),
            _opt_float(joined, "open").alias("open"),
            _opt_float(joined, "high").alias("high"),
            _opt_float(joined, "low").alias("low"),
            _opt_float(joined, "close").alias("close"),
            _opt_float(joined, "pre_close").alias("pre_close"),
            _opt_float(joined, "vol", 100.0).alias("volume"),
            _opt_float(joined, "amount", 1000.0).alias("amount"),
            _opt_float(joined, "adj_factor").alias("adj_factor"),
            pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias("adj_status"),
            pl.col("price_limit_rate")
            .cast(pl.Float64)
            .fill_null(0.10)
            .alias("price_limit_rate"),
            _opt_float(joined, "up_limit").alias("up_limit"),
            _opt_float(joined, "down_limit").alias("down_limit"),
        )
        .unique(
            subset=["instrument_id", "trade_date"],
            keep="last",
            maintain_order=True,
        )
        .sort(["instrument_id", "trade_date"])
    )
    etf_div_ex = _load_dividend_ex_dates(lake_reader, "etf_dividend_events")
    applied, divergences = apply_etf_price_limits(staged, dividend_ex_dates=etf_div_ex)
    return (
        applied.select(
            "instrument_id",
            "trade_date",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "volume",
            "amount",
            "adj_factor",
            "up_limit",
            "down_limit",
            "limit_rule",
            "limit_source",
            "adj_status",
        ),
        divergences,
    )


def _load_existing_etf_nav_overlap(
    lake_reader: LakePartitionReader | None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Load persisted ``etf_nav_daily`` rows overlapping ``trade_dates``."""
    if lake_reader is None or not trade_dates:
        return pl.DataFrame()
    target_days = sorted(set(trade_dates))
    years = sorted({str(d.year) for d in target_days})
    available = set(lake_reader.list_partitions("etf_nav_daily"))
    parts: list[pl.DataFrame] = []
    for yr in years:
        if yr not in available:
            continue
        part = lake_reader.read_partition("etf_nav_daily", yr)
        if part.is_empty() or "trade_date" not in part.columns:
            continue
        matched = part.filter(pl.col("trade_date").is_in(target_days))
        if not matched.is_empty():
            parts.append(matched)
    if not parts:
        return pl.DataFrame()
    return parts[0] if len(parts) == 1 else pl.concat(parts, how="diagonal_relaxed")


def _coalesce_etf_nav_with_existing(
    new_frame: pl.DataFrame,
    old_frame: pl.DataFrame,
) -> pl.DataFrame:
    """Outer-join ``new_frame`` and ``old_frame`` on PK and coalesce non-null cols."""
    if old_frame.is_empty():
        return new_frame
    pk = ["instrument_id", "trade_date"]
    old_clean = old_frame.unique(subset=pk, keep="last")
    joined = new_frame.join(old_clean, on=pk, how="full", coalesce=True, suffix="__old")
    coalesce_cols = set(ETF_NAV_COALESCE_COLUMNS) | {"available_date"}
    exprs: list[pl.Expr] = []
    for col in new_frame.columns:
        old_col = f"{col}__old"
        if col in pk or old_col not in joined.columns:
            exprs.append(pl.col(col))
        elif col in coalesce_cols:
            exprs.append(pl.coalesce([pl.col(col), pl.col(old_col)]).alias(col))
        else:
            exprs.append(pl.col(col))
    return joined.select(exprs).sort(pk)


def _normalize_etf_nav_daily(
    joined: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None = None,
    existing_overlap: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Normalize Wave 3/4 ``etf_nav_daily`` with non-null ``available_date``."""
    if joined.is_empty():
        return empty_lake_frame("etf_nav_daily")
    staged = (
        joined.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            _opt_float(joined, "unit_nav").alias("unit_nav"),
            _opt_float(joined, "accum_nav").alias("accum_nav"),
            _opt_float(joined, "fund_shares").alias("fund_shares"),
            (
                pl.col("nav_ann_date").cast(pl.Date)
                if "nav_ann_date" in joined.columns
                else pl.lit(None, dtype=pl.Date).alias("nav_ann_date")
            ),
            (
                pl.col("nav_lag_days").cast(pl.Int64).fill_null(0)
                if "nav_lag_days" in joined.columns
                else pl.lit(0, dtype=pl.Int64).alias("nav_lag_days")
            ),
        )
        .filter(pl.col("unit_nav").is_not_null() | pl.col("fund_shares").is_not_null())
        .unique(
            subset=["instrument_id", "trade_date"],
            keep="last",
            maintain_order=True,
        )
        .sort(["instrument_id", "trade_date"])
    )
    if staged.is_empty():
        return empty_lake_frame("etf_nav_daily")
    with_avail = _attach_etf_nav_available_dates(
        staged, reference_store=reference_store
    ).select(
        "instrument_id",
        "trade_date",
        "available_date",
        "unit_nav",
        "accum_nav",
        "fund_shares",
        "share_available_date",
    )
    if existing_overlap is not None and not existing_overlap.is_empty():
        return _coalesce_etf_nav_with_existing(with_avail, existing_overlap)
    return with_avail
