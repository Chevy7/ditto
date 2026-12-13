"""Unit tests for spec-hash-gated strategy version publish command."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from ditto_application.commands.strategy_governance import (
    PublishStrategyVersionCommand,
    PublishStrategyVersionHandler,
)
from ditto_application.exceptions import AppCommandError, AppProcessError
from ditto_application.processes.strategy.promotion import (
    PromotionResult,
    StrategyPromotionProcess,
)
from ditto_strategy.governance.models import (
    StrategyActivePointer,
)
from ditto_strategy.governance.models import (
    StrategyVersion as GovernanceStrategyVersion,
)
from ditto_strategy.storage.sqlite.strategy_governance_store import (
    StrategyGovernanceCasConflict,
)

_SPEC_HASH = "b" * 64


def _command(*, bundle_hash: str = _SPEC_HASH) -> PublishStrategyVersionCommand:
    return PublishStrategyVersionCommand(
        strategy_id="s1",
        version=1,
        bundle_hash=bundle_hash,
        actor="analyst",
        reason="promotion",
    )


def _process(*, spec_hash: str = _SPEC_HASH) -> MagicMock:
    process = MagicMock(spec=StrategyPromotionProcess)
    process.get_version.return_value = GovernanceStrategyVersion(
        strategy_id="s1",
        version=1,
        parent_version=None,
        schema_version=1,
        spec_hash=spec_hash,
        created_at="2026-07-31T00:00:00Z",
    )
    return process


def test_publish_strategy_version_handler_promotes() -> None:
    process = _process()
    process.promote.return_value = PromotionResult(
        strategy_id="s1",
        version=1,
        bundle_hash=_SPEC_HASH,
        active_pointer=StrategyActivePointer("s1", 1, 0, "event-1"),
    )
    handler = PublishStrategyVersionHandler(process=process)

    result = handler.handle(_command())

    assert result.strategy_id == "s1"
    assert result.active_version == 1
    process.promote.assert_called_once()
    request = process.promote.call_args.args[0]
    assert request.expected_strategy_spec_hash == _SPEC_HASH
    assert request.expected_bundle_hash == _SPEC_HASH


def test_publish_strategy_version_handler_maps_process_error() -> None:
    process = _process()
    process.promote.side_effect = AppProcessError(
        "stale",
        details={"code": "STALE_EVIDENCE_BUNDLE", "reason": "stale_evidence_bundle"},
    )
    handler = PublishStrategyVersionHandler(process=process)

    with pytest.raises(AppCommandError) as info:
        handler.handle(_command())

    assert info.value.details["code"] == "STALE_EVIDENCE_BUNDLE"
    assert info.value.details["strategy_id"] == "s1"


def test_publish_strategy_version_handler_maps_atomic_promotion_conflict() -> None:
    """A concurrent atomic CAS miss must not escape the application boundary."""
    process = _process()
    process.promote.side_effect = StrategyGovernanceCasConflict(
        "active pointer revision changed"
    )
    handler = PublishStrategyVersionHandler(process=process)

    with pytest.raises(AppCommandError) as info:
        handler.handle(_command())

    assert info.value.details["code"] == "STRATEGY_REVISION_CONFLICT"
    assert info.value.details["strategy_id"] == "s1"
    assert info.value.details["version"] == 1


def test_publish_strategy_version_handler_preserves_missing_target_reason() -> None:
    process = _process()
    process.get_version.return_value = None
    handler = PublishStrategyVersionHandler(process=process)

    with pytest.raises(AppCommandError) as info:
        handler.handle(_command())

    assert info.value.details["code"] == "STRATEGY_VERSION_NOT_FOUND"
    assert info.value.details["reason"] == "strategy_version_not_found"
    process.promote.assert_not_called()
