"""Real HTTP account period review routes over an isolated SQLite store."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_analysis.storage.sqlite.research import (
    SQLiteAccountPeriodReviewStore,
    SQLiteResearchJudgmentStore,
)
from ditto_application.processes.portfolio.record_account_review import (
    RecordAccountPeriodReview,
)
from ditto_application.queries.account_reviews import (
    AccountPeriodReviewQueryService,
)
from ditto_apps.api.routes.account_review_routes import router
from ditto_apps.middleware import configure_exception_handlers
from ditto_apps.registry.account_review import (
    AnalysisAccountPeriodReviewFactory,
    AnalysisAccountPeriodReviewStoreAdapter,
)
from ditto_apps.registry.research_judgment import (
    AnalysisResearchJudgmentStoreAdapter,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool
from fastapi import FastAPI
from fastapi.testclient import TestClient

_SAVED_JUDGMENT_ID = "research-judgment:sha256:" + "5" * 64


def _seed_saved_judgment(store: SQLiteResearchJudgmentStore) -> str:
    """Seed one saved judgment and return its content-addressed identity."""
    from ditto_analysis.research.judgments import ResearchJudgment

    saved = store.save(
        ResearchJudgment(
            run_ids=("sys-fx-nav-001",),
            judgment="已保存的判断, 供复盘证据引用",
            created_at=datetime(2026, 11, 10, 15, 5, tzinfo=UTC),
        )
    )
    return saved.judgment_id


def _app(path: Path) -> tuple[FastAPI, SQLitePool, str]:
    pool = SQLitePool(str(path))
    client = SQLiteClient(pool)
    review_store = SQLiteAccountPeriodReviewStore(client)
    review_store.init_schema()
    judgment_store = SQLiteResearchJudgmentStore(client)
    judgment_store.init_schema()
    saved_judgment_id = _seed_saved_judgment(judgment_store)
    judgment_reader = AnalysisResearchJudgmentStoreAdapter(judgment_store)
    recording_minutes = iter(range(5, 60))

    def _clock() -> datetime:
        return datetime(2026, 11, 12, 16, next(recording_minutes), tzinfo=UTC)

    class TestProvider(Provider):
        scope = Scope.APP

        @provide
        def record_process(self) -> RecordAccountPeriodReview:
            return RecordAccountPeriodReview(
                factory=AnalysisAccountPeriodReviewFactory(),
                recorder=AnalysisAccountPeriodReviewStoreAdapter(review_store),
                clock=_clock,
                judgment_reader=judgment_reader,
            )

        @provide
        def review_query(self) -> AccountPeriodReviewQueryService:
            return AccountPeriodReviewQueryService(
                AnalysisAccountPeriodReviewStoreAdapter(review_store)
            )

    app = FastAPI()
    configure_exception_handlers(app)
    setup_dishka(container=make_async_container(TestProvider()), app=app)
    app.include_router(router, prefix="/api/v1")
    return app, pool, saved_judgment_id


def _body(saved_judgment_id: str = _SAVED_JUDGMENT_ID) -> dict[str, object]:
    return {
        "account_kind": "paper",
        "account_id": "cmp-live-paper-main",
        "start_date": "2026-03-02",
        "end_date": "2026-03-04",
        "session_id": "cmp-live-paper-main-session",
        "evidence_ids": ["paper-history:sha256:" + "a" * 64, saved_judgment_id],
        "judgment": "区间两连阳来自 600519 提价, 与信号假设一致",
        "deviation": "510300 缺价日暴露了缺口, 期间少一个可估值点",
        "improvement": "次日先核对快照覆盖再下结论",
    }


def test_http_review_record_reopen_and_window_freeze(tmp_path: Path) -> None:
    app, pool, saved_judgment_id = _app(tmp_path / "reviews.sqlite")
    body = _body(saved_judgment_id)
    try:
        with TestClient(app, raise_server_exceptions=False) as web:
            created = web.post("/api/v1/portfolio/reviews", json=body)
            assert created.status_code == 201, created.text
            data = created.json()["data"]
            assert data["review_id"].startswith("account-review:sha256:")
            assert data["evidence_ids"] == [
                "paper-history:sha256:" + "a" * 64,
                saved_judgment_id,
            ]
            # Exact replay is an idempotent no-op (content addressing).
            replay = web.post("/api/v1/portfolio/reviews", json=body)
            assert replay.status_code == 201
            assert replay.json()["data"] == data
            # Edits append as separate immutable entries; history is never
            # overwritten by current data.
            revised = web.post(
                "/api/v1/portfolio/reviews",
                json={**body, "judgment": "修订: 提价贡献低于初判"},
            )
            assert revised.status_code == 201
            assert revised.json()["data"]["review_id"] != data["review_id"]
            listed = web.get("/api/v1/portfolio/reviews")
            assert listed.status_code == 200, listed.text
            entries = listed.json()["data"]
            assert [item["review_id"] for item in entries] == [
                revised.json()["data"]["review_id"],
                data["review_id"],
            ]
            assert entries[0]["evidence_count"] == 2
            # The saved review reopens by its exact identity and keeps its
            # original window, session and evidence.
            reopened = web.get(f"/api/v1/portfolio/reviews/{data['review_id']}")
            assert reopened.status_code == 200
            assert reopened.json()["data"]["start_date"] == "2026-03-02"
            assert reopened.json()["data"]["end_date"] == "2026-03-04"
            assert reopened.json()["data"]["session_id"] == (
                "cmp-live-paper-main-session"
            )
            missing = web.get(
                "/api/v1/portfolio/reviews/account-review:sha256:" + "0" * 64
            )
            assert missing.status_code == 404
    finally:
        pool.close_all()
    # A clean restart over the same SQLite file reopens the same reviews.
    reopened_app, reopened_pool, _ = _app(tmp_path / "reviews.sqlite")
    try:
        with TestClient(reopened_app) as web:
            listed = web.get("/api/v1/portfolio/reviews")
            assert listed.status_code == 200
            assert len(listed.json()["data"]) == 2
    finally:
        reopened_pool.close_all()


def test_http_review_rejects_invalid_windows_and_texts(tmp_path: Path) -> None:
    app, pool, saved_judgment_id = _app(tmp_path / "reviews.sqlite")
    try:
        with TestClient(app, raise_server_exceptions=False) as web:
            crossed_window = web.post(
                "/api/v1/portfolio/reviews",
                json={**_body(saved_judgment_id), "start_date": "2026-03-05"},
            )
            assert crossed_window.status_code == 422
            blank_text = web.post(
                "/api/v1/portfolio/reviews",
                json={**_body(saved_judgment_id), "deviation": " "},
            )
            assert blank_text.status_code == 422
            no_evidence = web.post(
                "/api/v1/portfolio/reviews",
                json={**_body(saved_judgment_id), "evidence_ids": []},
            )
            assert no_evidence.status_code == 422
            duplicate_evidence = web.post(
                "/api/v1/portfolio/reviews",
                json={**_body(saved_judgment_id), "evidence_ids": ["a", "a"]},
            )
            assert duplicate_evidence.status_code == 422
            # 伪造/未知族证据身份按 422 拒绝，不静默保存（票 local-010）。
            forged_identity = web.post(
                "/api/v1/portfolio/reviews",
                json={
                    **_body(saved_judgment_id),
                    "evidence_ids": ["my-note:observations"],
                },
            )
            assert forged_identity.status_code == 422, forged_identity.text
            truncated_digest = web.post(
                "/api/v1/portfolio/reviews",
                json={
                    **_body(saved_judgment_id),
                    "evidence_ids": ["paper-history:sha256:abc123"],
                },
            )
            assert truncated_digest.status_code == 422, truncated_digest.text
            non_paper_session = web.post(
                "/api/v1/portfolio/reviews",
                json={
                    **_body(saved_judgment_id),
                    "account_kind": "manual",
                    "session_id": "some-session",
                },
            )
            assert non_paper_session.status_code == 422
            # Nothing was persisted by the rejected records.
            listed = web.get("/api/v1/portfolio/reviews")
            assert listed.status_code == 200
            assert listed.json()["data"] == []
    finally:
        pool.close_all()


def test_http_review_rejects_ghost_judgment_evidence(tmp_path: Path) -> None:
    """Ghost judgment citations fail closed before persistence."""
    app, pool, saved_judgment_id = _app(tmp_path / "reviews.sqlite")
    try:
        with TestClient(app, raise_server_exceptions=False) as web:
            ghost = web.post(
                "/api/v1/portfolio/reviews",
                json={
                    **_body(saved_judgment_id),
                    "evidence_ids": ["research-judgment:sha256:" + "9" * 64],
                },
            )
            assert ghost.status_code == 422, ghost.text
            assert ghost.json()["error_code"] == "EVIDENCE_JUDGMENT_NOT_FOUND"
            listed = web.get("/api/v1/portfolio/reviews")
            assert listed.status_code == 200
            assert listed.json()["data"] == []
    finally:
        pool.close_all()


def test_http_review_accepts_manual_and_model_windows(tmp_path: Path) -> None:
    """manual/model 复盘不带会话身份，窗口照常冻结。"""
    app, pool, _ = _app(tmp_path / "reviews.sqlite")
    try:
        with TestClient(app, raise_server_exceptions=False) as web:
            for kind, account_id in (
                ("manual", "cmp-live-manual"),
                ("model", "live-history-comparison"),
            ):
                created = web.post(
                    "/api/v1/portfolio/reviews",
                    json={
                        "account_kind": kind,
                        "account_id": account_id,
                        "start_date": "2026-03-02",
                        "end_date": "2026-03-04",
                        "session_id": None,
                        "evidence_ids": [f"{kind}-history:sha256:" + "f" * 64],
                        "judgment": "窗口判断",
                        "deviation": "窗口偏差",
                        "improvement": "窗口改进",
                    },
                )
                assert created.status_code == 201, created.text
                assert created.json()["data"]["session_id"] is None
    finally:
        pool.close_all()


def test_http_reopen_fails_closed_on_a_poisoned_evidence_row(
    tmp_path: Path,
) -> None:
    """伪造证据身份的存量行在重开/列表读取时明确报 422（票 local-010）。"""
    import json

    app, pool, saved_judgment_id = _app(tmp_path / "reviews.sqlite")
    try:
        with TestClient(app, raise_server_exceptions=False) as web:
            created = web.post(
                "/api/v1/portfolio/reviews", json=_body(saved_judgment_id)
            )
            assert created.status_code == 201, created.text
            review_id = created.json()["data"]["review_id"]

            client = SQLiteClient(pool)
            client.execute(
                "UPDATE account_period_review SET payload_json = ? WHERE review_id = ?",
                (
                    json.dumps(
                        {
                            "schema_version": 1,
                            "account_kind": "paper",
                            "account_id": "cmp-live-paper-main",
                            "start_date": "2026-03-02",
                            "end_date": "2026-03-04",
                            "evidence_ids": ["my-note:observations"],
                            "judgment": "被注入自由文本身份的正文",
                            "deviation": "窗口偏差",
                            "improvement": "窗口改进",
                            "session_id": "cmp-live-paper-main-session",
                            "created_at": "2026-11-12T16:05:00Z",
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    review_id,
                ),
            )
            client.commit()

            reopened = web.get(f"/api/v1/portfolio/reviews/{review_id}")
            assert reopened.status_code == 422, reopened.text
            listed = web.get("/api/v1/portfolio/reviews")
            assert listed.status_code == 422, listed.text
    finally:
        pool.close_all()
