"""SQLite persistence and domain rules for immutable account period reviews."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import orjson
import pytest
from ditto_analysis.errors import AccountPeriodReviewIntegrityError
from ditto_analysis.research.reviews import AccountPeriodReview
from ditto_analysis.storage.sqlite.research.review_store import (
    SQLiteAccountPeriodReviewStore,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool

_CREATED = datetime(2026, 11, 10, 15, 5, tzinfo=UTC)


def _review(**overrides: object) -> AccountPeriodReview:
    baseline = AccountPeriodReview(
        account_kind="paper",
        account_id="cmp-live-paper-main",
        start_date=date(2026, 3, 2),
        end_date=date(2026, 3, 4),
        judgment="区间两连阳来自 600519 提价, 与信号假设一致",
        deviation="510300 缺价日暴露了缺口, 期间少一个可估值点",
        improvement="次日先核对快照覆盖再下结论",
        created_at=_CREATED,
        evidence_ids=("paper-history:sha256:abc123",),
        session_id="cmp-live-paper-main-session",
    )
    return replace(baseline, **overrides)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SQLiteAccountPeriodReviewStore]:
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    value = SQLiteAccountPeriodReviewStore(client)
    value.init_schema()
    yield value
    pool.close_all()


def test_review_is_content_addressed_and_idempotent_on_replay(
    store: SQLiteAccountPeriodReviewStore,
) -> None:
    review = _review()

    store.save(review)
    store.save(review)

    restored = store.get(review.review_id)
    assert restored is not None
    assert restored == review
    assert restored.review_id.startswith("account-review:sha256:")
    assert len(store.list_recent(limit=10)) == 1


def test_edited_reviews_are_separate_immutable_entries(
    store: SQLiteAccountPeriodReviewStore,
) -> None:
    first = _review()
    revised = _review(
        judgment="修订: 提价贡献低于初判, 区间判断改为中性",
        created_at=datetime(2026, 11, 10, 15, 40, tzinfo=UTC),
    )

    store.save(first)
    store.save(revised)

    assert first.review_id != revised.review_id
    listed = store.list_recent(limit=10)
    assert [item.review_id for item in listed] == [
        revised.review_id,
        first.review_id,
    ]
    # 旧条目原文保留：当前数据（新修订）不覆盖历史记录。
    assert store.get(first.review_id) == first


def test_a_retry_keeps_one_identity_regardless_of_recording_time(
    store: SQLiteAccountPeriodReviewStore,
) -> None:
    """同一用户内容重试只产生一条记录；created_at 不参与内容身份。"""
    first = _review()
    retried = _review(created_at=datetime(2026, 11, 10, 15, 41, tzinfo=UTC))

    assert retried.review_id == first.review_id
    store.save(first)

    listed = store.list_recent(limit=10)
    assert len(listed) == 1
    assert listed[0].created_at == first.created_at


def test_a_sequential_retry_returns_the_first_recorded_entry(
    store: SQLiteAccountPeriodReviewStore,
) -> None:
    """顺序重试：save(较晚 created_at 的同内容) 返回首存条目而非报错。"""
    first = _review()
    retried = _review(created_at=datetime(2026, 11, 10, 15, 41, tzinfo=UTC))

    store.save(first)
    returned = store.save(retried)

    assert returned == first
    assert returned.created_at == first.created_at
    assert len(store.list_recent(limit=10)) == 1


def test_a_concurrent_same_content_writer_converges_on_the_stored_entry(
    tmp_path: Path,
) -> None:
    """并发交错：get 与 INSERT 之间对手已提交同内容写入，重放收敛首存。"""
    pool_a = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client_a = SQLiteClient(pool_a)
    store_a = SQLiteAccountPeriodReviewStore(client_a)
    store_a.init_schema()
    pool_b = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client_b = SQLiteClient(pool_b)
    store_b = SQLiteAccountPeriodReviewStore(client_b)
    try:
        first = _review()
        store_a.save(first)
        retried = _review(created_at=datetime(2026, 11, 10, 15, 41, tzinfo=UTC))
        with patch.object(store_b, "get", return_value=None):
            returned = store_b.save(retried)
        assert returned == first
        assert returned.created_at == first.created_at
        assert len(store_a.list_recent(limit=10)) == 1
    finally:
        pool_b.close_all()
        pool_a.close_all()


def test_get_returns_none_for_an_unknown_review(
    store: SQLiteAccountPeriodReviewStore,
) -> None:
    assert store.get("account-review:sha256:" + "0" * 64) is None


def test_save_rejects_a_row_that_breaks_content_addressing(
    store: SQLiteAccountPeriodReviewStore,
) -> None:
    review = _review()
    store.save(review)
    # 直接篡改持久化载荷（模拟存储层缺陷/外部写入）：同 review_id 已属
    # 不同内容，重放必须 fail closed 而不是静默覆盖。
    other = _review(judgment="被篡改的判断正文")
    store._sqlite_client.execute(
        "UPDATE account_period_review SET payload_json = ? WHERE review_id = ?",
        (
            orjson.dumps(
                {**other.canonical_payload, "created_at": "2026-11-10T15:05:00Z"}
            ).decode(),
            review.review_id,
        ),
    )
    store._sqlite_client.commit()

    with pytest.raises(AccountPeriodReviewIntegrityError):
        store.save(review)
    with pytest.raises(AccountPeriodReviewIntegrityError):
        store.get(review.review_id)


def test_session_reference_rides_in_the_content_addressed_payload() -> None:
    without = _review(
        account_kind="manual", account_id="cmp-live-manual", session_id=None
    )
    with_session = _review()

    assert with_session.review_id != without.review_id
    payload = with_session.canonical_payload
    assert payload["session_id"] == "cmp-live-paper-main-session"
    assert "session_id" not in without.canonical_payload


def test_cited_evidence_order_is_preserved_for_the_reader() -> None:
    review = _review(
        evidence_ids=(
            "paper-history:sha256:second",
            "research-judgment:sha256:" + "1" * 64,
        )
    )

    assert review.evidence_ids == (
        "paper-history:sha256:second",
        "research-judgment:sha256:" + "1" * 64,
    )
    assert review.canonical_payload["evidence_ids"] == [
        "paper-history:sha256:second",
        "research-judgment:sha256:" + "1" * 64,
    ]


def test_a_review_survives_a_clean_store_restart(tmp_path: Path) -> None:
    """重启后同一 SQLite 文件按原身份重开原期间与证据。"""
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    store = SQLiteAccountPeriodReviewStore(client)
    store.init_schema()
    review = _review()
    store.save(review)
    pool.close_all()

    reopened_pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    reopened_client = SQLiteClient(reopened_pool)
    reopened_store = SQLiteAccountPeriodReviewStore(reopened_client)
    try:
        restored = reopened_store.get(review.review_id)
        assert restored == review
        assert restored is not None
        assert restored.evidence_ids == review.evidence_ids
        assert restored.start_date == review.start_date
        assert restored.end_date == review.end_date
    finally:
        reopened_pool.close_all()


@pytest.mark.parametrize(
    "overrides_factory",
    [
        lambda: {"account_kind": "broker"},
        lambda: {"account_id": " "},
        lambda: {"account_id": " padded "},
        lambda: {"start_date": datetime(2026, 3, 2, tzinfo=UTC)},
        lambda: {"start_date": date(2026, 3, 5)},
        lambda: {"evidence_ids": ()},
        lambda: {"evidence_ids": ("a", "a")},
        lambda: {"evidence_ids": (" ",)},
        lambda: {"judgment": " "},
        lambda: {"deviation": ""},
        lambda: {"improvement": " padded "},
        lambda: {"created_at": datetime(2026, 11, 10, 15, 5)},
        lambda: {"session_id": " "},
        lambda: {"session_id": "paper-session", "account_kind": "manual"},
        lambda: {"schema_version": 2},
    ],
)
def test_review_rejects_invalid_payloads(
    overrides_factory: Callable[[], dict[str, object]],
) -> None:
    with pytest.raises(ValueError):
        _review(**overrides_factory())
