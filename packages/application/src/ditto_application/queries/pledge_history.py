"""Read PIT-visible share pledge history from Tier 1 Lake under QueryClock."""

from __future__ import annotations

import polars as pl
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.lake_market import LakeMarketReader

__all__ = ["read_pledge_history"]


def read_pledge_history(
    lake_market: LakeMarketReader,
    instrument_id: int,
    clock: QueryClock,
) -> pl.DataFrame:
    """
    Read PIT-visible pledge ratio records for one instrument at ``clock``.

    Queries ``smart_pledge_margin`` (pledge rows, ``record_type != "margin"``).
    ``LakeQueryService`` enforces business-time event announcement visibility.
    """
    try:
        rows = lake_market.query_dataset(
            "smart_pledge_margin",
            clock=clock,
            instrument_ids=[instrument_id],
        )
    except (KeyError, ValueError, OSError, pl.exceptions.PolarsError) as exc:
        raise AppQueryError(f"pledge ratio lake query failed: {exc}") from exc

    if rows.is_empty():
        return rows

    pledge_rows = rows.filter(pl.col("record_type") != "margin")
    if pledge_rows.is_empty():
        return pledge_rows

    version_id = lake_market.version_id("smart_pledge_margin")
    return (
        pledge_rows.sort("trade_date", descending=True)
        .unique("trade_date", keep="first")
        .with_columns(
            pl.col("trade_date").alias("report_date"),
            pl.col("trade_date").alias("effective_from"),
            pl.lit(None, dtype=pl.Date).alias("effective_to"),
            pl.col("trade_date").cast(pl.Datetime("us", "UTC")).alias("observed_at"),
            pl.col("trade_date").cast(pl.Datetime("us", "UTC")).alias("available_at"),
            pl.lit(version_id).alias("source_snapshot_id"),
            pl.lit(version_id).alias("data_version_id"),
        )
        .sort("report_date", descending=True)
    )
