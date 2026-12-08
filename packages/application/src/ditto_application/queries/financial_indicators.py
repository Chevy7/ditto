"""Read normalized indicator values visible by a historical cutoff."""

from datetime import date

import polars as pl
from ditto_data.services.canonical_data import CanonicalDataService, CanonicalRead

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import FINANCIAL_INDICATOR_DATASET


def financial_indicators_as_of(
    canonical: CanonicalDataService, window: CanonicalRead, cutoff: date
) -> pl.DataFrame:
    """Use each report period's latest disclosure, as of a cutoff day."""
    publication = canonical.bind(scope_key=FINANCIAL_INDICATOR_DATASET)
    rows = canonical.read(publication, FINANCIAL_INDICATOR_DATASET, window)
    # A disclosure is knowable from the day after its announcement, like a
    # statement (ADR 0020), so the cutoff has to be a later day.
    visible = rows.filter(pl.col("knowledge_date") < cutoff)
    if visible.is_empty():
        raise AppQueryError(
            "financial indicators have no disclosure known at this cutoff"
        )
    key = ("instrument_id", "report_date")
    latest = visible.sort("knowledge_date", descending=True).unique(key, keep="first")
    # One disclosure carries one value (ADR 0020): a second row of the disclosure
    # announced the same day has no order left to break the tie.
    tied = visible.join(
        latest.select(*key, "knowledge_date"),
        on=[*key, "knowledge_date"],
        how="semi",
        nulls_equal=True,
    )
    if tied.height != latest.height:
        raise AppQueryError("financial indicator disclosure has conflicting values")
    return latest.with_columns(
        pl.lit(publication.version_id).alias("data_version_id")
    ).sort("report_date")
