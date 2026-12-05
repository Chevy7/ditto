"""Point-in-time index weights from a fixed canonical publication."""

from datetime import UTC, date, datetime

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead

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
    observations: pl.DataFrame, as_of: date, *, before: datetime
) -> pl.DataFrame:
    """Choose a single complete monthly basket at an exclusive cutoff."""
    if before.utcoffset() is None:
        raise ValueError("index weight cutoff requires a timezone")
    eligible = observations.filter(
        pl.col("trade_date") <= as_of, pl.col("available_at") < before.astimezone(UTC)
    )
    if eligible.is_empty():
        return eligible
    latest = eligible.filter(pl.col("trade_date") == pl.col("trade_date").max())
    latest = latest.filter(pl.col("available_at") == pl.col("available_at").max())
    latest = latest.filter(pl.col("observed_at") == pl.col("observed_at").max())
    if latest["source_snapshot_id"].n_unique() != 1:
        raise ValueError("index weight observations have ambiguous receipt precedence")
    if latest["instrument_id"].null_count():
        raise ValueError(
            "index weight basket has constituents without verified identity"
        )
    return latest.sort("instrument_id")
