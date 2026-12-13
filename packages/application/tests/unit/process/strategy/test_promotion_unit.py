"""Unit tests for the strategy promotion process."""

from __future__ import annotations

from pathlib import Path

import pytest
from ditto_application.exceptions import AppProcessError
from ditto_application.mutation_idempotency import MutationIdempotency
from ditto_application.processes.strategy.promotion import (
    PromotionRequest,
    StrategyPromotionProcess,
)
from ditto_platform.foundation import SQLitePool
from ditto_strategy.governance.models import (
    GOVERNANCE_SCHEMA_VERSION,
    StrategyVersion,
)
from ditto_strategy.governance.service import GovernanceService
from ditto_strategy.storage.sqlite.strategy_governance_store import (
    SQLiteStrategyGovernanceStore,
)


def _governance(tmp_path: Path) -> GovernanceService:
    pool = SQLitePool(str(tmp_path / "governance.sqlite"))
    store = SQLiteStrategyGovernanceStore(pool)
    store.init_schema()
    return GovernanceService(store)


def _seed_approved_version(
    service: GovernanceService,
    version: int = 1,
    *,
    spec_hash: str = "a" * 64,
) -> None:
    service._store.insert_version(
        StrategyVersion(
            strategy_id="strategy-1",
            version=version,
            parent_version=None,
            schema_version=GOVERNANCE_SCHEMA_VERSION,
            spec_hash=spec_hash,
            created_at="2026-07-23T00:00:00Z",
        )
    )
    service.submit_review(
        "strategy-1",
        version,
        event_id="e1",
        actor="r",
        reason="ok",
        decided_at="2026-07-23T00:00:01Z",
    )
    service.approve(
        "strategy-1",
        version,
        event_id="e2",
        actor="r",
        reason="ok",
        decided_at="2026-07-23T00:00:02Z",
    )


def _request(
    *,
    expected_bundle_hash: str = "a" * 64,
    expected_strategy_spec_hash: str = "a" * 64,
    idempotency: MutationIdempotency | None = None,
) -> PromotionRequest:
    return PromotionRequest(
        strategy_id="strategy-1",
        version=1,
        actor="publisher-1",
        reason="go live",
        decided_at="2026-07-23T00:00:03Z",
        expected_bundle_hash=expected_bundle_hash,
        expected_strategy_spec_hash=expected_strategy_spec_hash,
        idempotency=idempotency,
    )


def test_promote_publishes_and_switches_active_pointer(tmp_path: Path) -> None:
    governance = _governance(tmp_path)
    _seed_approved_version(governance)
    process = StrategyPromotionProcess(governance)

    result = process.promote(_request())

    assert result.active_pointer.active_version == 1
    assert result.bundle_hash == "a" * 64


def test_promote_rejects_stale_evidence_bundle(tmp_path: Path) -> None:
    governance = _governance(tmp_path)
    _seed_approved_version(governance)
    process = StrategyPromotionProcess(governance)

    with pytest.raises(AppProcessError) as exc:
        process.promote(_request(expected_bundle_hash="stale-hash"))

    assert exc.value.details["reason"] == "stale_evidence_bundle"
    assert governance._store.get_active_pointer("strategy-1") is None


def test_promote_rejects_different_strategy_spec_before_write(
    tmp_path: Path,
) -> None:
    governance = _governance(tmp_path)
    _seed_approved_version(governance)
    process = StrategyPromotionProcess(governance)
    state_before = governance._store.get_state("strategy-1", 1)

    with pytest.raises(AppProcessError) as exc:
        process.promote(_request(expected_strategy_spec_hash="9" * 64))

    assert exc.value.details["reason"] == "strategy_spec_hash_mismatch"
    assert governance._store.get_state("strategy-1", 1) == state_before
    assert governance._store.get_active_pointer("strategy-1") is None


def test_promote_rejects_unregistered_target_before_write(tmp_path: Path) -> None:
    governance = _governance(tmp_path)
    process = StrategyPromotionProcess(governance)

    with pytest.raises(AppProcessError) as exc:
        process.promote(_request())

    assert exc.value.details["reason"] == "strategy_version_not_found"
    assert governance._store.get_active_pointer("strategy-1") is None


def test_promote_with_idempotency_persists_paired_receipt(tmp_path: Path) -> None:
    governance = _governance(tmp_path)
    _seed_approved_version(governance)
    process = StrategyPromotionProcess(governance)
    idem = MutationIdempotency(
        operation_id="strategy_publish",
        resource_id="strategy-1:1",
        key_hash="c" * 64,
        request_hash="b" * 64,
    )

    result = process.promote(_request(idempotency=idem))

    assert result.active_pointer.active_version == 1
    assert result.active_pointer.pointer_revision == 1
    assert (
        process.get_activation_event(result.active_pointer.activation_event_id)
        is not None
    )


@pytest.mark.parametrize("bad_hash", ["", "not-a-sha256", "A" * 64])
def test_promote_rejects_empty_or_noncanonical_spec_hash_even_when_matching(
    tmp_path: Path, bad_hash: str
) -> None:
    governance = _governance(tmp_path)
    _seed_approved_version(governance, spec_hash=bad_hash)
    process = StrategyPromotionProcess(governance)

    with pytest.raises(AppProcessError) as exc:
        process.promote(
            _request(
                expected_bundle_hash=bad_hash,
                expected_strategy_spec_hash=bad_hash,
            )
        )

    assert exc.value.details["reason"] == "strategy_spec_hash_invalid"
    assert exc.value.details["code"] == "STRATEGY_SPEC_HASH_MISMATCH"
    assert governance._store.get_active_pointer("strategy-1") is None
