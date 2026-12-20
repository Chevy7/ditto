"""Read PIT-visible ETF listings from ``ReferenceReaderPort`` under QueryClock."""

from __future__ import annotations

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock

__all__ = ["read_etf_listings"]

_ETF_LISTING_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "instrument_id": pl.Int64,
    "ts_code": pl.String,
    "ticker": pl.String,
    "name": pl.String,
    "asset_class": pl.String,
    "exchange": pl.String,
    "list_date": pl.Date,
    "delist_date": pl.Date,
    "is_active": pl.Boolean,
    "etf_category": pl.String,
    "settlement_cycle": pl.Int64,
    "limit_pct": pl.Float64,
    "nav_lag_days": pl.Int64,
    "data_version_id": pl.String,
}


def read_etf_listings(
    lake_market: LakeMarketReader,
    *,
    clock: QueryClock,
) -> pl.DataFrame:
    """
    Select ETF listings visible at ``clock.as_of_date``.

    Filters ``instrument_master`` rows with ``asset_class == "etf"`` by
    ``list_date <= clock.as_of_date`` and active listing status at ``clock``.
    """
    as_of = clock.as_of_date
    rows = lake_market.reference_store.list_instruments(asset_class="etf")
    version_id = lake_market.version_id("etf_bars_nav_daily")
    records = [
        {
            "instrument_id": row.instrument_id,
            "ts_code": row.ts_code,
            "ticker": row.ticker,
            "name": row.name,
            "asset_class": row.asset_class,
            "exchange": row.exchange,
            "list_date": row.list_date,
            "delist_date": row.delist_date,
            "is_active": row.delist_date is None or row.delist_date > as_of,
            "etf_category": row.etf_category,
            "settlement_cycle": row.settlement_cycle,
            "limit_pct": row.price_limit_rate,
            "nav_lag_days": row.nav_lag_days,
            "data_version_id": version_id,
        }
        for row in rows
        if row.list_date is not None
        and row.list_date <= as_of
        and (row.delist_date is None or row.delist_date > as_of)
    ]
    if not records:
        return pl.DataFrame(schema=_ETF_LISTING_SCHEMA)
    return pl.DataFrame(records, schema=_ETF_LISTING_SCHEMA).sort("instrument_id")
