"""Stages 1, 2, 6, and 8: locks, space check, pre-backup, atomic swap & rollback."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import shutil
import sqlite3
from collections.abc import Generator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from ditto_platform.foundation import json_dumps_bytes, json_loads

from ditto_application.processes.maintenance._migration_contracts import (
    DEFAULT_MIN_FREE_BYTES,
    DataArchitectureMigrationError,
    DataArchitectureMigrationLockError,
    DataArchitectureMigrationSpaceError,
    DomainPaths,
    SqliteBackupReceipt,
    SwapState,
    atomic_copy_file,
    cleanup_sqlite_sidecars,
    fsync_file,
    sha256_file,
)

__all__ = [
    "BACKUP_LAKE_DIRNAME",
    "BOOTSTRAP_CHECKPOINT_FILENAME",
    "STAGING_LAKE_DIRNAME",
    "StagedSwapBundle",
    "acquire_exclusive_locks",
    "check_free_space",
    "check_incomplete_prior_migration",
    "create_online_pre_backup",
    "perform_atomic_swap",
    "prepare_staging_dirs",
    "resolve_domain_paths",
    "rollback_all",
    "write_journal",
]

_JOURNAL_FILENAME: Final[str] = "migrate_data_architecture_journal.json"
STAGING_LAKE_DIRNAME: Final[str] = ".g5_staging"
BACKUP_LAKE_DIRNAME: Final[str] = ".g5_backup"
_STAGING_DB_DIRNAME: Final[str] = ".g5_staging_db"
_STATE_BACKUP_DIRNAME: Final[str] = ".g5_backup_state"
BOOTSTRAP_CHECKPOINT_FILENAME: Final[str] = "bootstrap_v2_checkpoint.json"
_SPACE_MULTIPLIER: Final[float] = 1.25


@dataclass(frozen=True, slots=True)
class StagedSwapBundle:
    """Artifacts ready for Stage 6 atomic cutover."""

    swap_lake: bool
    staged_ref_db: Path
    staged_cat_db: Path
    staged_ws_db: Path
    ws_migrated: bool
    staged_ckpt: Path
    ckpt_updated: bool
    stale_locks: list[Path]


def resolve_domain_paths(
    state_root: Path,
    lake_root: Path | None = None,
) -> DomainPaths:
    """Resolve explicit five-domain paths plus volume-local staging/backup dirs."""
    root = state_root.expanduser().resolve()
    resolved_lake = (
        lake_root.expanduser().resolve() if lake_root is not None else root / "lake"
    )
    catalog_dir = root / "catalog"
    runtime_dir = root / "runtime"
    return DomainPaths(
        state_root=root,
        lake_root=resolved_lake,
        reference_db=root / "reference" / "reference.sqlite",
        catalog_dir=catalog_dir,
        catalog_db=catalog_dir / "lake_catalog.sqlite",
        checkpoint_path=catalog_dir / BOOTSTRAP_CHECKPOINT_FILENAME,
        workstation_db=root / "workstation" / "workstation.sqlite",
        runtime_dir=runtime_dir,
        locks_dir=runtime_dir / "locks",
        backups_dir=root / "backups",
        journal_path=runtime_dir / _JOURNAL_FILENAME,
        staging_lake_dir=resolved_lake / STAGING_LAKE_DIRNAME,
        backup_lake_dir=resolved_lake / BACKUP_LAKE_DIRNAME,
        staging_db_dir=runtime_dir / _STAGING_DB_DIRNAME,
        state_backup_dir=runtime_dir / _STATE_BACKUP_DIRNAME,
    )


def write_journal(journal_path: Path, payload: dict[str, Any]) -> None:
    """Atomically write and fsync the migration journal."""
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = journal_path.with_suffix(".json.tmp")
    tmp_path.write_bytes(json_dumps_bytes(payload, indent=2))
    fsync_file(tmp_path)
    tmp_path.replace(journal_path)


def _compute_lake_bytes(lake_root: Path) -> int:
    if not lake_root.is_dir():
        return 0
    total = 0
    for item in lake_root.rglob("*.parquet"):
        with contextlib.suppress(OSError):
            total += item.stat().st_size
    return total


def _acquire_nonblocking_flock(
    stack: ExitStack,
    lock_path: Path,
    *,
    create: bool,
    locked_paths: set[Path],
) -> None:
    resolved = lock_path.expanduser().resolve(strict=False)
    if resolved in locked_paths:
        return
    if not create and not resolved.exists():
        return
    if create:
        resolved.parent.mkdir(parents=True, exist_ok=True)
    flags = (os.O_CREAT | os.O_RDWR) if create else os.O_RDWR
    try:
        fd = os.open(resolved, flags, 0o600)
    except OSError as exc:
        msg = f"Unable to open lock {resolved}: {exc}"
        raise DataArchitectureMigrationLockError(msg) from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(fd)
        if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
            msg = (
                f"Active lock held on {resolved}; stop Ditto server, ingestion waves, "
                "and backups before running migrate-data-architecture"
            )
            raise DataArchitectureMigrationLockError(msg) from exc
        msg = f"Unable to acquire lock on {resolved}: {exc}"
        raise DataArchitectureMigrationLockError(msg) from exc

    def _release(file_desc: int = fd) -> None:
        try:
            fcntl.flock(file_desc, fcntl.LOCK_UN)
        finally:
            os.close(file_desc)

    stack.callback(_release)
    locked_paths.add(resolved)


@contextmanager
def acquire_exclusive_locks(
    paths: DomainPaths,
    *,
    create_locks: bool = True,
) -> Generator[None]:
    """
    Fail-closed exclusive locks across server, lake, backup, waves & SQLite.

    When ``create_locks=False`` (used by ``--dry-run``), checks all existing lock
    files and SQLite writer locks without creating any new files or directories.
    """
    with ExitStack() as stack:
        locked: set[Path] = set()
        for mandatory in (
            paths.runtime_dir / ".server.lock",
            paths.lake_root / ".writer.lock",
            paths.backups_dir / "workstation_backup.lock",
            paths.backups_dir / "workstation_restore.lock",
            paths.runtime_dir / ".backup.lock",
        ):
            _acquire_nonblocking_flock(
                stack, mandatory, create=create_locks, locked_paths=locked
            )

        if paths.runtime_dir.is_dir():
            for wave_lock in sorted(paths.runtime_dir.glob("wave_*.lock")):
                _acquire_nonblocking_flock(
                    stack, wave_lock, create=False, locked_paths=locked
                )

        for db_path in (paths.workstation_db, paths.reference_db, paths.catalog_db):
            if not db_path.is_file():
                continue
            conn = sqlite3.connect(str(db_path), timeout=0.0, isolation_level=None)
            try:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("ROLLBACK")
                except sqlite3.OperationalError as exc:
                    msg = f"Active SQLite writer lock detected on {db_path}: {exc}"
                    raise DataArchitectureMigrationLockError(msg) from exc
            finally:
                conn.close()
        yield


def check_incomplete_prior_migration(paths: DomainPaths) -> None:
    """Fail closed if an in-progress journal or leftover rollback dir exists."""
    if paths.journal_path.is_file():
        try:
            journal = json_loads(paths.journal_path.read_bytes())
        except json.JSONDecodeError as exc:
            msg = f"Unreadable migration journal at {paths.journal_path}: {exc}"
            raise DataArchitectureMigrationError(msg) from exc
        if isinstance(journal, dict) and journal.get("status") == "in_progress":
            msg = (
                "Incomplete prior migration detected "
                f"(journal={paths.journal_path}). Inspect and recover before retrying."
            )
            raise DataArchitectureMigrationError(msg)
    for leftover in (paths.backup_lake_dir, paths.state_backup_dir):
        if leftover.is_dir() and any(leftover.rglob("*")):
            msg = (
                f"Leftover rollback directory found at {leftover}. "
                "Refusing to overwrite prior migration backup state."
            )
            raise DataArchitectureMigrationError(msg)


def check_free_space(
    paths: DomainPaths,
    *,
    min_free_bytes: int | None,
) -> tuple[int, int]:
    """Verify free disk space meets ``max(2 GiB, 1.25 * lake_bytes)``."""
    lake_bytes = _compute_lake_bytes(paths.lake_root)
    required = (
        min_free_bytes
        if min_free_bytes is not None
        else max(DEFAULT_MIN_FREE_BYTES, int(lake_bytes * _SPACE_MULTIPLIER))
    )
    probe = paths.lake_root
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    free_bytes = shutil.disk_usage(probe).free
    if free_bytes < required:
        msg = (
            f"Insufficient free disk space at {probe}: "
            f"{free_bytes} bytes < required {required} bytes "
            f"(lake_size={lake_bytes} bytes)"
        )
        raise DataArchitectureMigrationSpaceError(msg)
    return free_bytes, required


def create_online_pre_backup(
    paths: DomainPaths,
    stamp: str,
) -> tuple[Path, dict[str, SqliteBackupReceipt]]:
    """Stage 2: SQLite Online Backup API + integrity_check + SHA-256 sidecars."""
    backup_dir = paths.backups_dir / f"g5_pre_migration_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backed_up: dict[str, SqliteBackupReceipt] = {}

    for db_name, src_path in (
        ("workstation", paths.workstation_db),
        ("reference", paths.reference_db),
        ("lake_catalog", paths.catalog_db),
    ):
        if not src_path.is_file():
            continue
        dst_path = backup_dir / f"{db_name}_{stamp}.sqlite"
        with (
            closing(sqlite3.connect(str(src_path), timeout=30.0)) as src_conn,
            closing(sqlite3.connect(str(dst_path), timeout=30.0)) as dst_conn,
        ):
            src_conn.backup(dst_conn)
            integrity = [
                str(r[0]) for r in dst_conn.execute("PRAGMA integrity_check").fetchall()
            ]
            if integrity != ["ok"]:
                dst_path.unlink(missing_ok=True)
                msg = (
                    f"Pre-migration online backup integrity_check failed for "
                    f"{db_name}: {integrity}"
                )
                raise DataArchitectureMigrationError(msg)
        sha = sha256_file(dst_path)
        sha_path = Path(f"{dst_path}.sha256")
        sha_path.write_text(f"{sha}  {dst_path.name}\n", encoding="utf-8")
        fsync_file(dst_path)
        fsync_file(sha_path)
        backed_up[db_name] = SqliteBackupReceipt(
            db_name=db_name, path=dst_path, sha256=sha
        )

    return backup_dir, backed_up


def prepare_staging_dirs(paths: DomainPaths) -> None:
    """Clean and recreate volume-local staging and rollback directories."""
    for temp_dir in (
        paths.staging_lake_dir,
        paths.backup_lake_dir,
        paths.staging_db_dir,
        paths.state_backup_dir,
    ):
        if temp_dir.exists():
            shutil.rmtree(temp_dir)
        temp_dir.mkdir(parents=True, exist_ok=True)


def _swap_lake_domain_entries(paths: DomainPaths, swap_state: SwapState) -> None:
    old_lake_bak = paths.backup_lake_dir / "lake_entries"
    old_lake_bak.mkdir(parents=True, exist_ok=True)
    reserved_names = {".writer.lock", STAGING_LAKE_DIRNAME, BACKUP_LAKE_DIRNAME}

    if paths.lake_root.is_dir():
        for child in sorted(paths.lake_root.iterdir(), key=lambda p: p.name):
            if child.name not in reserved_names:
                child.replace(old_lake_bak / child.name)
                swap_state.moved_old_lake_entries.append(child.name)

    if paths.staging_lake_dir.is_dir():
        for child in sorted(paths.staging_lake_dir.iterdir(), key=lambda p: p.name):
            child.replace(paths.lake_root / child.name)
            swap_state.moved_new_lake_entries.append(child.name)


def _snapshot_sqlite_with_sidecars(
    target_db: Path,
    dest_dir: Path,
    db_name: str,
) -> None:
    """Copy main DB plus any uncheckpointed ``-wal``/``-shm`` sidecars verbatim."""
    if not target_db.is_file():
        return
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target_db, dest_dir / f"{db_name}.sqlite")
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{target_db}{suffix}")
        if sidecar.is_file():
            shutil.copy2(sidecar, dest_dir / f"{db_name}.sqlite{suffix}")


def perform_atomic_swap(
    paths: DomainPaths,
    bundle: StagedSwapBundle,
    swap_state: SwapState,
) -> None:
    """Stage 6: volume-local atomic swap of lake domains, SQLite DBs & aux state."""
    if bundle.swap_lake:
        _swap_lake_domain_entries(paths, swap_state)

    db_pairs: list[tuple[str, Path, Path]] = [
        ("reference", bundle.staged_ref_db, paths.reference_db),
        ("lake_catalog", bundle.staged_cat_db, paths.catalog_db),
    ]
    if bundle.ws_migrated and bundle.staged_ws_db.is_file():
        db_pairs.append(("workstation", bundle.staged_ws_db, paths.workstation_db))

    sqlite_orig_dir = paths.state_backup_dir / "sqlite_orig"
    for db_name, staged_db, target_db in db_pairs:
        _snapshot_sqlite_with_sidecars(target_db, sqlite_orig_dir, db_name)
        # Register before touching sidecars so any failure triggers full restore.
        swap_state.replaced_sqlite_dbs.append(db_name)
        cleanup_sqlite_sidecars(target_db)
        atomic_copy_file(staged_db, target_db)

    if bundle.ckpt_updated and bundle.staged_ckpt.is_file():
        if paths.checkpoint_path.is_file():
            ckpt_bak = (
                paths.state_backup_dir / "catalog" / BOOTSTRAP_CHECKPOINT_FILENAME
            )
            ckpt_bak.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(paths.checkpoint_path, ckpt_bak)
        swap_state.checkpoint_replaced = True
        atomic_copy_file(bundle.staged_ckpt, paths.checkpoint_path)

    if bundle.stale_locks:
        locks_bak_dir = paths.state_backup_dir / "locks"
        locks_bak_dir.mkdir(parents=True, exist_ok=True)
        for lock_path in bundle.stale_locks:
            if lock_path.is_file():
                lock_path.replace(locks_bak_dir / lock_path.name)
                swap_state.archived_lock_names.append(lock_path.name)


def _restore_lake_entries(paths: DomainPaths, swap_state: SwapState) -> None:
    for name in reversed(swap_state.moved_new_lake_entries):
        dst = paths.lake_root / name
        if dst.is_dir():
            shutil.rmtree(dst, ignore_errors=True)
        elif dst.exists():
            with contextlib.suppress(OSError):
                dst.unlink()

    old_lake_dir = paths.backup_lake_dir / "lake_entries"
    for name in reversed(swap_state.moved_old_lake_entries):
        src_bak = old_lake_dir / name
        orig = paths.lake_root / name
        if not src_bak.exists():
            continue
        if orig.is_dir():
            shutil.rmtree(orig, ignore_errors=True)
        elif orig.exists():
            orig.unlink(missing_ok=True)
        src_bak.replace(orig)


def _restore_one_sqlite_db(
    db_name: str,
    target_db: Path,
    sqlite_orig_dir: Path,
    pre_backups: dict[str, SqliteBackupReceipt],
) -> None:
    cleanup_sqlite_sidecars(target_db)
    orig_bak = sqlite_orig_dir / f"{db_name}.sqlite"
    if orig_bak.is_file():
        atomic_copy_file(orig_bak, target_db)
        for suffix in ("-wal", "-shm"):
            sidecar_bak = sqlite_orig_dir / f"{db_name}.sqlite{suffix}"
            if sidecar_bak.is_file():
                atomic_copy_file(sidecar_bak, Path(f"{target_db}{suffix}"))
    elif db_name in pre_backups:
        atomic_copy_file(pre_backups[db_name].path, target_db)
    else:
        target_db.unlink(missing_ok=True)


def _restore_sqlite_and_aux(
    paths: DomainPaths,
    swap_state: SwapState,
    pre_backups: dict[str, SqliteBackupReceipt],
) -> None:
    db_targets = {
        "workstation": paths.workstation_db,
        "reference": paths.reference_db,
        "lake_catalog": paths.catalog_db,
    }
    sqlite_orig_dir = paths.state_backup_dir / "sqlite_orig"
    for db_name in reversed(swap_state.replaced_sqlite_dbs):
        _restore_one_sqlite_db(
            db_name, db_targets[db_name], sqlite_orig_dir, pre_backups
        )

    if swap_state.checkpoint_replaced:
        ckpt_bak = paths.state_backup_dir / "catalog" / BOOTSTRAP_CHECKPOINT_FILENAME
        if swap_state.checkpoint_existed and ckpt_bak.is_file():
            atomic_copy_file(ckpt_bak, paths.checkpoint_path)
        elif not swap_state.checkpoint_existed:
            paths.checkpoint_path.unlink(missing_ok=True)

    locks_bak_dir = paths.state_backup_dir / "locks"
    for lock_name in reversed(swap_state.archived_lock_names):
        src_lock = locks_bak_dir / lock_name
        if src_lock.is_file():
            paths.locks_dir.mkdir(parents=True, exist_ok=True)
            src_lock.replace(paths.locks_dir / lock_name)


def rollback_all(
    paths: DomainPaths,
    swap_state: SwapState,
    pre_backups: dict[str, SqliteBackupReceipt],
    *,
    error_detail: str,
) -> None:
    """Stage 8 (failure): reverse swapped lake dirs, DBs (incl. WAL), ckpt & locks."""
    _restore_lake_entries(paths, swap_state)
    _restore_sqlite_and_aux(paths, swap_state, pre_backups)
    for temp_dir in (
        paths.staging_lake_dir,
        paths.backup_lake_dir,
        paths.staging_db_dir,
        paths.state_backup_dir,
    ):
        shutil.rmtree(temp_dir, ignore_errors=True)

    write_journal(
        paths.journal_path,
        {
            "status": "rolled_back",
            "rolled_back_at": datetime.now(UTC).isoformat(),
            "error": error_detail,
            "restored_lake_entries": len(swap_state.moved_old_lake_entries),
            "restored_sqlite_dbs": list(swap_state.replaced_sqlite_dbs),
            "restored_locks": len(swap_state.archived_lock_names),
        },
    )
