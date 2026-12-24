"""Read PIT-visible financial indicators from ``fin_metric_vintages``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppErrorCategory, AppQueryError

__all__ = ["financial_indicators_as_of"]


def financial_indicators_as_of(
    lake_market: LakeMarketReader,
    *,
    clock: QueryClock,
    instrument_ids: Sequence[int] | None = None,
    start: date | None = None,
    end: date | None = None,
) -> pl.DataFrame:
    """
    Read each report period's latest PIT-visible TTM/single-quarter indicators.

    ``LakeQueryService`` enforces ``POST_CLOSE(first_ann_date)`` (with non-trading
    disclosure days rolled to ``PRE_OPEN(next_trading_day)``).
    """
    rows = lake_market.query_dataset(
        "fin_metric_vintages",
        clock=clock,
        start=start,
        end=end,
        instrument_ids=instrument_ids,
    )
    if rows.is_empty():
        raise AppQueryError(
            "financial indicators have no disclosure known at this cutoff",
            category=AppErrorCategory.BAD_REQUEST,
        )
    anchor_expr = pl.coalesce(["available_date", "first_ann_date", "ann_date"])
    version_id = lake_market.version_id("fin_metric_vintages")
    latest = (
        rows.with_columns(
            anchor_expr.alias("knowledge_date"),
            pl.col("period_end_date").alias("report_date"),
        )
        .sort("knowledge_date", descending=True)
        .unique(subset=("instrument_id", "period_end_date"), keep="first")
        .with_columns(pl.lit(version_id).alias("data_version_id"))
        .sort(["instrument_id", "period_end_date"])
    )
    return latest
