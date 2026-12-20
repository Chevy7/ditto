"""Post-period account review recording over isolated application ports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

import pytest
from ditto_application.contracts.account_review import (
    AccountPeriodReviewMaterial,
    AccountPeriodReviewView,
)
from ditto_application.exceptions import AppCommandError
from ditto_application.processes.portfolio.record_account_review import (
    RecordAccountPeriodReview,
    RecordAccountPeriodReviewRequest,
)

_CREATED = datetime(2026, 11, 10, 15, 5, tzinfo=UTC)
_SAVED_JUDGMENT_ID = "research-judgment:sha256:" + "3" * 64
_GHOST_JUDGMENT_ID = "research-judgment:sha256:" + "4" * 64


@dataclass(frozen=True)
class _StubView:
    material: AccountPeriodReviewMaterial

    @property
    def review_id(self) -> str:
        digest = f"{hash(self.material) & 0xFFFFFFFFFFFFFFFF:016x}"
        return f"account-review:sha256:{digest}"

    @property
    def account_kind(self) -> str:
        return self.material.account_kind

    @property
    def account_id(self) -> str:
        return self.material.account_id

    @property
    def start_date(self) -> date:
        return date.fromisoformat(self.material.start_date)

    @property
    def end_date(self) -> date:
        return date.fromisoformat(self.material.end_date)

    @property
    def session_id(self) -> str | None:
        return self.material.session_id

    @property
    def evidence_ids(self) -> tuple[str, ...]:
        return self.material.evidence_ids

    @property
    def judgment(self) -> str:
        return self.material.judgment

    @property
    def deviation(self) -> str:
        return self.material.deviation

    @property
    def improvement(self) -> str:
        return self.material.improvement

    @property
    def created_at(self) -> datetime:
        return self.material.created_at

    @property
    def schema_version(self) -> int:
        return 1


class _Factory:
    def __init__(self) -> None:
        self.materials: list[AccountPeriodReviewMaterial] = []

    def create(self, material: AccountPeriodReviewMaterial) -> AccountPeriodReviewView:
        self.materials.append(material)
        return _StubView(material)


class _Recorder:
    def __init__(self) -> None:
        self.saved: list[AccountPeriodReviewView] = []

    def save(self, review: AccountPeriodReviewView) -> AccountPeriodReviewView:
        self.saved.append(review)
        return review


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

    def get(self, judgment_id: str) -> _SavedJudgment | None:
        return self._saved.get(judgment_id)

    def list_recent(self, *, limit: int = 20) -> tuple[_SavedJudgment, ...]:
        return ()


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
    *_judgment_ids: str,
) -> tuple[RecordAccountPeriodReview, _Factory, _Recorder]:
    factory = _Factory()
    recorder = _Recorder()
    process = RecordAccountPeriodReview(
        factory=factory,
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(*_judgment_ids),
    )
    return process, factory, recorder


def test_record_stamps_the_server_clock_and_appends_once() -> None:
    process, factory, recorder = _process()

    view = process.record(_request())

    assert len(factory.materials) == 1
    assert factory.materials[0].created_at == _CREATED
    assert recorder.saved == [view]
    assert view.account_kind == "paper"
    assert view.evidence_ids == ("paper-history:sha256:" + "a" * 64,)


def test_record_accepts_saved_judgment_evidence() -> None:
    process, _, _ = _process(_SAVED_JUDGMENT_ID)

    view = process.record(
        _request(evidence_ids=("paper-history:sha256:" + "b" * 64, _SAVED_JUDGMENT_ID))
    )

    assert view.evidence_ids == (
        "paper-history:sha256:" + "b" * 64,
        _SAVED_JUDGMENT_ID,
    )


def test_record_maps_domain_identity_rejection_to_a_command_error() -> None:
    """领域证据族校验失败按 422 语义透出（票 local-010），不冒充服务端故障。"""

    class _DomainLikeFactory:
        def create(
            self, material: AccountPeriodReviewMaterial
        ) -> AccountPeriodReviewView:
            raise ValueError(
                "evidence identity must match a known family: my-note:observations"
            )

    recorder = _Recorder()
    process = RecordAccountPeriodReview(
        factory=_DomainLikeFactory(),
        recorder=recorder,
        clock=lambda: _CREATED,
        judgment_reader=_JudgmentReader(),
    )

    with pytest.raises(AppCommandError) as excinfo:
        process.record(_request(evidence_ids=("my-note:observations",)))
    assert excinfo.value.details["code"] == "ACCOUNT_REVIEW_INVALID"
    assert excinfo.value.details["reason"] == "review_material_invalid"
    assert recorder.saved == []


def test_record_rejects_cited_judgment_evidence_that_was_never_saved() -> None:
    process, _, recorder = _process(_SAVED_JUDGMENT_ID)

    with pytest.raises(AppCommandError) as excinfo:
        process.record(_request(evidence_ids=(_GHOST_JUDGMENT_ID,)))
    assert excinfo.value.details["code"] == "EVIDENCE_JUDGMENT_NOT_FOUND"
    assert recorder.saved == []


def test_record_rejects_a_session_bound_to_a_non_paper_account() -> None:
    process, _, recorder = _process()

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
    process, factory, recorder = _process()

    with pytest.raises(AppCommandError):
        process.record(_request(**overrides))
    assert factory.materials == []
    assert recorder.saved == []
