"""Shared HTTP QueryClock cutoff helpers and Idempotency-Key header aliases."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from ditto_kernel.query_clock import QueryClock, QueryPhase
from fastapi import Header

from ditto_apps.errors import UnprocessableEntityError

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

IdempotencyKeyHeader = Annotated[
    str,
    Header(alias="Idempotency-Key", min_length=1, max_length=256),
]
OptionalIdempotencyKeyHeader = Annotated[
    str | None,
    Header(alias="Idempotency-Key", min_length=1, max_length=256),
]

__all__ = [
    "SHANGHAI_TZ",
    "IdempotencyKeyHeader",
    "OptionalIdempotencyKeyHeader",
    "clock_daily_end_bound",
    "clock_to_close_cutoff",
    "clock_to_shanghai_cutoff",
    "resolve_window_clock",
]


def clock_to_shanghai_cutoff(
    as_of_date: date, phase: QueryPhase = "POST_CLOSE"
) -> datetime:
    """Convert ``(as_of_date, phase)`` to a Wave-1 publication cutoff (CST)."""
    if phase == "PRE_OPEN":
        return datetime.combine(as_of_date, time(9, 0), tzinfo=SHANGHAI_TZ)
    return datetime.combine(as_of_date, time(20, 30), tzinfo=SHANGHAI_TZ)


def clock_to_close_cutoff(
    as_of_date: date, phase: QueryPhase = "POST_CLOSE"
) -> datetime:
    """Convert ``(as_of_date, phase)`` to an A-share session close cutoff (15:00)."""
    if phase == "PRE_OPEN":
        return datetime.combine(as_of_date, time(9, 0), tzinfo=SHANGHAI_TZ)
    return datetime.combine(as_of_date, time(15, 0), tzinfo=SHANGHAI_TZ)


def clock_daily_end_bound(
    as_of_date: date,
    phase: QueryPhase = "POST_CLOSE",
    requested_end: date | None = None,
) -> date:
    """Resolve inclusive daily trade_date upper bound from ``(as_of_date, phase)``."""
    clock_bound = as_of_date - timedelta(days=1) if phase == "PRE_OPEN" else as_of_date
    if requested_end is None:
        return clock_bound
    return min(requested_end, clock_bound)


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
