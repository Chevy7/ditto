"""
Two-phase business-time PIT query clock (ADR 0021).

Zero third-party dependencies, zero I/O, and strictly fail-closed: callers must
supply an explicit ``as_of_date`` and ``phase`` (``PRE_OPEN`` or ``POST_CLOSE``);
wall-clock ``date.today()`` is never substituted implicitly.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import IntEnum
from typing import Final, Literal

__all__ = [
    "DEFAULT_PIT_TIME_COLUMN",
    "PIT_POLICY_FAIL_CLOSED",
    "POST_CLOSE",
    "PRE_OPEN",
    "ClockPhase",
    "QueryClock",
    "QueryPhase",
]

DEFAULT_PIT_TIME_COLUMN: Final[str] = "knowledge_date"
PIT_POLICY_FAIL_CLOSED: Final[str] = "knowledge_date_fail_closed"

type QueryPhase = Literal["PRE_OPEN", "POST_CLOSE"]

PRE_OPEN: Final[QueryPhase] = "PRE_OPEN"
POST_CLOSE: Final[QueryPhase] = "POST_CLOSE"


class ClockPhase(IntEnum):
    """Totally ordered business-time decision phase (``PRE_OPEN < POST_CLOSE``)."""

    PRE_OPEN = 0  # 09:00 CST 早盘集合竞价前
    POST_CLOSE = 1  # 20:30 CST 晚间收盘跑批后

    @classmethod
    def from_query_phase(cls, phase: QueryPhase) -> ClockPhase:
        """Convert a canonical ``QueryPhase`` literal into a ``ClockPhase`` enum."""
        if phase == PRE_OPEN:
            return cls.PRE_OPEN
        if phase == POST_CLOSE:
            return cls.POST_CLOSE
        msg = f"Unsupported QueryPhase: {phase!r}"
        raise ValueError(msg)


_PHASE_RANK: Final[dict[str, int]] = {
    PRE_OPEN: int(ClockPhase.PRE_OPEN),
    POST_CLOSE: int(ClockPhase.POST_CLOSE),
}
_BEIJING_CUTOFF_LABELS: Final[dict[str, str]] = {
    PRE_OPEN: "09:00 CST",
    POST_CLOSE: "20:30 CST",
}


@dataclass(frozen=True, slots=True)
class QueryClock:
    """
    Immutable dual-phase business-time PIT query clock.

    Total order invariant:
        ``PRE_OPEN(D) < POST_CLOSE(D) < PRE_OPEN(D + 1)``
    """

    as_of_date: date
    phase: QueryPhase

    def __post_init__(self) -> None:
        """Validate strict ``date`` (non-datetime) and allowed phase values."""
        if type(self.as_of_date) is not date:
            if isinstance(self.as_of_date, datetime):
                msg = (
                    "QueryClock.as_of_date must be a calendar date, not datetime "
                    + "(avoid timezone ambiguity)"
                )
                raise TypeError(msg)
            type_name = type(self.as_of_date).__name__
            msg = f"QueryClock.as_of_date must be a date, got {type_name}"
            raise TypeError(msg)
        if self.phase not in _PHASE_RANK:
            msg = (
                "QueryClock.phase must be 'PRE_OPEN' or 'POST_CLOSE', "
                + f"got {self.phase!r}"
            )
            raise ValueError(msg)

    @classmethod
    def pre_open(cls, as_of_date: date) -> QueryClock:
        """Create a pre-open clock (09:00 CST) for ``as_of_date``."""
        return cls(as_of_date=as_of_date, phase=PRE_OPEN)

    @classmethod
    def post_close(cls, as_of_date: date) -> QueryClock:
        """Create a post-close clock (20:30 CST) for ``as_of_date``."""
        return cls(as_of_date=as_of_date, phase=POST_CLOSE)

    @classmethod
    def parse(
        cls,
        as_of_date: date | str | None,
        phase: str | None,
    ) -> QueryClock:
        """Parse explicit date and phase inputs; fail closed if missing or malformed."""
        if as_of_date is None:
            msg = "QueryClock requires an explicit as_of_date (fail-closed)"
            raise ValueError(msg)
        if isinstance(as_of_date, datetime):
            msg = "QueryClock.as_of_date must be a calendar date, not datetime"
            raise TypeError(msg)
        if isinstance(as_of_date, str):
            raw = as_of_date.strip()
            try:
                resolved_date = date.fromisoformat(raw)
            except ValueError as error:
                msg = (
                    "Invalid QueryClock as_of_date (expected YYYY-MM-DD): "
                    + f"{as_of_date!r}"
                )
                raise ValueError(msg) from error
            if raw != resolved_date.isoformat():
                msg = (
                    "Invalid QueryClock as_of_date (expected YYYY-MM-DD): "
                    + f"{as_of_date!r}"
                )
                raise ValueError(msg)
        else:
            resolved_date = as_of_date

        if phase == PRE_OPEN:
            return cls(as_of_date=resolved_date, phase=PRE_OPEN)
        if phase == POST_CLOSE:
            return cls(as_of_date=resolved_date, phase=POST_CLOSE)
        msg = f"QueryClock requires phase 'PRE_OPEN' or 'POST_CLOSE', got {phase!r}"
        raise ValueError(msg)

    @property
    def clock_phase(self) -> ClockPhase:
        """Return the totally ordered ``ClockPhase`` enum for this clock."""
        return ClockPhase.from_query_phase(self.phase)

    def slot_key(self) -> tuple[date, int]:
        """Return the totally ordered ``(as_of_date, phase_rank)`` tuple."""
        return (self.as_of_date, _PHASE_RANK[self.phase])

    def to_cache_key(self) -> str:
        """Return a canonical cache key fragment binding both date and phase."""
        return f"{self.as_of_date.isoformat()}:{self.phase}"

    def beijing_cutoff_label(self) -> str:
        """Return the documented Beijing cutoff label for display and audit logs."""
        return _BEIJING_CUTOFF_LABELS[self.phase]

    def __lt__(self, other: object) -> bool:
        """Compare whether this clock slot precedes ``other``."""
        if not isinstance(other, QueryClock):
            return NotImplemented
        return self.slot_key() < other.slot_key()

    def __le__(self, other: object) -> bool:
        """Compare whether this clock slot precedes or equals ``other``."""
        if not isinstance(other, QueryClock):
            return NotImplemented
        return self.slot_key() <= other.slot_key()

    def __gt__(self, other: object) -> bool:
        """Compare whether this clock slot follows ``other``."""
        if not isinstance(other, QueryClock):
            return NotImplemented
        return self.slot_key() > other.slot_key()

    def __ge__(self, other: object) -> bool:
        """Compare whether this clock slot follows or equals ``other``."""
        if not isinstance(other, QueryClock):
            return NotImplemented
        return self.slot_key() >= other.slot_key()
