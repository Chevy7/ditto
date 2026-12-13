"""Record one post-market candidate-reason and next-day-plan revision."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ditto_application.account_review_contracts import AccountPeriodReviewReader
from ditto_application.exceptions import AppCommandError
from ditto_application.next_day_plan_contracts import (
    NextDayPlanFactory,
    NextDayPlanMaterial,
    NextDayPlanRecorder,
    NextDayPlanScreenerSourceInput,
    NextDayPlanView,
    PlanClock,
)
from ditto_application.research_judgment_contracts import ResearchJudgmentReader

__all__ = ["RecordNextDayPlan", "RecordNextDayPlanRequest"]


@dataclass(frozen=True, slots=True)
class RecordNextDayPlanRequest:
    """Exact user record: one observation date, reasons and the next plan."""

    observation_date: str
    candidate_notes: tuple[tuple[int, str], ...]
    next_day_plan: str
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


_JUDGMENT_ID_PREFIX = "research-judgment:sha256:"
_REVIEW_ID_PREFIX = "account-review:sha256:"


class RecordNextDayPlan:
    """Validate one record, stamp the server clock and append it."""

    def __init__(
        self,
        *,
        factory: NextDayPlanFactory,
        recorder: NextDayPlanRecorder,
        clock: PlanClock,
        judgment_reader: ResearchJudgmentReader,
        review_reader: AccountPeriodReviewReader,
    ) -> None:
        self._factory = factory
        self._recorder = recorder
        self._clock = clock
        self._judgment_reader = judgment_reader
        self._review_reader = review_reader

    def record(self, request: RecordNextDayPlanRequest) -> NextDayPlanView:
        """Persist one immutable plan revision and return its exact view."""
        observation_date = _observation_date(request.observation_date)
        notes = _candidate_notes(request.candidate_notes)
        plan_text = _text(request.next_day_plan, field_name="next_day_plan")
        source_judgment_id = self._existing_judgment_id(
            _source_judgment_id(request.source_judgment_id)
        )
        source_review_id = self._existing_review_id(
            _source_review_id(request.source_review_id)
        )
        view = self._factory.create(
            NextDayPlanMaterial(
                observation_date=observation_date,
                candidate_notes=notes,
                next_day_plan=plan_text,
                created_at=self._clock(),
                source_judgment_id=source_judgment_id,
                source_review_id=source_review_id,
                account_id=request.account_id,
                screener_sources=request.screener_sources,
                structured_condition=request.structured_condition,
                planned_entry=request.planned_entry,
                planned_stop=request.planned_stop,
                planned_target=request.planned_target,
                risk_1r=request.risk_1r,
                tags=request.tags,
                signal_id=request.signal_id,
            )
        )
        return self._recorder.save(view)

    def _existing_judgment_id(self, value: str | None) -> str | None:
        """Fail closed: a cited source judgment must already be saved."""
        if value is None:
            return None
        if self._judgment_reader.get(value) is None:
            raise AppCommandError(
                f"Source judgment has never been saved: {value}",
                details={
                    "code": "SOURCE_JUDGMENT_NOT_FOUND",
                    "reason": "source_judgment_not_found",
                    "source_judgment_id": value,
                },
            )
        return value

    def _existing_review_id(self, value: str | None) -> str | None:
        """Fail closed: a cited source review must already be saved."""
        if value is None:
            return None
        if self._review_reader.get(value) is None:
            raise AppCommandError(
                f"Source review has never been saved: {value}",
                details={
                    "code": "SOURCE_REVIEW_NOT_FOUND",
                    "reason": "source_review_not_found",
                    "source_review_id": value,
                },
            )
        return value


def _observation_date(value: str) -> str:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise AppCommandError("observation_date must be an ISO calendar date") from exc
    if parsed.isoformat() != value:
        raise AppCommandError("observation_date must be a canonical ISO date")
    return value


def _candidate_notes(
    values: tuple[tuple[int, str], ...],
) -> tuple[tuple[int, str], ...]:
    if not values:
        raise AppCommandError("candidate reasons are required")
    notes = tuple(
        (instrument_id, _text(reason, field_name="candidate reason"))
        for instrument_id, reason in values
    )
    ids = [item[0] for item in notes]
    if any(value <= 0 for value in ids) or len(set(ids)) != len(ids):
        raise AppCommandError("candidates must be unique positive identities")
    return notes


def _text(value: str, *, field_name: str) -> str:
    if not value or value != value.strip():
        raise AppCommandError(f"{field_name} must be a non-empty unpadded text")
    return value


def _source_judgment_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not value.startswith(_JUDGMENT_ID_PREFIX) or value != value.strip():
        raise AppCommandError(
            "source_judgment_id must follow research-judgment:sha256:{hash}"
        )
    return value


def _source_review_id(value: str | None) -> str | None:
    if value is None:
        return None
    if not value.startswith(_REVIEW_ID_PREFIX) or value != value.strip():
        raise AppCommandError(
            "source_review_id must follow account-review:sha256:{hash}"
        )
    return value
