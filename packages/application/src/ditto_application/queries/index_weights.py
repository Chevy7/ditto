"""Point-in-time index weights from a fixed canonical publication."""

from datetime import UTC, date, datetime

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import INDEX_WEIGHT_DATASET


def read_index_weight_observations(
    canonical: CanonicalDataService, index_id: str, through: date
) -> pl.DataFrame:
    """Read normalized observations for one index without mutable weights."""
    publication = canonical.bind(scope_key=INDEX_WEIGHT_DATASET)
    return (
        canonical.scan_verified(
            publication, INDEX_WEIGHT_DATASET, CanonicalRead(end=through)
        )
        .filter(pl.col("index_id") == index_id)
        .with_columns(pl.lit(publication.version_id).alias("data_version_id"))
        .collect()
    )


def visible_index_weight_basket(
    observations: pl.DataFrame,
    as_of: date,
    *,
    before: datetime,
    allow_external_sse_members: bool = False,
) -> pl.DataFrame:
    """Choose a single complete monthly basket at an exclusive cutoff."""
    if before.utcoffset() is None:
        raise AppQueryError("index weight cutoff requires a timezone")
    eligible = observations.filter(
        pl.col("trade_date") <= as_of, pl.col("available_at") < before.astimezone(UTC)
    )
    if eligible.is_empty():
        return eligible
    latest = eligible.filter(pl.col("trade_date") == pl.col("trade_date").max())
    latest = latest.filter(pl.col("available_at") == pl.col("available_at").max())
    latest = latest.filter(pl.col("observed_at") == pl.col("observed_at").max())
    if latest["source_snapshot_id"].n_unique() != 1:
        raise AppQueryError(
            "index weight observations have ambiguous receipt precedence"
        )
    if latest["instrument_id"].null_count():
        unbound = latest.filter(pl.col("instrument_id").is_null())
        # The cash A-share registry deliberately excludes Shanghai B shares.
        # They remain in the exchange index's source weights and denominator.
        if allow_external_sse_members:
            unbound = unbound.filter(
                ~(pl.col("source_ticker").str.contains(r"^900\d{3}\.SH$")).fill_null(
                    True
                )
            )
        if unbound.height:
            raise AppQueryError(
                "index weight basket has unverified constituent identities"
            )
    return latest.sort("instrument_id")
