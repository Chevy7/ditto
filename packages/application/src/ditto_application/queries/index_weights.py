"""Point-in-time index weights from Tier 1 Parquet Lake under QueryClock."""

from __future__ import annotations

from datetime import date

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError

__all__ = [
    "read_index_weight_observations",
    "visible_index_weight_basket",
]


def read_index_weight_observations(
    lake_market: LakeMarketReader,
    index_id: str,
    clock: QueryClock,
    *,
    start: date | None = None,
) -> pl.DataFrame:
    """
    Read PIT-visible index weight observations for one index.

    ``LakeQueryService`` enforces ``PRE_OPEN(next_trading_day(obs_date))``
    visibility for ``idx_constituent_weights_monthly``.
    """
    frame = lake_market.query_dataset(
        "idx_constituent_weights_monthly",
        clock=clock,
        start=start,
        end=clock.as_of_date,
    )
    if frame.is_empty():
        return frame.with_columns(
            pl.lit(lake_market.version_id("idx_constituent_weights_monthly")).alias(
                "data_version_id"
            )
        )
    filtered = frame.filter(pl.col("index_code") == index_id)
    version_id = lake_market.version_id("idx_constituent_weights_monthly")
    return filtered.with_columns(
        pl.col("index_code").alias("index_id"),
        pl.col("obs_date").alias("trade_date"),
        pl.col("ticker").alias("source_ticker"),
        pl.lit(version_id).alias("data_version_id"),
    )


def visible_index_weight_basket(
    observations: pl.DataFrame,
    clock: QueryClock | date,
    *,
    allow_external_sse_members: bool = False,
) -> pl.DataFrame:
    """Select the single latest complete visible basket at ``clock``."""
    as_of = clock.as_of_date if isinstance(clock, QueryClock) else clock
    if observations.is_empty():
        return observations
    date_col = "obs_date" if "obs_date" in observations.columns else "trade_date"
    eligible = observations.filter(pl.col(date_col) <= as_of)
    if eligible.is_empty():
        return eligible
    latest = eligible.filter(pl.col(date_col) == pl.col(date_col).max())
    if latest["instrument_id"].null_count():
        unbound = latest.filter(pl.col("instrument_id").is_null())
        # Cash A-share registry excludes Shanghai B shares, which remain in SSE weights.
        if allow_external_sse_members:
            ticker_col = (
                "ticker"
                if "ticker" in unbound.columns
                else ("ts_code" if "ts_code" in unbound.columns else "source_ticker")
            )
            if ticker_col in unbound.columns:
                unbound = unbound.filter(
                    ~(
                        pl.col(ticker_col)
                        .str.contains(r"^900\d{3}\.SH$")
                        .fill_null(False)
                    )
                )
        if unbound.height:
            raise AppQueryError(
                "index weight basket has unverified constituent identities"
            )
    return latest.sort("instrument_id")
