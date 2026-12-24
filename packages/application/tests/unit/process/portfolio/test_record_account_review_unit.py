"""Post-period account review recording over narrow persistence ports."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from ditto_analysis.research.judgments import ResearchJudgment
from ditto_analysis.research.reviews import AccountPeriodReview
from ditto_application.exceptions import AppCommandError
from ditto_application.processes.portfolio.record_account_review import (
    RecordAccountPeriodReview,
    RecordAccountPeriodReviewRequest,
)

_CREATED = datetime(2026, 11, 10, 15, 5, tzinfo=UTC)
_SAVED_JUDGMENT = ResearchJudgment(
    run_ids=("sys-fx-nav-001",),
    judgment="saved",
    created_at=_CREATED,
)
_SAVED_JUDGMENT_ID = _SAVED_JUDGMENT.judgment_id
_GHOST_JUDGMENT_ID = "research-judgment:sha256:" + "4" * 64


class _Recorder:
    def __init__(self) -> None:
        self.saved: list[AccountPeriodReview] = []

    def save(self, review: AccountPeriodReview) -> AccountPeriodReview:
        self.saved.append(review)
        return review


class _JudgmentReader:
    """Reader port stub exposing exactly the given saved judgments."""

    def __init__(self, *judgments: ResearchJudgment) -> None:
        self._saved = {j.judgment_id: j for j in judgments}

    def get(self, judgment_id: str) -> ResearchJudgment | None:
        return self._saved.get(judgment_id)

    def list_recent(self, *, limit: int = 20) -> tuple[ResearchJudgment, ...]:
        return tuple(self._saved.values())[:limit]


def _request(**overrides: object) -> RecordAccountPeriodReviewRequest:
    baseline: dict[str, object] = {
        "account_kind": "paper",
        "account_id": "cmp-live-paper-main",
        "start_date": "2026-03-02",
        "end_date": "2026-03-04",
        "judgment": "区间两连阳来自 600519 提价, 与信号假设一致",
        "deviation": "510300 缺价日暴露了缺口, 期间少一个可估值点",
        "improvement": "次日先核对快照覆盖再下结论",
        "evidence_ids": ("paper-history:sha256:" + "a" * 64,),
        "session_id": "cmp-live-paper-main-session",
    }
    return RecordAccountPeriodReviewRequest(**{**baseline, **overrides})  # ty: ignore[invalid-argument-type]


def _process(
    *judgments: ResearchJudgment,
) -> tuple[RecordAccountPeriodReview, _Recorder]:
    recorder = _Recorder()
    process = RecordAccountPeriodReview(
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(*judgments),
    )
    return process, recorder


def test_record_stamps_the_server_clock_and_appends_once() -> None:
    process, recorder = _process()

    view = process.record(_request())

    assert view.created_at == _CREATED
    assert recorder.saved == [view]
    assert view.account_kind == "paper"
    assert view.evidence_ids == ("paper-history:sha256:" + "a" * 64,)


def test_record_accepts_saved_judgment_evidence() -> None:
    process, _ = _process(_SAVED_JUDGMENT)

    view = process.record(
        _request(evidence_ids=("paper-history:sha256:" + "b" * 64, _SAVED_JUDGMENT_ID))
    )

    assert view.evidence_ids == (
        "paper-history:sha256:" + "b" * 64,
        _SAVED_JUDGMENT_ID,
    )


def test_record_maps_domain_identity_rejection_to_a_command_error() -> None:
    """领域证据族校验失败按 422 语义透出（票 local-010），不冒充服务端故障。"""
    process, recorder = _process()

    with pytest.raises(AppCommandError) as excinfo:
        process.record(_request(evidence_ids=("my-note:observations",)))
    assert excinfo.value.details["code"] == "ACCOUNT_REVIEW_INVALID"
    assert excinfo.value.details["reason"] == "review_material_invalid"
    assert recorder.saved == []


def test_record_rejects_cited_judgment_evidence_that_was_never_saved() -> None:
    process, recorder = _process(_SAVED_JUDGMENT)

    with pytest.raises(AppCommandError) as excinfo:
        process.record(_request(evidence_ids=(_GHOST_JUDGMENT_ID,)))
    assert excinfo.value.details["code"] == "EVIDENCE_JUDGMENT_NOT_FOUND"
    assert recorder.saved == []


def test_record_rejects_a_session_bound_to_a_non_paper_account() -> None:
    process, recorder = _process()

    with pytest.raises(AppCommandError) as excinfo:
        process.record(_request(account_kind="manual", session_id="some-session"))
    assert excinfo.value.details["reason"] == "session_requires_paper_account"
    assert recorder.saved == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"account_kind": "broker"},
        {"account_id": " "},
        {"start_date": "2026-3-2"},
        {"start_date": "not-a-date"},
        {"end_date": "2026-03-01"},
        {"evidence_ids": ()},
        {"evidence_ids": ("a", "a")},
        {"evidence_ids": (" ",)},
        {"judgment": " "},
        {"deviation": ""},
        {"improvement": " padded "},
        {"session_id": " "},
    ],
)
def test_record_rejects_invalid_requests_without_persisting(
    overrides: dict[str, object],
) -> None:
    process, recorder = _process()

    with pytest.raises(AppCommandError):
        process.record(_request(**overrides))
    assert recorder.saved == []
