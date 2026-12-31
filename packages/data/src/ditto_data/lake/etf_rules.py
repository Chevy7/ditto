"""Polars batch wrapper over ``ditto_kernel.etf_taxonomy`` for ``etf_basic``."""

from __future__ import annotations

from datetime import date

import polars as pl
from ditto_kernel.etf_taxonomy import (
    classify_etf_record,
    evaluate_etf_master_eligibility,
    is_lof_instrument,
)

__all__ = [
    "classify_etf_rules",
]


def _parse_optional_date(raw: object) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    text = str(raw).strip()
    if len(text) == 8 and text.isdigit():
        return date(int(text[:4]), int(text[4:6]), int(text[6:8]))
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def classify_etf_rules(etf_basic: pl.DataFrame) -> pl.DataFrame:
    """Filter non-ETFs and add category, settlement_cycle, price_limit_rate & lag."""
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
    has_exchange = "exchange" in cols
    has_list_date = "list_date" in cols
    has_delist_date = "delist_date" in cols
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
        exchange = (
            str(row["exchange"]) if has_exchange and row.get("exchange") else None
        )
        list_d = _parse_optional_date(row.get("list_date")) if has_list_date else None
        delist_d = (
            _parse_optional_date(row.get("delist_date")) if has_delist_date else None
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
        eligibility = evaluate_etf_master_eligibility(
            ticker=code,
            name=name,
            asset_class="etf",
            exchange=exchange,
            etf_category=classified.etf_category,
            fund_type=fund_type,
            list_date=list_d,
            delist_date=delist_d,
        )
        allowed_reasons = () if has_list_date else ("listing_date_unverified",)
        blocking = [
            r for r in eligibility.exclusion_reasons if r not in allowed_reasons
        ]
        if blocking:
            keep_mask.append(False)
            continue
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
