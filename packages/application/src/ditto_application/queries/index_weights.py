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
    visibility for ``idx_constituent_weight_monthly``.
    """
    frame = lake_market.query_dataset(
        "idx_constituent_weight_monthly",
        clock=clock,
        start=start,
        end=clock.as_of_date,
    )
    version_id = lake_market.version_id("idx_constituent_weight_monthly")
    if frame.is_empty():
        return frame.with_columns(pl.lit(version_id).alias("data_version_id"))
    idx_iid = lake_market.reference_store.resolve_instrument_id(index_id)
    if "index_instrument_id" in frame.columns:
        if idx_iid is None:
            return frame.head(0).with_columns(
                pl.lit(index_id).alias("index_id"),
                pl.col("obs_date").alias("trade_date"),
                pl.lit("", dtype=pl.String).alias("source_ticker"),
                pl.lit(version_id).alias("data_version_id"),
            )
        filtered = frame.filter(pl.col("index_instrument_id") == idx_iid)
    else:
        filtered = frame.filter(pl.col("index_code") == index_id)
    if filtered.is_empty():
        return filtered.with_columns(
            pl.lit(index_id).alias("index_id"),
            pl.col("obs_date").alias("trade_date"),
            pl.lit("", dtype=pl.String).alias("source_ticker"),
            pl.lit(version_id).alias("data_version_id"),
        )
    if "ticker" in filtered.columns:
        ticker_expr = pl.col("ticker").cast(pl.String)
    else:
        iids = filtered.get_column("instrument_id").drop_nulls().unique().to_list()
        code_map = lake_market.reference_store.get_ts_codes_by_ids(iids)
        ticker_expr = pl.col("instrument_id").replace_strict(
            code_map, default="", return_dtype=pl.String
        )
    return filtered.with_columns(
        pl.lit(index_id).alias("index_id"),
        pl.col("obs_date").alias("trade_date"),
        ticker_expr.alias("source_ticker"),
        ticker_expr.alias("ticker"),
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
