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
    """Membership changes require both business effectiveness and disclosure."""
    if observed is not None:
        return max(membership_close(day), membership_disclosure(observed))
    if inferred:
        return membership_close(day)
    raise ValueError("membership transition has no observation time")
