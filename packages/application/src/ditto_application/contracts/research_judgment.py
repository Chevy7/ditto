"""Narrow persistence ports for saved ResearchJudgment entities."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Protocol

from ditto_analysis.research.judgments import ResearchJudgment

__all__ = [
    "JudgmentClock",
    "ResearchJudgmentReader",
    "ResearchJudgmentRecorder",
]


class ResearchJudgmentRecorder(Protocol):
    """Append-only persistence port for saved research judgments."""

    def save(self, value: ResearchJudgment, /) -> ResearchJudgment:
        """Persist one judgment and return the authoritative stored entry."""
        ...


class ResearchJudgmentReader(Protocol):
    """Exact read port backed by the append-only judgment store."""

    def get(self, judgment_id: str) -> ResearchJudgment | None:
        """Return one exact judgment or None when never saved."""
        ...

    def list_recent(self, *, limit: int = 20) -> tuple[ResearchJudgment, ...]:
        """Return the most recently saved judgments, newest first."""
        ...


JudgmentClock = Callable[[], datetime]
