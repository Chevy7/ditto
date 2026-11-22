"""Decision-time membership of a fixed canonical publication."""

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import polars as pl
from ditto_platform.foundation.json_types import JsonValue

from ditto_application.exceptions import AppQueryError
from ditto_application.published_history import PublishedHistoryScope

_MEMBERSHIP_MISSING = {"reason": "MEMBERSHIP_EVIDENCE_MISSING"}
DECISION_MEMBERSHIP_VERSION = "time-v3-decision-membership"


def decision_close(column: str = "trade_date") -> pl.Expr:
    """Expressions use the same local close for all decision observations."""
    return (
        pl.col(column).cast(pl.Datetime).dt.replace_time_zone("Asia/Shanghai")
        + pl.duration(hours=15)
    ).dt.convert_time_zone("UTC")


def _close(day: date) -> datetime:
    return datetime.combine(day, time(15), ZoneInfo("Asia/Shanghai")).astimezone(UTC)


def _disclosed(value: object) -> datetime:
    raw = str(value)
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        timestamp = datetime.fromisoformat(raw)
        if timestamp.tzinfo is None:
            raise ValueError(
                "membership disclosure timestamp must be timezone aware"
            ) from None
        return timestamp.astimezone(UTC)
    # A dated disclosure without an hour is usable after that local date.
    return datetime.combine(
        day + timedelta(days=1), time.min, ZoneInfo("Asia/Shanghai")
    ).astimezone(UTC)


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
            listing = roster.get(instrument, {})
            fixed_roster = not dynamic and first <= scope.start and last is None
            entry = _transition(
                first,
                interval.get("known_at"),
                inferred=fixed_roster
                or (listing_scope and listing.get("list_date") == first.isoformat()),
            )
            exit_time = None
            if last is not None:
                exit_time = _transition(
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
        rows,
        schema={
            "instrument_id": pl.Int64,
            "membership_entry": pl.Datetime(time_zone="UTC"),
            "membership_exit": pl.Datetime(time_zone="UTC"),
        },
        orient="row",
    ).filter(
        pl.col("membership_exit").is_null()
        | (pl.col("membership_entry") < pl.col("membership_exit"))
    )


def _transition(day: date, observed: object, *, inferred: bool) -> datetime:
    if observed is not None:
        return max(_close(day), _disclosed(observed))
    if inferred:
        return _close(day)
    raise ValueError("membership transition has no observation time")


def membership_overlaps_start(interval: Mapping[str, object], start: date) -> bool:
    """Retain intervals that could still be active at the first decision close."""
    raw_end = interval.get("effective_to")
    if raw_end is None:
        return True
    effective_end = date.fromisoformat(str(raw_end))
    observed_end = interval.get("effective_to_known_at")
    if observed_end is not None:
        return _transition(effective_end, observed_end, inferred=False) > _close(start)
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


def assert_aligned_membership(timeline: pl.DataFrame, mapping: pl.DataFrame) -> None:
    """A cross-sectional factor cannot be moved over a membership change."""
    transitions = (
        pl.concat(
            [
                timeline.select(pl.col(name).alias("membership_change"))
                for name in ("membership_entry", "membership_exit")
            ]
        )
        .drop_nulls()
        .unique()
        .sort("membership_change")
    )
    if (
        mapping.with_columns(decision_close().alias("effective_close"))
        .sort("effective_close")
        .join_asof(
            transitions,
            left_on="effective_close",
            right_on="membership_change",
            strategy="forward",
            allow_exact_matches=False,
        )
        .filter(pl.col("membership_change") <= pl.col("decision_time"))
        .height
    ):
        raise AppQueryError(
            "membership changed before the cross-sectional factor became available",
            details=_MEMBERSHIP_MISSING,
        )
