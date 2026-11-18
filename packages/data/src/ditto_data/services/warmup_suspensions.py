"""Issuer-disclosed suspensions admitted solely for missing 2013 lookback quotes."""

from collections.abc import Mapping
from datetime import date, datetime
from importlib.resources import files
from io import BytesIO

import polars as pl

_REVIEWED_YEAR = 2013


def visible_warmup_notices(frozen_at: datetime) -> pl.DataFrame:
    """Read the 2013 filings received by this freeze cutoff."""
    resource = files("ditto_data.services").joinpath("warmup_suspensions_2013.json")
    return pl.read_json(BytesIO(resource.read_bytes())).filter(
        pl.col("observed_at").str.to_datetime(time_zone="UTC") <= frozen_at
    )


def disclosed_warmup_suspensions(
    missing: pl.DataFrame,
    status: pl.LazyFrame,
    tickers: Mapping[str, int],
    *,
    execution_start: date,
    frozen_at: datetime,
) -> pl.DataFrame:
    """Return the exact reviewed no-quote dates and both sides of each ruling."""
    keys = ["instrument_id", "trade_date"]
    candidates = missing.filter(
        (pl.col("trade_date").dt.year() == _REVIEWED_YEAR)
        & (pl.col("trade_date") < execution_start)
    )
    if candidates.is_empty():
        return candidates
    notices = (
        visible_warmup_notices(frozen_at)
        .explode("trade_date")
        .with_columns(
            pl.col(
                "trade_date", "knowledge_date", "suspension_known_from"
            ).str.to_date()
        )
        .filter(
            pl.col("knowledge_date") < pl.col("trade_date"),
            pl.col("suspension_known_from") <= pl.col("trade_date"),
            pl.col("source_ticker").replace_strict(
                tickers, default=None, return_dtype=pl.Int64
            )
            == pl.col("instrument_id"),
        )
    )
    selected = notices.join(candidates, on=keys, how="semi")
    if selected.is_empty():
        return selected
    vendor = status.select(
        *keys,
        pl.lit(True).alias("_has_vendor_row"),
        pl.col("source_ticker").alias("vendor_source_ticker"),
        pl.col("is_suspended").alias("vendor_is_suspended"),
        pl.col("is_st").alias("vendor_is_st"),
        pl.col("list_status").alias("vendor_list_status"),
        pl.col("source_snapshot_id").alias("vendor_status_snapshot_id"),
    ).join(selected.lazy().select(keys), on=keys, how="semi")
    return (
        selected.lazy()
        .join(vendor, on=keys, how="left", validate="1:1")
        .filter(
            pl.col("_has_vendor_row").is_null()
            | (
                ~pl.col("vendor_is_suspended")
                & (pl.col("vendor_status_snapshot_id").str.strip_chars() != "")
            )
        )
        .with_columns(
            pl.col("_has_vendor_row").fill_null(False).alias("vendor_status_conflict")
        )
        .drop("_has_vendor_row")
        .with_columns(
            pl.concat_str(
                pl.lit("cninfo:issuer-disclosure:sha256:"), "notice_sha256"
            ).alias("source_snapshot_id")
        )
        .collect()
    )
