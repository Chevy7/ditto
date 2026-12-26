"""Tests for persisted reconciliation repair execution audit records."""

from __future__ import annotations

import json
from collections.abc import Generator
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest
from ditto_execution.audit import ExecutionAuditService
from ditto_execution.audit.models import AuditRecordType, RepairExecutionPayload
from ditto_execution.reconciliation.types import (
    MismatchType,
    RepairActionRecord,
    RepairActionStatus,
    RepairActionType,
)
from ditto_platform.foundation import SQLitePool


@pytest.fixture
def audit_service(tmp_path: Path) -> Generator[ExecutionAuditService]:
    """Create an ExecutionAuditService with a temporary SQLite database."""
    pool = SQLitePool(str(tmp_path / "test_audit_repair_execution.db"))
    service = ExecutionAuditService(pool)
    service.init_schema()
    yield service
    pool.close()


def _payload(
    *,
    status: str = "executed",
    message: str = "imported broker fill fill-001",
) -> RepairExecutionPayload:
    return RepairExecutionPayload(
        trade_date="2026-05-31",
        report_id="rec-001",
        action_id="rec-001:0",
        action_type="import_broker_fill",
        order_id="ord-001",
        fill_id="fill-001",
        status=status,
        message=message,
        effect_count=1,
        correlation_id="rec-001:0",
        client_order_id="client-001",
        broker_order_id="broker-001",
    )


def _action() -> RepairActionRecord:
    return RepairActionRecord(
        action_id="rec-001:0",
        report_id="rec-001",
        account_id="acct-001",
        trade_date="2026-05-31",
        action_index=0,
        action_type=RepairActionType.IMPORT_BROKER_FILL,
        mismatch_type=MismatchType.EXTRA_FILL,
        status=RepairActionStatus.APPROVED,
        order_id="ord-001",
        fill_id="fill-001",
        client_order_id="client-001",
        broker_order_id="broker-001",
    )


class TestRepairExecutionPayload:
    """Tests for RepairExecutionPayload."""

    def test_record_type_value(self) -> None:
        assert AuditRecordType.REPAIR_EXECUTION == "repair_execution"

    def test_is_frozen(self) -> None:
        payload = _payload()
        with pytest.raises(FrozenInstanceError):
            payload.message = "changed"  # ty: ignore[invalid-assignment]


class TestSaveRepairExecutionLog:
    """Tests for ExecutionAuditService.save_repair_execution_log()."""

    def test_saves_single_record(self, audit_service: ExecutionAuditService) -> None:
        count = audit_service.save_repair_execution_log("run-001", (_payload(),))

        assert count == 1
        rows = audit_service.query("run-001", record_type="repair_execution")
        assert len(rows) == 1
        assert rows[0]["trade_date"] == "2026-05-31"
        assert rows[0]["record_type"] == "repair_execution"
        assert rows[0]["instrument_id"] is None
        assert rows[0]["instrument_scope"] == "workflow"
        assert rows[0]["order_id"] == "ord-001"
        assert rows[0]["fill_id"] == "fill-001"
        assert rows[0]["correlation_id"] == "rec-001:0"

        payload = json.loads(rows[0]["payload"])
        assert payload["report_id"] == "rec-001"
        assert payload["action_id"] == "rec-001:0"
        assert payload["action_type"] == "import_broker_fill"
        assert payload["order_id"] == "ord-001"
        assert payload["fill_id"] == "fill-001"
        assert payload["client_order_id"] == "client-001"
        assert payload["broker_order_id"] == "broker-001"
        assert payload["status"] == "executed"
        assert payload["effect_count"] == 1
        assert payload["correlation_id"] == "rec-001:0"

    def test_empty_tuple_returns_zero(
        self, audit_service: ExecutionAuditService
    ) -> None:
        assert audit_service.save_repair_execution_log("run-001", ()) == 0
