"""Composition binding & pure baseline schema for ADR 0024 ``workstation.sqlite``."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Final

from dishka import Provider, Scope, provide
from ditto_data.config.data_store import DataStoreSettings
from ditto_platform.foundation import (
    SQLiteMigration,
    SQLiteMigrationError,
    SQLitePool,
    WorkstationDatabase,
    logger,
    read_sqlite_user_version,
    run_sqlite_migrations,
    validate_sqlite_schema_version_for_open,
    verify_sqlite_schema_version,
)

__all__ = [
    "WORKSTATION_BASELINE_VERSION",
    "WORKSTATION_SCHEMA_VERSION",
    "WorkstationStorageProvider",
    "create_pre_migration_online_backup",
    "initialize_workstation_storage",
    "workstation_sqlite_migrations",
]

WORKSTATION_BASELINE_VERSION: Final[int] = 8
WORKSTATION_SCHEMA_VERSION: Final[int] = 8


def _load_workstation_schema_sql() -> str:
    return (files("ditto_apps.registry.infra") / "workstation_schema.sql").read_text(
        encoding="utf-8"
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def create_pre_migration_online_backup(
    db_path: Path,
    *,
    from_version: int,
    to_version: int,
) -> tuple[Path, str]:
    """
    Create a verified SQLite online backup + SHA-256 sidecar before upgrading.

    Uses ``sqlite3.Connection.backup()`` outside any migration transaction, checks
    ``PRAGMA integrity_check`` on the backup copy, writes ``<backup>.sha256``,
    and fsyncs both files.
    """
    backup_dir = db_path.parent / "pre_migration_backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = (
        backup_dir / f"{db_path.stem}_v{from_version}_to_v{to_version}_{stamp}.sqlite"
    )
    sha_path = Path(f"{backup_path}.sha256")

    with (
        closing(sqlite3.connect(str(db_path), timeout=30.0)) as src_conn,
        closing(sqlite3.connect(str(backup_path), timeout=30.0)) as dst_conn,
    ):
        src_conn.backup(dst_conn)
        integrity = [
            str(r[0]) for r in dst_conn.execute("PRAGMA integrity_check").fetchall()
        ]
        if integrity != ["ok"]:
            backup_path.unlink(missing_ok=True)
            raise SQLiteMigrationError(
                f"Pre-migration online backup integrity_check failed: {integrity}"
            )

    sha256 = _sha256_file(backup_path)
    sha_path.write_text(f"{sha256}  {backup_path.name}\n", encoding="utf-8")
    for fpath in (backup_path, sha_path):
        with fpath.open("rb") as fh:
            os.fsync(fh.fileno())

    logger.info(
        "Created pre-migration SQLite online backup",
        event="workstation_pre_migration_backup",
        from_version=from_version,
        to_version=to_version,
        backup_path=str(backup_path),
        sha256=sha256,
    )
    return backup_path, sha256


def workstation_sqlite_migrations() -> tuple[SQLiteMigration, ...]:
    """Return single-step STRICT baseline migration for ``workstation.sqlite`` (v8)."""
    return (
        SQLiteMigration(
            version=WORKSTATION_BASELINE_VERSION,
            name="workstation_strict_baseline_v8",
            sql=_load_workstation_schema_sql(),
        ),
    )


def initialize_workstation_storage(pool: SQLitePool) -> None:
    """Apply the single-step STRICT baseline (and future upgrades) to workstation DB."""
    migrations = workstation_sqlite_migrations()
    baseline_version = migrations[0].version
    target_version = migrations[-1].version
    if str(pool.db_path) != ":memory:" and pool.db_path.is_file():
        validate_sqlite_schema_version_for_open(pool.db_path, migrations)
    conn = pool.get_connection()
    current_version = read_sqlite_user_version(conn)
    if (
        baseline_version <= current_version < target_version
        and str(pool.db_path) != ":memory:"
        and pool.db_path.is_file()
    ):
        create_pre_migration_online_backup(
            pool.db_path,
            from_version=current_version,
            to_version=target_version,
        )
    run_sqlite_migrations(conn, migrations)


class WorkstationStorageProvider(Provider):
    """Bind the single RPO=0 ``workstation/workstation.sqlite`` pool across the app."""

    scope = Scope.APP

    def __init__(self, *, read_only: bool = False) -> None:
        super().__init__()
        self._read_only = read_only

    @provide
    def sqlite_pool(
        self,
        settings: DataStoreSettings,
    ) -> Iterator[SQLitePool]:
        """Own the sole workstation SQLite pool (retiring ``metadata.sqlite``)."""
        database = settings.resolved_workstation_sqlite_path
        migrations = workstation_sqlite_migrations()
        if self._read_only:
            pool = SQLitePool(str(database), read_only=True)
            try:
                verify_sqlite_schema_version(pool.get_connection(), migrations)
                yield pool
            finally:
                pool.close_all()
            return
        if database.is_file():
            validate_sqlite_schema_version_for_open(database, migrations)
        database.parent.mkdir(parents=True, exist_ok=True)
        pool = SQLitePool(str(database), synchronous="FULL")
        try:
            initialize_workstation_storage(pool)
            yield pool
        finally:
            pool.close_all()

    @provide
    def workstation_database(
        self,
        sqlite_pool: SQLitePool,
    ) -> WorkstationDatabase:
        """Bind ``WorkstationDatabase`` to initialized ``workstation.sqlite`` pool."""
        return WorkstationDatabase(sqlite_pool, schema_initialized=True)
