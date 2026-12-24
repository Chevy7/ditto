"""Record one post-period review bound to an exact account window."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ditto_analysis.errors import AccountPeriodReviewIntegrityError
from ditto_analysis.research.reviews import AccountPeriodReview
from ditto_portfolio.account_projection import is_consolidated_manual_account_id

from ditto_application.contracts.account_review import (
    AccountPeriodReviewRecorder,
    ReviewClock,
)
from ditto_application.contracts.research_judgment import ResearchJudgmentReader
from ditto_application.exceptions import AppCommandError

__all__ = ["RecordAccountPeriodReview", "RecordAccountPeriodReviewRequest"]


@dataclass(frozen=True, slots=True)
class RecordAccountPeriodReviewRequest:
    """Exact user record: one account window, evidence and three texts."""

    account_kind: str
    account_id: str
    start_date: str
    end_date: str
    judgment: str
    deviation: str
    improvement: str
    evidence_ids: tuple[str, ...]
    session_id: str | None = None


_ACCOUNT_KINDS = ("manual", "paper", "model")

_JUDGMENT_ID_PREFIX = "research-judgment:sha256:"


class RecordAccountPeriodReview:
    """Validate one review, stamp the server clock and append it."""

    def __init__(
        self,
        *,
        recorder: AccountPeriodReviewRecorder,
        clock: ReviewClock,
        judgment_reader: ResearchJudgmentReader,
    ) -> None:
        self._recorder = recorder
        self._clock = clock
        self._judgment_reader = judgment_reader

    def record(self, request: RecordAccountPeriodReviewRequest) -> AccountPeriodReview:
        """Persist one immutable review and return its exact domain entity."""
        account_kind = _account_kind(request.account_kind)
        account_id = _text(request.account_id, field_name="account_id")
        if is_consolidated_manual_account_id(account_id):
            raise AppCommandError(
                "ALL_MANUAL is a virtual consolidated read-only view "
                "and cannot be mutated",
                details={
                    "code": "CONSOLIDATED_ACCOUNT_READ_ONLY",
                    "account_id": account_id,
                },
            )
        start_date = _iso_date(request.start_date, field_name="start_date")
        end_date = _iso_date(request.end_date, field_name="end_date")
        if start_date > end_date:
            raise AppCommandError("start_date must not be after end_date")
        session_id = self._session_reference(
            _optional_text(request.session_id, field_name="session_id"),
            account_kind,
        )
        evidence_ids = _evidence_ids(request.evidence_ids)
        self._require_saved_judgment_evidence(evidence_ids)
        judgment = _text(request.judgment, field_name="judgment")
        deviation = _text(request.deviation, field_name="deviation")
        improvement = _text(request.improvement, field_name="improvement")
        try:
            review = AccountPeriodReview(
                account_kind=account_kind,
                account_id=account_id,
                start_date=start_date,
                end_date=end_date,
                judgment=judgment,
                deviation=deviation,
                improvement=improvement,
                created_at=self._clock(),
                evidence_ids=evidence_ids,
                session_id=session_id,
            )
        except ValueError as exc:
            # 到达领域校验的只剩域内材质拒绝（当前=证据身份族格式）：
            # 按 422 语义透出原文，不冒充服务端故障（票 local-010）。
            raise AppCommandError(
                str(exc),
                details={
                    "code": "ACCOUNT_REVIEW_INVALID",
                    "reason": "review_material_invalid",
                },
            ) from exc
        try:
            return self._recorder.save(review)
        except AccountPeriodReviewIntegrityError as exc:
            raise AppCommandError(
                str(exc),
                details={
                    "code": "ACCOUNT_REVIEW_INTEGRITY_INVALID",
                    "reason": "account_review_integrity_invalid",
                },
            ) from exc

    def _session_reference(
        self, session_id: str | None, account_kind: str
    ) -> str | None:
        """Fail closed: only paper reviews bind a session identity."""
        if session_id is None:
            return None
        if account_kind != "paper":
            raise AppCommandError(
                "session_id is only valid for paper account reviews",
                details={
                    "code": "ACCOUNT_REVIEW_INVALID",
                    "reason": "session_requires_paper_account",
                },
            )
        return session_id

    def _require_saved_judgment_evidence(self, evidence_ids: tuple[str, ...]) -> None:
        """Fail closed: a cited judgment evidence identity must be saved."""
        for evidence_id in evidence_ids:
            if not evidence_id.startswith(_JUDGMENT_ID_PREFIX):
                continue
            if self._judgment_reader.get(evidence_id) is None:
                raise AppCommandError(
                    f"Cited judgment evidence has never been saved: {evidence_id}",
                    details={
                        "code": "EVIDENCE_JUDGMENT_NOT_FOUND",
                        "reason": "evidence_judgment_not_found",
                        "evidence_id": evidence_id,
                    },
                )


def _account_kind(value: str) -> str:
    if value not in _ACCOUNT_KINDS:
        raise AppCommandError(
            "account_kind must be one of manual, paper, model",
            details={
                "code": "ACCOUNT_REVIEW_INVALID",
                "reason": "invalid_account_kind",
            },
        )
    return value


def _iso_date(value: str, *, field_name: str) -> date:
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise AppCommandError(f"{field_name} must be an ISO calendar date") from exc
    if parsed.isoformat() != value:
        raise AppCommandError(f"{field_name} must be a canonical ISO date")
    return parsed


def _evidence_ids(values: tuple[str, ...]) -> tuple[str, ...]:
    if not values:
        raise AppCommandError(
            "evidence identities are required",
            details={
                "code": "ACCOUNT_REVIEW_INVALID",
                "reason": "evidence_required",
            },
        )
    evidence_ids = tuple(
        _text(value, field_name="evidence identity") for value in values
    )
    if len(set(evidence_ids)) != len(evidence_ids):
        raise AppCommandError(
            "evidence identities must be unique",
            details={
                "code": "ACCOUNT_REVIEW_INVALID",
                "reason": "evidence_not_unique",
            },
        )
    return evidence_ids


def _optional_text(value: str | None, *, field_name: str) -> str | None:
    if value is None:
        return None
    return _text(value, field_name=field_name)


def _text(value: str, *, field_name: str) -> str:
    if not value or value != value.strip():
        raise AppCommandError(
            f"{field_name} must be a non-empty unpadded text",
            details={
                "code": "ACCOUNT_REVIEW_INVALID",
                "reason": "invalid_text",
            },
        )
    return value
