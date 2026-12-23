"""SQLite persistence and domain rules for immutable account period reviews."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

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
        evidence_ids=("paper-history:sha256:" + "a" * 64,),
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
            json.dumps(
                {**other.canonical_payload, "created_at": "2026-11-10T15:05:00Z"},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            review.review_id,
        ),
    )
    store._sqlite_client.commit()

    with pytest.raises(AccountPeriodReviewIntegrityError):
        store.save(review)
    with pytest.raises(AccountPeriodReviewIntegrityError):
        store.get(review.review_id)


def test_reopen_fails_closed_on_a_poisoned_evidence_identity(
    store: SQLiteAccountPeriodReviewStore,
) -> None:
    """伪造/未知族证据身份的存量行在重开与列表读取时明确报错（票 local-010）。"""
    review = _review()
    store.save(review)
    poisoned = _review(judgment="被注入自由文本身份的正文")
    # 保持 review_id 一致仅定位行：decode 在身份比对前先按族校验证据身份。
    store._sqlite_client.execute(
        "UPDATE account_period_review SET payload_json = ? WHERE review_id = ?",
        (
            json.dumps(
                {
                    **poisoned.canonical_payload,
                    "evidence_ids": ["my-note:observations"],
                    "created_at": "2026-11-10T15:05:00Z",
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            review.review_id,
        ),
    )
    store._sqlite_client.commit()

    with pytest.raises(AccountPeriodReviewIntegrityError):
        store.get(review.review_id)
    with pytest.raises(AccountPeriodReviewIntegrityError):
        store.list_recent(limit=10)


def test_legacy_free_text_evidence_row_fails_closed_on_decode(
    store: SQLiteAccountPeriodReviewStore,
) -> None:
    """旧校验窗口（功能落地次日即收敛）写入的自洽自由文本证据行：重开拒收。

    升级时点真实库零复盘行（reviews.py shortcut 留档）；本测试钉死该语义——
    族外「历史合法」行不做静默迁移或跳行，按内容校验 fail-closed。
    """
    legacy_payload = {
        "schema_version": 1,
        "account_kind": "paper",
        "account_id": "cmp-live-paper-main",
        "start_date": "2026-03-02",
        "end_date": "2026-03-04",
        "evidence_ids": ["run-xyz"],
        "judgment": "旧窗口写入的自由文本证据",
        "deviation": "窗口偏差",
        "improvement": "窗口改进",
        "session_id": "cmp-live-paper-main-session",
    }
    digest = hashlib.sha256(
        json.dumps(
            legacy_payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
    ).hexdigest()
    legacy_id = f"account-review:sha256:{digest}"
    store._sqlite_client.execute(
        "INSERT INTO account_period_review"
        " (review_id, created_at, payload_json) VALUES (?, ?, ?)",
        (
            legacy_id,
            "2026-11-13T16:05:00",
            json.dumps(
                {**legacy_payload, "created_at": "2026-11-13T16:05:00Z"},
                ensure_ascii=False,
                separators=(",", ":"),
            ),
        ),
    )
    store._sqlite_client.commit()

    with pytest.raises(AccountPeriodReviewIntegrityError):
        store.get(legacy_id)
    with pytest.raises(AccountPeriodReviewIntegrityError):
        store.list_recent(limit=10)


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
            "paper-history:sha256:" + "2" * 64,
            "research-judgment:sha256:" + "1" * 64,
        )
    )

    assert review.evidence_ids == (
        "paper-history:sha256:" + "2" * 64,
        "research-judgment:sha256:" + "1" * 64,
    )
    assert review.canonical_payload["evidence_ids"] == [
        "paper-history:sha256:" + "2" * 64,
        "research-judgment:sha256:" + "1" * 64,
    ]


def test_review_accepts_every_known_evidence_family() -> None:
    """已知六族身份全部可引用：三 history、judgment、selection-run、research-run。"""
    review = _review(
        evidence_ids=(
            "manual-history:sha256:" + "3" * 64,
            "paper-history:sha256:" + "4" * 64,
            "model-history:sha256:" + "5" * 64,
            "research-judgment:sha256:" + "6" * 64,
            "selection-run:sha256:" + "7" * 64,
            "research-run-" + "8" * 64,
        )
    )

    assert len(review.evidence_ids) == 6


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
        lambda: {"evidence_ids": ("paper-history:sha256:abc123",)},  # 截断摘要
        lambda: {"evidence_ids": ("paper-history:sha256:" + "A" * 64,)},  # 大写
        lambda: {"evidence_ids": ("research-run-" + "9" * 63,)},  # 裸十六进制短一位
        lambda: {"evidence_ids": ("run-xyz",)},  # 未知身份族
        lambda: {"evidence_ids": ("my-note:observations",)},  # 自由文本身份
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
