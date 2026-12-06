"""Read each pledge report as it was known at the requested Shanghai cutoff."""

from datetime import UTC, date, datetime, time, timedelta
from sqlite3 import Error as SQLiteError
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead
from ditto_data.services.metadata.instrument import InstrumentService

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import PLEDGE_RATIO_DATASET


def read_pledge_history(
    canonical: CanonicalDataService,
    instruments: InstrumentService,
    instrument_id: int,
    as_of_date: date,
) -> pl.DataFrame:
    """Select one latest visible revision per report period."""
    source = "tushare"
    before = datetime.combine(
        as_of_date + timedelta(days=1), time.min, ZoneInfo("Asia/Shanghai")
    ).astimezone(UTC)
    try:
        codes = {
            ticker
            for ticker, _, _ in instruments.get_ticker_aliases(
                [instrument_id], source=source
            )
        }
        if not codes:
            return pl.DataFrame()
        publication = canonical.bind(scope_key=PLEDGE_RATIO_DATASET)
        definition = publication.manifest.datasets[PLEDGE_RATIO_DATASET]
        if not definition.files_for_window(None, as_of_date):
            return pl.DataFrame()
        rows = (
            canonical.scan_verified(
                publication, PLEDGE_RATIO_DATASET, CanonicalRead(end=as_of_date)
            )
            .filter(
                pl.col("source_ticker").is_in(codes), pl.col("available_at") < before
            )
            .collect()
        )
        canonical.assert_usable(publication.version_id)
        if rows.is_empty():
            return rows

        periods = sorted(period.isoformat() for period in rows["report_date"].unique())
        cutoff = min(
            publication.manifest.inputs.source_cutoff,
            before - timedelta(microseconds=1),
        )
        tickers = instruments.get_source_tickers(
            instrument_id, source=source, asofs=periods, cutoff=cutoff.isoformat()
        )
    except (
        KeyError,
        ValueError,
        OSError,
        SQLiteError,
        pl.exceptions.PolarsError,
    ) as exc:
        raise AppQueryError(f"pledge ratio canonical publication: {exc}") from exc
    return (
        rows.filter(
            pl.col("source_ticker")
            == pl.col("report_date")
            .cast(pl.String)
            .replace_strict(tickers, default=None)
        )
        .sort("available_at", "observed_at", descending=True)
        .unique("report_date", keep="first")
        .with_columns(
            pl.lit(instrument_id).alias("instrument_id"),
            pl.col("knowledge_date").alias("effective_from"),
            pl.lit(None, dtype=pl.Date).alias("effective_to"),
            pl.lit(publication.version_id).alias("data_version_id"),
        )
        .sort("report_date", descending=True)
    )
