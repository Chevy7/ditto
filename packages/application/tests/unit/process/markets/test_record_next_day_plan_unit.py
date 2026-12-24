"""Post-market candidate reasons and next-day plan recording."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from ditto_analysis.research.judgments import ResearchJudgment
from ditto_analysis.research.plans import NextDayPlan
from ditto_analysis.research.reviews import AccountPeriodReview
from ditto_application.exceptions import AppCommandError
from ditto_application.processes.markets.record_next_day_plan import (
    RecordNextDayPlan,
    RecordNextDayPlanRequest,
)

_CREATED = datetime(2026, 11, 10, 15, 5, tzinfo=UTC)
_SAVED_JUDGMENT = ResearchJudgment(
    run_ids=("sys-fx-nav-001",),
    judgment="saved",
    created_at=_CREATED,
)
_SAVED_JUDGMENT_ID = _SAVED_JUDGMENT.judgment_id
_SAVED_REVIEW = AccountPeriodReview(
    account_kind="manual",
    account_id="account-1",
    start_date=date(2026, 11, 3),
    end_date=date(2026, 11, 9),
    judgment="saved",
    deviation="saved",
    improvement="saved",
    created_at=_CREATED,
    evidence_ids=("manual-history:sha256:" + "a" * 64,),
)
_SAVED_REVIEW_ID = _SAVED_REVIEW.review_id


class _Recorder:
    def __init__(self) -> None:
        self.saved: list[NextDayPlan] = []

    def save(self, plan: NextDayPlan) -> NextDayPlan:
        self.saved.append(plan)
        return plan


class _JudgmentReader:
    """Reader port stub exposing exactly the given saved judgments."""

    def __init__(self, *judgments: ResearchJudgment) -> None:
        self._saved = {j.judgment_id: j for j in judgments}
        self.requested: list[str] = []

    def get(self, judgment_id: str) -> ResearchJudgment | None:
        self.requested.append(judgment_id)
        return self._saved.get(judgment_id)

    def list_recent(self, *, limit: int = 20) -> tuple[ResearchJudgment, ...]:
        return tuple(self._saved.values())[:limit]


class _ReviewReader:
    """Reader port stub exposing exactly the given saved reviews."""

    def __init__(self, *reviews: AccountPeriodReview) -> None:
        self._saved = {r.review_id: r for r in reviews}
        self.requested: list[str] = []

    def get(self, review_id: str) -> AccountPeriodReview | None:
        self.requested.append(review_id)
        return self._saved.get(review_id)

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReview, ...]:
        return tuple(self._saved.values())[:limit]


def _request() -> RecordNextDayPlanRequest:
    return RecordNextDayPlanRequest(
        observation_date="2026-11-10",
        candidate_notes=((600779, "缩量回踩半年线"), (510888, "跟随大盘缩量")),
        next_day_plan="次日开盘观察 600779 放量情况",
    )


def test_record_stamps_the_server_clock_and_persists_the_view() -> None:
    recorder = _Recorder()
    process = RecordNextDayPlan(
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT),
        review_reader=_ReviewReader(_SAVED_REVIEW),
    )

    view = process.record(_request())

    assert view.observation_date == date(2026, 11, 10)
    notes = [(int(note.instrument_id), note.reason) for note in view.candidate_notes]
    assert notes == [
        (600779, "缩量回踩半年线"),
        (510888, "跟随大盘缩量"),
    ]
    assert view.created_at == _CREATED
    assert recorder.saved == [view]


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
        lambda r: replace(r, source_judgment_id="research-judgment:sha256:" + "9" * 64),
        lambda r: replace(r, source_review_id="next-day-plan:sha256:" + "1" * 64),
        lambda r: replace(r, source_review_id="account-review:md5:" + "1" * 32),
        lambda r: replace(r, source_review_id=" "),
        lambda r: replace(r, source_review_id="account-review:sha256:" + "8" * 64),
    ],
)
def test_record_rejects_invalid_user_input(
    mutation: Callable[[RecordNextDayPlanRequest], RecordNextDayPlanRequest],
) -> None:
    process = RecordNextDayPlan(
        recorder=_Recorder(),
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT),
        review_reader=_ReviewReader(_SAVED_REVIEW),
    )

    with pytest.raises(AppCommandError):
        process.record(mutation(_request()))


def test_record_rejects_a_source_judgment_that_was_never_saved() -> None:
    recorder = _Recorder()
    reader = _JudgmentReader()
    process = RecordNextDayPlan(
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=reader,
        review_reader=_ReviewReader(_SAVED_REVIEW),
    )
    missing = "research-judgment:sha256:" + "4" * 64

    with pytest.raises(AppCommandError, match="never been saved") as exc_info:
        process.record(replace(_request(), source_judgment_id=missing))

    assert exc_info.value.details["reason"] == "source_judgment_not_found"
    assert reader.requested == [missing]
    assert recorder.saved == []


def test_record_carries_the_optional_source_judgment_reference() -> None:
    recorder = _Recorder()
    process = RecordNextDayPlan(
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT),
        review_reader=_ReviewReader(_SAVED_REVIEW),
    )

    view = process.record(replace(_request(), source_judgment_id=_SAVED_JUDGMENT_ID))

    assert view.source_judgment_id == _SAVED_JUDGMENT_ID
    assert recorder.saved == [view]


def test_record_rejects_a_source_review_that_was_never_saved() -> None:
    recorder = _Recorder()
    reader = _ReviewReader()
    process = RecordNextDayPlan(
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT),
        review_reader=reader,
    )
    missing = "account-review:sha256:" + "4" * 64

    with pytest.raises(AppCommandError, match="never been saved") as exc_info:
        process.record(replace(_request(), source_review_id=missing))

    assert exc_info.value.details["code"] == "SOURCE_REVIEW_NOT_FOUND"
    assert exc_info.value.details["reason"] == "source_review_not_found"
    assert exc_info.value.details["source_review_id"] == missing
    assert reader.requested == [missing]
    assert recorder.saved == []


def test_record_carries_the_optional_source_review_reference() -> None:
    recorder = _Recorder()
    process = RecordNextDayPlan(
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT),
        review_reader=_ReviewReader(_SAVED_REVIEW),
    )

    view = process.record(replace(_request(), source_review_id=_SAVED_REVIEW_ID))

    assert view.source_review_id == _SAVED_REVIEW_ID
    assert recorder.saved == [view]


def test_record_carries_both_source_references_independently() -> None:
    """两个来源字段独立校验、可同时携带（复盘入口可再引判断）。"""
    recorder = _Recorder()
    process = RecordNextDayPlan(
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(_SAVED_JUDGMENT),
        review_reader=_ReviewReader(_SAVED_REVIEW),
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
    assert recorder.saved == [view]
