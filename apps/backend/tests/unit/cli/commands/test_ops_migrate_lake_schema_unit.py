"""CLI tests for ``ditto ops migrate-lake-schema``."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from ditto_apps.cli.commands.ops import app as ops_app
from ditto_data.ingestion.schema_migration import (
    LakeSchemaMigrationError,
    LakeSchemaMigrationLockError,
    LakeSchemaMigrationReport,
    LakeSchemaMigrationSpaceError,
    MigrationDatasetSummary,
    MigrationStatus,
)
from typer.testing import CliRunner

_RUNNER = CliRunner()


def _sample_report(
    status: MigrationStatus, state_root: Path
) -> LakeSchemaMigrationReport:
    return LakeSchemaMigrationReport(
        status=status,
        state_root=str(state_root),
        lake_root=str(state_root / "lake"),
        free_bytes=10_000_000_000,
        legacy_files_found=1 if status != "NOOP_ALREADY_MIGRATED" else 0,
        canonical_files_written=1 if status == "MIGRATED" else 0,
        total_rows_source=10 if status != "NOOP_ALREADY_MIGRATED" else 0,
        total_rows_target=10 if status != "NOOP_ALREADY_MIGRATED" else 0,
        datasets=(
            MigrationDatasetSummary(
                dataset_key="eq_bars_daily",
                source_dataset_key="equity_daily",
                partitions_migrated=("2026",),
                rows_written=10,
                checksums={"2026": "abc123"},
            ),
        ),
        catalog_rows_updated={"dataset_watermarks": 1},
        checkpoint_updated=True,
        doctor_ok=True if status == "MIGRATED" else None,
        doctor_errors=(),
        duration_ms=12.5,
    )


def test_migrate_lake_schema_cli_dry_run_and_confirmation_gate(tmp_path: Path) -> None:
    dry_report = _sample_report("DRY_RUN", tmp_path)
    with patch(
        "ditto_application.processes.ingestion.wave_facade.dry_run_lake_schema_migration",
        return_value=dry_report,
    ):
        dry_res = _RUNNER.invoke(
            ops_app,
            ["migrate-lake-schema", "--state-root", str(tmp_path), "--dry-run"],
        )
        assert dry_res.exit_code == 0
        payload = json.loads(dry_res.stdout)
        assert payload["status"] == "DRY_RUN"
        assert payload["datasets"][0]["dataset_key"] == "eq_bars_daily"

        confirm_res = _RUNNER.invoke(
            ops_app,
            ["migrate-lake-schema", "--state-root", str(tmp_path)],
        )
        assert confirm_res.exit_code == 2
        confirm_payload = json.loads(confirm_res.stdout)
        assert confirm_payload["status"] == "confirmation_required"


def test_migrate_lake_schema_cli_yes_executes_and_maps_errors(tmp_path: Path) -> None:
    migrated = _sample_report("MIGRATED", tmp_path)
    with patch(
        "ditto_application.processes.ingestion.wave_facade.execute_lake_schema_migration",
        return_value=migrated,
    ):
        ok_res = _RUNNER.invoke(
            ops_app,
            ["migrate-lake-schema", "--state-root", str(tmp_path), "--yes"],
        )
        assert ok_res.exit_code == 0
        payload = json.loads(ok_res.stdout)
        assert payload["status"] == "MIGRATED"
        assert payload["doctor_ok"] is True

    for exc, expected_code in (
        (
            LakeSchemaMigrationLockError("Active lock held"),
            "LAKE_SCHEMA_MIGRATION_ACTIVE_LOCK",
        ),
        (
            LakeSchemaMigrationSpaceError("Low disk space"),
            "LAKE_SCHEMA_MIGRATION_INSUFFICIENT_SPACE",
        ),
        (
            LakeSchemaMigrationError("Doctor failed"),
            "LAKE_SCHEMA_MIGRATION_FAILED",
        ),
    ):
        with patch(
            "ditto_application.processes.ingestion.wave_facade.execute_lake_schema_migration",
            side_effect=exc,
        ):
            err_res = _RUNNER.invoke(
                ops_app,
                ["migrate-lake-schema", "--state-root", str(tmp_path), "--yes"],
            )
            assert err_res.exit_code != 0
            assert expected_code in err_res.stdout
