"""Published strategy governance version to one controlled Paper session."""

from __future__ import annotations

from datetime import UTC, date, datetime
from hashlib import sha256

from ditto_strategy.governance.models import (
    ReviewOutcome,
    StrategyVersionState,
    StrategyVersionStateRecord,
)
from ditto_strategy.governance.protocols import StrategyVersionStateReader
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from ditto_application.commands.paper_session import (
    CreatePaperSessionCommand,
    PaperSessionCommandHandler,
    PaperSessionCommandReceipt,
    StartPaperSessionCommand,
)
from ditto_application.exceptions import AppCommandError, AppConflictError
from ditto_application.mutation_idempotency import build_mutation_idempotency
from ditto_application.strategy_paper_contracts import (
    StrategyPaperAuthorizationRequest,
    StrategyPaperHandoffRequest,
    strategy_paper_authorization_id_prefix,
    strategy_paper_session_strategy_id,
)

__all__ = ["StrategyPaperAuthorization", "StrategyPaperHandoff"]


def _invalid(message: str, *, code: str) -> AppCommandError:
    return AppCommandError(message, details={"code": code})


class StrategyPaperAuthorization:
    """
    Record and verify separate operator consent for one published version.

    A research review approval never authorizes Paper execution by itself:
    the operator records an explicit consent scoped to one immutable
    published version, one Paper account, one session id and one intended
    trade date, and the handoff re-reads that receipt before any session is
    created.
    """

    def __init__(
        self,
        *,
        governance: StrategyVersionStateReader,
        artifacts: StrategyArtifactService,
    ) -> None:
        self._governance = governance
        self._artifacts = artifacts

    def authorize(
        self, request: StrategyPaperAuthorizationRequest
    ) -> StrategyArtifactRecord:
        """Persist one durable authorization receipt or replay it exactly."""
        if (
            not request.strategy_id.strip()
            or not request.actor.strip()
            or not request.reason.strip()
            or not request.account_id
            or not request.session_id
        ):
            raise _invalid(
                "Strategy Paper authorizer, reason, account and session are required",
                code="STRATEGY_PAPER_INPUT_INVALID",
            )
        if request.version < 1:
            raise _invalid(
                "Strategy Paper target version must be positive",
                code="STRATEGY_PAPER_INPUT_INVALID",
            )
        try:
            date.fromisoformat(request.intended_trade_date)
        except ValueError as exc:
            raise _invalid(
                "Strategy Paper trade date is invalid",
                code="STRATEGY_PAPER_INPUT_INVALID",
            ) from exc
        state = self._published_state(request.strategy_id, request.version)
        namespace = strategy_paper_session_strategy_id(
            request.strategy_id, request.version
        )
        # Deterministic scope claim: the store's primary key makes the
        # (version, account, trade date) binding atomic against concurrent
        # authorizations; identical replays are accepted, sibling sessions
        # conflict on payload (mirrors the ETF Paper authorization fence).
        claim = StrategyArtifactRecord(
            artifact_id=(
                f"{namespace}:paper-claim:"
                f"{request.account_id}:{request.intended_trade_date}"
            ),
            strategy_id=namespace,
            run_id=namespace,
            artifact_type=ArtifactKind.DIAGNOSTICS,
            file_path="",
            metadata={
                "action": "authorize_strategy_paper_claim",
                "strategy_id": request.strategy_id,
                "version": request.version,
                "account_id": request.account_id,
                "session_id": request.session_id,
                "intended_trade_date": request.intended_trade_date,
            },
            status="active",
            created_at=datetime.now(UTC).isoformat(),
        )
        try:
            self._artifacts.save_artifact(claim)
        except ValueError as exc:
            raise AppConflictError(
                "Strategy Paper authorization is bound to another session"
            ) from exc
        identity = build_mutation_idempotency(
            operation_id="strategy_paper_authorize",
            resource_id=namespace,
            raw_key=request.idempotency_key,
            request_payload={
                "strategy_id": request.strategy_id,
                "version": request.version,
                "account_id": request.account_id,
                "session_id": request.session_id,
                "intended_trade_date": request.intended_trade_date,
                "actor": request.actor.strip(),
                "reason": request.reason.strip(),
            },
        )
        receipt_id_prefix = strategy_paper_authorization_id_prefix(
            request.strategy_id, request.version
        )
        receipt = StrategyArtifactRecord(
            artifact_id=f"{receipt_id_prefix}:{identity.key_hash[:32]}",
            strategy_id=namespace,
            run_id=namespace,
            artifact_type=ArtifactKind.DIAGNOSTICS,
            file_path="",
            metadata={
                "action": "authorize_strategy_paper",
                "strategy_id": request.strategy_id,
                "version": request.version,
                "account_id": request.account_id,
                "session_id": request.session_id,
                "intended_trade_date": request.intended_trade_date,
                "state_revision": state.state_revision,
                "actor": request.actor.strip(),
                "reason": request.reason.strip(),
                "key_hash": identity.key_hash,
            },
            status="active",
            created_at=datetime.now(UTC).isoformat(),
        )
        try:
            return self._artifacts.save_artifact(receipt)
        except ValueError as exc:
            raise AppConflictError("Strategy Paper authorization key conflict") from exc

    def authorized_session(
        self,
        *,
        strategy_id: str,
        version: int,
        authorization_id: str,
        account_id: str,
        session_id: str,
        intended_trade_date: str,
    ) -> None:
        """Fail closed unless the exact published version consent exists."""
        self._published_state(strategy_id, version)
        namespace = strategy_paper_session_strategy_id(strategy_id, version)
        authorization = self._artifacts.get_artifact(authorization_id)
        if (
            authorization is None
            or authorization.strategy_id != namespace
            or authorization.artifact_type is not ArtifactKind.DIAGNOSTICS
            or authorization.status != "active"
            or authorization.metadata.get("action") != "authorize_strategy_paper"
            or authorization.metadata.get("strategy_id") != strategy_id
            or authorization.metadata.get("version") != version
            or authorization.metadata.get("account_id") != account_id
            or authorization.metadata.get("session_id") != session_id
            or authorization.metadata.get("intended_trade_date") != intended_trade_date
        ):
            raise AppConflictError(
                "Strategy Paper authorization is missing for this scope"
            )

    def _published_state(
        self, strategy_id: str, version: int
    ) -> StrategyVersionStateRecord:
        """Read the governance projection; only published/approved passes."""
        state = self._governance.get_state(strategy_id, version)
        if state is None:
            raise _invalid(
                f"Strategy version not found: {strategy_id} v{version}",
                code="STRATEGY_VERSION_NOT_FOUND",
            )
        if (
            state.state is not StrategyVersionState.PUBLISHED
            or state.review_outcome is not ReviewOutcome.APPROVED
        ):
            current = f"{state.state.value}/{state.review_outcome.value}"
            detail = f"{strategy_id} v{version} is {current}"
            raise _invalid(
                f"Strategy version is not published for Paper handoff: {detail}",
                code="STRATEGY_VERSION_NOT_PUBLISHED",
            )
        return state


class StrategyPaperHandoff:
    """Create or replay one Paper session bound to an authorized version."""

    def __init__(
        self,
        *,
        authorizations: StrategyPaperAuthorization,
        sessions: PaperSessionCommandHandler,
    ) -> None:
        self._authorizations = authorizations
        self._sessions = sessions

    def handoff(
        self, request: StrategyPaperHandoffRequest
    ) -> PaperSessionCommandReceipt:
        """Start an idempotent Paper session for one authorized version."""
        if (
            not request.idempotency_key
            or not request.account_id
            or not request.session_id
        ):
            raise _invalid(
                "Paper account, session and retry key are required",
                code="STRATEGY_PAPER_INPUT_INVALID",
            )
        self._authorizations.authorized_session(
            strategy_id=request.strategy_id,
            version=request.version,
            authorization_id=request.authorization_id,
            account_id=request.account_id,
            session_id=request.session_id,
            intended_trade_date=request.intended_trade_date,
        )
        identity = build_mutation_idempotency(
            operation_id="strategy_paper_handoff",
            resource_id=request.session_id,
            raw_key=request.idempotency_key,
            request_payload={
                "strategy_id": request.strategy_id,
                "version": request.version,
                "authorization_id": request.authorization_id,
                "account_id": request.account_id,
                "session_id": request.session_id,
                "intended_trade_date": request.intended_trade_date,
            },
        )
        session_key = sha256(
            f"{identity.key_hash}:{identity.request_hash}".encode("ascii")
        ).hexdigest()
        self._sessions.create(
            CreatePaperSessionCommand(
                session_id=request.session_id,
                account_id=request.account_id,
                strategy_id=strategy_paper_session_strategy_id(
                    request.strategy_id, request.version
                ),
                trade_date=request.intended_trade_date,
                idempotency_key=session_key,
            )
        )
        return self._sessions.start(
            StartPaperSessionCommand(
                session_id=request.session_id,
                idempotency_key=f"{session_key}:start",
            )
        )
