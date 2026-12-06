"""Read normalized indicator values visible by a historical cutoff."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import FINANCIAL_INDICATOR_DATASET

_VERSION_ORDER = (
    "knowledge_date",
    "provider_correction",
    "available_at",
    "observed_at",
)


def financial_indicators_as_of(
    canonical: CanonicalDataService, window: CanonicalRead, cutoff: date
) -> pl.DataFrame:
    """Choose the observed disclosure and revision independently per report period."""
    publication = canonical.bind(scope_key=FINANCIAL_INDICATOR_DATASET)
    rows = canonical.read(publication, FINANCIAL_INDICATOR_DATASET, window)
    before = datetime.combine(
        cutoff + timedelta(days=1), time.min, ZoneInfo("Asia/Shanghai")
    )
    visible = rows.filter(
        pl.col("knowledge_date") <= cutoff,
        pl.col("available_at") < before.astimezone(UTC),
    )
    if visible.is_empty():
        raise AppQueryError(
            "financial indicators have no verified version at this cutoff"
        )
    key = ("instrument_id", "report_date")
    latest = visible.sort(_VERSION_ORDER, descending=True, nulls_last=True).unique(
        key, keep="first"
    )
    tied = visible.join(
        latest.select(*key, *_VERSION_ORDER),
        on=[*key, *_VERSION_ORDER],
        how="semi",
        nulls_equal=True,
    )
    if tied.height != latest.height:
        raise AppQueryError("financial indicator revision precedence is ambiguous")
    return (
        latest.drop("values_sha256")
        .with_columns(pl.lit(publication.version_id).alias("data_version_id"))
        .sort("report_date")
    )
