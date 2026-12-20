"""Cross-market FX and commodity daily bar fetchers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl

from ditto_data.ingestion.fetchers._common import (
    _date_expr,
    _opt_float,
    _query_range_with_bisection,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "CORE_COMMODITY_CODES",
    "CORE_FX_CODES",
    "fetch_macro_fx_commodity_range",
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


def fetch_macro_fx_commodity_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    fx_codes: Sequence[str] = CORE_FX_CODES,
    commodity_codes: Sequence[str] = CORE_COMMODITY_CODES,
) -> pl.DataFrame:
    """Fetch FX pairs and metal proxies via ``fx_daily`` with ``change_rate``."""
    fetch_start = start_date - timedelta(days=_FX_PCT_CHANGE_WARMUP_DAYS)
    symbol_specs: list[tuple[str, str]] = [
        *((code, "fx") for code in fx_codes),
        *((code, "commodity") for code in commodity_codes),
    ]
    parts: list[pl.DataFrame] = []
    for raw_code, category in symbol_specs:
        raw = _query_range_with_bisection(
            client,
            "fx_daily",
            "ts_code,trade_date,bid_close",
            start_date=fetch_start,
            end_date=end_date,
            extra_params={"ts_code": raw_code},
            propagate_permission=True,
        )
        if raw.is_empty() or "trade_date" not in raw.columns:
            continue
        close_col = "bid_close" if "bid_close" in raw.columns else "close"
        clean_symbol = raw_code.split(".", maxsplit=1)[0].upper()
        parts.append(
            raw.select(
                pl.lit(clean_symbol, dtype=pl.String).alias("symbol"),
                _date_expr("trade_date").alias("trade_date"),
                pl.lit(category, dtype=pl.String).alias("category"),
                _opt_float(raw, close_col).alias("close"),
            ).drop_nulls(subset=["symbol", "trade_date"])
        )

    if not parts:
        return empty_lake_frame("mkt_fx_commodity_bars_daily")

    merged = (
        pl.concat(parts, how="diagonal_relaxed")
        .unique(subset=["symbol", "trade_date"], keep="last")
        .sort(["symbol", "trade_date"])
    )
    prev_close = pl.col("close").shift(1).over("symbol")
    with_pct = merged.with_columns(
        pl.when(
            pl.col("close").is_not_null()
            & prev_close.is_not_null()
            & (prev_close > 0.0)
        )
        .then((pl.col("close") - prev_close) / prev_close)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("change_rate"),
        pl.lit("tushare_fxcm", dtype=pl.String).alias("source"),
    )
    return with_pct.filter(
        (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date)
    ).select("symbol", "trade_date", "category", "close", "change_rate", "source")
