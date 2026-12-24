"""Shared route helpers for Factor Lab and Dual-Speed Backtest HTTP endpoints."""

from __future__ import annotations

from datetime import date

from ditto_kernel.query_clock import QueryClock

from ditto_apps.api.errors import UnprocessableEntityError


def resolve_window_clock(
    start_date: date,
    end_date: date,
    as_of_date: date | None,
) -> QueryClock:
    """Validate ``start_date <= end_date`` and build the PIT QueryClock."""
    if start_date > end_date:
        raise UnprocessableEntityError(
            "start_date must be on or before end_date",
            error_code="INVALID_DATE_RANGE",
        )
    return QueryClock.post_close(as_of_date or end_date)


__all__ = [
    "resolve_window_clock",
]
