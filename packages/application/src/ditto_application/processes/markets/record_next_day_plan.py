"""Record one post-market candidate-reason and next-day-plan revision."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from ditto_analysis.errors import AccountPeriodReviewIntegrityError
from ditto_analysis.research.plans import (
    NextDayPlan,
    PlanCandidateNote,
    PlanScreenerSource,
)
from ditto_kernel.identity import InstrumentId

from ditto_application.contracts.account_review import AccountPeriodReviewReader
from ditto_application.contracts.next_day_plan import (
    NextDayPlanRecorder,
    PlanClock,
)
from ditto_application.contracts.research_judgment import ResearchJudgmentReader
from ditto_application.exceptions import AppCommandError

__all__ = [
    "NextDayPlanScreenerSourceInput",
    "RecordNextDayPlan",
    "RecordNextDayPlanRequest",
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
        recorder: NextDayPlanRecorder,
        clock: PlanClock,
        judgment_reader: ResearchJudgmentReader,
        review_reader: AccountPeriodReviewReader,
    ) -> None:
        self._recorder = recorder
        self._clock = clock
        self._judgment_reader = judgment_reader
        self._review_reader = review_reader

    def record(self, request: RecordNextDayPlanRequest) -> NextDayPlan:
        """Persist one immutable plan revision and return its exact domain entity."""
        observation_date = _observation_date(request.observation_date)
        notes = _candidate_notes(request.candidate_notes)
        plan_text = _text(request.next_day_plan, field_name="next_day_plan")
        source_judgment_id = self._existing_judgment_id(
            _source_judgment_id(request.source_judgment_id)
        )
        source_review_id = self._existing_review_id(
            _source_review_id(request.source_review_id)
        )
        try:
            plan = NextDayPlan(
                observation_date=observation_date,
                candidate_notes=tuple(
                    PlanCandidateNote(
                        instrument_id=InstrumentId(instrument_id), reason=reason
                    )
                    for instrument_id, reason in notes
                ),
                next_day_plan=plan_text,
                created_at=self._clock(),
                source_judgment_id=source_judgment_id,
                source_review_id=source_review_id,
                account_id=request.account_id,
                screener_sources=tuple(
                    PlanScreenerSource(
                        screener_id=src.screener_id,
                        screener_name=src.screener_name,
                        observation_date=_observation_date(src.observation_date),
                        comparison_date=(
                            _observation_date(src.comparison_date)
                            if src.comparison_date is not None
                            else None
                        ),
                        change_kind=src.change_kind,
                        hit_value=src.hit_value,
                        threshold=src.threshold,
                    )
                    for src in request.screener_sources
                ),
                structured_condition=request.structured_condition,
                planned_entry=request.planned_entry,
                planned_stop=request.planned_stop,
                planned_target=request.planned_target,
                risk_1r=request.risk_1r,
                tags=request.tags,
                signal_id=request.signal_id,
            )
        except ValueError as exc:
            raise AppCommandError(str(exc)) from exc
        return self._recorder.save(plan)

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
        try:
            found = self._review_reader.get(value)
        except AccountPeriodReviewIntegrityError as exc:
            raise AppCommandError(
                str(exc),
                details={
                    "code": "ACCOUNT_REVIEW_INTEGRITY_INVALID",
                    "reason": "account_review_integrity_invalid",
                },
            ) from exc
        if found is None:
            raise AppCommandError(
                f"Source review has never been saved: {value}",
                details={
                    "code": "SOURCE_REVIEW_NOT_FOUND",
                    "reason": "source_review_not_found",
                    "source_review_id": value,
                },
            )
        return value


def _observation_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise AppCommandError("observation_date must be an ISO calendar date") from exc
    if parsed.isoformat() != value:
        raise AppCommandError("observation_date must be a canonical ISO date")
    return parsed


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
