"""Decision-time membership of a fixed canonical publication."""

from collections.abc import Mapping
from datetime import date, datetime
from itertools import groupby

import polars as pl
from ditto_data.helpers.pit.membership import membership_close, membership_transition
from ditto_features.materialization.time_evidence import (
    MEMBERSHIP_EXPIRES_AT,
    requires_membership_evidence,
)
from ditto_platform.foundation.json_types import JsonValue

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import PublishedHistoryScope

_MEMBERSHIP_MISSING = {"reason": "MEMBERSHIP_EVIDENCE_MISSING"}


def uses_decision_membership(manifest: Mapping[str, object]) -> bool:
    """Surface an unproved interpretation as canonical membership evidence failure."""
    try:
        return requires_membership_evidence(manifest)
    except ValueError as exc:
        raise AppQueryError(str(exc), details=_MEMBERSHIP_MISSING) from exc


def decision_close(column: str = "trade_date") -> pl.Expr:
    """Expressions use the same local close for all decision observations."""
    return (
        pl.col(column).cast(pl.Datetime).dt.replace_time_zone("Asia/Shanghai")
        + pl.duration(hours=15)
    ).dt.convert_time_zone("UTC")


def membership_timeline(scope: PublishedHistoryScope) -> pl.DataFrame:
    """Bind each entry and exit independently, refusing unproved transitions."""
    source = str(scope.sample_pool.get("source_ref", ""))
    listing_scope = source.split(":", 1)[0] == "instrument_registry"
    dynamic = scope.sample_pool.get("universe_type") in ("index", "sector")
    roster: dict[int, dict[str, JsonValue]] = {}
    for row in scope.roster:
        iid = row.get("instrument_id")
        if type(iid) is not int:
            raise AppQueryError(
                "invalid canonical membership roster", details=_MEMBERSHIP_MISSING
            )
        roster[iid] = row
    rows: list[tuple[int, datetime, datetime | None]] = []
    for interval in scope.membership_intervals:
        try:
            instrument = int(str(interval["instrument_id"]))
            first = date.fromisoformat(str(interval["effective_from"]))
            raw_end = interval.get("effective_to")
            last = date.fromisoformat(str(raw_end)) if raw_end is not None else None
            if instrument <= 0 or (last is not None and first > last):
                raise ValueError("invalid membership interval")
            if first == last and (
                interval.get("known_at") is None
                or interval.get("effective_to_known_at") is None
            ):
                raise ValueError("same-day membership requires both observations")
            if interval.get("known_at_source") == "local:legacy_constituent_created_at":
                raise ValueError(
                    "legacy row creation time does not prove observed membership"
                )
            listing = roster.get(instrument, {})
            fixed_roster = not dynamic and first <= scope.start and last is None
            entry = membership_transition(
                first,
                interval.get("known_at"),
                inferred=fixed_roster
                or (listing_scope and listing.get("list_date") == first.isoformat()),
            )
            exit_time = None
            if last is not None:
                exit_time = membership_transition(
                    last,
                    interval.get("effective_to_known_at"),
                    inferred=listing_scope
                    and listing.get("delist_date") == last.isoformat(),
                )
        except (KeyError, ValueError) as exc:
            raise AppQueryError(
                "canonical decision membership lacks valid entry or exit evidence",
                details=_MEMBERSHIP_MISSING,
            ) from exc
        rows.append((instrument, entry, exit_time))

    if not roster or not set(roster).issubset({row[0] for row in rows}):
        raise AppQueryError(
            "canonical decision membership evidence is incomplete",
            details=_MEMBERSHIP_MISSING,
        )
    return pl.DataFrame(
        _union_intervals(rows),
        schema={
            "instrument_id": pl.Int64,
            "membership_entry": pl.Datetime(time_zone="UTC"),
            "membership_exit": pl.Datetime(time_zone="UTC"),
        },
        orient="row",
    )


def _union_intervals(
    rows: list[tuple[int, datetime, datetime | None]],
) -> list[tuple[int, datetime, datetime | None]]:
    """Canonicalize overlapping or adjacent observed periods per instrument."""
    union: list[tuple[int, datetime, datetime | None]] = []
    rows.sort(key=lambda row: (row[0], row[1]))
    for instrument, periods in groupby(rows, key=lambda row: row[0]):
        for _, entry, exit_time in periods:
            if exit_time is not None and entry >= exit_time:
                continue
            if union and union[-1][0] == instrument:
                _, previous_entry, previous_exit = union[-1]
                if previous_exit is None:
                    continue
                if entry <= previous_exit:
                    union[-1] = (
                        instrument,
                        previous_entry,
                        max(previous_exit, exit_time)
                        if exit_time is not None
                        else None,
                    )
                    continue
            union.append((instrument, entry, exit_time))
    return union


def membership_overlaps_start(interval: Mapping[str, object], start: date) -> bool:
    """Retain intervals that could still be active at the first decision close."""
    raw_end = interval.get("effective_to")
    if raw_end is None:
        return True
    effective_end = date.fromisoformat(str(raw_end))
    observed_end = interval.get("effective_to_known_at")
    if observed_end is not None:
        return membership_transition(
            effective_end, observed_end, inferred=False
        ) > membership_close(start)
    # An observed entry with no exit receipt cannot prove an end before the window.
    return effective_end > start or interval.get("known_at") is not None


def member_at(decision_time: pl.Expr) -> pl.Expr:
    """Membership includes an observed entry and excludes an observed exit."""
    return (pl.col("membership_entry") <= decision_time) & (
        pl.col("membership_exit").is_null()
        | (decision_time < pl.col("membership_exit"))
    )


def active_member_keys(
    timeline: pl.DataFrame,
    frame: pl.DataFrame | None = None,
    *,
    sessions: pl.DataFrame | None = None,
) -> pl.DataFrame:
    """Select known members for observed keys or for every requested session."""
    if frame is not None:
        candidates = frame.select("instrument_id", "trade_date").join(
            timeline, on="instrument_id"
        )
    elif sessions is not None:
        candidates = sessions.select("trade_date").unique().join(timeline, how="cross")
    else:
        raise ValueError("membership requires candidate keys or decision sessions")
    return (
        candidates.filter(member_at(decision_close()))
        .select("instrument_id", "trade_date")
        .unique()
    )


def eligible_member_count(timeline: pl.DataFrame, sessions: pl.DataFrame) -> int:
    """Count all eligible security-sessions."""
    return int(eligible_member_counts(timeline, sessions)["eligible_count"].sum())


def eligible_member_counts(
    timeline: pl.DataFrame, sessions: pl.DataFrame
) -> pl.DataFrame:
    """Sweep disjoint membership periods for each session without a dense join."""
    events = (
        pl.concat(
            [
                timeline.select(
                    pl.col("membership_entry").alias("event"),
                    pl.lit(1, dtype=pl.Int64).alias("delta"),
                ),
                timeline.select(
                    pl.col("membership_exit").alias("event"),
                    pl.lit(-1, dtype=pl.Int64).alias("delta"),
                ),
            ]
        )
        .drop_nulls("event")
        .group_by("event")
        .agg(pl.col("delta").sum())
        .sort("event")
        .with_columns(pl.col("delta").cum_sum().alias("count"))
    )
    return (
        sessions.select("trade_date", decision_close().alias("close"))
        .unique()
        .sort("close")
        .join_asof(events, left_on="close", right_on="event")
        .select("trade_date", pl.col("count").fill_null(0).alias("eligible_count"))
    )


def membership_expiry(timeline: pl.DataFrame, dates: pl.DataFrame) -> pl.DataFrame:
    """Attach the first membership change after each origin close."""
    transitions = (
        pl.concat(
            [
                timeline.select(pl.col(name).alias(MEMBERSHIP_EXPIRES_AT))
                for name in ("membership_entry", "membership_exit")
            ]
        )
        .drop_nulls()
        .unique()
        .sort(MEMBERSHIP_EXPIRES_AT)
    )
    return (
        dates.select("trade_date")
        .unique()
        .with_columns(decision_close().alias("effective_close"))
        .sort("effective_close")
        .join_asof(
            transitions,
            left_on="effective_close",
            right_on=MEMBERSHIP_EXPIRES_AT,
            strategy="forward",
            allow_exact_matches=False,
        )
        .select("trade_date", MEMBERSHIP_EXPIRES_AT)
    )


def membership_changes(timeline: pl.DataFrame, mapping: pl.DataFrame) -> pl.DataFrame:
    """Find section origins that cross a membership transition by decision time."""
    return (
        membership_expiry(timeline, mapping)
        .join(mapping.select("trade_date", "decision_time"), on="trade_date")
        .filter(pl.col(MEMBERSHIP_EXPIRES_AT) <= pl.col("decision_time"))
        .select("trade_date")
    )


def assert_aligned_membership(timeline: pl.DataFrame, mapping: pl.DataFrame) -> None:
    """A cross-sectional factor cannot be moved over a membership change."""
    if not membership_changes(timeline, mapping).is_empty():
        raise AppQueryError(
            "membership changed before the cross-sectional factor became available",
            details=_MEMBERSHIP_MISSING,
        )
