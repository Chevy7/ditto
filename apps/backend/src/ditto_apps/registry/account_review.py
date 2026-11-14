"""Composition adapter for the isolated Analysis AccountPeriodReview domain."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import cast

from dishka import Provider, Scope, provide
from ditto_analysis.errors import AccountPeriodReviewIntegrityError
from ditto_analysis.research.reviews import AccountPeriodReview
from ditto_analysis.storage.sqlite.research import SQLiteAccountPeriodReviewStore
from ditto_application.account_review_contracts import (
    AccountPeriodReviewFactory,
    AccountPeriodReviewMaterial,
    AccountPeriodReviewReader,
    AccountPeriodReviewRecorder,
    AccountPeriodReviewView,
)
from ditto_application.exceptions import AppCommandError, AppQueryError
from ditto_application.processes.portfolio.record_account_review import (
    RecordAccountPeriodReview,
)
from ditto_application.queries.account_reviews import (
    AccountPeriodReviewQueryService,
)
from ditto_application.research_judgment_contracts import ResearchJudgmentReader

__all__ = [
    "AccountPeriodReviewCompositionProvider",
    "AnalysisAccountPeriodReviewFactory",
]


class AnalysisAccountPeriodReviewFactory:
    """Adapt application record material to the isolated Analysis contract."""

    def create(self, material: AccountPeriodReviewMaterial) -> AccountPeriodReviewView:
        """Build a content-addressed AccountPeriodReview without leaking Analysis."""
        return AccountPeriodReview(
            account_kind=material.account_kind,
            account_id=material.account_id,
            start_date=date.fromisoformat(material.start_date),
            end_date=date.fromisoformat(material.end_date),
            judgment=material.judgment,
            deviation=material.deviation,
            improvement=material.improvement,
            created_at=material.created_at,
            evidence_ids=material.evidence_ids,
            session_id=material.session_id,
        )


class AnalysisAccountPeriodReviewStoreAdapter:
    """Bind the Analysis store to the application-owned persistence ports."""

    def __init__(self, store: SQLiteAccountPeriodReviewStore) -> None:
        self._store = store

    def save(self, review: AccountPeriodReviewView) -> AccountPeriodReviewView:
        """Persist one saved review; replay returns the stored entry."""
        try:
            return self._store.save(cast(AccountPeriodReview, review))
        except AccountPeriodReviewIntegrityError as exc:
            raise AppCommandError(
                str(exc),
                details={
                    "code": "ACCOUNT_REVIEW_INTEGRITY_INVALID",
                    "reason": "account_review_integrity_invalid",
                },
            ) from exc

    def get(self, review_id: str) -> AccountPeriodReviewView | None:
        """Return one exact review through the application read port."""
        try:
            return self._store.get(review_id)
        except AccountPeriodReviewIntegrityError as exc:
            # 被篡改/无法解码的存量行在重开时明确报错（票 local-010），
            # 不以未分类 500 冒出。
            raise AppQueryError(
                str(exc),
                details={"reason": "account_review_integrity_invalid"},
            ) from exc

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReviewView, ...]:
        """Return the newest reviews through the application read port."""
        try:
            return self._store.list_recent(limit=limit)
        except AccountPeriodReviewIntegrityError as exc:
            raise AppQueryError(
                str(exc),
                details={"reason": "account_review_integrity_invalid"},
            ) from exc


class AccountPeriodReviewCompositionProvider(Provider):
    """Bind the Analysis implementation to the Application-owned port."""

    scope = Scope.APP

    @provide
    def account_period_review_factory(self) -> AccountPeriodReviewFactory:
        """Provide the exact cross-plane adapter at the composition root."""
        return AnalysisAccountPeriodReviewFactory()

    @provide
    def account_period_review_recorder(
        self, store: SQLiteAccountPeriodReviewStore
    ) -> AccountPeriodReviewRecorder:
        """Bind append-only persistence to the application write port."""
        return AnalysisAccountPeriodReviewStoreAdapter(store)

    @provide
    def account_period_review_reader(
        self, store: SQLiteAccountPeriodReviewStore
    ) -> AccountPeriodReviewReader:
        """Bind exact review reads to the application read port."""
        return AnalysisAccountPeriodReviewStoreAdapter(store)

    @provide
    def account_period_review_query(
        self, reader: AccountPeriodReviewReader
    ) -> AccountPeriodReviewQueryService:
        """Provide exact persisted-review reads for the portfolio routes."""
        return AccountPeriodReviewQueryService(reader)

    @provide
    def record_account_period_review(
        self,
        factory: AccountPeriodReviewFactory,
        recorder: AccountPeriodReviewRecorder,
        judgment_reader: ResearchJudgmentReader,
    ) -> RecordAccountPeriodReview:
        """Provide the recording process with the server wall clock."""
        return RecordAccountPeriodReview(
            factory=factory,
            recorder=recorder,
            clock=lambda: datetime.now(UTC),
            judgment_reader=judgment_reader,
        )
