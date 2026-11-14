"""Exact account period review reads for reopening saved conclusions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

import pytest
from ditto_application.account_review_contracts import AccountPeriodReviewView
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.account_reviews import (
    AccountPeriodReviewQueryService,
)

_CREATED = datetime(2026, 11, 10, 15, 5, tzinfo=UTC)


@dataclass(frozen=True)
class _StubView:
    review_id: str
    account_kind: str
    account_id: str
    start_date: date
    end_date: date
    judgment: str
    deviation: str
    improvement: str
    created_at: datetime
    evidence_ids: tuple[str, ...]
    session_id: str | None = None

    @property
    def schema_version(self) -> int:
        return 1


_VIEWS = (
    _StubView(
        review_id="account-review:sha256:" + "1" * 64,
        account_kind="paper",
        account_id="cmp-live-paper-main",
        start_date=date(2026, 3, 2),
        end_date=date(2026, 3, 4),
        judgment="区间两连阳来自 600519 提价",
        deviation="510300 缺价日暴露缺口",
        improvement="次日先核对快照覆盖",
        created_at=_CREATED,
        evidence_ids=("paper-history:sha256:" + "c" * 64,),
        session_id="cmp-live-paper-main-session",
    ),
    _StubView(
        review_id="account-review:sha256:" + "2" * 64,
        account_kind="manual",
        account_id="cmp-live-manual",
        start_date=date(2026, 3, 2),
        end_date=date(2026, 3, 4),
        judgment="实盘记录与模拟一致",
        deviation="费用录入晚一天",
        improvement="当日盘后立即记账",
        created_at=datetime(2026, 11, 11, 15, 5, tzinfo=UTC),
        evidence_ids=("manual-history:sha256:" + "d" * 64, "research-run-" + "e" * 64),
    ),
)


class _Reader:
    def get(self, review_id: str) -> AccountPeriodReviewView | None:
        for view in _VIEWS:
            if view.review_id == review_id:
                return view
        return None

    def list_recent(self, *, limit: int = 20) -> tuple[AccountPeriodReviewView, ...]:
        return _VIEWS[:limit]


def test_get_returns_one_exact_review() -> None:
    service = AccountPeriodReviewQueryService(_Reader())

    view = service.get("account-review:sha256:" + "1" * 64)

    assert isinstance(view, _StubView)
    assert view.session_id == "cmp-live-paper-main-session"
    assert view.evidence_ids == ("paper-history:sha256:" + "c" * 64,)


def test_get_raises_a_typed_error_for_unknown_reviews() -> None:
    service = AccountPeriodReviewQueryService(_Reader())

    with pytest.raises(AppQueryError) as excinfo:
        service.get("account-review:sha256:" + "0" * 64)

    assert excinfo.value.details["reason"] == "account_review_not_found"


def test_get_rejects_blank_identities() -> None:
    service = AccountPeriodReviewQueryService(_Reader())

    with pytest.raises(AppQueryError) as excinfo:
        service.get("  ")

    assert excinfo.value.details["reason"] == "invalid_account_review_id"


def test_list_recent_returns_reopen_summaries() -> None:
    service = AccountPeriodReviewQueryService(_Reader())

    summaries = service.list_recent(limit=10)

    assert [item.review_id for item in summaries] == [view.review_id for view in _VIEWS]
    first = summaries[0]
    assert first.evidence_count == 1
    assert first.session_id == "cmp-live-paper-main-session"
    assert first.start_date == date(2026, 3, 2)
    assert first.judgment == "区间两连阳来自 600519 提价"


def test_list_recent_rejects_non_positive_limits() -> None:
    service = AccountPeriodReviewQueryService(_Reader())

    with pytest.raises(AppQueryError) as excinfo:
        service.list_recent(limit=0)

    assert excinfo.value.details["reason"] == "invalid_account_review_limit"
