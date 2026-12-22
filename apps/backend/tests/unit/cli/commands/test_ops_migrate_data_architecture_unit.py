"""CLI unit tests for ``ditto ops migrate-data-architecture``."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from ditto_application.processes.maintenance import (
    DataArchitectureDatasetSummary,
    DataArchitectureMigrationError,
    DataArchitectureMigrationLockError,
    DataArchitectureMigrationReport,
    DataArchitectureMigrationSpaceError,
    MigrationStatus,
    SQLiteUpgradeSummary,
)
from ditto_apps.cli.commands.ops import app as ops_app
from typer.testing import CliRunner

_RUNNER = CliRunner()


def _sample_report(
    status: MigrationStatus,
    state_root: Path,
    *,
    lake_root: Path | None = None,
) -> DataArchitectureMigrationReport:
    resolved_lake = lake_root if lake_root is not None else state_root / "lake"
    return DataArchitectureMigrationReport(
        status=status,
        state_root=str(state_root),
        lake_root=str(resolved_lake),
        free_bytes=20_000_000_000,
        required_free_bytes=2_147_483_648,
        source_files_found=27 if status != "NOOP_ALREADY_MIGRATED" else 0,
        target_files_written=34 if status == "MIGRATED" else 0,
        total_rows_source=100 if status != "NOOP_ALREADY_MIGRATED" else 0,
        total_rows_target=100 if status != "NOOP_ALREADY_MIGRATED" else 0,
        datasets=(
            DataArchitectureDatasetSummary(
                dataset_key="eq_bar_daily",
                source_dataset_key="eq_bars_daily",
                partitions_migrated=("2025",),
                rows_written=10,
                checksums={"2025": "abc123"},
            ),
        ),
        sqlite_upgrades=(
            SQLiteUpgradeSummary(
                db_name="reference",
                present=True,
                version_before=2,
                version_after=3,
                table_count_after=7 if status == "MIGRATED" else None,
            ),
            SQLiteUpgradeSummary(
                db_name="lake_catalog",
                present=True,
                version_before=1,
                version_after=2,
                table_count_after=6 if status == "MIGRATED" else None,
            ),
            SQLiteUpgradeSummary(
                db_name="workstation",
                present=True,
                version_before=6,
                version_after=7,
                table_count_after=51 if status == "MIGRATED" else None,
            ),
        ),
        reference_enrichment={"etf_profile": 1} if status == "MIGRATED" else {},
        catalog_rows_updated={"dataset_watermark": 34} if status == "MIGRATED" else {},
        checkpoint_updated=status != "NOOP_ALREADY_MIGRATED",
        stale_locks_removed=2 if status != "NOOP_ALREADY_MIGRATED" else 0,
        doctor_ok=True if status in ("MIGRATED", "NOOP_ALREADY_MIGRATED") else None,
        doctor_errors=(),
        backup_dir=str(state_root / "backups" / "g5_pre_migration_x")
        if status == "MIGRATED"
        else None,
        duration_ms=42.5,
    )


def test_migrate_data_architecture_cli_dry_run_and_confirmation_gate(
    tmp_path: Path,
) -> None:
    dry_report = _sample_report("DRY_RUN", tmp_path)
    with patch(
        "ditto_apps.cli.commands.ops.dry_run_data_architecture_migration",
        return_value=dry_report,
    ) as dry_mock:
        dry_res = _RUNNER.invoke(
            ops_app,
            ["migrate-data-architecture", "--state-root", str(tmp_path), "--dry-run"],
        )
        assert dry_res.exit_code == 0
        payload = json.loads(dry_res.stdout)
        assert payload["status"] == "DRY_RUN"
        assert payload["datasets"][0]["dataset_key"] == "eq_bar_daily"
        assert len(payload["sqlite_upgrades"]) == 3
        dry_mock.assert_called_once()

        confirm_res = _RUNNER.invoke(
            ops_app,
            ["migrate-data-architecture", "--state-root", str(tmp_path)],
        )
        assert confirm_res.exit_code == 2
        confirm_payload = json.loads(confirm_res.stdout)
        assert confirm_payload["status"] == "confirmation_required"
        assert confirm_payload["datasets"][0]["dataset_key"] == "eq_bar_daily"


def test_migrate_data_architecture_cli_yes_executes_with_hooks_and_maps_errors(
    tmp_path: Path,
) -> None:
    custom_lake = tmp_path / "external_lake"
    migrated = _sample_report("MIGRATED", tmp_path, lake_root=custom_lake)
    with patch(
        "ditto_apps.cli.commands.ops.execute_data_architecture_migration",
        return_value=migrated,
    ) as exec_mock:
        ok_res = _RUNNER.invoke(
            ops_app,
            [
                "migrate-data-architecture",
                "--state-root",
                str(tmp_path),
                "--lake-root",
                str(custom_lake),
                "--yes",
            ],
        )
        assert ok_res.exit_code == 0
        payload = json.loads(ok_res.stdout)
        assert payload["status"] == "MIGRATED"
        assert payload["doctor_ok"] is True
        assert payload["lake_root"] == str(custom_lake)
        _, kwargs = exec_mock.call_args
        assert kwargs["lake_root"] == custom_lake
        assert kwargs["workstation_hooks"] is not None

    for exc, expected_code in (
        (
            DataArchitectureMigrationLockError("Active server lock held"),
            "DATA_ARCHITECTURE_MIGRATION_ACTIVE_LOCK",
        ),
        (
            DataArchitectureMigrationSpaceError("Disk space below 2 GiB"),
            "DATA_ARCHITECTURE_MIGRATION_INSUFFICIENT_SPACE",
        ),
        (
            DataArchitectureMigrationError("Inline doctor verification failed"),
            "DATA_ARCHITECTURE_MIGRATION_FAILED",
        ),
    ):
        with patch(
            "ditto_apps.cli.commands.ops.execute_data_architecture_migration",
            side_effect=exc,
        ):
            err_res = _RUNNER.invoke(
                ops_app,
                ["migrate-data-architecture", "--state-root", str(tmp_path), "--yes"],
            )
            assert err_res.exit_code != 0
            assert expected_code in err_res.stdout
