"""Point-in-time selection from published consolidated statement history."""

from datetime import date

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
from ditto_data.services.fundamental_store import statement_query_columns
from ditto_data.services.metadata.instrument import InstrumentService

from ditto_application.exceptions import AppQueryError
from ditto_application.financial_disclosures import FINANCIAL_DISCLOSURE_COLUMN
from ditto_application.published_history import FINANCIAL_STATEMENT_SCOPE


def read_financial_history(
    canonical: CanonicalDataService,
    instruments: InstrumentService,
    dataset: str,
    instrument_id: int,
    as_of_date: date,
) -> pl.DataFrame | None:
    """Bind a single verified publication and resolve the instrument at disclosure."""
    source = "tushare"
    codes = sorted(
        {
            ticker
            for ticker, _, _ in instruments.get_ticker_aliases(
                [instrument_id], source=source
            )
        }
    )
    if not codes:
        return None
    try:
        bound = canonical.bind(scope_key=FINANCIAL_STATEMENT_SCOPE)
        definition = bound.manifest.datasets[dataset]
        if not definition.files_for_window(None, as_of_date):
            return None
        versions = (
            canonical.scan_verified(bound, dataset, CanonicalRead(end=as_of_date))
            .filter(pl.col("source_ticker").is_in(codes))
            .collect()
        )
        canonical.assert_usable(bound.version_id)
    except (KeyError, ValueError, OSError, pl.exceptions.PolarsError) as exc:
        raise AppQueryError(f"{dataset} canonical publication: {exc}") from exc
    if versions.is_empty():
        return None
    anchor = pl.col(FINANCIAL_DISCLOSURE_COLUMN).cast(pl.String)
    days = sorted({day.isoformat() for day in versions[FINANCIAL_DISCLOSURE_COLUMN]})
    tickers = instruments.get_source_tickers(
        instrument_id,
        source=source,
        asofs=days,
        cutoff=bound.manifest.inputs.source_cutoff.isoformat(),
    )
    versions = versions.filter(
        pl.col("source_ticker") == anchor.replace_strict(tickers, default=None)
    )
    if versions.is_empty():
        return None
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
