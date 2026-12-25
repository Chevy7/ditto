"""Tests for normalized execution audit timeline links."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from ditto_execution.audit.execution_audit_service import ExecutionAuditService
from ditto_execution.audit.models import (
    PreTradeDecisionPayload,
    RepairExecutionPayload,
    TradeFillPayload,
)
from ditto_platform.foundation import SQLiteClient, SQLitePool

_LEGACY_POSITIONS_DDL = """
CREATE TABLE IF NOT EXISTS actual_positions (
    snapshot_id TEXT PRIMARY KEY,
    strategy_id TEXT NOT NULL,
    run_id TEXT NOT NULL DEFAULT '',
    snapshot_date TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    avg_cost REAL NOT NULL,
    market_value REAL NOT NULL,
    created_at TEXT NOT NULL
);
"""
_LEGACY_ACCOUNT_SNAPSHOTS_DDL = """
CREATE TABLE IF NOT EXISTS account_snapshots (
    snapshot_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    snapshot_date TEXT NOT NULL,
    cash REAL NOT NULL,
    nav REAL NOT NULL,
    source TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


@pytest.fixture
def audit_service(tmp_path: Path) -> Generator[ExecutionAuditService]:
    pool = SQLitePool(str(tmp_path / "test_audit_timeline.db"))
    service = ExecutionAuditService(pool)
    service.init_schema()
    yield service
    pool.close()


@pytest.fixture
def timeline_db(tmp_path: Path) -> Generator[tuple[ExecutionAuditService, Path]]:
    db_path = tmp_path / "test_operating_timeline.db"
    pool = SQLitePool(str(db_path))
    service = ExecutionAuditService(pool)
    service.init_schema()
    yield service, db_path
    pool.close()


def _pre_trade(order_id: str = "ord-001") -> PreTradeDecisionPayload:
    return PreTradeDecisionPayload(
        trade_date="2026-06-01",
        order_id=order_id,
        instrument_id=510300,
        direction="buy",
        original_quantity=1000,
        final_quantity=1000,
        decision="accepted",
        reason=None,
        check_sequence=("lot_size",),
    )


def _fill(
    *,
    order_id: str = "ord-001",
    fill_id: str = "fill-001",
    correlation_id: str | None = "ord-001",
) -> TradeFillPayload:
    return TradeFillPayload(
        trade_date="2026-06-01",
        fill_id=fill_id,
        order_id=order_id,
        instrument_id=510300,
        direction="buy",
        filled_quantity=1000,
        fill_price=4.123,
        fee=5.0,
        slippage=0.002,
        correlation_id=correlation_id,
    )


def _repair(order_id: str = "ord-001") -> RepairExecutionPayload:
    return RepairExecutionPayload(
        trade_date="2026-06-01",
        report_id="rec-001",
        action_id="rec-001:0",
        action_type="import_broker_fill",
        order_id=order_id,
        status="executed",
        message="imported broker fill fill-001",
        effect_count=1,
        correlation_id="rec-001:0",
    )


class TestAuditTimelineLinks:
    """Tests for top-level audit correlation columns."""

    def test_query_rows_expose_top_level_link_columns(
        self,
        audit_service: ExecutionAuditService,
    ) -> None:
        audit_service.save_pre_trade_log("run-001", (_pre_trade(),))
        audit_service.save_trade_fill_log("run-001", (_fill(),))

        rows = audit_service.query("run-001")

        pre_trade = rows[0]
        assert pre_trade["order_id"] == "ord-001"
        assert pre_trade["fill_id"] is None
        assert pre_trade["correlation_id"] == "ord-001"

        fill = rows[1]
        assert fill["order_id"] == "ord-001"
        assert fill["fill_id"] == "fill-001"
        assert fill["correlation_id"] == "ord-001"

    def test_query_timeline_filters_by_order_fill_and_correlation(
        self,
        audit_service: ExecutionAuditService,
    ) -> None:
        audit_service.save_pre_trade_log(
            "run-001", (_pre_trade(), _pre_trade("ord-002"))
        )
        audit_service.save_trade_fill_log(
            "run-001",
            (
                _fill(),
                _fill(order_id="ord-002", fill_id="fill-002", correlation_id="ord-002"),
            ),
        )
        audit_service.save_repair_execution_log("run-001", (_repair(),))

        by_order = audit_service.query_timeline("run-001", order_id="ord-001")
        assert [entry.record_type for entry in by_order] == [
            "pre_trade_decision",
            "trade_fill",
            "repair_execution",
        ]
        assert [entry.order_id for entry in by_order] == [
            "ord-001",
            "ord-001",
            "ord-001",
        ]
        assert by_order[1].fill_id == "fill-001"
        assert by_order[2].payload["action_id"] == "rec-001:0"

        by_fill = audit_service.query_timeline("run-001", fill_id="fill-001")
        assert [entry.record_type for entry in by_fill] == ["trade_fill"]

        by_correlation = audit_service.query_timeline(
            "run-001",
            correlation_id="ord-001",
        )
        assert [entry.record_type for entry in by_correlation] == [
            "pre_trade_decision",
            "trade_fill",
        ]

    def test_operating_timeline_includes_positions_and_accounts(
        self,
        timeline_db: tuple[ExecutionAuditService, Path],
    ) -> None:
        audit_service, _db_path = timeline_db
        audit_service.save_pre_trade_log("run-001", (_pre_trade(),))
        audit_service.save_trade_fill_log("run-001", (_fill(),))

        client = SQLiteClient(audit_service._pool)
        client.executescript(_LEGACY_POSITIONS_DDL + _LEGACY_ACCOUNT_SNAPSHOTS_DDL)
        client.execute(
            """
            INSERT INTO actual_positions
                (snapshot_id, strategy_id, run_id, snapshot_date, instrument_id,
                 quantity, avg_cost, market_value, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pos-001",
                "STRAT-A",
                "run-001",
                "2026-06-01",
                510300,
                1000,
                4.12,
                4120.0,
                "2026-06-01T15:00:00+00:00",
            ),
        )
        client.execute(
            """
            INSERT INTO actual_positions
                (snapshot_id, strategy_id, run_id, snapshot_date, instrument_id,
                 quantity, avg_cost, market_value, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pos-002",
                "STRAT-A",
                "run-002",
                "2026-06-01",
                510300,
                2000,
                4.12,
                8240.0,
                "2026-06-01T15:00:00+00:00",
            ),
        )
        client.execute(
            """
            INSERT INTO account_snapshots
                (snapshot_id, account_id, strategy_id, run_id, snapshot_date,
                 cash, nav, source, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "acct-snap-001",
                "acct-001",
                "STRAT-A",
                "run-001",
                "2026-06-01",
                95_875.0,
                99_995.0,
                "manual",
                "2026-06-01T15:00:00+00:00",
            ),
        )
        client.commit()

        timeline = audit_service.query_operating_timeline(
            "run-001",
            strategy_id="STRAT-A",
            order_id="ord-001",
            start_date="2026-06-01",
            end_date="2026-06-01",
        )

        assert "pre_trade_decision" in {entry.record_type for entry in timeline}
        assert "trade_fill" in {entry.record_type for entry in timeline}
        assert "position_snapshot" in {entry.record_type for entry in timeline}
        assert "account_snapshot" in {entry.record_type for entry in timeline}

        positions = [e for e in timeline if e.record_type == "position_snapshot"]
        assert len(positions) == 1
        assert positions[0].run_id == "run-001"
        assert positions[0].instrument_id == 510300
        assert positions[0].correlation_id == "STRAT-A"
        assert positions[0].payload["snapshot_id"] == "pos-001"
        assert positions[0].payload["run_id"] == "run-001"
        assert positions[0].payload["quantity"] == 1000

        accounts = [e for e in timeline if e.record_type == "account_snapshot"]
        assert len(accounts) == 1
        assert accounts[0].instrument_scope == "account"
        assert accounts[0].correlation_id == "acct-001"
        assert accounts[0].payload["nav"] == pytest.approx(99_995.0)
