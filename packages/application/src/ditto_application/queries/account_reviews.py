"""Exact account period review reads for reopening saved conclusions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ditto_analysis.errors import AccountPeriodReviewIntegrityError
from ditto_analysis.research.reviews import AccountPeriodReview

from ditto_application.contracts.account_review import AccountPeriodReviewReader
from ditto_application.exceptions import AppQueryError

__all__ = ["AccountPeriodReviewQueryService", "AccountPeriodReviewSummary"]


@dataclass(frozen=True, slots=True)
class AccountPeriodReviewSummary:
    """Compact review summary for the reopen list."""

    review_id: str
    account_kind: str
    account_id: str
    start_date: date
    end_date: date
    created_at: datetime
    session_id: str | None
    evidence_count: int
    judgment: str


class AccountPeriodReviewQueryService:
    """Read only exact persisted reviews; never consult cited evidence."""

    def __init__(self, reader: AccountPeriodReviewReader) -> None:
        self._reader = reader

    def get(self, review_id: str) -> AccountPeriodReview:
        """Return one exact persisted review or a typed query error."""
        if not review_id.strip():
            raise AppQueryError(
                "account review review_id must be non-empty",
                details={"reason": "invalid_account_review_id"},
            )
        try:
            value = self._reader.get(review_id)
        except AccountPeriodReviewIntegrityError as exc:
            raise AppQueryError(
                str(exc),
                details={"reason": "account_review_integrity_invalid"},
            ) from exc
        if value is None:
            raise AppQueryError(
                f"account review not found: {review_id}",
                details={
                    "reason": "account_review_not_found",
                    "review_id": review_id,
                },
            )
        return value

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReviewSummary, ...]:
        """List the newest saved reviews as reopen summaries."""
        resolved_limit = _limit(limit)
        try:
            rows = self._reader.list_recent(limit=resolved_limit)
        except AccountPeriodReviewIntegrityError as exc:
            raise AppQueryError(
                str(exc),
                details={"reason": "account_review_integrity_invalid"},
            ) from exc
        return tuple(_summary(item) for item in rows)


def _summary(item: AccountPeriodReview) -> AccountPeriodReviewSummary:
    return AccountPeriodReviewSummary(
        review_id=item.review_id,
        account_kind=item.account_kind,
        account_id=item.account_id,
        start_date=item.start_date,
        end_date=item.end_date,
        created_at=item.created_at,
        session_id=item.session_id,
        evidence_count=len(item.evidence_ids),
        judgment=item.judgment,
    )


def _limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < 1:
        raise AppQueryError(
            "account review list limit must be positive",
            details={"reason": "invalid_account_review_limit"},
        )
    return limit
