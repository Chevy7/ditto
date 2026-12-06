"""Select a financial disclosure at its qualified availability date."""

from datetime import date

import polars as pl
from ditto_data.catalog.dataset_spec import TUSHARE_DATED_CONSOLIDATED_REPORT_TYPES
from ditto_data.catalog.source_snapshot import ISSUER_PUBLICATION_VERIFIED
from ditto_data.services.financial_statement_evidence import consolidated_statement_rows

from ditto_application.exceptions import AppBuilderError

FINANCIAL_DISCLOSURE_COLUMN = "source_disclosure_date"


def resolve_financial_versions(
    frame: pl.DataFrame, cutoff: date, *, receipt_lag_days: int = 1
) -> pl.DataFrame:
    """Bind each version to its dated publication or actual observation."""
    frame = consolidated_statement_rows(frame)
    disclosure_key = ["source_ticker", "report_date", "knowledge_date"]
    receipt = "_observed_at"
    provenance = "source_report_type"
    conflict = "source_report_conflict"
    ambiguous = "source_report_ambiguous"
    payload_columns = [
        name
        for name in frame.columns
        if name
        not in {
            receipt,
            "source_snapshot_id",
            provenance,
            conflict,
            ambiguous,
            "effective_from",
        }
    ]
    consumable = (
        frame.filter(~pl.col(ambiguous).fill_null(False))
        if ambiguous in frame.columns
        else frame
    )
    versions = consumable.sort(receipt, "source_snapshot_id").unique(
        subset=[*payload_columns, receipt], keep="first", maintain_order=True
    )

    if versions.select(
        pl.struct(*disclosure_key, receipt).is_duplicated().any()
    ).item():
        raise AppBuilderError(
            "financial disclosure has conflicting values at one receipt time"
        )

    values = pl.struct(payload_columns)
    versions = versions.filter(values.ne_missing(values.shift(1).over(disclosure_key)))
    observed_day = (
        pl.col(receipt)
        .dt.convert_time_zone("Asia/Shanghai")
        .dt.date()
        .dt.offset_by(f"{receipt_lag_days}d")
    )
    available = pl.max_horizontal("knowledge_date", observed_day)
    if provenance in frame.columns or ISSUER_PUBLICATION_VERIFIED in frame.columns:
        issuer = _optional_marker(frame, ISSUER_PUBLICATION_VERIFIED)
        typed = (
            (pl.col("source") == "tushare")
            & pl.col(provenance).is_in(TUSHARE_DATED_CONSOLIDATED_REPORT_TYPES)
            if provenance in frame.columns
            else pl.lit(False)
        )
        unambiguous = (values.n_unique().over(disclosure_key) == 1) & ~_optional_marker(
            frame, conflict
        ).any().over(disclosure_key)
        published_on = pl.col("knowledge_date").dt.offset_by("1d")
        dates = (
            pl.when(issuer)
            .then(pl.col("knowledge_date").dt.offset_by(f"{receipt_lag_days}d"))
            .otherwise(published_on)
        )
        publications = (
            frame.with_columns(
                unambiguous.alias("_unambiguous_disclosure"),
                (issuer | typed).alias("_dated_publication"),
                dates.alias("_publication_available_on"),
            )
            .filter(
                pl.col("_dated_publication")
                & (pl.col("report_date") <= pl.col("knowledge_date"))
                & pl.col("_unambiguous_disclosure")
            )
            .sort(receipt, "source_snapshot_id")
            .unique(disclosure_key, keep="first")
            .select(
                *disclosure_key,
                "_publication_available_on",
                pl.col("source_snapshot_id").alias("_publication_snapshot_id"),
            )
        )
        versions = versions.join(
            publications, on=disclosure_key, how="left"
        ).with_columns(
            pl.coalesce("_publication_snapshot_id", "source_snapshot_id").alias(
                "source_snapshot_id"
            )
        )
        available = pl.coalesce(pl.col("_publication_available_on"), available)

    return (
        versions.with_columns(
            pl.col("knowledge_date").alias(FINANCIAL_DISCLOSURE_COLUMN),
            available.alias("knowledge_date"),
        )
        .filter(pl.col("knowledge_date") <= cutoff)
        .unique(
            subset=[
                "source_ticker",
                "report_date",
                FINANCIAL_DISCLOSURE_COLUMN,
                "knowledge_date",
            ],
            keep="last",
            maintain_order=True,
        )
        .drop(
            receipt,
            "_publication_snapshot_id",
            "_publication_available_on",
            provenance,
            conflict,
            ambiguous,
            ISSUER_PUBLICATION_VERIFIED,
            strict=False,
        )
        .sort(
            "source_ticker",
            "report_date",
            FINANCIAL_DISCLOSURE_COLUMN,
            "knowledge_date",
        )
    )


def _optional_marker(frame: pl.DataFrame, name: str) -> pl.Expr:
    return pl.col(name).fill_null(False) if name in frame.columns else pl.lit(False)
