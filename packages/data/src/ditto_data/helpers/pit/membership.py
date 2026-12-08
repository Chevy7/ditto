"""Visibility clocks for daily security membership observations."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

_SHANGHAI = ZoneInfo("Asia/Shanghai")


def membership_close(day: date) -> datetime:
    """Daily effective dates become active at the session close."""
    return datetime.combine(day, time(15), _SHANGHAI).astimezone(UTC)


def membership_disclosure(value: object) -> datetime:
    """A date-only observation is usable after its local date."""
    raw = str(value)
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        timestamp = datetime.fromisoformat(raw)
        if timestamp.utcoffset() is None:
            raise ValueError(
                "membership disclosure timestamp must be timezone aware"
            ) from None
        return timestamp.astimezone(UTC)
    return datetime.combine(day + timedelta(days=1), time.min, _SHANGHAI).astimezone(
        UTC
    )


def membership_transition(day: date, observed: object, *, inferred: bool) -> datetime:
    """
    Place a membership change at the close of its effective day.

    The observation only proves the interval was actually seen (ADR 0020); when it
    was seen does not move the change.
    """
    if observed is None and not inferred:
        raise ValueError("membership transition has no observation time")
    return membership_close(day)
