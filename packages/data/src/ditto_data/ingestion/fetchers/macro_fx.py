"""Orthogonal FX (``fx_bar_daily``) and commodity spot bar fetchers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceAssetClass, ReferenceReaderPort

from ditto_data.ingestion.fetchers._common import (
    _attach_available_date_next_open,
    _date_expr,
    _opt_float,
    _query_range_with_bisection,
    _resolve_or_register_instruments,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference._writers import InstrumentRegistrationSpec
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "CORE_COMMODITY_CODES",
    "CORE_FX_CODES",
    "fetch_commodity_spot_bar_daily_range",
    "fetch_fx_bar_daily_range",
]


CORE_FX_CODES: Final[tuple[str, ...]] = (
    "USDCNH.FXCM",
    "EURUSD.FXCM",
    "GBPUSD.FXCM",
    "USDJPY.FXCM",
    "AUDUSD.FXCM",
    "USDCAD.FXCM",
)

CORE_COMMODITY_CODES: Final[tuple[str, ...]] = (
    "XAUUSD.FXCM",
    "XAGUSD.FXCM",
)

_FX_PCT_CHANGE_WARMUP_DAYS: Final[int] = 10


def _fetch_fxcm_daily_bars(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort | None,
    raw_codes: Sequence[str],
    asset_class: ReferenceAssetClass,
    dataset_key: str,
    date_range: tuple[date, date],
) -> pl.DataFrame:
    start_date, end_date = date_range
    include_volume_amount = dataset_key == "commodity_spot_bar_daily"
    if end_date < start_date or not raw_codes:
        return empty_lake_frame(dataset_key)
    fetch_start = start_date - timedelta(days=_FX_PCT_CHANGE_WARMUP_DAYS)
    clean_symbols = [
        code.split(".", maxsplit=1)[0].strip().upper() for code in raw_codes
    ]
    specs = [
        InstrumentRegistrationSpec(
            asset_class=asset_class,
            vendor_code=sym,
            exchange="FXCM",
            ticker=sym,
            name=sym,
            market_region="GLOBAL",
            currency="USD",
        )
        for sym in clean_symbols
        if sym
    ]
    id_map = _resolve_or_register_instruments(reference_store, specs)
    if not id_map:
        return empty_lake_frame(dataset_key)

    parts: list[pl.DataFrame] = []
    for raw_code, clean_symbol in zip(raw_codes, clean_symbols, strict=True):
        iid = id_map.get(clean_symbol)
        if iid is None:
            continue
        raw = _query_range_with_bisection(
            client,
            "fx_daily",
            "ts_code,trade_date,bid_open,bid_high,bid_low,bid_close,tick_qty",
            start_date=fetch_start,
            end_date=end_date,
            extra_params={"ts_code": raw_code},
        )
        if raw.is_empty() or "trade_date" not in raw.columns:
            continue
        close_col = "bid_close" if "bid_close" in raw.columns else "close"
        open_col = "bid_open" if "bid_open" in raw.columns else "open"
        high_col = "bid_high" if "bid_high" in raw.columns else "high"
        low_col = "bid_low" if "bid_low" in raw.columns else "low"
        close_expr = _opt_float(raw, close_col)
        open_expr = pl.coalesce(_opt_float(raw, open_col), close_expr)
        high_expr = pl.max_horizontal(
            pl.coalesce(_opt_float(raw, high_col), close_expr),
            open_expr,
            close_expr,
        )
        low_expr = pl.min_horizontal(
            pl.coalesce(_opt_float(raw, low_col), close_expr),
            open_expr,
            close_expr,
        )
        exprs: list[pl.Expr] = [
            pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
            _date_expr("trade_date").alias("trade_date"),
            open_expr.alias("open"),
            high_expr.alias("high"),
            low_expr.alias("low"),
            close_expr.alias("close"),
        ]
        if include_volume_amount:
            exprs.append(_opt_float(raw, "tick_qty").alias("volume"))
            exprs.append(pl.lit(None, dtype=pl.Float64).alias("amount"))
        parts.append(
            raw.select(exprs).drop_nulls(
                subset=["instrument_id", "trade_date", "close"]
            )
        )

    if not parts:
        return empty_lake_frame(dataset_key)

    merged = (
        pl.concat(parts, how="diagonal_relaxed")
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )
    prev_close = pl.col("close").shift(1).over("instrument_id")
    with_pct = merged.with_columns(
        prev_close.alias("pre_close"),
        pl.when(
            pl.col("close").is_not_null()
            & prev_close.is_not_null()
            & (prev_close > 0.0)
        )
        .then((pl.col("close") - prev_close) / prev_close)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("change_rate"),
    ).filter((pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date))
    if with_pct.is_empty():
        return empty_lake_frame(dataset_key)
    with_avail = _attach_available_date_next_open(
        with_pct, date_col="trade_date", reference_store=reference_store
    )
    cols = [
        "instrument_id",
        "trade_date",
        "available_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
    ]
    if include_volume_amount:
        cols.extend(["volume", "amount"])
    cols.append("change_rate")
    return with_avail.select(cols)


def fetch_fx_bar_daily_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort | None = None,
    start_date: date,
    end_date: date,
    fx_codes: Sequence[str] = CORE_FX_CODES,
) -> pl.DataFrame:
    """Fetch FX currency pairs into canonical ``fx_bar_daily``."""
    return _fetch_fxcm_daily_bars(
        client=client,
        reference_store=reference_store,
        raw_codes=fx_codes,
        asset_class="fx",
        dataset_key="fx_bar_daily",
        date_range=(start_date, end_date),
    )


def fetch_commodity_spot_bar_daily_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort | None = None,
    start_date: date,
    end_date: date,
    commodity_codes: Sequence[str] = CORE_COMMODITY_CODES,
) -> pl.DataFrame:
    """Fetch spot precious metals into canonical ``commodity_spot_bar_daily``."""
    return _fetch_fxcm_daily_bars(
        client=client,
        reference_store=reference_store,
        raw_codes=commodity_codes,
        asset_class="commodity",
        dataset_key="commodity_spot_bar_daily",
        date_range=(start_date, end_date),
    )
