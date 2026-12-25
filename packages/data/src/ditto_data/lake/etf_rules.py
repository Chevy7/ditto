"""Polars batch wrapper over ``ditto_kernel.etf_taxonomy`` for ``etf_basic``."""

from __future__ import annotations

import polars as pl
from ditto_kernel.etf_taxonomy import classify_etf_record, is_lof_instrument

__all__ = [
    "classify_etf_rules",
]


def classify_etf_rules(etf_basic: pl.DataFrame) -> pl.DataFrame:
    """Filter LOFs and add etf_category, settlement_cycle, price_limit_rate & lag."""
    if etf_basic.is_empty():
        return etf_basic.with_columns(
            pl.lit(None, dtype=pl.String).alias("etf_category"),
            pl.lit(None, dtype=pl.Int64).alias("settlement_cycle"),
            pl.lit(None, dtype=pl.Float64).alias("price_limit_rate"),
            pl.lit(None, dtype=pl.Int64).alias("nav_lag_days"),
        )

    cols = set(etf_basic.columns)
    has_fund_type = "fund_type" in cols
    has_index_name = "index_name" in cols
    has_etf_type = "etf_type" in cols
    has_index_code = "index_code" in cols
    pub_col = (
        "index_publisher"
        if "index_publisher" in cols
        else ("pub_party_name" if "pub_party_name" in cols else None)
    )

    keep_mask: list[bool] = []
    categories: list[str] = []
    cycles: list[int] = []
    limits: list[float] = []
    lags: list[int] = []
    for row in etf_basic.to_dicts():
        code = str(
            row.get("ticker") or row.get("vendor_code") or row.get("ts_code") or ""
        )
        name = str(row.get("name") or "")
        fund_type = (
            str(row["fund_type"]) if has_fund_type and row.get("fund_type") else None
        )
        index_name = (
            str(row["index_name"]) if has_index_name and row.get("index_name") else None
        )
        etf_type = (
            str(row["etf_type"]) if has_etf_type and row.get("etf_type") else None
        )
        index_code = (
            str(row["index_code"]) if has_index_code and row.get("index_code") else None
        )
        index_publisher = (
            str(row[pub_col]) if pub_col is not None and row.get(pub_col) else None
        )
        if is_lof_instrument(ticker=code, name=name, fund_type=fund_type):
            keep_mask.append(False)
            continue
        classified = classify_etf_record(
            ticker=code,
            name=name,
            index_name=index_name,
            etf_type=etf_type,
            index_code=index_code,
            index_publisher=index_publisher,
        )
        keep_mask.append(True)
        categories.append(classified.etf_category)
        cycles.append(classified.settlement_cycle)
        limits.append(classified.price_limit_rate)
        lags.append(classified.nav_lag_days)

    if not categories:
        return etf_basic.head(0).with_columns(
            pl.lit(None, dtype=pl.String).alias("etf_category"),
            pl.lit(None, dtype=pl.Int64).alias("settlement_cycle"),
            pl.lit(None, dtype=pl.Float64).alias("price_limit_rate"),
            pl.lit(None, dtype=pl.Int64).alias("nav_lag_days"),
        )

    return etf_basic.filter(pl.Series(keep_mask)).with_columns(
        pl.Series("etf_category", categories, dtype=pl.String),
        pl.Series("settlement_cycle", cycles, dtype=pl.Int64),
        pl.Series("price_limit_rate", limits, dtype=pl.Float64),
        pl.Series("nav_lag_days", lags, dtype=pl.Int64),
    )
