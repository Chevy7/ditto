"""Dedicated trading recovery-unit composition contract."""

from __future__ import annotations

from pathlib import Path

from ditto_apps.registry.container import make_app_container
from ditto_execution.di import ExecutionDatabase, ExecutionSQLiteClient
from ditto_platform.foundation import SQLiteClient


def test_app_container_binds_execution_database_to_trading_store(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))

    container = make_app_container()
    try:
        database = container.get(ExecutionDatabase)
        location = (
            database.pool.get_connection().execute("PRAGMA database_list").fetchone()[2]
        )
    finally:
        container.close()

    assert Path(location).resolve() == (tmp_path / "trading/trading.sqlite").resolve()


def test_app_container_honors_explicit_trading_sqlite_override(
    monkeypatch,
    tmp_path: Path,
) -> None:
    override = tmp_path / "acceptance" / "q4-account-acceptance.sqlite3"
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "default-data"))
    monkeypatch.setenv("DITTO_TRADING_SQLITE_PATH", str(override))

    container = make_app_container()
    try:
        database = container.get(ExecutionDatabase)
        location = (
            database.pool.get_connection().execute("PRAGMA database_list").fetchone()[2]
        )
    finally:
        container.close()

    assert Path(location).resolve() == override.resolve()


def test_app_container_keeps_data_and_execution_sqlite_clients_distinct(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))

    container = make_app_container()
    try:
        data_client = container.get(SQLiteClient)
        execution_client = container.get(ExecutionSQLiteClient)
        data_location = data_client.conn.execute("PRAGMA database_list").fetchone()[2]
        execution_location = execution_client.conn.execute(
            "PRAGMA database_list"
        ).fetchone()[2]
    finally:
        container.close()

    assert (
        Path(data_location).resolve()
        == (tmp_path / "metadata/metadata.sqlite").resolve()
    )
    assert (
        Path(execution_location).resolve()
        == (tmp_path / "trading/trading.sqlite").resolve()
    )


def test_app_container_workstation_backup_honors_custom_trading_path(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """DI container binds one WorkstationBackupService with custom trading path."""
    from datetime import date

    from ditto_application.processes.ingestion.doctor_v2 import DataLakeDoctorV2
    from ditto_application.processes.ingestion.system_v2_actions import (
        SystemV2OperatorActions,
    )
    from ditto_application.processes.ingestion.wave_scheduler import (
        DataLakeWaveScheduler,
    )
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupService,
        latest_workstation_backup_receipt,
    )

    state_root = tmp_path / "workstation"
    custom_trading = tmp_path / "external_ledger" / "custom-trading.sqlite"
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_TRADING_SQLITE_PATH", str(custom_trading))
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    container = make_app_container()
    try:
        # Ensure trading DB file exists at the custom override path.
        _ = container.get(ExecutionDatabase)
        assert custom_trading.is_file()

        backup_svc = container.get(WorkstationBackupService)
        doctor = container.get(DataLakeDoctorV2)
        actions = container.get(SystemV2OperatorActions)
        scheduler = container.get(DataLakeWaveScheduler)

        assert backup_svc.db_path("trading") == custom_trading.resolve()

        # 1. /system operator action delegates to WorkstationBackupService (core)
        receipt = actions.backup_sqlite()
        assert receipt.status == "completed"
        assert receipt.included_dbs == ("trading",)
        assert receipt.archive_path is not None
        assert receipt.archive_path.is_file()
        assert latest_workstation_backup_receipt(state_root) is not None

        # 2. DataLakeDoctorV2 inspects the SAME archive & receipt
        doc_report = doctor.run()
        assert doc_report.ok is True
        assert doc_report.latest_backup_valid is True
        backup_check = next(
            c for c in doc_report.checks if c.name == "sqlite_latest_backup"
        )
        assert backup_check.status == "pass"

        # 3. Wave 3 invokes the SAME WorkstationBackupService (dedups unchanged archive)
        wave3 = scheduler.run_wave(
            "wave3", target_date=date(2026, 6, 5), only_datasets=()
        )
        assert wave3.backup_created is True
        assert wave3.backup_status == "skipped_unchanged"
        assert wave3.backup_path == str(receipt.archive_path)
    finally:
        container.close()


def test_trading_storage_skips_duplicate_executescript_ddl_after_migration(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """After trading.sqlite v1 migration, providers skip duplicate executescript DDL."""
    from ditto_execution.audit import ExecutionAuditService
    from ditto_execution.contracts import BrokerEventDataPort
    from ditto_execution.paper.session import PaperSessionStorePort
    from ditto_execution.storage.sqlite.reconciliation import SQLiteRepairWorkflowStore
    from ditto_portfolio.account_ledger import AccountEventJournalPort

    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

    container = make_app_container()
    try:
        db = container.get(ExecutionDatabase)
        assert db.schema_initialized is True

        scripts_called: list[str] = []
        orig_executescript = ExecutionSQLiteClient.executescript

        def _spy_executescript(self: ExecutionSQLiteClient, sql: str) -> None:
            scripts_called.append(sql)
            orig_executescript(self, sql)

        monkeypatch.setattr(ExecutionSQLiteClient, "executescript", _spy_executescript)

        _ = container.get(ExecutionAuditService)
        _ = container.get(SQLiteRepairWorkflowStore)
        _ = container.get(AccountEventJournalPort)
        _ = container.get(PaperSessionStorePort)
        _ = container.get(BrokerEventDataPort)

        assert scripts_called == []
    finally:
        container.close()


def test_v2_cli_backup_fails_closed_when_explicit_trading_sqlite_path_missing(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """Missing explicit DITTO_TRADING_SQLITE_PATH must raise WorkstationBackupError."""
    import pytest
    from ditto_application.processes.ingestion.v2_cli_facade import (
        run_v2_cli_core_backup,
    )
    from ditto_apps.cli.commands.data import app as data_cli_app
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupError,
        WorkstationBackupService,
    )
    from typer.testing import CliRunner

    data_root = tmp_path / "data"
    state_root = tmp_path / "state"
    missing_trading = tmp_path / "custom" / "missing-trading.sqlite"
    assert not missing_trading.exists()

    monkeypatch.setenv("DITTO_TRADING_SQLITE_PATH", str(missing_trading))
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    # 1. CLI `ditto data backup` fails closed with WorkstationBackupError.
    runner = CliRunner()
    with pytest.raises(WorkstationBackupError, match="missing"):
        runner.invoke(
            data_cli_app,
            [
                "backup",
                "--data-root",
                str(data_root),
                "--state-root",
                str(state_root),
            ],
            catch_exceptions=False,
        )

    # 2. Direct facade with explicit_trading_path=True fails closed.
    svc = WorkstationBackupService(
        tmp_path,
        db_paths={
            "trading": missing_trading,
            "ditto": state_root / "ditto.sqlite",
            "metadata": tmp_path / "metadata" / "metadata.sqlite",
        },
    )
    with pytest.raises(WorkstationBackupError, match="missing"):
        run_v2_cli_core_backup(svc, explicit_trading_path=True)
