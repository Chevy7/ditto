"""Application config helper utilities."""

from __future__ import annotations

from datetime import UTC, datetime


def now_iso() -> str:
    """
    Return current UTC timestamp in ISO 8601 format with microsecond precision.

    Format: ``2026-05-11T12:34:56.789012+00:00`` (UTC offset ``+00:00``).
    Intended for materialization manifests, publication records, and research
    dataset metadata where sub-second precision is required.
    """
    return datetime.now(UTC).isoformat()
