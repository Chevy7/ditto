"""Application-owned contract for post-market next-day plans."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol

__all__ = [
    "NextDayPlanFactory",
    "NextDayPlanMaterial",
    "NextDayPlanReader",
    "NextDayPlanRecorder",
    "NextDayPlanScreenerSourceInput",
    "NextDayPlanView",
    "PlanCandidateNoteView",
    "PlanClock",
    "PlanScreenerSourceView",
]


@dataclass(frozen=True, slots=True)
class NextDayPlanScreenerSourceInput:
    """One screener source carried into NextDayPlan creation."""

    screener_id: str
    screener_name: str
    observation_date: str
    comparison_date: str | None = None
    change_kind: Literal["added", "exited", "matched"] = "matched"
    hit_value: float | None = None
    threshold: float | None = None


@dataclass(frozen=True, slots=True)
class NextDayPlanMaterial:
    """Complete immutable material passed to the isolated analysis plane."""

    observation_date: str
    candidate_notes: tuple[tuple[int, str], ...]
    next_day_plan: str
    created_at: datetime
    source_judgment_id: str | None = None
    source_review_id: str | None = None
    account_id: str | None = None
    screener_sources: tuple[NextDayPlanScreenerSourceInput, ...] = ()
    structured_condition: str | None = None
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None


class PlanScreenerSourceView(Protocol):
    """Narrow structural view of one screener source attached to a plan."""

    @property
    def screener_id(self) -> str:
        """Return the originating screener identifier."""
        ...

    @property
    def screener_name(self) -> str:
        """Return the originating screener display name."""
        ...

    @property
    def observation_date(self) -> date:
        """Return the screener observation date."""
        ...

    @property
    def comparison_date(self) -> date | None:
        """Return the prior comparable snapshot date if any."""
        ...

    @property
    def change_kind(self) -> Literal["added", "exited", "matched"]:
        """Return whether the instrument was added, exited, or matched."""
        ...

    @property
    def hit_value(self) -> float | None:
        """Return the screener metric hit value."""
        ...

    @property
    def threshold(self) -> float | None:
        """Return the screener rule threshold."""
        ...


class PlanCandidateNoteView(Protocol):
    """Narrow candidate note shape shared with the analysis plane."""

    @property
    def instrument_id(self) -> int:
        """Return the candidate's instrument identity."""
        ...

    @property
    def reason(self) -> str:
        """Return the recorded reason this candidate stays on the list."""
        ...


class NextDayPlanView(Protocol):
    """Narrow structural result returned by an analysis-plane factory."""

    @property
    def plan_id(self) -> str:
        """Return the immutable next-day-plan identity."""
        ...

    @property
    def observation_date(self) -> date:
        """Return the original observation date the plan was made under."""
        ...

    @property
    def candidate_notes(self) -> tuple[PlanCandidateNoteView, ...]:
        """Return each candidate identity with its recorded reason."""
        ...

    @property
    def next_day_plan(self) -> str:
        """Return the recorded plan text for the next session."""
        ...

    @property
    def created_at(self) -> datetime:
        """Return the server-stamped recording instant."""
        ...

    @property
    def schema_version(self) -> int:
        """Return the plan schema version."""
        ...

    @property
    def source_judgment_id(self) -> str | None:
        """Return the optional research judgment this plan continues."""
        ...

    @property
    def source_review_id(self) -> str | None:
        """Return the optional account review this plan grew out of."""
        ...

    @property
    def account_id(self) -> str | None:
        """Return optional explicit account ownership (None = pure observation)."""
        ...

    @property
    def screener_sources(self) -> tuple[PlanScreenerSourceView, ...]:
        """Return screener change sources cited by this plan."""
        ...

    @property
    def structured_condition(self) -> str | None:
        """Return optional structured condition copied from screener."""
        ...

    @property
    def planned_entry(self) -> Decimal | None:
        """Return optional planned entry price."""
        ...

    @property
    def planned_stop(self) -> Decimal | None:
        """Return optional planned stop price."""
        ...

    @property
    def planned_target(self) -> Decimal | None:
        """Return optional planned target price."""
        ...

    @property
    def risk_1r(self) -> Decimal | None:
        """Return optional planned 1R risk amount."""
        ...

    @property
    def tags(self) -> tuple[str, ...]:
        """Return optional PA/ICT/Wyckoff/discipline tags."""
        ...

    @property
    def signal_id(self) -> str | None:
        """Return optional linked signal identity."""
        ...


class NextDayPlanFactory(Protocol):
    """Port implemented only at the apps composition boundary."""

    def create(self, material: NextDayPlanMaterial) -> NextDayPlanView:
        """Validate and create one immutable analysis-owned plan."""
        ...


class NextDayPlanRecorder(Protocol):
    """Append-only persistence port for recorded plans."""

    def save(self, plan: NextDayPlanView) -> NextDayPlanView:
        """
        Persist one plan and return the authoritative stored entry.

        An exact replay keeps the first-recorded entry (and its timestamp).
        """
        ...


class NextDayPlanReader(Protocol):
    """Exact read port backed by the append-only plan store."""

    def get(self, plan_id: str) -> NextDayPlanView | None:
        """Return one exact plan or None when never recorded."""
        ...

    def list_recent(self, *, limit: int = 20) -> tuple[NextDayPlanView, ...]:
        """Return the most recently recorded plans, newest first."""
        ...

    def list_by_observation(
        self, observation_date: str, *, limit: int = 20
    ) -> tuple[NextDayPlanView, ...]:
        """Return plans recorded under one exact original observation date."""
        ...


PlanClock = Callable[[], datetime]
