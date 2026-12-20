"""Shared HTTP QueryClock dependency and cutoff conversion helpers."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from ditto_kernel.query_clock import QueryClock, QueryPhase
from fastapi import Query
from pydantic import BaseModel, ConfigDict

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

__all__ = [
    "SHANGHAI_TZ",
    "QueryClockParams",
    "RequiredQueryClockParams",
    "clock_daily_end_bound",
    "clock_to_shanghai_cutoff",
    "resolve_optional_clock",
]


def clock_to_shanghai_cutoff(
    as_of_date: date, phase: QueryPhase = "POST_CLOSE"
) -> datetime:
    """Convert ``(as_of_date, phase)`` to a timezone-aware Asia/Shanghai cutoff."""
    if phase == "PRE_OPEN":
        return datetime.combine(as_of_date, time(9, 0), tzinfo=SHANGHAI_TZ)
    return datetime.combine(as_of_date, time(20, 30), tzinfo=SHANGHAI_TZ)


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


def resolve_optional_clock(
    as_of_date: date | None,
    phase: QueryPhase = "POST_CLOSE",
) -> QueryClock | None:
    """Build a ``QueryClock`` when ``as_of_date`` is present."""
    if as_of_date is None:
        return None
    return QueryClock(as_of_date=as_of_date, phase=phase)


class QueryClockParams(BaseModel):
    """Optional PIT QueryClock query parameters (as_of_date + phase)."""

    model_config = ConfigDict(extra="forbid")

    as_of_date: Annotated[
        date | None,
        Query(description="PIT 观察截止日期 (YYYY-MM-DD); 省略时读取最新可用"),
    ] = None
    phase: Annotated[
        QueryPhase,
        Query(
            description=(
                "日内时相: PRE_OPEN (盘前仅见前日收盘) 或 POST_CLOSE (盘后可见当日收盘)"
            )
        ),
    ] = "POST_CLOSE"

    def to_clock(self) -> QueryClock | None:
        """Convert optional query parameters to a QueryClock when set."""
        return resolve_optional_clock(self.as_of_date, self.phase)

    def to_cutoff(self) -> datetime | None:
        """Convert optional query parameters to a Shanghai cutoff datetime."""
        if self.as_of_date is None:
            return None
        return clock_to_shanghai_cutoff(self.as_of_date, self.phase)


class RequiredQueryClockParams(BaseModel):
    """Required PIT QueryClock query parameters (as_of_date + phase)."""

    model_config = ConfigDict(extra="forbid")

    as_of_date: Annotated[
        date,
        Query(description="PIT 观察截止日期 (YYYY-MM-DD)"),
    ]
    phase: Annotated[
        QueryPhase,
        Query(
            description=(
                "日内时相: PRE_OPEN (盘前仅见前日收盘) 或 POST_CLOSE (盘后可见当日收盘)"
            )
        ),
    ] = "POST_CLOSE"

    def to_clock(self) -> QueryClock:
        """Convert required query parameters to a QueryClock."""
        return QueryClock(as_of_date=self.as_of_date, phase=self.phase)

    def to_cutoff(self) -> datetime:
        """Convert required query parameters to a Shanghai cutoff datetime."""
        return clock_to_shanghai_cutoff(self.as_of_date, self.phase)
