"""Keep one row per financial disclosure, knowable the day after its announcement."""

from datetime import date

import polars as pl
from ditto_data.services.financial_statement_evidence import consolidated_statement_rows

from ditto_application.exceptions import AppBuilderError

FINANCIAL_DISCLOSURE_COLUMN = "source_disclosure_date"


def resolve_financial_versions(frame: pl.DataFrame, cutoff: date) -> pl.DataFrame:
    """Let the latest observed value of a disclosure cover earlier ones (ADR 0020)."""
    frame = consolidated_statement_rows(frame)
    disclosure_key = ["source_ticker", "report_date", "knowledge_date"]
    receipt = "_observed_at"
    provenance = (
        "source_report_type",
        "source_report_conflict",
        "source_report_ambiguous",
    )
    payload_columns = [
        name
        for name in frame.columns
        if name not in {receipt, "source_snapshot_id", "effective_from", *provenance}
    ]
    consumable = (
        frame.filter(~pl.col("source_report_ambiguous").fill_null(False))
        if "source_report_ambiguous" in frame.columns
        else frame
    )
    distinct = consumable.sort(receipt, "source_snapshot_id").unique(
        subset=[*payload_columns, receipt], keep="first", maintain_order=True
    )
    if distinct.select(
        pl.struct(*disclosure_key, receipt).is_duplicated().any()
    ).item():
        raise AppBuilderError(
            "financial disclosure has conflicting values at one receipt time"
        )
    return (
        distinct.unique(disclosure_key, keep="last", maintain_order=True)
        .with_columns(
            pl.col("knowledge_date").alias(FINANCIAL_DISCLOSURE_COLUMN),
            pl.col("knowledge_date").dt.offset_by("1d").alias("knowledge_date"),
        )
        .filter(pl.col("knowledge_date") <= cutoff)
        .drop(receipt, *provenance, strict=False)
        .sort("source_ticker", "report_date", FINANCIAL_DISCLOSURE_COLUMN)
    )
