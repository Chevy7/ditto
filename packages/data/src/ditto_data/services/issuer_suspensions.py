"""Retain contemporaneous issuer evidence for active days missing a stock quote."""

from collections.abc import Mapping
from datetime import datetime
from importlib.resources import files
from io import BytesIO

import polars as pl

from ditto_data.config.data_source import verify_issuer_notice
from ditto_data.services.warmup_suspensions import visible_warmup_notices


def _visible_rules(frozen_at: datetime) -> pl.DataFrame:
    resource = files("ditto_data.services").joinpath("issuer_suspensions.json")
    return (
        pl.read_json(BytesIO(resource.read_bytes()))
        .with_columns(
            pl.col("knowledge_date", "suspended_from", "end_exclusive").str.to_date()
        )
        .filter(
            pl.col("observed_at").str.to_datetime(time_zone="UTC") <= frozen_at,
            pl.col("end_notice_observed_at").str.to_datetime(time_zone="UTC")
            <= frozen_at,
        )
    )


def _rules(tickers: Mapping[str, int], frozen_at: datetime) -> pl.DataFrame:
    return _visible_rules(frozen_at).filter(
        pl.col("source_ticker").replace_strict(
            tickers, default=None, return_dtype=pl.Int64
        )
        == pl.col("instrument_id")
    )


def visible_suspension_records(
    instruments: list[int], frozen_at: datetime
) -> list[str]:
    """Pin effective local evidence for members, including historical ticker aliases."""
    if not instruments:
        return []
    scope = pl.col("instrument_id").is_in(instruments)
    return [
        rules.filter(scope).sort("instrument_id", "notice_sha256").write_json()
        for rules in (_visible_rules(frozen_at), visible_warmup_notices(frozen_at))
    ]


def suspension_end_notices(
    tickers: Mapping[str, int], frozen_at: datetime, notices: set[str]
) -> dict[str, list[str]]:
    """Pin retrospective boundary documents separately from decision-time rows."""
    if not notices:
        return {}
    prefix = "cninfo:issuer-disclosure:sha256:"
    pairs = (
        _rules(tickers, frozen_at)
        .select(
            pl.concat_str(pl.lit(prefix), "notice_sha256").alias("notice"),
            pl.concat_str(pl.lit(prefix), "end_notice_sha256").alias("end_notice"),
        )
        .filter(pl.col("notice").is_in(notices))
        .unique()
        .sort("notice", "end_notice")
    )
    result: dict[str, list[str]] = {}
    for notice, ending in pairs.iter_rows():
        result.setdefault(notice, []).append(ending)
    if result.keys() != notices:
        raise ValueError("missing original boundary for an issuer suspension")
    return result


def _during_halt() -> pl.Expr:
    return (
        (pl.col("trade_date") >= pl.col("suspended_from"))
        & (pl.col("trade_date") < pl.col("end_exclusive"))
        & (pl.col("knowledge_date") < pl.col("trade_date"))
    )


def verify_issuer_status_rows(
    frame: pl.DataFrame | pl.LazyFrame, frozen_at: datetime | None
) -> set[tuple[str, str]]:
    """Authenticate each claimed suspension against its dated issuer originals."""
    column = "status_source_snapshot_id"
    if column not in frame.collect_schema():
        return set()
    prefix = "cninfo:issuer-disclosure:sha256:"
    claims = (
        frame.lazy()
        .filter(
            pl.col(column).cast(pl.String).str.starts_with("cninfo:issuer-disclosure:")
        )
        .select("instrument_id", pl.col("trade_date").cast(pl.Date), column)
        .unique()
        .collect()
    )
    if claims.is_empty():
        return set()
    if frozen_at is None:
        raise ValueError("issuer status requires a frozen source cutoff")
    rules = _visible_rules(frozen_at).with_columns(
        pl.concat_str(pl.lit(prefix), "notice_sha256").alias(column)
    )
    matched = claims.join(rules, on=["instrument_id", column]).filter(_during_halt())
    if claims.join(matched, on=claims.columns, how="anti").height:
        raise ValueError(
            "issuer status is outside its verified security, date or receipt scope"
        )
    pairs = set(
        matched.select("notice_sha256", "end_notice_sha256").unique().iter_rows()
    )
    for digest in {digest for pair in pairs for digest in pair}:
        verify_issuer_notice(digest)
    return {(prefix + opening, prefix + ending) for opening, ending in pairs}


def issuer_quote_conflicts(
    quotes: pl.LazyFrame,
    tickers: Mapping[str, int],
    *,
    frozen_at: datetime,
) -> pl.DataFrame:
    """Find dated quotes that contradict an already announced continuous halt."""
    rules = _rules(tickers, frozen_at)
    if rules.is_empty():
        return pl.DataFrame()
    return (
        quotes.filter(pl.col("instrument_id").is_in(rules["instrument_id"].to_list()))
        .select(
            "instrument_id",
            "source_ticker",
            "trade_date",
            pl.col("source_snapshot_id").alias("quote_snapshot_id"),
        )
        .join(rules.lazy(), on=["instrument_id", "source_ticker"])
        .filter(_during_halt())
        .select(
            "instrument_id",
            "trade_date",
            "source_ticker",
            "quote_snapshot_id",
            "notice_url",
            "notice_sha256",
            "knowledge_date",
            "observed_at",
        )
        .unique()
        .collect()
    )


def reviewed_issuer_halts(
    calendar: pl.LazyFrame,
    status: pl.LazyFrame,
    quotes: pl.LazyFrame,
    tickers: Mapping[str, int],
    *,
    frozen_at: datetime,
) -> pl.DataFrame:
    """A disclosure can establish a halt. Valuation still needs independent facts."""
    rules = _rules(tickers, frozen_at)
    if rules.is_empty():
        return pl.DataFrame()
    keys = ["instrument_id", "trade_date"]
    ids = rules["instrument_id"].unique().to_list()
    # The closing notice bounds the retrospective interval. Never expose its
    # future resumption date to a strategy on a suspended day.
    vendor = status.filter(
        pl.col("instrument_id").is_in(ids),
        pl.col("source_snapshot_id").str.strip_chars() != "",
    ).select(
        *keys,
        "source_ticker",
        pl.col("is_suspended").alias("vendor_is_suspended"),
        pl.col("is_st").alias("vendor_is_st"),
        pl.col("list_status").alias("vendor_list_status"),
        pl.col("source_snapshot_id").alias("vendor_status_snapshot_id"),
    )
    return (
        calendar.filter(pl.col("is_open") == 1)
        .select("trade_date")
        .unique()
        .join(rules.lazy(), how="cross")
        .filter(_during_halt())
        .join(vendor, on=[*keys, "source_ticker"], how="left", validate="1:1")
        .join(
            quotes.filter(pl.col("instrument_id").is_in(ids)).select(keys),
            on=keys,
            how="anti",
        )
        .drop(
            "end_exclusive",
            "end_notice_date",
            "end_notice_url",
            "end_notice_sha256",
            "end_notice_observed_at",
        )
        .with_columns(
            pl.concat_str(
                pl.lit("cninfo:issuer-disclosure:sha256:"), "notice_sha256"
            ).alias("source_snapshot_id")
        )
        .sort(keys)
        .collect()
    )
