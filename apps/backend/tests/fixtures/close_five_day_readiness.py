"""Count C2 on-time sessions from a reviewed, per-use evidence ledger."""

import argparse
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_REQUIRED_SESSIONS = 5

type EvidenceRef = Annotated[str, Field(min_length=1, pattern=r"\S")]
type Revision = Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]


class CalendarDay(BaseModel):
    """An explicitly covered calendar date and its declared hard cutoff."""

    model_config = ConfigDict(extra="forbid")

    trade_date: date
    deadline: AwareDatetime | None


class OriginalCheckpoint(BaseModel):
    """Reviewed first-cutoff evidence, with later recovery recorded separately."""

    model_config = ConfigDict(extra="forbid")

    trade_date: date
    evidence_ref: EvidenceRef
    worker_revision: Revision
    mode: Literal["natural", "manual", "isolated", "accelerated"]
    started_at: AwareDatetime
    cutoff_at: AwareDatetime
    recorded_at: AwareDatetime
    outcome: Literal[
        "ready_by_deadline",
        "closed",
        "open_at_check",
        "published_after_deadline",
        "unknown_at_deadline",
    ]
    qualified_at: AwareDatetime | None = None
    recovered_at: AwareDatetime | None = None


class ReadinessLedger(BaseModel):
    """Operator-reviewed evidence for one purpose and one hard checkpoint."""

    model_config = ConfigDict(extra="forbid")

    purpose: EvidenceRef
    checkpoint: EvidenceRef
    deadline_day_offset: Annotated[int, Field(ge=0, le=1)]
    policy_ref: EvidenceRef
    calendar_ref: EvidenceRef
    deployed_at: AwareDatetime
    as_of: AwareDatetime
    accepted_worker_revisions: Annotated[list[Revision], Field(min_length=1)]
    calendar: list[CalendarDay]
    observations: list[OriginalCheckpoint]


def _calendar_window(
    ledger: ReadinessLedger,
) -> dict[date, datetime | None]:
    """Select the covered days of this deployment at the reporting instant."""
    calendar = {day.trade_date: day.deadline for day in ledger.calendar}
    observations = {day.trade_date: day for day in ledger.observations}
    if len(calendar) != len(ledger.calendar) or len(observations) != len(
        ledger.observations
    ):
        raise ValueError("calendar dates and original checkpoints must be unique")

    offset = timedelta(days=ledger.deadline_day_offset)
    start = ledger.deployed_at.astimezone(_SHANGHAI).date() - offset
    through = ledger.as_of.astimezone(_SHANGHAI).date()
    if ledger.as_of < ledger.deployed_at:
        raise ValueError("as_of precedes the effective deployment")
    dates = [
        start + timedelta(days=offset) for offset in range((through - start).days + 1)
    ]
    if missing := set(dates) - calendar.keys():
        raise ValueError(f"calendar coverage missing at {min(missing)}")
    if any(calendar.get(day) is None for day in observations):
        raise ValueError("checkpoint evidence requires a covered trading session")

    if outside := observations.keys() - dates:
        raise ValueError(
            f"checkpoint evidence outside the observation window at {min(outside)}"
        )
    window = {day: calendar[day] for day in dates}
    if invalid := [
        day
        for day, cutoff in window.items()
        if cutoff is not None and cutoff.astimezone(_SHANGHAI).date() - day != offset
    ]:
        raise ValueError(
            f"cutoff falls outside its declared date offset at {invalid[0]}"
        )
    return window


def evaluate(ledger: ReadinessLedger) -> dict[str, object]:
    """Check the current streak against a complete reviewed calendar."""
    calendar = _calendar_window(ledger)
    observations = {day.trade_date: day for day in ledger.observations}
    sessions: list[dict[str, object]] = []
    streak: list[date] = []
    previous_deadline: datetime | None = None
    for day, deadline in calendar.items():
        if deadline is None or deadline < ledger.deployed_at:
            continue
        if previous_deadline is not None and deadline <= previous_deadline:
            raise ValueError(f"invalid cutoff chronology for {day}")
        previous_deadline = deadline
        item = observations.get(day)
        if item is not None and (
            deadline > ledger.as_of or item.recorded_at > ledger.as_of
        ):
            item = None

        result = _checkpoint_result(ledger, deadline, item)
        if result == "on_time":
            streak.append(day)
        elif result != "pending":
            streak.clear()
        recovered_at = item.recovered_at if item is not None else None
        if recovered_at is not None and recovered_at > ledger.as_of:
            recovered_at = None
        if recovered_at is not None and recovered_at <= deadline:
            raise ValueError(f"recovery must follow the original cutoff for {day}")
        sessions.append(
            {
                "trade_date": day,
                "deadline": deadline,
                "result": result,
                "original": item.outcome if item is not None else None,
                "cutoff_at": item.cutoff_at if item is not None else None,
                "recorded_at": item.recorded_at if item is not None else None,
                "evidence_ref": item.evidence_ref if item is not None else None,
                "worker_revision": item.worker_revision if item is not None else None,
                "recovered_at": recovered_at,
            }
        )

    return {
        "purpose": ledger.purpose,
        "checkpoint": ledger.checkpoint,
        "deadline_day_offset": ledger.deadline_day_offset,
        "policy_ref": ledger.policy_ref,
        "calendar_ref": ledger.calendar_ref,
        "deployed_at": ledger.deployed_at,
        "as_of": ledger.as_of,
        "consecutive_on_time": len(streak),
        "five_day_on_time": len(streak) >= _REQUIRED_SESSIONS,
        "qualifying_trade_dates": streak[-_REQUIRED_SESSIONS:]
        if len(streak) >= _REQUIRED_SESSIONS
        else [],
        "sessions": sessions,
    }


def _checkpoint_result(
    ledger: ReadinessLedger, deadline: datetime, item: OriginalCheckpoint | None
) -> str:
    if deadline > ledger.as_of:
        return "pending"
    if item is None:
        return "missing"
    if (
        item.mode != "natural"
        or item.worker_revision not in ledger.accepted_worker_revisions
        or not ledger.deployed_at <= item.started_at <= item.recorded_at
        or item.recorded_at < deadline
        or item.cutoff_at != deadline
    ):
        return "ineligible"
    if item.outcome != "ready_by_deadline":
        return item.outcome
    if (
        item.qualified_at is None
        or not ledger.deployed_at <= item.qualified_at <= deadline
        or item.qualified_at.astimezone(_SHANGHAI).date() < item.trade_date
    ):
        return "unverified"
    return "on_time"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    args = parser.parse_args()
    try:
        report = evaluate(
            ReadinessLedger.model_validate_json(args.ledger.read_bytes(), strict=True)
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    sys.stdout.write(
        json.dumps(report, default=str, ensure_ascii=False, indent=2) + "\n"
    )
    return 0 if report["five_day_on_time"] is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
