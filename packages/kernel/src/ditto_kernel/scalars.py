"""Pure scalar parsing and domain-invariant validation primitives."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime

__all__ = [
    "finite_float",
    "require_calendar_date",
    "require_unpadded_text",
    "require_utc_datetime",
]


def finite_float(value: object) -> float | None:
    """Return finite ``float`` for numeric scalars (excluding ``bool``)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        try:
            converted = float(value)
        except OverflowError:
            return None
        return converted if math.isfinite(converted) else None
    return None


def require_unpadded_text(value: object, *, field_name: str) -> str:
    """Require a non-empty ``str`` with no leading or trailing whitespace."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"{field_name} must be a non-empty unpadded string")
    return value


def require_utc_datetime(value: object, *, field_name: str) -> datetime:
    """Require a timezone-aware ``datetime`` and normalize it to UTC."""
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError(f"{field_name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def require_calendar_date(value: object, *, field_name: str) -> date:
    """Require a plain calendar ``date`` (rejecting ``datetime`` subclasses)."""
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError(f"{field_name} must be a plain calendar date")
    return value
