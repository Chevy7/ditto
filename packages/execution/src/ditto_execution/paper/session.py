"""Paper-session state, durable execution records, and persistence port."""

from __future__ import annotations

from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from math import isfinite
from threading import Lock
from typing import Literal, Protocol, runtime_checkable

from ditto_execution.errors import ExecutionError
from ditto_execution.paper.contracts import (
    FillAssumption,
    MarketSnapshotLineage,
    PaperRealityResult,
)

__all__ = [
    "InMemoryPaperSessionStore",
    "PaperAutoFollowBinding",
    "PaperAutoFollowPriceMode",
    "PaperBindingChangedError",
    "PaperBindingExpectation",
    "PaperExecutionRecord",
    "PaperReconciliation",
    "PaperSession",
    "PaperSessionConflictError",
    "PaperSessionMutation",
    "PaperSessionStatus",
    "PaperSessionStorePort",
    "validate_execution_batch",
]

type PaperAutoFollowPriceMode = Literal["next_open", "next_vwap"]


@dataclass(frozen=True, kw_only=True)
class PaperAutoFollowBinding:
    """Automatic mechanical execution binding between a PAPER account and strategy."""

    account_id: str
    strategy_id: str
    auto_follow: bool
    price_mode: PaperAutoFollowPriceMode = "next_open"
    slippage_bps: float = 2.0
    updated_at: datetime

    def __post_init__(self) -> None:
        """Validate PAPER auto-follow binding invariants."""
        if not self.account_id.strip():
            raise ValueError("account_id must be non-empty")
        if not self.strategy_id.strip():
            raise ValueError("strategy_id must be non-empty")
        if self.price_mode not in ("next_open", "next_vwap"):
            raise ValueError("price_mode must be next_open or next_vwap")
        if not isfinite(self.slippage_bps) or self.slippage_bps < 0:
            raise ValueError("slippage_bps must be finite and non-negative")
        if self.updated_at.tzinfo is None or self.updated_at.utcoffset() is None:
            raise ValueError("updated_at must be timezone-aware")


# None requires an unbound account. Direct account edits are unconditional.
type PaperBindingExpectation = PaperAutoFollowBinding | None | Literal["any"]


class PaperSessionConflictError(ExecutionError):
    """A paper identity, revision, or idempotency contract conflicted."""


class PaperBindingChangedError(PaperSessionConflictError):
    """The expected binding snapshot no longer owns the account row."""


class PaperSessionStatus(StrEnum):
    """Durable paper-session lifecycle."""

    CREATED = "created"
    RUNNING = "running"
    PAUSED = "paused"


@dataclass(frozen=True, kw_only=True)
class PaperSession:
    """One recoverable paper session tied to one immutable PAPER account."""

    session_id: str
    account_id: str
    strategy_id: str
    trade_date: str
    status: PaperSessionStatus
    revision: int
    created_at: datetime
    updated_at: datetime
    pause_reason: str | None = None

    def __post_init__(self) -> None:
        """Validate durable identity, time, and revision fields."""
        for name, value in (
            ("session_id", self.session_id),
            ("account_id", self.account_id),
            ("strategy_id", self.strategy_id),
        ):
            if not value.strip():
                raise ValueError(f"{name} must be non-empty")
        date.fromisoformat(self.trade_date)
        if self.revision < 0:
            raise ValueError("paper session revision must be non-negative")
        for name, value in (
            ("created_at", self.created_at),
            ("updated_at", self.updated_at),
        ):
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} must be timezone-aware")

    def start(self, *, updated_at: datetime) -> PaperSession:
        """Start a created or paused session."""
        if self.status not in {PaperSessionStatus.CREATED, PaperSessionStatus.PAUSED}:
            raise PaperSessionConflictError(
                f"paper session must be created or paused to start: {self.status.value}"
            )
        return replace(
            self,
            status=PaperSessionStatus.RUNNING,
            revision=self.revision + 1,
            updated_at=updated_at,
            pause_reason=None,
        )

    def pause(self, *, updated_at: datetime, reason: str) -> PaperSession:
        """Pause only a running session and retain the operational reason."""
        if self.status is not PaperSessionStatus.RUNNING:
            raise PaperSessionConflictError(
                f"paper session must be running to pause: {self.status.value}"
            )
        if not reason.strip():
            raise ValueError("paper pause reason must be non-empty")
        return replace(
            self,
            status=PaperSessionStatus.PAUSED,
            revision=self.revision + 1,
            updated_at=updated_at,
            pause_reason=reason,
        )


@dataclass(frozen=True, kw_only=True)
class PaperSessionMutation:
    """Stored exact command receipt for session lifecycle idempotency."""

    session_id: str
    idempotency_key: str
    action: str
    request_hash: str
    resulting_session: PaperSession


@dataclass(frozen=True, kw_only=True)
class PaperExecutionRecord:
    """Immutable outcome and replay evidence for one order operation."""

    execution_id: str
    session_id: str
    account_id: str
    idempotency_key: str
    request_hash: str
    result: PaperRealityResult
    assumption: FillAssumption
    lineage: MarketSnapshotLineage
    created_at: datetime
    ledger_event_id: str | None = None
    expected_ledger_hash: str | None = None
    rule_snapshot_id: str | None = None
    rule_cutoff: str | None = None
    batch_request_hash: str | None = None

    def with_ledger_event(self, event_id: str) -> PaperExecutionRecord:
        """Attach one exact account-ledger event identity."""
        if self.ledger_event_id is not None and self.ledger_event_id != event_id:
            raise PaperSessionConflictError("paper execution ledger event conflict")
        return replace(self, ledger_event_id=event_id)


def validate_execution_batch(
    records: Sequence[PaperExecutionRecord], batch_hash: str | None
) -> None:
    """A persisted fill pins the batch even before its ledger event exists."""
    if any(
        (record.result.fill is not None or record.ledger_event_id is not None)
        and record.batch_request_hash != batch_hash
        for record in records
    ):
        raise PaperSessionConflictError("Paper batch execution payload conflict")


@dataclass(frozen=True, kw_only=True)
class PaperReconciliation:
    """Signed end-of-day comparison between fills and PAPER ledger facts."""

    reconciliation_id: str
    session_id: str
    trade_date: str
    order_count: int
    fill_count: int
    ledger_fill_count: int
    balanced: bool
    checksum: str
    reconciled_at: datetime


@runtime_checkable
class PaperSessionStorePort(Protocol):
    """Persistence-neutral paper session and execution journal."""

    def create_session(
        self,
        session: PaperSession,
        mutation: PaperSessionMutation | None = None,
    ) -> PaperSession:
        """Create one session and optional initial command receipt."""
        ...

    def get_session(self, session_id: str) -> PaperSession | None:
        """Read one exact session."""
        ...

    def list_sessions(self, account_id: str) -> tuple[PaperSession, ...]:
        """Read one account's sessions in deterministic trade-date order."""
        ...

    def update_session(
        self,
        session: PaperSession,
        *,
        expected_revision: int,
        mutation: PaperSessionMutation,
    ) -> PaperSession:
        """Apply one compare-and-set lifecycle mutation."""
        ...

    def get_mutation(
        self,
        session_id: str,
        idempotency_key: str,
    ) -> PaperSessionMutation | None:
        """Read one exact lifecycle command receipt."""
        ...

    def append_execution(self, record: PaperExecutionRecord) -> PaperExecutionRecord:
        """Append or exactly replay one execution."""
        ...

    def get_execution(
        self,
        session_id: str,
        idempotency_key: str,
    ) -> PaperExecutionRecord | None:
        """Resolve an execution idempotency key."""
        ...

    def list_executions(self, session_id: str) -> tuple[PaperExecutionRecord, ...]:
        """List executions in append order."""
        ...

    def mark_execution_ledgered(
        self,
        execution_id: str,
        event_id: str,
    ) -> PaperExecutionRecord:
        """Mark one persisted execution as represented in the account ledger."""
        ...

    def discard_execution(
        self,
        execution_id: str,
        *,
        request_hash: str,
    ) -> None:
        """Retract one not-yet-ledgered execution whose balance basis went stale."""
        ...

    def append_reconciliation(
        self,
        reconciliation: PaperReconciliation,
    ) -> PaperReconciliation:
        """Append or replay one reconciliation artifact."""
        ...

    def get_reconciliation(
        self,
        reconciliation_id: str,
    ) -> PaperReconciliation | None:
        """Read one reconciliation by identity."""
        ...

    def latest_reconciliation(self, session_id: str) -> PaperReconciliation | None:
        """Return the latest reconciliation for a session."""
        ...

    def upsert_auto_follow_binding(
        self,
        binding: PaperAutoFollowBinding,
        *,
        expected: PaperBindingExpectation = "any",
    ) -> PaperAutoFollowBinding:
        """Raise PaperSessionConflictError if the supplied snapshot is stale."""
        ...

    def disable_auto_follow_for_strategy(self, strategy_id: str, now: datetime) -> None:
        """Disable all rows still owned by strategy_id in one write."""
        ...

    def get_auto_follow_binding(
        self,
        account_id: str,
    ) -> PaperAutoFollowBinding | None:
        """Read one PAPER account's auto-follow binding if configured."""
        ...

    def list_auto_follow_bindings(
        self,
        *,
        enabled_only: bool = False,
        strategy_id: str | None = None,
    ) -> tuple[PaperAutoFollowBinding, ...]:
        """List auto-follow bindings ordered deterministically by account_id."""
        ...


class InMemoryPaperSessionStore:
    """Deterministic in-memory port implementation for application tests."""

    def __init__(self) -> None:
        self._sessions: dict[str, PaperSession] = {}
        self._mutations: dict[tuple[str, str], PaperSessionMutation] = {}
        self._executions: dict[str, PaperExecutionRecord] = {}
        self._execution_keys: dict[tuple[str, str], str] = {}
        self._reconciliations: dict[str, list[PaperReconciliation]] = {}
        self._binding_lock = Lock()
        self._auto_follow_bindings: dict[str, PaperAutoFollowBinding] = {}

    def create_session(
        self,
        session: PaperSession,
        mutation: PaperSessionMutation | None = None,
    ) -> PaperSession:
        """Create one exact in-memory session."""
        existing = self._sessions.get(session.session_id)
        if existing is not None:
            if existing != session:
                raise PaperSessionConflictError("paper session identity conflict")
            return existing
        self._sessions[session.session_id] = session
        if mutation is not None:
            self._store_mutation(mutation)
        return session

    def get_session(self, session_id: str) -> PaperSession | None:
        """Read one in-memory session."""
        return self._sessions.get(session_id)

    def list_sessions(self, account_id: str) -> tuple[PaperSession, ...]:
        """Read one account's in-memory sessions in trade-date order."""
        owned = [
            session
            for session in self._sessions.values()
            if session.account_id == account_id
        ]
        return tuple(sorted(owned, key=lambda s: (s.trade_date, s.session_id)))

    def update_session(
        self,
        session: PaperSession,
        *,
        expected_revision: int,
        mutation: PaperSessionMutation,
    ) -> PaperSession:
        """Apply an in-memory compare-and-set mutation."""
        current = self._sessions.get(session.session_id)
        if current is None:
            raise PaperSessionConflictError("paper session not found")
        if current.revision != expected_revision:
            raise PaperSessionConflictError("paper session revision conflict")
        self._store_mutation(mutation)
        self._sessions[session.session_id] = session
        return session

    def get_mutation(
        self,
        session_id: str,
        idempotency_key: str,
    ) -> PaperSessionMutation | None:
        """Read an in-memory mutation receipt."""
        return self._mutations.get((session_id, idempotency_key))

    def _store_mutation(self, mutation: PaperSessionMutation) -> None:
        key = (mutation.session_id, mutation.idempotency_key)
        existing = self._mutations.get(key)
        if existing is not None and existing != mutation:
            raise PaperSessionConflictError("paper session idempotency conflict")
        self._mutations[key] = mutation

    def append_execution(self, record: PaperExecutionRecord) -> PaperExecutionRecord:
        """Append or replay an in-memory execution."""
        key = (record.session_id, record.idempotency_key)
        execution_id = self._execution_keys.get(key)
        if execution_id is not None:
            existing = self._executions[execution_id]
            if existing.request_hash != record.request_hash:
                raise PaperSessionConflictError("paper execution idempotency conflict")
            return existing
        if record.execution_id in self._executions:
            raise PaperSessionConflictError("paper execution identity conflict")
        validate_execution_batch(
            self.list_executions(record.session_id), record.batch_request_hash
        )
        self._executions[record.execution_id] = record
        self._execution_keys[key] = record.execution_id
        return record

    def get_execution(
        self,
        session_id: str,
        idempotency_key: str,
    ) -> PaperExecutionRecord | None:
        """Resolve an in-memory execution key."""
        execution_id = self._execution_keys.get((session_id, idempotency_key))
        return self._executions.get(execution_id) if execution_id is not None else None

    def list_executions(self, session_id: str) -> tuple[PaperExecutionRecord, ...]:
        """List in-memory executions in insertion order."""
        return tuple(
            record
            for record in self._executions.values()
            if record.session_id == session_id
        )

    def mark_execution_ledgered(
        self,
        execution_id: str,
        event_id: str,
    ) -> PaperExecutionRecord:
        """Attach an account event to an in-memory execution."""
        existing = self._executions.get(execution_id)
        if existing is None:
            raise PaperSessionConflictError("paper execution not found")
        updated = existing.with_ledger_event(event_id)
        self._executions[execution_id] = updated
        return updated

    def discard_execution(
        self,
        execution_id: str,
        *,
        request_hash: str,
    ) -> None:
        """Retract one not-yet-ledgered in-memory execution."""
        existing = self._executions.get(execution_id)
        if (
            existing is None
            or existing.request_hash != request_hash
            or existing.ledger_event_id is not None
        ):
            raise PaperSessionConflictError("paper execution cannot be discarded")
        del self._executions[execution_id]
        self._execution_keys.pop((existing.session_id, existing.idempotency_key), None)

    def append_reconciliation(
        self,
        reconciliation: PaperReconciliation,
    ) -> PaperReconciliation:
        """Append or replay an in-memory reconciliation."""
        records = self._reconciliations.setdefault(reconciliation.session_id, [])
        for existing in records:
            if existing.reconciliation_id == reconciliation.reconciliation_id:
                if existing != reconciliation:
                    raise PaperSessionConflictError(
                        "paper reconciliation identity conflict"
                    )
                return existing
        records.append(reconciliation)
        return reconciliation

    def get_reconciliation(
        self,
        reconciliation_id: str,
    ) -> PaperReconciliation | None:
        """Read an in-memory reconciliation by identity."""
        for records in self._reconciliations.values():
            for record in records:
                if record.reconciliation_id == reconciliation_id:
                    return record
        return None

    def latest_reconciliation(self, session_id: str) -> PaperReconciliation | None:
        """Return the latest in-memory reconciliation."""
        records = self._reconciliations.get(session_id, [])
        return records[-1] if records else None

    @contextmanager
    def _binding_guard(self) -> Generator[None]:
        if not self._binding_lock.acquire(timeout=5):
            raise PaperSessionConflictError("paper binding lock timed out")
        try:
            yield
        finally:
            self._binding_lock.release()

    def disable_auto_follow_for_strategy(self, strategy_id: str, now: datetime) -> None:
        """Release the strategy without replacing any concurrent account settings."""
        with self._binding_guard():
            for account_id, binding in self._auto_follow_bindings.items():
                if binding.strategy_id == strategy_id and binding.auto_follow:
                    self._auto_follow_bindings[account_id] = replace(
                        binding, auto_follow=False, updated_at=now
                    )

    def upsert_auto_follow_binding(
        self,
        binding: PaperAutoFollowBinding,
        *,
        expected: PaperBindingExpectation = "any",
    ) -> PaperAutoFollowBinding:
        """Store or replace one in-memory auto-follow binding."""
        with self._binding_guard():
            if (
                expected != "any"
                and self._auto_follow_bindings.get(binding.account_id) != expected
            ):
                raise PaperBindingChangedError("Paper binding changed")
            self._auto_follow_bindings[binding.account_id] = binding
        return binding

    def get_auto_follow_binding(
        self,
        account_id: str,
    ) -> PaperAutoFollowBinding | None:
        """Read one in-memory auto-follow binding."""
        with self._binding_guard():
            return self._auto_follow_bindings.get(account_id)

    def list_auto_follow_bindings(
        self,
        *,
        enabled_only: bool = False,
        strategy_id: str | None = None,
    ) -> tuple[PaperAutoFollowBinding, ...]:
        """List in-memory auto-follow bindings in account_id order."""
        with self._binding_guard():
            bindings = tuple(self._auto_follow_bindings.values())
        items = [
            b
            for b in bindings
            if (not enabled_only or b.auto_follow)
            and (strategy_id is None or b.strategy_id == strategy_id)
        ]
        return tuple(sorted(items, key=lambda b: b.account_id))
