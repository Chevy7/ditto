"""Application-owned contract for saved account period reviews."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

__all__ = [
    "AccountPeriodReviewFactory",
    "AccountPeriodReviewMaterial",
    "AccountPeriodReviewReader",
    "AccountPeriodReviewRecorder",
    "AccountPeriodReviewView",
    "ReviewClock",
]


@dataclass(frozen=True, slots=True)
class AccountPeriodReviewMaterial:
    """Complete immutable material passed to the isolated analysis plane."""

    account_kind: str
    account_id: str
    start_date: str
    end_date: str
    judgment: str
    deviation: str
    improvement: str
    created_at: datetime
    evidence_ids: tuple[str, ...]
    session_id: str | None = None


class AccountPeriodReviewView(Protocol):
    """Narrow structural result returned by an analysis-plane factory."""

    @property
    def review_id(self) -> str:
        """Return the immutable account-review identity."""
        ...

    @property
    def account_kind(self) -> str:
        """Return the reviewed account kind (manual, paper or model)."""
        ...

    @property
    def account_id(self) -> str:
        """Return the reviewed account (or strategy) identity."""
        ...

    @property
    def start_date(self) -> date:
        """Return the original reviewed window start."""
        ...

    @property
    def end_date(self) -> date:
        """Return the original reviewed window end."""
        ...

    @property
    def session_id(self) -> str | None:
        """Return the optional paper session the review is bound to."""
        ...

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        """Return the cited evidence identities in recorder order."""
        ...

    @property
    def judgment(self) -> str:
        """Return the recorded judgment text."""
        ...

    @property
    def deviation(self) -> str:
        """Return the recorded deviation text."""
        ...

    @property
    def improvement(self) -> str:
        """Return the recorded improvement text."""
        ...

    @property
    def created_at(self) -> datetime:
        """Return the server-stamped recording instant."""
        ...

    @property
    def schema_version(self) -> int:
        """Return the review schema version."""
        ...


class AccountPeriodReviewFactory(Protocol):
    """Port implemented only at the apps composition boundary."""

    def create(self, material: AccountPeriodReviewMaterial) -> AccountPeriodReviewView:
        """Validate and create one immutable analysis-owned review."""
        ...


class AccountPeriodReviewRecorder(Protocol):
    """Append-only persistence port for saved reviews."""

    def save(self, review: AccountPeriodReviewView) -> AccountPeriodReviewView:
        """
        Persist one review and return the authoritative stored entry.

        An exact replay keeps the first-recorded entry (and its timestamp).
        """
        ...


class AccountPeriodReviewReader(Protocol):
    """Exact read port backed by the append-only review store."""

    def get(self, review_id: str) -> AccountPeriodReviewView | None:
        """Return one exact review or None when never saved."""
        ...

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReviewView, ...]:
        """Return the most recently saved reviews, newest first."""
        ...


ReviewClock = Callable[[], datetime]
