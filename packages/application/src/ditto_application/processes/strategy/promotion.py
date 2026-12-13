"""
Strategy promotion process: spec-hash-bound publish and active-pointer switch.

Advances a reviewed strategy version into production after verifying that the
requested bundle hash matches the immutable governance version's ``spec_hash``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ditto_strategy.governance.models import (
    StrategyActivationEvent,
    StrategyActivePointer,
    StrategyDecisionEvent,
    StrategyVersion,
)
from ditto_strategy.governance.service import (
    GovernanceService,
    PublishReviewedActivationRequest,
)

from ditto_application.exceptions import AppProcessError
from ditto_application.mutation_idempotency import (
    MutationIdempotency,
    mutation_event_id,
    mutation_receipt_reason,
)

__all__ = [
    "PromotionRequest",
    "PromotionResult",
    "StrategyPromotionProcess",
    "is_canonical_sha256",
]

_CANONICAL_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def is_canonical_sha256(value: str) -> bool:
    """Return True iff ``value`` is a canonical 64-char lowercase hex SHA-256."""
    return bool(_CANONICAL_SHA256_RE.fullmatch(value))


@dataclass(frozen=True, slots=True)
class PromotionRequest:
    """One promotion attempt bound to an exact immutable strategy spec hash."""

    strategy_id: str
    version: int
    actor: str
    reason: str
    decided_at: str
    expected_bundle_hash: str
    expected_strategy_spec_hash: str
    idempotency: MutationIdempotency | None = None


@dataclass(frozen=True, slots=True)
class PromotionResult:
    """Outcome of a successful promotion."""

    strategy_id: str
    version: int
    bundle_hash: str
    active_pointer: StrategyActivePointer


class StrategyPromotionProcess:
    """Promote a reviewed candidate to active after spec-hash verification."""

    def __init__(self, governance: GovernanceService) -> None:
        self._governance = governance

    def get_decision_event(self, event_id: str) -> StrategyDecisionEvent | None:
        """Expose the narrow durable receipt read needed before evidence probes."""
        return self._governance.get_decision_event(event_id)

    def get_activation_event(self, event_id: str) -> StrategyActivationEvent | None:
        """Expose the paired activation receipt read for atomic replay validation."""
        return self._governance.get_activation_event(event_id)

    def get_version(self, strategy_id: str, version: int) -> StrategyVersion | None:
        """Expose the immutable target read needed by the promotion command."""
        return self._governance.get_version(strategy_id, version)

    def promote(self, request: PromotionRequest) -> PromotionResult:
        """Validate target spec hash, publish, and switch the active pointer."""
        target = self._governance.get_version(request.strategy_id, request.version)
        if target is None:
            raise AppProcessError(
                "strategy version is not registered for promotion",
                reason="strategy_version_not_found",
                strategy_id=request.strategy_id,
                version=request.version,
            )
        if not is_canonical_sha256(target.spec_hash):
            raise AppProcessError(
                "strategy version spec hash is missing or non-canonical",
                code="STRATEGY_SPEC_HASH_MISMATCH",
                reason="strategy_spec_hash_invalid",
                strategy_id=request.strategy_id,
                version=request.version,
                actual=target.spec_hash,
            )
        if target.spec_hash != request.expected_strategy_spec_hash:
            raise AppProcessError(
                "strategy spec does not match promotion target",
                code="STRATEGY_SPEC_HASH_MISMATCH",
                reason="strategy_spec_hash_mismatch",
                strategy_id=request.strategy_id,
                version=request.version,
                expected=target.spec_hash,
                actual=request.expected_strategy_spec_hash,
            )
        if (
            not is_canonical_sha256(request.expected_bundle_hash)
            or request.expected_bundle_hash != target.spec_hash
        ):
            raise AppProcessError(
                "strategy spec hash mismatch for promotion",
                code="STRATEGY_SPEC_HASH_MISMATCH",
                reason="stale_evidence_bundle",
                expected=target.spec_hash,
                actual=request.expected_bundle_hash,
            )
        publish_event_id = (
            mutation_event_id(request.idempotency)
            if request.idempotency is not None
            else f"{request.strategy_id}:{request.version}:publish:{request.decided_at}"
        )
        activate_event_id = (
            f"{mutation_event_id(request.idempotency)}:activate"
            if request.idempotency is not None
            else (
                f"{request.strategy_id}:{request.version}:activate:{request.decided_at}"
            )
        )
        reason = request.reason
        expected_pointer: StrategyActivePointer | None = None
        if request.idempotency is not None:
            current_pointer = self._governance.get_active_pointer(request.strategy_id)
            current_revision = (
                0 if current_pointer is None else current_pointer.pointer_revision
            )
            expected_pointer = StrategyActivePointer(
                strategy_id=request.strategy_id,
                active_version=request.version,
                pointer_revision=current_revision + 1,
                activation_event_id=activate_event_id,
            )
            reason = mutation_receipt_reason(
                request.idempotency,
                response={
                    "strategy_id": expected_pointer.strategy_id,
                    "active_version": expected_pointer.active_version,
                    "pointer_revision": expected_pointer.pointer_revision,
                },
                human_reason=request.reason,
            )
        pointer = self._governance.publish_reviewed_and_activate(
            PublishReviewedActivationRequest(
                strategy_id=request.strategy_id,
                version=request.version,
                publish_event_id=publish_event_id,
                activate_event_id=activate_event_id,
                actor=request.actor,
                reason=reason,
                decided_at=request.decided_at,
                expected_pointer_revision=(
                    None
                    if expected_pointer is None
                    else expected_pointer.pointer_revision - 1
                ),
            ),
        )
        if expected_pointer is not None and pointer != expected_pointer:
            raise AppProcessError(
                "promotion receipt does not match committed pointer",
                reason="idempotency_receipt_invalid",
                code="IDEMPOTENCY_RECEIPT_INVALID",
            )
        return PromotionResult(
            strategy_id=request.strategy_id,
            version=request.version,
            bundle_hash=request.expected_bundle_hash,
            active_pointer=pointer,
        )
