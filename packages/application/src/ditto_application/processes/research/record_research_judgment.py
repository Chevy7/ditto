"""Record one research judgment bound to explicit compared run identities."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Protocol

from ditto_analysis.research.judgments import ResearchJudgment
from ditto_kernel.scalars import require_unpadded_text
from ditto_strategy.specs.models import StrategySpec

from ditto_application.contracts.research_judgment import (
    JudgmentClock,
    ResearchJudgmentRecorder,
)
from ditto_application.exceptions import AppCommandError

__all__ = [
    "JudgmentStrategyVersionReader",
    "RecordResearchJudgment",
    "RecordResearchJudgmentRequest",
]


@dataclass(frozen=True, slots=True)
class RecordResearchJudgmentRequest:
    """Exact user record: compared runs, the conclusion, optional follow-up."""

    run_ids: tuple[str, ...]
    judgment: str
    strategy_id: str | None = None
    strategy_version: int | None = None
    baseline_run_id: str | None = None
    variant_run_id: str | None = None
    selected_start_date: str | None = None
    selected_end_date: str | None = None
    pinned_date: str | None = None


class JudgmentStrategyVersionReader(Protocol):
    """Narrow read port proving a follow-up 5-block strategy version exists."""

    def get(
        self, strategy_id: str, *, version: int | None = None
    ) -> StrategySpec | None:
        """Return one persisted 5-block strategy version or ``None`` when absent."""
        ...


class RecordResearchJudgment:
    """Validate one judgment, stamp the server clock and append it."""

    def __init__(
        self,
        *,
        recorder: ResearchJudgmentRecorder,
        clock: JudgmentClock,
        strategy_version_reader: JudgmentStrategyVersionReader,
    ) -> None:
        self._recorder = recorder
        self._clock = clock
        self._strategy_version_reader = strategy_version_reader

    def record(self, request: RecordResearchJudgmentRequest) -> ResearchJudgment:
        """Persist one immutable judgment and return its exact domain entity."""
        run_ids = _run_ids(request.run_ids)
        judgment_text = _text(request.judgment, field_name="judgment")
        strategy_id, strategy_version = self._existing_strategy_reference(
            *_strategy_reference(request.strategy_id, request.strategy_version)
        )
        baseline_run_id = (
            _text(request.baseline_run_id, field_name="baseline_run_id")
            if request.baseline_run_id is not None
            else None
        )
        variant_run_id = (
            _text(request.variant_run_id, field_name="variant_run_id")
            if request.variant_run_id is not None
            else None
        )
        selected_start_date = (
            _iso_date(request.selected_start_date, field_name="selected_start_date")
            if request.selected_start_date is not None
            else None
        )
        selected_end_date = (
            _iso_date(request.selected_end_date, field_name="selected_end_date")
            if request.selected_end_date is not None
            else None
        )
        if (
            selected_start_date is not None
            and selected_end_date is not None
            and selected_start_date > selected_end_date
        ):
            raise AppCommandError(
                "selected_start_date must be on or before selected_end_date"
            )
        pinned_date = (
            _iso_date(request.pinned_date, field_name="pinned_date")
            if request.pinned_date is not None
            else None
        )
        try:
            judgment = ResearchJudgment(
                run_ids=run_ids,
                judgment=judgment_text,
                created_at=self._clock(),
                strategy_id=strategy_id,
                strategy_version=strategy_version,
                baseline_run_id=baseline_run_id,
                variant_run_id=variant_run_id,
                selected_start_date=selected_start_date,
                selected_end_date=selected_end_date,
                pinned_date=pinned_date,
            )
        except ValueError as exc:
            raise AppCommandError(str(exc)) from exc
        return self._recorder.save(judgment)

    def _existing_strategy_reference(
        self, strategy_id: str | None, strategy_version: int | None
    ) -> tuple[str | None, int | None]:
        """Fail closed: a cited follow-up strategy version must exist."""
        if strategy_id is None or strategy_version is None:
            return None, None
        if (
            self._strategy_version_reader.get(strategy_id, version=strategy_version)
            is None
        ):
            raise AppCommandError(
                f"Strategy version not found: {strategy_id} v{strategy_version}",
                details={
                    "code": "STRATEGY_VERSION_NOT_FOUND",
                    "reason": "strategy_version_not_found",
                    "strategy_id": strategy_id,
                    "version": strategy_version,
                },
            )
        return strategy_id, strategy_version


def _run_ids(values: tuple[str, ...]) -> tuple[str, ...]:
    if not values:
        raise AppCommandError("compared run identities are required")
    run_ids = tuple(_text(value, field_name="run id") for value in values)
    if len(set(run_ids)) != len(run_ids):
        raise AppCommandError("compared run identities must be unique")
    return run_ids


def _strategy_reference(
    strategy_id: str | None, strategy_version: int | None
) -> tuple[str | None, int | None]:
    if (strategy_id is None) != (strategy_version is None):
        raise AppCommandError(
            "strategy_id and strategy_version must be provided together"
        )
    if strategy_id is None or strategy_version is None:
        return None, None
    if strategy_version < 1:
        raise AppCommandError("strategy_version must be a positive integer")
    return _text(strategy_id, field_name="strategy_id"), strategy_version


def _text(value: str, *, field_name: str) -> str:
    try:
        return require_unpadded_text(value, field_name=field_name)
    except ValueError as exc:
        raise AppCommandError(
            f"{field_name} must be a non-empty unpadded text"
        ) from exc


def _iso_date(value: str, *, field_name: str) -> str:
    text = _text(value, field_name=field_name)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise AppCommandError(f"{field_name} must be a valid YYYY-MM-DD date") from exc
    if parsed.isoformat() != text:
        raise AppCommandError(f"{field_name} must be a valid YYYY-MM-DD date")
    return text
