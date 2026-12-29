"""Stable identities for visible calendar disclosures and their source families."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from hashlib import sha256

import polars as pl
from ditto_data.lake.corporate_events import (
    active_unlock_versions,
    unlinked_repurchase,
    unlock_total,
)
from ditto_data.lake.layout import get_lake_dataset_spec
from ditto_kernel.scalars import finite_float
from ditto_platform.foundation import json_dumps_bytes

from ditto_application.contracts.markets_calendar import DisclosureStatus

_DATASETS = {
    "dividend": "corp_dividend_events",
    "holder_trade": "corp_insider_trade_events",
    "earnings": "fin_earnings_events",
    "repurchase": "corp_repurchase_events",
    "share_unlock": "corp_share_unlock_events",
}


def _digest(values: tuple[object, ...]) -> str:
    encoded = json_dumps_bytes(
        [v.isoformat() if isinstance(v, date) else v for v in values]
    )
    return sha256(encoded).hexdigest()[:32]


def disclosure_id(category: str, row: Mapping[str, object]) -> str:
    # local-214 consumers aggregate *all* holders for this security and unlock
    # day. Never incorporate the names or expanded list into its identity.
    keys = (
        ("instrument_id", "unlock_date")
        if category == "share_unlock"
        else get_lake_dataset_spec(_DATASETS[category]).primary_key_columns
    )
    return f"lake:{category}:" + _digest(tuple(row.get(key) for key in keys))


def source_group(category: str, row: Mapping[str, object]) -> str:
    key = row.get("event_key")
    return _digest((category, key)) if key else disclosure_id(category, row)


def disclosure_status(row: Mapping[str, object]) -> DisclosureStatus:
    if row.get("_ambiguous"):
        return "unresolved"
    if row.get("_replaced"):
        return "superseded"
    if row.get("update_flag") in (1, "1"):
        return "revision"
    return "disclosure"


def monthly_notices(
    frame: pl.DataFrame,
    *,
    start: date,
    end: date,
    as_of: date,
    earnings: bool,
) -> pl.DataFrame:
    """
    Retain distinct filings.

    Equal-day forecasts have an explicit update flag.
    two proposals with the same session key have no proven order.
    """
    notices = frame.filter(pl.col("ann_date").is_between(start, end)).unique(
        maintain_order=True
    )
    if notices.is_empty():
        return notices
    superseded = (
        (pl.col("superseded_date") <= as_of).fill_null(False)
        if "superseded_date" in notices.columns
        else pl.lit(False)
    )
    ambiguous = pl.lit(False)
    if "event_key" in notices.columns:
        if earnings and "update_flag" in notices.columns:
            revision = pl.col("update_flag").cast(pl.String) == "1"
            superseded |= (~revision) & revision.any().over(["event_key", "ann_date"])
        elif not earnings:
            ambiguous = (
                unlinked_repurchase()
                | pl.struct("event_key", "ann_date", "stage").is_duplicated()
            )
    return notices.with_columns(
        superseded.alias("_replaced"), ambiguous.alias("_ambiguous")
    )


def unlock_batches(
    frame: pl.DataFrame, *, start: date, end: date, as_of: date
) -> pl.DataFrame:
    """Apply visible revisions before selecting a month by economic date."""
    # The economic date is part of every version's identity. Restrict the
    # potentially multi-million-row history before resolving same-open revisions.
    window = frame.filter(pl.col("unlock_date").is_between(start, end))
    return active_unlock_versions(window, as_of=as_of).unique(maintain_order=True)


@dataclass(frozen=True, slots=True)
class UnlockBatch:
    """One announcement and share type within a security's unlock day."""

    batch_id: str
    ann_date: date | None
    share_type: str | None
    record_count: int
    float_ratio: float | None


def unlock_breakdown(
    frame: pl.DataFrame,
) -> dict[tuple[int, date], tuple[UnlockBatch, ...]]:
    """Keep the daily risk total, splitting its evidence only for distinct batches."""
    if frame.is_empty() or not {"ann_date", "share_type"}.issubset(frame.columns):
        return {}
    group = ["instrument_id", "unlock_date"]
    fields = [*group, "ann_date", "share_type"]
    complete = (
        unlock_total("unlock_share_ratio")
        if "unlock_share_ratio" in frame.columns
        else pl.lit(None, dtype=pl.Float64)
    )
    separate = (
        frame.group_by(fields)
        .agg(
            pl.len().alias("records"),
            complete.alias("ratio"),
        )
        .filter(pl.len().over(group) > 1)
        .sort(fields)
    )
    result: dict[tuple[int, date], list[UnlockBatch]] = {}
    for row in separate.iter_rows(named=True):
        key = (row["instrument_id"], row["unlock_date"])
        result.setdefault(key, []).append(
            UnlockBatch(
                batch_id=_digest(tuple(row[k] for k in fields)),
                ann_date=row["ann_date"],
                share_type=row["share_type"],
                record_count=row["records"],
                float_ratio=finite_float(row["ratio"]),
            )
        )
    return {key: tuple(value) for key, value in result.items()}


def repurchase_summary(row: Mapping[str, object]) -> str:
    parts = [str(row.get("stage") or "股份回购公告")]
    for key, label in (("cutoff_date", "进度截至"), ("expiration_date", "期限至")):
        if row.get(key):
            parts.append(f"{label} {row[key]}")
    return " · ".join(parts)
