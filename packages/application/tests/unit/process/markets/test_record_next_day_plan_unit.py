"""Post-market candidate reasons and next-day plan recording."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from ditto_application.contracts.account_review import AccountPeriodReviewView
from ditto_application.contracts.next_day_plan import (
    NextDayPlanMaterial,
    NextDayPlanView,
    PlanCandidateNoteView,
    PlanScreenerSourceView,
)
from ditto_application.contracts.research_judgment import ResearchJudgmentView
from ditto_application.exceptions import AppCommandError
from ditto_application.processes.markets.record_next_day_plan import (
    RecordNextDayPlan,
    RecordNextDayPlanRequest,
)

_CREATED = datetime(2026, 11, 10, 15, 5, tzinfo=UTC)
_SAVED_JUDGMENT_ID = "research-judgment:sha256:" + "3" * 64
_SAVED_REVIEW_ID = "account-review:sha256:" + "5" * 64


@dataclass(frozen=True)
class _StubNote:
    instrument_id: int
    reason: str


@dataclass(frozen=True)
class _StubView:
    material: NextDayPlanMaterial

    @property
    def plan_id(self) -> str:
        return f"next-day-plan:sha256:{hash(self.material) & 0xFFFFFFFFFFFFFFFF:016x}"

    @property
    def observation_date(self) -> date:
        return date.fromisoformat(self.material.observation_date)

    @property
    def candidate_notes(self) -> tuple[PlanCandidateNoteView, ...]:
        return tuple(_StubNote(i, r) for i, r in self.material.candidate_notes)

    @property
    def next_day_plan(self) -> str:
        return self.material.next_day_plan

    @property
    def created_at(self) -> datetime:
        return self.material.created_at

    @property
    def schema_version(self) -> int:
        return 1

    @property
    def source_judgment_id(self) -> str | None:
        return self.material.source_judgment_id

    @property
    def source_review_id(self) -> str | None:
        return self.material.source_review_id

    @property
    def account_id(self) -> str | None:
        return self.material.account_id

    @property
    def screener_sources(self) -> tuple[PlanScreenerSourceView, ...]:
        return ()

    @property
    def structured_condition(self) -> str | None:
        return self.material.structured_condition

    @property
    def planned_entry(self) -> Decimal | None:
        return self.material.planned_entry

    @property
    def planned_stop(self) -> Decimal | None:
        return self.material.planned_stop

    @property
    def planned_target(self) -> Decimal | None:
        return self.material.planned_target

    @property
    def risk_1r(self) -> Decimal | None:
        return self.material.risk_1r

    @property
    def tags(self) -> tuple[str, ...]:
        return self.material.tags

    @property
    def signal_id(self) -> str | None:
        return self.material.signal_id


class _Factory:
    def __init__(self) -> None:
        self.materials: list[NextDayPlanMaterial] = []

    def create(self, material: NextDayPlanMaterial) -> NextDayPlanView:
        self.materials.append(material)
        return _StubView(material)


class _Recorder:
    def __init__(self) -> None:
        self.saved: list[NextDayPlanView] = []

    def save(self, plan: NextDayPlanView) -> NextDayPlanView:
        self.saved.append(plan)
        return plan


@dataclass(frozen=True)
class _SavedJudgment:
    """Minimal structural view standing in for one saved judgment."""

    judgment_id: str

    @property
    def run_ids(self) -> tuple[str, ...]:
        return ()

    @property
    def judgment(self) -> str:
        return "saved"

    @property
    def created_at(self) -> datetime:
        return _CREATED

    @property
    def strategy_id(self) -> str | None:
        return None

    @property
    def strategy_version(self) -> int | None:
        return None

    @property
    def schema_version(self) -> int:
        return 1

    @property
    def baseline_run_id(self) -> str | None:
        return None

    @property
    def variant_run_id(self) -> str | None:
        return None

    @property
    def selected_start_date(self) -> str | None:
        return None

    @property
    def selected_end_date(self) -> str | None:
        return None

    @property
    def pinned_date(self) -> str | None:
        return None


class _JudgmentReader:
    """Reader port stub exposing exactly the given saved judgments."""

    def __init__(self, *_judgment_ids: str) -> None:
        self._saved = {
            judgment_id: _SavedJudgment(judgment_id) for judgment_id in _judgment_ids
        }
        self.requested: list[str] = []

    def get(self, judgment_id: str) -> ResearchJudgmentView | None:
        self.requested.append(judgment_id)
        return self._saved.get(judgment_id)

    def list_recent(self, *, limit: int = 20) -> tuple[ResearchJudgmentView, ...]:
        return tuple(self._saved.values())


@dataclass(frozen=True)
class _SavedReview:
    """Minimal structural view standing in for one saved account review."""

    review_id: str

    @property
    def account_kind(self) -> str:
        return "manual"

    @property
    def account_id(self) -> str:
        return "account-1"

    @property
    def start_date(self) -> date:
        return date(2026, 11, 3)

    @property
    def end_date(self) -> date:
        return date(2026, 11, 9)

    @property
    def session_id(self) -> str | None:
        return None

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return ()

    @property
    def judgment(self) -> str:
        return "saved"

    @property
    def deviation(self) -> str:
        return "saved"

    @property
    def improvement(self) -> str:
        return "saved"

    @property
    def created_at(self) -> datetime:
        return _CREATED

    @property
    def schema_version(self) -> int:
        return 1


class _ReviewReader:
    """Reader port stub exposing exactly the given saved reviews."""

    def __init__(self, *_review_ids: str) -> None:
        self._saved = {review_id: _SavedReview(review_id) for review_id in _review_ids}
        self.requested: list[str] = []

    def get(self, review_id: str) -> AccountPeriodReviewView | None:
        self.requested.append(review_id)
        return self._saved.get(review_id)

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReviewView, ...]:
        return tuple(self._saved.values())


def _request() -> RecordNextDayPlanRequest:
    return RecordNextDayPlanRequest(
        observation_date="2026-11-10",
        candidate_notes=((600779, "缩量回踩半年线"), (510888, "跟随大盘缩量")),
        next_day_plan="次日开盘观察 600779 放量情况",
    )


def test_record_stamps_the_server_clock_and_persists_the_view() -> None:
    factory, recorder = _Factory(), _Recorder()
    process = RecordNextDayPlan(
        factory=factory,
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT_ID),
        review_reader=_ReviewReader(_SAVED_REVIEW_ID),
    )

    view = process.record(_request())

    assert view.observation_date == date(2026, 11, 10)
    assert [(note.instrument_id, note.reason) for note in view.candidate_notes] == [
        (600779, "缩量回踩半年线"),
        (510888, "跟随大盘缩量"),
    ]
    assert view.created_at == _CREATED
    assert recorder.saved == [view]
    assert factory.materials[0].created_at == _CREATED


@pytest.mark.parametrize(
    "mutation",
    [
        lambda r: replace(r, observation_date="2026-13-40"),
        lambda r: replace(r, observation_date="not-a-date"),
        lambda r: replace(r, candidate_notes=()),
        lambda r: replace(r, candidate_notes=((600779, "a"), (600779, "b"))),
        lambda r: replace(r, candidate_notes=((0, "a"),)),
        lambda r: replace(r, candidate_notes=((600779, " "),)),
        lambda r: replace(r, candidate_notes=((600779, " padded "),)),
        lambda r: replace(r, next_day_plan=" "),
        lambda r: replace(r, next_day_plan=" padded "),
        lambda r: replace(r, source_judgment_id="next-day-plan:sha256:" + "1" * 64),
        lambda r: replace(r, source_judgment_id="research-judgment:md5:" + "1" * 32),
        lambda r: replace(r, source_judgment_id=" "),
        # 格式合法但从未保存过的判断身份同样 fail closed（悬空来源）。
        lambda r: replace(r, source_judgment_id="research-judgment:sha256:" + "9" * 64),
        lambda r: replace(r, source_review_id="next-day-plan:sha256:" + "1" * 64),
        lambda r: replace(r, source_review_id="account-review:md5:" + "1" * 32),
        lambda r: replace(r, source_review_id=" "),
        # 格式合法但从未保存过的复盘身份同样 fail closed（悬空来源）。
        lambda r: replace(r, source_review_id="account-review:sha256:" + "8" * 64),
    ],
)
def test_record_rejects_invalid_user_input(
    mutation: Callable[[RecordNextDayPlanRequest], RecordNextDayPlanRequest],
) -> None:
    process = RecordNextDayPlan(
        factory=_Factory(),
        recorder=_Recorder(),
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT_ID),
        review_reader=_ReviewReader(_SAVED_REVIEW_ID),
    )

    with pytest.raises(AppCommandError):
        process.record(mutation(_request()))


def test_record_rejects_a_source_judgment_that_was_never_saved() -> None:
    factory, recorder = _Factory(), _Recorder()
    reader = _JudgmentReader()  # 空判断库：任何来源身份都不可解析
    process = RecordNextDayPlan(
        factory=factory,
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=reader,
        review_reader=_ReviewReader(_SAVED_REVIEW_ID),
    )
    missing = "research-judgment:sha256:" + "4" * 64

    with pytest.raises(AppCommandError, match="never been saved") as exc_info:
        process.record(replace(_request(), source_judgment_id=missing))

    assert exc_info.value.details["reason"] == "source_judgment_not_found"
    assert reader.requested == [missing]
    # Fail closed 发生在持久化之前：不落悬空引用。
    assert recorder.saved == []
    assert factory.materials == []


def test_record_carries_the_optional_source_judgment_reference() -> None:
    factory, recorder = _Factory(), _Recorder()
    process = RecordNextDayPlan(
        factory=factory,
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT_ID),
        review_reader=_ReviewReader(_SAVED_REVIEW_ID),
    )

    view = process.record(replace(_request(), source_judgment_id=_SAVED_JUDGMENT_ID))

    assert view.source_judgment_id == _SAVED_JUDGMENT_ID
    assert factory.materials[0].source_judgment_id == _SAVED_JUDGMENT_ID
    assert recorder.saved == [view]


def test_record_rejects_a_source_review_that_was_never_saved() -> None:
    factory, recorder = _Factory(), _Recorder()
    reader = _ReviewReader()  # 空复盘库：任何来源身份都不可解析
    process = RecordNextDayPlan(
        factory=factory,
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT_ID),
        review_reader=reader,
    )
    missing = "account-review:sha256:" + "4" * 64

    with pytest.raises(AppCommandError, match="never been saved") as exc_info:
        process.record(replace(_request(), source_review_id=missing))

    assert exc_info.value.details["code"] == "SOURCE_REVIEW_NOT_FOUND"
    assert exc_info.value.details["reason"] == "source_review_not_found"
    assert exc_info.value.details["source_review_id"] == missing
    assert reader.requested == [missing]
    # Fail closed 发生在持久化之前：不落悬空引用。
    assert recorder.saved == []
    assert factory.materials == []


def test_record_carries_the_optional_source_review_reference() -> None:
    factory, recorder = _Factory(), _Recorder()
    process = RecordNextDayPlan(
        factory=factory,
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT_ID),
        review_reader=_ReviewReader(_SAVED_REVIEW_ID),
    )

    view = process.record(replace(_request(), source_review_id=_SAVED_REVIEW_ID))

    assert view.source_review_id == _SAVED_REVIEW_ID
    assert factory.materials[0].source_review_id == _SAVED_REVIEW_ID
    assert recorder.saved == [view]


def test_record_carries_both_source_references_independently() -> None:
    """两个来源字段独立校验、可同时携带（复盘入口可再引判断）。"""
    factory, recorder = _Factory(), _Recorder()
    process = RecordNextDayPlan(
        factory=factory,
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT_ID),
        review_reader=_ReviewReader(_SAVED_REVIEW_ID),
    )

    view = process.record(
        replace(
            _request(),
            source_judgment_id=_SAVED_JUDGMENT_ID,
            source_review_id=_SAVED_REVIEW_ID,
        )
    )

    assert view.source_judgment_id == _SAVED_JUDGMENT_ID
    assert view.source_review_id == _SAVED_REVIEW_ID
    assert factory.materials[0].source_review_id == _SAVED_REVIEW_ID
    assert recorder.saved == [view]
