"""Strategy Paper authorization and handoff through HTTP and SQLite.

Mirrors the ETF Paper route acceptance (``test_etf_allocation_api.py``):
the HTTP boundary drives the real governance read port, artifact store and
paper session handler; a research review approval alone must never create
a Paper session (票 775).
"""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.commands.paper_session import PaperSessionCommandHandler
from ditto_application.strategy_paper_handoff import (
    StrategyPaperAuthorization,
    StrategyPaperHandoff,
)
from ditto_application.strategy_spec_deserialization import (
    canonical_spec_hash_for_record,
)
from ditto_apps.api.routes.strategy import router
from ditto_apps.middleware import configure_exception_handlers
from ditto_execution.paper.session import InMemoryPaperSessionStore
from ditto_platform.foundation import SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventJournalPort,
    AccountKind,
)
from ditto_strategy.alpha.seeds import SEED_STRATEGY_SPECS
from ditto_strategy.governance.service import GovernanceService
from ditto_strategy.models import StrategySpecRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from ditto_strategy.storage.sqlite.strategy_governance_store import (
    SQLiteStrategyGovernanceStore,
)
from ditto_strategy.storage.sqlite.strategy_spec_store import (
    SQLiteStrategySpecWriter,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient

NOW = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
ACCOUNT_ID = "paper-strategy-http"


class _AccountJournal:
    def get_account(self, account_id: str) -> AccountDefinition | None:
        if account_id != ACCOUNT_ID:
            return None
        return AccountDefinition(
            account_id=account_id,
            kind=AccountKind.PAPER,
            name="Strategy Paper HTTP account",
            opened_at=NOW,
        )


def _spec(strategy_id: str, version: int) -> StrategySpecRecord:
    seed = next(iter(SEED_STRATEGY_SPECS.values()))
    record = StrategySpecRecord(
        strategy_id=strategy_id,
        name=seed.name,
        spec_json=asdict(seed),
        tags=seed.tags,
        version=version,
        created_at=NOW.isoformat(),
    )
    return replace(record, spec_hash=canonical_spec_hash_for_record(record))


class _Harness:
    def __init__(self, path: Path) -> None:
        self.pool = SQLitePool(str(path))
        SQLiteStrategySpecWriter(self.pool).init_schema()
        self.governance_store = SQLiteStrategyGovernanceStore(self.pool)
        self.governance_store.init_schema()
        artifact_writer = SQLiteStrategyArtifactWriter(self.pool)
        artifact_writer.init_schema()
        self.artifacts = StrategyArtifactService(
            SQLiteStrategyArtifactReader(self.pool), artifact_writer
        )
        self.governance = GovernanceService(self.governance_store)
        authorization = StrategyPaperAuthorization(
            governance=self.governance_store,
            artifacts=self.artifacts,
        )
        sessions = PaperSessionCommandHandler(
            store=InMemoryPaperSessionStore(),
            account_journal=cast(AccountEventJournalPort, _AccountJournal()),
            clock=lambda: NOW,
        )
        handoff = StrategyPaperHandoff(
            authorizations=authorization,
            sessions=sessions,
        )

        class TestProvider(Provider):
            scope = Scope.APP

            @provide
            def strategy_paper_authorization(self) -> StrategyPaperAuthorization:
                return authorization

            @provide
            def strategy_paper_handoff(self) -> StrategyPaperHandoff:
                return handoff

        self.app = FastAPI()
        configure_exception_handlers(self.app)
        setup_dishka(container=make_async_container(TestProvider()), app=self.app)
        self.app.include_router(router, prefix="/api/v1")

    def publish(self, strategy_id: str, version: int) -> None:
        steps = (NOW, NOW + timedelta(microseconds=1), NOW + timedelta(microseconds=2))
        self.governance.create_draft(
            strategy_id=strategy_id,
            version=version,
            spec_record=_spec(strategy_id, version),
            created_at=steps[0].isoformat(),
        )
        for at, decision in (
            (steps[0], "submit_review"),
            (steps[1], "approve"),
            (steps[2], "publish"),
        ):
            getattr(self.governance, decision)(
                strategy_id,
                version,
                event_id=f"{strategy_id}:{version}:{decision}:{at.isoformat()}",
                actor="reviewer",
                reason="reviewed",
                decided_at=at.isoformat(),
            )

    def close(self) -> None:
        self.pool.close_all()


def _authorize_body() -> dict[str, object]:
    return {
        "actor": "operator",
        "reason": "hand off published version",
        "account_id": ACCOUNT_ID,
        "session_id": "strategy-session-http",
        "intended_trade_date": "2026-09-02",
    }


def test_http_strategy_paper_authorize_and_handoff(tmp_path: Path) -> None:
    harness = _Harness(tmp_path / "strategy-paper-http.sqlite")
    try:
        with TestClient(harness.app) as web:
            base = "/api/v1/strategies/demo-momentum/versions/1"
            harness.publish("demo-momentum", 1)
            handoff_body = {
                "account_id": ACCOUNT_ID,
                "session_id": "strategy-session-http",
                "intended_trade_date": "2026-09-02",
            }
            # A handoff without authorization evidence is refused with the
            # structured family conflict code.
            refused = web.post(
                f"{base}/paper-handoffs",
                json={**handoff_body, "authorization_id": "missing"},
                headers={"Idempotency-Key": "handoff-no-auth"},
            )
            assert refused.status_code == 409, refused.text
            assert refused.json()["error_code"] == "STRATEGY_PAPER_CONFLICT"

            first = web.post(
                f"{base}/paper-authorizations",
                json=_authorize_body(),
                headers={"Idempotency-Key": "authorize-one"},
            )
            assert first.status_code == 201, first.text
            data = first.json()["data"]
            assert data["strategy_id"] == "demo-momentum"
            assert data["version"] == 1
            assert data["authorization_id"].startswith(
                "strategy:demo-momentum:v1:paper:"
            )
            # Same key + payload replays the same durable receipt.
            replay = web.post(
                f"{base}/paper-authorizations",
                json=_authorize_body(),
                headers={"Idempotency-Key": "authorize-one"},
            )
            assert replay.status_code == 201
            assert replay.json()["data"] == data

            session = web.post(
                f"{base}/paper-handoffs",
                json={**handoff_body, "authorization_id": data["authorization_id"]},
                headers={"Idempotency-Key": "handoff-one"},
            )
            assert session.status_code == 201, session.text
            session_data = session.json()["data"]
            assert session_data["session"]["strategy_id"] == (
                "strategy:demo-momentum:v1"
            )
            assert session_data["session"]["trade_date"] == "2026-09-02"
            assert session_data["session"]["status"] == "running"
            # Identical retry replays the persisted mutations without a rebuild.
            replayed = web.post(
                f"{base}/paper-handoffs",
                json={**handoff_body, "authorization_id": data["authorization_id"]},
                headers={"Idempotency-Key": "handoff-one"},
            )
            assert replayed.status_code == 201
            assert replayed.json()["data"]["status"] == "replayed"
            assert replayed.json()["data"]["session"] == session_data["session"]
    finally:
        harness.close()


def test_http_unpublished_version_refusal_is_structured(tmp_path: Path) -> None:
    harness = _Harness(tmp_path / "strategy-paper-unpublished.sqlite")
    try:
        with TestClient(harness.app) as web:
            harness.publish("demo-draft", 1)
            # Version 2 exists only as a draft: publish it manually as draft.
            harness.governance.create_draft(
                strategy_id="demo-draft",
                version=2,
                spec_record=_spec("demo-draft", 2),
                created_at=(NOW + timedelta(milliseconds=1)).isoformat(),
            )
            draft = web.post(
                "/api/v1/strategies/demo-draft/versions/2/paper-authorizations",
                json=_authorize_body(),
                headers={"Idempotency-Key": "authorize-draft"},
            )
            assert draft.status_code == 422, draft.text
            assert draft.json()["error_code"] == "STRATEGY_VERSION_NOT_PUBLISHED"

            unknown = web.post(
                "/api/v1/strategies/ghost/versions/7/paper-authorizations",
                json=_authorize_body(),
                headers={"Idempotency-Key": "authorize-ghost"},
            )
            assert unknown.status_code == 422
            assert unknown.json()["error_code"] == "STRATEGY_VERSION_NOT_FOUND"

            bad_date = web.post(
                "/api/v1/strategies/demo-draft/versions/1/paper-authorizations",
                json={**_authorize_body(), "intended_trade_date": "2026-9-2"},
                headers={"Idempotency-Key": "authorize-bad-date"},
            )
            assert bad_date.status_code == 422

            # Authorization bound to one session cannot be re-authorized for a
            # sibling session under the same version/account/date scope.
            authorized = web.post(
                "/api/v1/strategies/demo-draft/versions/1/paper-authorizations",
                json=_authorize_body(),
                headers={"Idempotency-Key": "authorize-scope"},
            )
            assert authorized.status_code == 201, authorized.text
            sibling = web.post(
                "/api/v1/strategies/demo-draft/versions/1/paper-authorizations",
                json={**_authorize_body(), "session_id": "session-two"},
                headers={"Idempotency-Key": "authorize-scope-two"},
            )
            assert sibling.status_code == 409
            assert sibling.json()["error_code"] == "STRATEGY_PAPER_CONFLICT"

            # 边界拒绝的结构化码原样透传，不重标为家族兜底码（票 775 对抗轴 F3）。
            overlong = web.post(
                "/api/v1/strategies/demo-draft/versions/1/paper-authorizations",
                json=_authorize_body(),
                headers={"Idempotency-Key": "k" * 129},
            )
            assert overlong.status_code == 422, overlong.text
            assert overlong.json()["error_code"] == "IDEMPOTENCY_KEY_INVALID"
    finally:
        harness.close()
