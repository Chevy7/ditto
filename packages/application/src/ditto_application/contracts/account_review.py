"""Narrow persistence ports for saved AccountPeriodReview entities."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from ditto_analysis.research.reviews import AccountPeriodReview

__all__ = [
    "AccountPeriodReviewReader",
    "AccountPeriodReviewRecorder",
    "ReviewClock",
]


class AccountPeriodReviewRecorder(Protocol):
    """Append-only persistence port for saved account period reviews."""

    def save(self, value: AccountPeriodReview, /) -> AccountPeriodReview:
        """Persist one review and return the authoritative stored entry."""
        ...


class AccountPeriodReviewReader(Protocol):
    """Exact read port backed by the append-only review store."""

    def get(self, review_id: str) -> AccountPeriodReview | None:
        """Return one exact review or None when never saved."""
        ...

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReview, ...]:
        """Return the most recently saved reviews, newest first."""
        ...


ReviewClock = Callable[[], datetime]
