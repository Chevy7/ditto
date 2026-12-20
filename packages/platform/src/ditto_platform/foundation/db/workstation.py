"""Nominal DI binding tokens for ADR 0024 ``workstation.sqlite`` and legacy compat."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from ditto_platform.foundation.db.sqlite_pool import SQLitePool

__all__ = [
    "LegacyCompatDatabase",
    "WorkstationDatabase",
    "format_utc_iso",
    "utc_iso_now",
]


@dataclass(frozen=True, slots=True)
class WorkstationDatabase:
    """Nominal workstation database binding selected by the composition root."""

    pool: SQLitePool
    schema_initialized: bool = False


@dataclass(frozen=True, slots=True)
class LegacyCompatDatabase:
    """Ephemeral disposable runtime SQLite pool for retiring pre-local-219 routes."""

    pool: SQLitePool
    schema_initialized: bool = False


def format_utc_iso(value: datetime | str) -> str:
    """Normalize an aware datetime or ISO string to UTC ISO-8601 ending in ``Z``."""
    if isinstance(value, datetime):
        dt = (
            value.astimezone(UTC)
            if value.tzinfo is not None
            else value.replace(tzinfo=UTC)
        )
        return dt.isoformat().replace("+00:00", "Z")
    text = value.strip()
    if not text:
        return utc_iso_now()
    if text.endswith("Z"):
        return text
    if text.endswith("+00:00"):
        return f"{text[:-6]}Z"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text.replace(" ", "T") + "Z"
    dt = (
        parsed.astimezone(UTC)
        if parsed.tzinfo is not None
        else parsed.replace(tzinfo=UTC)
    )
    return dt.isoformat().replace("+00:00", "Z")


def utc_iso_now() -> str:
    """Return current UTC timestamp in canonical ISO-8601 ``...Z`` form."""
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")
