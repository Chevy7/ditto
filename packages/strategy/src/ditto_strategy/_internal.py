"""Internal shared utilities for ditto_strategy — NOT public API."""

from __future__ import annotations

from datetime import UTC, datetime

__all__ = ["utc_now"]


def utc_now() -> str:
    """
    Return current UTC timestamp in RFC 3339 format (second precision).

    Format: ``2026-05-11T12:34:56Z`` (UTC ``Z`` suffix, no microseconds).
    Intended for SQLite lifecycle timestamps where second-level granularity is
    sufficient.
    """
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
