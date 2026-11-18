"""Adjudicated research-only suspension valuations for the 2026-02-03 vendor gap."""

from datetime import date
from importlib.resources import files
from io import BytesIO

import polars as pl

RESEARCH_VALUATION_DATE = date(2026, 2, 3)
VALUATION_LIMITATION = (
    "受限历史估值使用 2026-02-03 的已核准停牌格的先前已知原生因子。"
    "仅用于历史回放。禁止正式回测、信号、策略晋级及 Paper。"
)
_KEYS = ["instrument_id", "trade_date"]


def research_suspension_factors(
    bars: pl.DataFrame, factors: pl.DataFrame, history: pl.LazyFrame
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Attach estimates only to approved, non-tradable marks with absent native rows."""
    missing = bars.filter(
        (pl.col("trade_date") == RESEARCH_VALUATION_DATE)
        & pl.col("is_valuation_only")
        & pl.col("is_suspended")
        & (pl.col("volume") == 0)
        & (pl.col("amount") == 0)
        & (pl.col("knowledge_date") <= RESEARCH_VALUATION_DATE)
    ).join(factors.select(_KEYS), on=_KEYS, how="anti")
    if missing.is_empty():
        return bars, factors
    resource = files("ditto_data.services").joinpath(
        "suspension_valuation_20260203.json"
    )
    rules = pl.read_json(BytesIO(resource.read_bytes())).with_columns(
        pl.col("valuation_date", "disclosure_date").str.to_date()
    )
    approved = missing.join(
        rules.filter(pl.col("disclosure_date") <= RESEARCH_VALUATION_DATE),
        on=["instrument_id", "source_ticker", "valuation_date"],
        validate="1:1",
    ).filter(
        (pl.col("source_snapshot_id") == pl.col("quote_source"))
        & (pl.col("status_source_snapshot_id") == pl.col("status_source"))
    )
    if approved.is_empty():
        return bars, factors
    prior = history.filter(
        pl.col("instrument_id").is_in(approved["instrument_id"].to_list()),
        pl.col("trade_date") < RESEARCH_VALUATION_DATE,
        pl.col("knowledge_date") <= RESEARCH_VALUATION_DATE,
        pl.col("adj_factor").is_finite() & (pl.col("adj_factor") > 0),
    ).select("instrument_id", "trade_date", "adj_factor", "source_snapshot_id")
    last_session = prior.filter(pl.col("trade_date") == date(2026, 2, 2)).select(
        "instrument_id",
        "adj_factor",
        pl.col("source_snapshot_id").alias("prior_factor_source"),
    )
    trade_anchor = prior.select(
        "instrument_id",
        "adj_factor",
        pl.col("trade_date").alias("valuation_date"),
        pl.col("source_snapshot_id").alias("valuation_trade_factor_source"),
    )
    proved = (
        approved.lazy()
        .join(last_session, on=["instrument_id", "prior_factor_source"], validate="1:1")
        .join(
            trade_anchor,
            on=["instrument_id", "valuation_date", "adj_factor"],
            validate="1:1",
        )
        .collect()
    )
    if proved.is_empty():
        return bars, factors
    lineage = proved.select(
        *_KEYS,
        "prior_factor_source",
        pl.col("adj_factor").alias("valuation_prior_native_factor"),
        "valuation_trade_factor_source",
        pl.col("notice_sha256").alias("valuation_notice_sha256"),
    )
    estimates = proved.select(
        *_KEYS,
        "adj_factor",
        pl.concat_str(pl.lit("derived:suspension-valuation:"), "notice_sha256").alias(
            "source_snapshot_id"
        ),
    )
    return (
        bars.join(lineage, on=_KEYS, how="left", validate="1:1"),
        pl.concat([factors.select(estimates.columns), estimates]),
    )
