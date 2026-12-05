"""Read a single completed ETF roster from a bound market publication."""

from datetime import datetime
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.canonical_data import (
    BoundPublication,
    CanonicalDataService,
    CanonicalRead,
)

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import ETF_BASIC_DATASET

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def read_etf_listings(
    canonical: CanonicalDataService,
    publication: BoundPublication,
    *,
    cutoff: datetime,
) -> pl.DataFrame:
    """Select the most recent observed roster usable at the explicit cutoff."""
    if cutoff.utcoffset() is None:
        raise AppQueryError("ETF listing cutoff must be timezone-aware")
    day = cutoff.astimezone(_SHANGHAI).date()
    definition = publication.manifest.datasets[ETF_BASIC_DATASET]
    if not definition.files_for_window(None, day):
        canonical.assert_usable(publication.version_id)
        return pl.DataFrame()
    return (
        canonical.read(publication, ETF_BASIC_DATASET, CanonicalRead(end=day))
        .filter(pl.col("available_at") <= cutoff)
        .sort("observed_at", "available_at", "source_snapshot_id", descending=True)
        .filter(pl.col("source_snapshot_id") == pl.col("source_snapshot_id").first())
    )
