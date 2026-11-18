"""Authenticated issuer documents used by historical data rules."""

import polars as pl

from ditto_data.config.data_source import verify_issuer_notice

_NOTICE_PREFIX = "cninfo:issuer-disclosure:sha256:"


def issuer_notice_ids(frame: pl.LazyFrame) -> set[str]:
    """Read original disclosure identities recorded in this table's actual rows."""
    columns = {"notice_sha256", "end_notice_sha256", "valuation_notice_sha256"}
    present = sorted(columns.intersection(frame.collect_schema().names()))
    if not present:
        return set()
    values = (
        frame.select(pl.col(present).drop_nulls().unique().implode()).collect().row(0)
    )
    return {_NOTICE_PREFIX + digest for column in values for digest in column}


def verify_publication_notices(sources: set[str]) -> None:
    """Authenticate the exact issuer documents named in the publication and its rows."""
    for source in sorted(sources):
        if source.startswith(_NOTICE_PREFIX):
            verify_issuer_notice(source.removeprefix(_NOTICE_PREFIX))
