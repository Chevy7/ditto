"""Ditto workstation five-domain SQLite backup specification (application config)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Final, Literal

from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupLayout,
    WorkstationBackupSpec,
    latest_workstation_backup_receipt,
)

__all__ = [
    "ALL_WORKSTATION_DBS",
    "DEFAULT_CORE_DBS",
    "DITTO_DB_RELATIVE_PATHS",
    "DITTO_WORKSTATION_BACKUP_SPEC",
    "DittoWorkstationDbName",
    "ditto_backup_dir",
    "ditto_backup_layout",
    "latest_ditto_backup_receipt",
]

type DittoWorkstationDbName = Literal["workstation", "reference", "lake_catalog"]

ALL_WORKSTATION_DBS: Final[tuple[DittoWorkstationDbName, ...]] = (
    "workstation",
    "reference",
    "lake_catalog",
)
DEFAULT_CORE_DBS: Final[tuple[DittoWorkstationDbName, ...]] = (
    "workstation",
    "reference",
)
DITTO_DB_RELATIVE_PATHS: Final[dict[str, Path]] = {
    "workstation": Path("workstation/workstation.sqlite"),
    "reference": Path("reference/reference.sqlite"),
    "lake_catalog": Path("catalog/lake_catalog.sqlite"),
}

DITTO_WORKSTATION_BACKUP_SPEC: Final[WorkstationBackupSpec] = WorkstationBackupSpec(
    all_dbs=ALL_WORKSTATION_DBS,
    default_core_dbs=DEFAULT_CORE_DBS,
    db_relative_paths=DITTO_DB_RELATIVE_PATHS,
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


def ditto_backup_layout(
    state_root: Path,
    *,
    lake_root: Path | None = None,
) -> WorkstationBackupLayout:
    """Build a ``WorkstationBackupLayout`` configured with Ditto's five-domain spec."""
    return WorkstationBackupLayout(
        state_root=state_root,
        spec=DITTO_WORKSTATION_BACKUP_SPEC,
        lake_root=lake_root,
    )


def ditto_backup_dir(state_root: Path) -> Path:
    """Return the default local workstation backup archive directory for Ditto."""
    return (
        state_root.expanduser().resolve(strict=False)
        / DITTO_WORKSTATION_BACKUP_SPEC.backup_dir_relpath
    )


def latest_ditto_backup_receipt(
    state_root: Path,
    *,
    backup_dir: Path | None = None,
) -> dict[str, Any] | None:
    """Read the persisted ``latest-receipt.json`` using Ditto's backup directory."""
    return latest_workstation_backup_receipt(
        state_root,
        backup_dir=backup_dir,
        spec=DITTO_WORKSTATION_BACKUP_SPEC,
    )
