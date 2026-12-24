"""Narrow persistence ports for post-market NextDayPlan entities."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from ditto_analysis.research.plans import NextDayPlan

__all__ = [
    "NextDayPlanReader",
    "NextDayPlanRecorder",
    "PlanClock",
]


class NextDayPlanRecorder(Protocol):
    """Append-only persistence port for recorded next-day plans."""

    def save(self, value: NextDayPlan, /) -> NextDayPlan:
        """Persist one plan and return the authoritative stored entry."""
        ...


class NextDayPlanReader(Protocol):
    """Exact read port backed by the append-only plan store."""

    def get(self, plan_id: str) -> NextDayPlan | None:
        """Return one exact plan or None when never recorded."""
        ...

    def list_recent(self, *, limit: int = 20) -> tuple[NextDayPlan, ...]:
        """Return the most recently recorded plans, newest first."""
        ...

    def list_by_observation(
        self, observation_date: str, *, limit: int = 20
    ) -> tuple[NextDayPlan, ...]:
        """Return plans recorded under one exact original observation date."""
        ...


PlanClock = Callable[[], datetime]
