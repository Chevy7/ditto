"""Offline maintenance & atomic data architecture migration processes."""

from __future__ import annotations

from ditto_application.processes.maintenance.data_architecture_migration import (
    DEFAULT_MIN_FREE_BYTES,
    G5_MAINTENANCE_MARKER_KEY,
    LEGACY_27_DATASETS,
    DataArchitectureDatasetSummary,
    DataArchitectureMigrationError,
    DataArchitectureMigrationLockError,
    DataArchitectureMigrationReport,
    DataArchitectureMigrationSpaceError,
    MigrationStatus,
    SQLiteUpgradeSummary,
    WorkstationMigrationHooks,
    dry_run_data_architecture_migration,
    execute_data_architecture_migration,
)

__all__ = [
    "DEFAULT_MIN_FREE_BYTES",
    "G5_MAINTENANCE_MARKER_KEY",
    "LEGACY_27_DATASETS",
    "DataArchitectureDatasetSummary",
    "DataArchitectureMigrationError",
    "DataArchitectureMigrationLockError",
    "DataArchitectureMigrationReport",
    "DataArchitectureMigrationSpaceError",
    "MigrationStatus",
    "SQLiteUpgradeSummary",
    "WorkstationMigrationHooks",
    "dry_run_data_architecture_migration",
    "execute_data_architecture_migration",
]
