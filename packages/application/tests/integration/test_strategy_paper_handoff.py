"""Strategy Paper handoff: published-version consent, idempotent sessions.

Mirrors the ETF Paper chain's acceptance shape (see
``test_etf_allocation.py``): a research review approval never authorizes
Paper execution; only a separate, scoped operator consent does, and the
handoff re-reads that receipt before binding a session to the exact
published governance version.
"""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from ditto_application.commands.paper_session import PaperSessionCommandHandler
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
)
from ditto_application.strategy_paper_contracts import (
    StrategyPaperAuthorizationRequest,
    StrategyPaperHandoffRequest,
)
from ditto_application.strategy_paper_handoff import (
    StrategyPaperAuthorization,
    StrategyPaperHandoff,
)
from ditto_application.strategy_spec_deserialization import (
    canonical_spec_hash_for_record,
)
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

NOW = datetime(2026, 9, 1, 8, 0, tzinfo=UTC)
ACCOUNT_ID = "paper-strategy-one"


class _AccountJournal:
    def get_account(self, account_id: str) -> AccountDefinition | None:
        if account_id != ACCOUNT_ID:
            return None
        return AccountDefinition(
            account_id=account_id,
            kind=AccountKind.PAPER,
            name="Strategy Paper Account",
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


def _publish(governance: GovernanceService, strategy_id: str, version: int) -> None:
    """Walk the real governance lifecycle draft→review→approved→published."""
    # Governance events must advance strictly; step one microsecond per event.
    steps = (NOW, NOW + timedelta(microseconds=1), NOW + timedelta(microseconds=2))
    governance.create_draft(
        strategy_id=strategy_id,
        version=version,
        spec_record=_spec(strategy_id, version),
        created_at=steps[0].isoformat(),
    )
    for at, decision, actor, reason in (
        (steps[0], "submit_review", "reviewer", "reviewed"),
        (steps[1], "approve", "reviewer", "approved"),
        (steps[2], "publish", "publisher", "published"),
    ):
        method = getattr(governance, decision)
        method(
            strategy_id,
            version,
            event_id=f"{strategy_id}:{version}:{decision}:{at.isoformat()}",
            actor=actor,
            reason=reason,
            decided_at=at.isoformat(),
        )


class _Stack:
    """Real governance + artifact stores and a real session handler."""

    def __init__(self, tmp_path: Path) -> None:
        self.pool = SQLitePool(str(tmp_path / "strategy-paper.sqlite"))
        SQLiteStrategySpecWriter(self.pool).init_schema()
        self.governance_store = SQLiteStrategyGovernanceStore(self.pool)
        self.governance_store.init_schema()
        artifact_writer = SQLiteStrategyArtifactWriter(self.pool)
        artifact_writer.init_schema()
        self.artifacts = StrategyArtifactService(
            SQLiteStrategyArtifactReader(self.pool), artifact_writer
        )
        self.governance = GovernanceService(self.governance_store)
        self.authorization = StrategyPaperAuthorization(
            governance=self.governance_store,
            artifacts=self.artifacts,
        )
        self.session_store = InMemoryPaperSessionStore()
        self.sessions = PaperSessionCommandHandler(
            store=self.session_store,
            account_journal=cast(AccountEventJournalPort, _AccountJournal()),
            clock=lambda: NOW,
        )
        self.handoff = StrategyPaperHandoff(
            authorizations=self.authorization,
            sessions=self.sessions,
        )

    def close(self) -> None:
        self.pool.close_all()


def _authorization(
    *,
    strategy_id: str = "momentum",
    version: int = 1,
    account_id: str = ACCOUNT_ID,
    session_id: str = "strategy-session-one",
    intended_trade_date: str = "2026-09-02",
    actor: str = "operator",
    reason: str = "hand off published version",
    idempotency_key: str = "authorize-one",
) -> StrategyPaperAuthorizationRequest:
    return StrategyPaperAuthorizationRequest(
        strategy_id=strategy_id,
        version=version,
        account_id=account_id,
        session_id=session_id,
        intended_trade_date=intended_trade_date,
        actor=actor,
        reason=reason,
        idempotency_key=idempotency_key,
    )


def _handoff(
    *,
    authorization_id: str,
    strategy_id: str = "momentum",
    version: int = 1,
    account_id: str = ACCOUNT_ID,
    session_id: str = "strategy-session-one",
    intended_trade_date: str = "2026-09-02",
    idempotency_key: str = "handoff-one",
) -> StrategyPaperHandoffRequest:
    return StrategyPaperHandoffRequest(
        strategy_id=strategy_id,
        version=version,
        authorization_id=authorization_id,
        account_id=account_id,
        session_id=session_id,
        intended_trade_date=intended_trade_date,
        idempotency_key=idempotency_key,
    )


def _code(error: AppCommandError) -> object:
    return error.details.get("code")


def test_handoff_binds_published_version_and_replays_exactly(tmp_path: Path) -> None:
    stack = _Stack(tmp_path)
    try:
        _publish(stack.governance, "momentum", 1)
        request = _authorization()
        receipt = stack.authorization.authorize(request)
        assert receipt.artifact_id.startswith("strategy:momentum:v1:paper:")
        # Same key + payload replays the same durable receipt.
        assert stack.authorization.authorize(request).artifact_id == receipt.artifact_id
        # Same key with a different payload is a conflict, not a second consent.
        with pytest.raises(AppConflictError):
            stack.authorization.authorize(replace(request, reason="different"))
        result = stack.handoff.handoff(_handoff(authorization_id=receipt.artifact_id))
        assert result.session.strategy_id == "strategy:momentum:v1"
        assert result.session.trade_date == "2026-09-02"
        assert result.session.status == "running"
        # Identical retry replays the stored mutations; nothing is rebuilt.
        replay = stack.handoff.handoff(_handoff(authorization_id=receipt.artifact_id))
        assert replay.status == "replayed"
        assert replay.session == result.session
        assert stack.session_store.get_session("strategy-session-one") is not None
    finally:
        stack.close()


def test_handoff_requires_separate_exact_authorization(tmp_path: Path) -> None:
    stack = _Stack(tmp_path)
    try:
        _publish(stack.governance, "momentum", 1)
        receipt = stack.authorization.authorize(_authorization())
        request = _handoff(authorization_id=receipt.artifact_id)
        for changed in (
            replace(request, account_id="other-account"),
            replace(request, session_id="other-session"),
            replace(request, intended_trade_date="2026-09-03"),
            replace(request, authorization_id="missing-authorization"),
        ):
            with pytest.raises(AppConflictError, match="authorization is missing"):
                stack.handoff.handoff(changed)
        assert stack.session_store.get_session("strategy-session-one") is None
    finally:
        stack.close()


def test_deprecated_version_refuses_handoff_even_with_valid_authorization(
    tmp_path: Path,
) -> None:
    """授权工件存在但版本随后被弃用：交接每次重读治理状态并 fail-closed（票 775）。"""
    stack = _Stack(tmp_path)
    try:
        _publish(stack.governance, "momentum", 1)
        receipt = stack.authorization.authorize(_authorization())
        at = NOW + timedelta(milliseconds=5)
        stack.governance.deprecate(
            "momentum",
            1,
            event_id=f"momentum:1:deprecate:{at.isoformat()}",
            actor="publisher",
            reason="superseded",
            decided_at=at.isoformat(),
        )
        with pytest.raises(AppCommandError) as error:
            stack.handoff.handoff(_handoff(authorization_id=receipt.artifact_id))
        assert _code(error.value) == "STRATEGY_VERSION_NOT_PUBLISHED"
        assert stack.session_store.get_session("strategy-session-one") is None
    finally:
        stack.close()


def test_unpublished_or_unknown_versions_cannot_authorize(tmp_path: Path) -> None:
    stack = _Stack(tmp_path)
    try:
        # Unknown strategy/version fails closed with a stable code.
        with pytest.raises(AppCommandError) as unknown:
            stack.authorization.authorize(
                _authorization(strategy_id="ghost", version=3)
            )
        assert _code(unknown.value) == "STRATEGY_VERSION_NOT_FOUND"
        # A draft version exists but is not published.
        stack.governance.create_draft(
            strategy_id="draft-only",
            version=1,
            spec_record=_spec("draft-only", 1),
            created_at=NOW.isoformat(),
        )
        with pytest.raises(AppCommandError) as draft:
            stack.authorization.authorize(
                _authorization(strategy_id="draft-only", version=1)
            )
        assert _code(draft.value) == "STRATEGY_VERSION_NOT_PUBLISHED"
        # A review-approved but unpublished version still fails closed.
        _publish(stack.governance, "approved-only", 1)
        later = NOW + timedelta(milliseconds=1)
        stack.governance.create_draft(
            strategy_id="approved-only",
            version=2,
            spec_record=_spec("approved-only", 2),
            created_at=later.isoformat(),
        )
        stack.governance.submit_review(
            "approved-only",
            2,
            event_id=f"approved-only:2:submit:{later.isoformat()}",
            actor="reviewer",
            reason="step",
            decided_at=later.isoformat(),
        )
        approved_at = later + timedelta(microseconds=1)
        stack.governance.approve(
            "approved-only",
            2,
            event_id=f"approved-only:2:approve:{approved_at.isoformat()}",
            actor="reviewer",
            reason="step",
            decided_at=approved_at.isoformat(),
        )
        with pytest.raises(AppCommandError) as review_state:
            stack.authorization.authorize(
                _authorization(strategy_id="approved-only", version=2)
            )
        assert _code(review_state.value) == "STRATEGY_VERSION_NOT_PUBLISHED"
    finally:
        stack.close()


def test_authorization_scope_binds_one_session_per_account_version_date(
    tmp_path: Path,
) -> None:
    stack = _Stack(tmp_path)
    try:
        _publish(stack.governance, "momentum", 1)
        request = _authorization()
        stack.authorization.authorize(request)
        # A second consent with a different key is a new receipt for the same
        # scope; the deterministic claim keeps the binding single-session.
        second = stack.authorization.authorize(
            replace(request, idempotency_key="authorize-two")
        )
        assert second.artifact_id != request.idempotency_key
        with pytest.raises(AppConflictError, match="bound to another session"):
            stack.authorization.authorize(
                replace(request, session_id="session-two", idempotency_key="three")
            )
    finally:
        stack.close()


def test_authorization_rejects_invalid_operator_input(tmp_path: Path) -> None:
    stack = _Stack(tmp_path)
    try:
        _publish(stack.governance, "momentum", 1)
        for invalid in (
            replace(_authorization(), actor="  "),
            replace(_authorization(), reason=""),
            replace(_authorization(), intended_trade_date="2026-9-2"),
        ):
            with pytest.raises(AppCommandError) as error:
                stack.authorization.authorize(invalid)
            assert _code(error.value) == "STRATEGY_PAPER_INPUT_INVALID"
    finally:
        stack.close()


def test_handoff_requires_existing_paper_account(tmp_path: Path) -> None:
    stack = _Stack(tmp_path)
    try:
        _publish(stack.governance, "momentum", 1)
        receipt = stack.authorization.authorize(
            _authorization(account_id="unknown-account")
        )
        with pytest.raises(AppNotFoundError):
            stack.handoff.handoff(
                _handoff(
                    authorization_id=receipt.artifact_id,
                    account_id="unknown-account",
                )
            )
    finally:
        stack.close()
