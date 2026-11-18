"""Authenticated issuer documents used by historical data rules."""

from collections.abc import Mapping

import polars as pl
from pydantic import JsonValue

from ditto_data.config.data_source import verify_issuer_notice

SUSPENSION_NOTICE_DATASETS = frozenset({"issuer_suspensions", "issuer_quote_conflicts"})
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


def require_suspension_end_notices(
    context: Mapping[str, JsonValue], sources: tuple[str, ...], row_notices: set[str]
) -> None:
    """Require paired originals recorded at build time for applied issuer halts."""
    rows = context.get("sources", [])
    if not isinstance(rows, list):
        raise ValueError("invalid canonical source evidence")
    halts = row_notices | {
        sid
        for row in rows
        if isinstance(row, dict)
        and isinstance(dataset := row.get("dataset"), str)
        and dataset in SUSPENSION_NOTICE_DATASETS
        and isinstance(sid := row.get("snapshot_id"), str)
    }
    if not halts:
        return
    pairs = context.get("issuer_suspension_end_notices")
    if (
        not isinstance(pairs, dict)
        or set(pairs) != halts
        or not halts.issubset(sources)
    ):
        raise ValueError(
            "issuer suspension boundary evidence missing; prepare data again"
        )
    registered = set(sources)
    for endings in pairs.values():
        if (
            not isinstance(endings, list)
            or not endings
            or not all(
                isinstance(sid, str)
                and sid.startswith(_NOTICE_PREFIX)
                and sid in registered
                for sid in endings
            )
        ):
            raise ValueError("invalid issuer suspension boundary evidence")
