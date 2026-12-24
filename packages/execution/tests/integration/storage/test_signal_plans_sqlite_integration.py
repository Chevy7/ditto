"""Real SQLite integration tests for signal execution plans & Tier-1 core backup."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import NamedTuple

import pytest
from ditto_execution.contracts import (
    ConfirmedPendingLegRecord,
    OrderDraftBatchRecord,
    SignalExecutionPlanRecord,
    SignalPlanFillLegRecord,
)
from ditto_execution.storage.sqlite.signal_plans import (
    SqliteSignalExecutionPlanStore,
)
from ditto_platform.foundation import (
    SQLiteClient,
    SQLitePool,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupLayout,
    WorkstationBackupService,
    WorkstationBackupSpec,
)

_LOCAL_BACKUP_SPEC = WorkstationBackupSpec(
    all_dbs=("workstation", "reference", "lake_catalog"),
    default_core_dbs=("workstation", "reference"),
    db_relative_paths={
        "workstation": Path("workstation/workstation.sqlite"),
        "reference": Path("reference/reference.sqlite"),
        "lake_catalog": Path("catalog/lake_catalog.sqlite"),
    },
    attachments_relpath=Path("workstation/attachments"),
    artifacts_relpath=Path("strategy-artifacts"),
    artifacts_member_prefix="strategy-artifacts",
    backup_dir_relpath=Path("backups/workstation"),
    server_lock_relpath=Path("runtime/.server.lock"),
    archive_prefix="ditto",
    env_enabled_dbs="DITTO_BACKUP_ENABLED_DBS",
    env_max_dir_bytes="DITTO_BACKUP_MAX_DIR_BYTES",
    env_min_free_bytes="DITTO_BACKUP_MIN_FREE_BYTES",
)


def _backup_layout(root: Path) -> WorkstationBackupLayout:
    return WorkstationBackupLayout(state_root=root, spec=_LOCAL_BACKUP_SPEC)


_T0 = datetime(2026, 12, 15, 9, 30, tzinfo=UTC)


class _FakeUsage(NamedTuple):
    total: int
    used: int
    free: int


@pytest.mark.integration
def test_sqlite_signal_plan_store_round_trip_and_tier1_core_backup_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Persist plans, legs, and draft batches; verify Tier-1 core backup & restore."""
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)
    state_root = tmp_path / "workstation_root"
    ws_db = state_root / "workstation" / "workstation.sqlite"
    ws_db.parent.mkdir(parents=True, exist_ok=True)

    pool = SQLitePool(str(ws_db))
    try:
        store = SqliteSignalExecutionPlanStore(SQLiteClient(pool), ensure_schema=True)

        plan = SignalExecutionPlanRecord(
            plan_id="plan-will-700",
            account_id="manual-1",
            signal_date="2026-12-14",
            basis_close_date="2026-12-14",
            earliest_executable_date="2026-12-15",
            instrument_id=603501,
            side="sell",
            planned_shares=700,
            plan_price=Decimal("106.90"),
            stop_price=Decimal("98.50"),
            target_price=Decimal("125.00"),
            risk_1r=Decimal("5880.00"),
            plan_version=2,
            status="partially_booked",
            confirmed_pending=ConfirmedPendingLegRecord(
                shares=100,
                price=Decimal("107.30"),
                executed_at="10:35:00",
                confirmed_at=_T0 + timedelta(minutes=15),
            ),
            legs=(
                SignalPlanFillLegRecord(
                    leg_id="plan-will-700:leg:1",
                    plan_id="plan-will-700",
                    leg_seq=1,
                    manual_entry_id="evt-1",
                    shares=400,
                    price=Decimal("106.90"),
                    executed_at="10:15:00",
                    status="active",
                    reversal_entry_id=None,
                    created_at=_T0 + timedelta(minutes=5),
                ),
                SignalPlanFillLegRecord(
                    leg_id="plan-will-700:leg:2",
                    plan_id="plan-will-700",
                    leg_seq=2,
                    manual_entry_id="evt-2",
                    shares=200,
                    price=Decimal("107.20"),
                    executed_at="10:25:00",
                    status="reversed",
                    reversal_entry_id="evt-rev-2",
                    created_at=_T0 + timedelta(minutes=10),
                ),
            ),
            created_at=_T0,
            updated_at=_T0 + timedelta(minutes=15),
        )
        store.save_plan(plan)

        loaded = store.get_plan("plan-will-700")
        assert loaded == plan

        listed = store.list_plans(
            account_id="manual-1",
            signal_date="2026-12-14",
            instrument_id=603501,
            status="partially_booked",
        )
        assert listed == (plan,)

        batch = OrderDraftBatchRecord(
            batch_id="batch-20261215-01",
            account_id="manual-1",
            signal_date="2026-12-14",
            items=(
                {
                    "plan_id": "plan-will-700",
                    "instrument_id": 603501,
                    "side": "sell",
                    "shares": 300,
                    "price": "106.90",
                    "executed_at": "10:15:00",
                },
            ),
            cash_summary={
                "starting_cash": 253038.0,
                "full_batch_cash": 72520.0,
                "var_status": "uncomputed",
            },
            created_at=_T0,
            updated_at=_T0 + timedelta(minutes=2),
        )
        store.save_draft_batch(batch)
        assert store.get_draft_batch("batch-20261215-01") == batch
        assert store.list_draft_batches(
            account_id="manual-1", signal_date="2026-12-14"
        ) == (batch,)

        # Perform Tier-1 core backup (workstation.sqlite).
        backup_svc = WorkstationBackupService(
            _backup_layout(state_root),
            disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
        )
        receipt = backup_svc.backup(profile="core", dbs=("workstation",))
        assert receipt.status == "completed"
        assert receipt.included_dbs == ("workstation",)
        assert receipt.archive_path is not None
    finally:
        pool.close_all()

    # Restore archive into a clean sandbox workstation and verify all 3 new tables!
    sandbox_root = tmp_path / "restored_sandbox"
    sandbox_root.mkdir(parents=True, exist_ok=True)
    restore_svc = WorkstationBackupService(
        _backup_layout(sandbox_root),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    restore_receipt = restore_svc.restore(receipt.archive_path)
    assert restore_receipt.restored_dbs == ("workstation",)

    restored_pool = SQLitePool(str(sandbox_root / "workstation" / "workstation.sqlite"))
    try:
        restored_store = SqliteSignalExecutionPlanStore(SQLiteClient(restored_pool))
        assert restored_store.get_plan("plan-will-700") == plan
        assert restored_store.get_draft_batch("batch-20261215-01") == batch
    finally:
        restored_pool.close_all()


@pytest.mark.integration
def test_signal_plan_store_optimistic_cas_and_irreversible_reversed_leg(
    tmp_path: Path,
) -> None:
    """Regression (#2): CAS checks plan_version & forbids resurrecting reversed legs."""
    from dataclasses import replace

    from ditto_execution.errors import SignalPlanConflictError

    pool = SQLitePool(str(tmp_path / "cas.sqlite"))
    try:
        store = SqliteSignalExecutionPlanStore(SQLiteClient(pool), ensure_schema=True)

        leg1_active = SignalPlanFillLegRecord(
            leg_id="plan-cas:leg:1",
            plan_id="plan-cas",
            leg_seq=1,
            manual_entry_id="evt-1",
            shares=200,
            price=Decimal("10.00"),
            executed_at="10:00:00",
            status="active",
            reversal_entry_id=None,
            created_at=_T0,
        )
        v1 = SignalExecutionPlanRecord(
            plan_id="plan-cas",
            account_id="manual-1",
            signal_date="2026-12-14",
            basis_close_date="2026-12-14",
            earliest_executable_date="2026-12-15",
            instrument_id=603501,
            side="sell",
            planned_shares=500,
            plan_price=Decimal("10.00"),
            stop_price=None,
            target_price=None,
            risk_1r=None,
            plan_version=1,
            status="partially_booked",
            confirmed_pending=None,
            legs=(leg1_active,),
            created_at=_T0,
            updated_at=_T0,
        )
        store.save_plan(v1, expected_version=0)

        # Duplicate creation with expected_version=0 must fail
        with pytest.raises(SignalPlanConflictError):
            store.save_plan(v1, expected_version=0)

        # Reverse leg1 in v2 using expected_version=1
        leg1_reversed = replace(
            leg1_active, status="reversed", reversal_entry_id="evt-rev-1"
        )
        v2 = replace(
            v1,
            plan_version=2,
            status="pending",
            legs=(leg1_reversed,),
            updated_at=_T0 + timedelta(minutes=1),
        )
        store.save_plan(v2, expected_version=1)

        # Stale writer holding expected_version=1 fails CAS
        stale_confirm = replace(
            v1,
            plan_version=2,
            confirmed_pending=ConfirmedPendingLegRecord(
                shares=100,
                price=Decimal("10.10"),
                executed_at="10:05:00",
                confirmed_at=_T0 + timedelta(minutes=2),
            ),
        )
        with pytest.raises(SignalPlanConflictError):
            store.save_plan(stale_confirm, expected_version=1)

        # Even with matching expected_version=2, reversed -> active must fail!
        resurrect = replace(
            v2,
            plan_version=3,
            status="partially_booked",
            legs=(leg1_active,),
        )
        with pytest.raises(SignalPlanConflictError):
            store.save_plan(resurrect, expected_version=2)

        persisted = store.get_plan("plan-cas")
        assert persisted is not None
        assert persisted.plan_version == 2
        assert persisted.legs[0].status == "reversed"
        assert persisted.legs[0].reversal_entry_id == "evt-rev-1"
    finally:
        pool.close_all()
