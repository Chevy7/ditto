"""Point-in-time financial statement selection from retained source receipts."""

from datetime import UTC, date, datetime

import polars as pl
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import report_period_gaps_for_snapshot
from ditto_data.services.financial_statement_evidence import (
    verify_statement_publications,
)
from ditto_data.services.fundamental_store import statement_query_columns
from ditto_data.services.metadata.instrument import InstrumentService

from ditto_application.exceptions import AppBuilderError, AppQueryError
from ditto_application.financial_versions import (
    FINANCIAL_DISCLOSURE_COLUMN,
    resolve_financial_versions,
)


def read_financial_history(
    reader: SnapshotReadService,
    instruments: InstrumentService,
    dataset: str,
    instrument_id: int,
    as_of_date: date,
) -> pl.DataFrame | None:
    """Use completed statement receipts for the workbench's instrument history."""
    source = "tushare"
    freeze = datetime.now(UTC)
    codes = {
        ticker
        for ticker, _, _ in instruments.get_ticker_aliases(
            [instrument_id], source=source
        )
    }
    if not codes:
        return None
    candidates = [
        snapshot
        for snapshot in reader.list_snapshots(dataset_id=dataset)
        if snapshot.payload_retained
        and snapshot.row_count
        and not report_period_gaps_for_snapshot(snapshot.snapshot_id)
        and (snapshot.market_wide or not codes.isdisjoint(snapshot.source_ticker_scope))
        and snapshot.created_at <= freeze
    ]
    completed = reader.completed_ids(candidates, freeze)
    parts: list[pl.DataFrame] = []
    anchor = pl.col("knowledge_date").cast(pl.Date)
    report = pl.col("report_date").cast(pl.Date)
    scope = pl.col("source_ticker").is_in(sorted(codes)) & anchor.is_between(
        report, as_of_date
    )
    seen: dict[tuple[str | None, str | None, int], pl.DataFrame] = {}
    for snapshot in candidates:
        if snapshot.snapshot_id not in completed:
            continue
        key = snapshot.payload_uri, snapshot.schema_fingerprint, snapshot.row_count
        try:
            frame = seen.get(key)
            if frame is None:
                frame = reader.read(
                    snapshot.snapshot_id, completed_before=freeze, row_filter=scope
                ).frame
                seen[key] = frame
            if frame.is_empty():
                continue
            frame = verify_statement_publications(
                reader, snapshot, frame, cutoff=freeze
            )
        except (ValueError, OSError, pl.exceptions.PolarsError) as exc:
            raise AppQueryError(
                f"{dataset} retained receipt {snapshot.snapshot_id}: {exc}"
            ) from exc
        observations = [
            observed
            for observed in (snapshot.observations or (snapshot.created_at,))
            if observed <= freeze
        ]
        parts.append(
            frame.with_columns(
                anchor.alias("knowledge_date"),
                report.alias("report_date"),
                pl.lit(snapshot.source).alias("source"),
                pl.lit(snapshot.snapshot_id).alias("source_snapshot_id"),
                pl.lit(observations).alias("_observed_at"),
            ).explode("_observed_at")
        )
    if not parts:
        return None
    combined = pl.concat(parts, how="diagonal_relaxed")
    days = sorted({day.isoformat() for day in combined["knowledge_date"]})
    tickers = instruments.get_source_tickers(
        instrument_id, source=source, asofs=days, cutoff=freeze.isoformat()
    )
    combined = combined.filter(
        pl.col("source_ticker")
        == anchor.cast(pl.String).replace_strict(tickers, default=None)
    )
    if combined.is_empty():
        return None
    try:
        versions = pl.concat(
            [
                resolve_financial_versions(part, as_of_date, receipt_lag_days=0)
                for part in combined.partition_by("source")
            ],
            how="diagonal_relaxed",
        )
    except AppBuilderError as exc:
        raise AppQueryError(str(exc)) from exc
    return (
        versions.sort(
            "report_date",
            FINANCIAL_DISCLOSURE_COLUMN,
            pl.col("source").is_in(["cninfo", "neeq", "sse"]),
            "knowledge_date",
            "source_snapshot_id",
            descending=True,
        )
        .unique("report_date", keep="first", maintain_order=True)
        .with_columns(
            pl.lit(instrument_id).alias("instrument_id"),
            pl.col("knowledge_date").alias("effective_from"),
            pl.col(FINANCIAL_DISCLOSURE_COLUMN).alias("knowledge_date"),
            pl.lit(None, dtype=pl.Date).alias("effective_to"),
        )
        .select(statement_query_columns(dataset))
    )
