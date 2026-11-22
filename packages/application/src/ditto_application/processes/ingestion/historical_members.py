"""Frozen ordinary membership intervals and explicit daily participation."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from itertools import pairwise
from typing import cast

import polars as pl
from ditto_data.services.metadata_service import MetadataService

from ditto_application.exceptions import AppBuilderError
from ditto_application.published_membership import membership_overlaps_start

FULL_A_SHARE_HISTORY = "csi_a_share"


def freeze_membership_intervals(
    metadata: MetadataService,
    universe: str,
    *,
    start: str,
    end: str,
    original: dict[str, object] | None = None,
) -> list[dict[str, object]]:
    """Pin the whole requested scope before any identity lookup can fail."""
    saved = (
        original.get("membership_intervals", original.get("roster"))
        if original is not None
        else None
    )
    if saved is not None and saved != []:
        if not isinstance(saved, list) or not all(
            isinstance(row, dict) for row in cast(list[object], saved)
        ):
            raise AppBuilderError("invalid frozen membership intervals")
        intervals = cast(list[dict[str, object]], saved)
    else:
        intervals = _membership_history(metadata, universe)
        legacy_ids = original.get("instrument_ids") if original is not None else None
        if legacy_ids is not None and legacy_ids != []:
            if not isinstance(legacy_ids, list) or not all(
                type(iid) is int and iid > 0 for iid in cast(list[object], legacy_ids)
            ):
                raise AppBuilderError("invalid original historical security scope")
            intervals = [
                {"instrument_id": iid, "effective_from": start, "effective_to": None}
                for iid in cast(list[int], legacy_ids)
            ]
    selected: list[dict[str, object]] = []
    window_start = date.fromisoformat(start)
    window_end = date.fromisoformat(end)
    for interval in intervals:
        first = str(interval["effective_from"])
        if date.fromisoformat(first) <= window_end and membership_overlaps_start(
            interval, window_start
        ):
            selected.append(
                {
                    "instrument_id": int(str(interval["instrument_id"])),
                    "effective_from": first,
                    "effective_to": interval.get("effective_to"),
                    **{
                        key: interval[key]
                        for key in (
                            "known_at",
                            "known_at_source",
                            "effective_to_known_at",
                            "effective_to_known_at_source",
                        )
                        if key in interval
                    },
                }
            )
    if not selected:
        raise AppBuilderError(
            f"universe {universe} 在 {start}..{end} 解析到 0 成员; 检查成员历史区间"
        )
    return selected


def _membership_history(
    metadata: MetadataService, universe: str
) -> list[dict[str, object]]:
    """Retain observation times for index and sector membership."""
    intervals = metadata.universe.get_constituent_history(universe)
    detail = metadata.universe.get_universe_detail(universe)
    if detail and detail.get("universe_type") in ("index", "sector"):
        for interval in intervals:
            observed = interval.get("created_at")
            if interval.get("known_at") is None and observed is not None:
                timestamp = datetime.fromisoformat(str(observed))
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=UTC)
                interval["known_at"] = timestamp.isoformat()
                interval["known_at_source"] = "local:legacy_constituent_created_at"
    return intervals


def freeze_roster(
    metadata: MetadataService,
    intervals: list[dict[str, object]],
    *,
    start: str,
    source: str,
    original: dict[str, object] | None = None,
) -> Iterator[dict[str, object]]:
    """Retain every resolved identity even if a later member lacks evidence."""
    saved = original.get("roster") if original is not None else None
    known: dict[int, dict[str, object]] = {}
    if saved is not None and saved != []:
        if not isinstance(saved, list) or not all(
            isinstance(row, dict) for row in cast(list[object], saved)
        ):
            raise AppBuilderError("invalid frozen listing identities")
        known = {
            int(str(row["instrument_id"])): row
            for row in _validated_roster(cast(list[dict[str, object]], saved))
        }
    resolved: list[dict[str, object]] = []
    for interval in intervals:
        iid = int(str(interval["instrument_id"]))
        if iid not in known:
            record = metadata.instrument.get_instrument(iid)
            if record is None or not record.get("list_date"):
                raise AppBuilderError(f"missing historical listing identity: {iid}")
            listed = str(record["list_date"])
            ticker = metadata.instrument.get_source_ticker(
                iid, source, max(start, listed)
            )
            if not ticker:
                raise AppBuilderError(f"missing historical provider identity: {iid}")
            known[iid] = {
                "instrument_id": iid,
                "list_date": listed,
                "delist_date": record.get("delist_date"),
                "ticker": str(record["ticker"]),
                "exchange": str(record["exchange"]),
                "asset_class": str(record["asset_class"]),
                "source_ticker": ticker,
            }
        row = {**known[iid], **interval}
        _validated_roster([row])
        resolved.append(row)
        yield row
    _validated_roster(resolved)


def _validated_roster(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Reject malformed frozen identities rather than refreshing a saved scope."""
    intervals: dict[int, list[tuple[str, str]]] = {}
    identities: dict[int, tuple[object, ...]] = {}
    for row in rows:
        iid = row.get("instrument_id")
        if type(iid) is not int or iid <= 0:
            raise AppBuilderError("invalid frozen instrument identity")
        required = (
            "effective_from",
            "list_date",
            "source_ticker",
            "ticker",
            "exchange",
            "asset_class",
        )
        if any(not isinstance(row.get(key), str) or not row[key] for key in required):
            raise AppBuilderError(f"missing frozen membership identity fields: {iid}")
        for key in ("effective_from", "effective_to", "list_date", "delist_date"):
            if row.get(key) is not None:
                date.fromisoformat(str(row[key]))
        first, last = (
            str(row["effective_from"]),
            str(row.get("effective_to") or "9999-12-31"),
        )
        identity = tuple(
            row.get(key)
            for key in (
                "list_date",
                "delist_date",
                "source_ticker",
                "ticker",
                "exchange",
                "asset_class",
            )
        )
        empty_without_evidence = first == last and (
            row.get("known_at") is None or row.get("effective_to_known_at") is None
        )
        if (
            first > last
            or empty_without_evidence
            or (iid in identities and identities[iid] != identity)
        ):
            raise AppBuilderError(f"conflicting frozen membership identity: {iid}")
        identities[iid] = identity
        intervals.setdefault(iid, []).append((first, last))
    for iid, periods in intervals.items():
        ordered = sorted(periods)
        if any(left[1] > right[0] for left, right in pairwise(ordered)):
            raise AppBuilderError(f"overlapping frozen membership intervals: {iid}")
    return rows


def registry_membership_intervals(
    metadata: MetadataService, *, through: str
) -> list[dict[str, object]]:
    """Overlay registry lifecycle facts for a candidate without changing the pool."""
    history = [
        row.copy()
        for row in metadata.universe.get_constituent_history(FULL_A_SHARE_HISTORY)
    ]
    existing = {row["instrument_id"] for row in history}
    active = {
        row["instrument_id"]: row
        for row in history
        if row["effective_to"] is None and row.get("source") == "instrument_registry"
    }
    stocks = metadata.find_securities(asset_class="stock", is_active=None)
    if stocks.is_empty():
        raise AppBuilderError("missing stock registry for A-share publication")
    relevant = stocks.filter(
        (pl.col("source") == "tushare")
        & pl.col("source_ticker").is_not_null()
        & pl.col("exchange").is_in(["SSE", "SZSE", "BSE"])
        & pl.col("list_date")
        .cast(pl.String)
        .is_between(pl.lit("1990-12-01"), pl.lit(through))
    )
    for item in relevant.iter_rows(named=True):
        iid = int(item["instrument_id"])
        listed = str(item["list_date"])
        delisted = str(item["delist_date"]) if item["delist_date"] is not None else None
        if delisted is not None and not listed < delisted <= through:
            delisted = None
        if iid not in existing:
            history.append(
                {
                    "instrument_id": iid,
                    "effective_from": listed,
                    "effective_to": delisted,
                    "source": "instrument_registry",
                    "source_ticker": item["source_ticker"],
                }
            )
        elif (
            (interval := active.get(iid)) is not None
            and delisted is not None
            and str(interval["effective_from"]) < delisted
        ):
            interval["effective_to"] = delisted
    return sorted(
        history,
        key=lambda row: (int(str(row["instrument_id"])), str(row["effective_from"])),
    )
