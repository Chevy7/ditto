"""Bind dated financial statement amounts to the original source response."""

from base64 import b64decode
from datetime import datetime
from hashlib import sha256
from typing import cast

import polars as pl

from ditto_data.catalog.dataset_spec import (
    TUSHARE_CONSOLIDATED_REPORT_TYPES,
    TUSHARE_DATED_CONSOLIDATED_REPORT_TYPES,
)
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_snapshot import (
    ISSUER_PUBLICATION_VERIFIED,
    ProviderSnapshot,
)
from ditto_data.sources.tushare.adapters.fundamental import statement_publication_rows


def consolidated_statement_rows(frame: pl.DataFrame) -> pl.DataFrame:
    """Exclude known non-consolidated amounts from the consolidated projection."""
    if "source_report_type" not in frame.columns:
        return frame
    return frame.filter(
        pl.col("source_report_type")
        .is_in(TUSHARE_CONSOLIDATED_REPORT_TYPES)
        .fill_null(True)
    )


def _mark_issuer_publications(
    reader: SnapshotReadService,
    snapshot: ProviderSnapshot,
    frame: pl.DataFrame,
    *,
    cutoff: datetime,
) -> pl.DataFrame:
    """Preserve accepted direct filings with the actual publication anchor."""
    if "source_publication_date" not in frame.columns:
        return frame
    dated = frame.filter(pl.col("knowledge_date") == pl.col("source_publication_date"))
    if dated.is_empty():
        return frame
    verified = pl.lit(False)
    for record, body in reader.linked_source_pages(snapshot.snapshot_id, cutoff=cutoff):
        parameters = record.get("request_parameters")
        if (
            record.get("source") != snapshot.source
            or record.get("api_name") != "issuer_filing"
            or not isinstance(parameters, dict)
        ):
            continue
        ticker = cast(dict[str, object], parameters).get("source_ticker")
        publication = body.get("source_publication_date")
        content = body.get("content")
        digest = body.get("source_sha256")
        if not all(
            isinstance(value, str) for value in (ticker, publication, content, digest)
        ):
            continue
        if sha256(b64decode(cast(str, content), validate=True)).hexdigest() != cast(
            str, digest
        ).removeprefix("sha256:"):
            continue
        verified |= (
            (pl.col("source_ticker") == ticker)
            & (pl.col("knowledge_date").cast(pl.String) == publication)
            & (pl.col("source_publication_date").cast(pl.String) == publication)
        )
    return frame.with_columns(verified.alias(ISSUER_PUBLICATION_VERIFIED))


def verify_statement_publications(
    reader: SnapshotReadService,
    snapshot: ProviderSnapshot,
    frame: pl.DataFrame,
    *,
    cutoff: datetime,
) -> pl.DataFrame:
    """Require the consolidated scope and linked raw pages for dated amounts."""
    frame = consolidated_statement_rows(frame)
    if snapshot.source in {"cninfo", "neeq", "sse"}:
        return _mark_issuer_publications(reader, snapshot, frame, cutoff=cutoff)
    kind = "source_report_type"
    if kind not in frame.columns:
        return frame
    indexed = frame.with_row_index("_statement_row")
    pending = indexed.filter(
        pl.col(kind).is_in(TUSHARE_DATED_CONSOLIDATED_REPORT_TYPES)
    )
    if pending.is_empty():
        return frame
    for record, body in reader.linked_source_pages(snapshot.snapshot_id, cutoff=cutoff):
        try:
            proof = statement_publication_rows(snapshot.dataset_id, record, body)
        except (ValueError, pl.exceptions.PolarsError):
            continue
        columns = proof.columns
        if not proof.is_empty() and set(columns) <= set(pending.columns):
            pending = pending.with_columns(
                pl.col(name).cast(proof.schema[name])
                for name in columns
                if pending.schema[name] == pl.Null
            )
            pending = pending.join(proof, on=columns, how="anti", nulls_equal=True)
            if pending.is_empty():
                break
    return indexed.with_columns(
        pl.when(~pl.col("_statement_row").is_in(pending["_statement_row"].implode()))
        .then(pl.col(kind))
        .alias(kind)
    ).drop("_statement_row")
