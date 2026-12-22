"""
Phase G5D offline atomic, zero-network, rollback-safe Data Architecture Migrator.

Upgrades an entire five-domain Ditto workstation state root in a single atomic,
idempotent, rollback-safe 8-stage state machine:
1. ``PreflightLockAndSpace`` — exclusive non-blocking locks + space + idempotency
2. ``OnlinePreBackup`` — verified SQLite Online Backups + SHA-256 + journal
3. ``BuildReferenceV3Staging`` — ``reference.sqlite v2 -> v3`` + offline enrichment
4. ``Transform34ParquetStaging`` — zero-network Polars 27->34 table transforms
5. ``MigrateCatalogV2AndWorkstationV7`` — ``lake_catalog v2``, ``workstation v7``,
   and canonical ``bootstrap_v2_checkpoint.json``
6. ``AtomicSwapDirectories`` — lock-preserving domain swap + retired lock cleanup
7. ``InlineDoctorVerification`` — full 8-check ``DataLakeDoctor`` + 3-SQLite STRICT
8. ``Committed / AutomaticRollback`` — maintenance marker or byte-for-byte rollback
"""

from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import os
import shutil
import sqlite3
import time
import uuid
from collections.abc import Generator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import orjson
import polars as pl
from ditto_data.lake.contracts import validate_parquet_lineage_metadata
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.schemas import get_lake_schema

from ditto_application.processes.maintenance._g5_catalog_and_verify import (
    TARGET_CATALOG_VERSION,
    TARGET_REFERENCE_VERSION,
    TARGET_WORKSTATION_VERSION,
    collect_stale_lock_files,
    has_non_canonical_checkpoint_tokens,
    stage_bootstrap_checkpoint,
    stage_catalog_v2,
    stage_workstation_v7,
    verify_migrated_architecture,
)
from ditto_application.processes.maintenance._g5_contracts import (
    DEFAULT_MIN_FREE_BYTES,
    G5_MAINTENANCE_MARKER_KEY,
    LEGACY_27_DATASETS,
    DataArchitectureDatasetSummary,
    DataArchitectureMigrationError,
    DataArchitectureMigrationLockError,
    DataArchitectureMigrationReport,
    DataArchitectureMigrationSpaceError,
    FaultInjector,
    Legacy27DatasetDef,
    MigrationStatus,
    SQLiteUpgradeSummary,
    StagedPartition,
    WorkstationMigrationHooks,
)
from ditto_application.processes.maintenance._g5_parquet_transforms import (
    stage_all_34_parquet_transforms,
)
from ditto_application.processes.maintenance._g5_reference_staging import (
    stage_reference_v3,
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

_JOURNAL_FILENAME: Final[str] = "migrate_data_architecture_journal.json"
_STAGING_LAKE_DIRNAME: Final[str] = ".g5_staging"
_BACKUP_LAKE_DIRNAME: Final[str] = ".g5_backup"
_STAGING_DB_DIRNAME: Final[str] = ".g5_staging_db"
_BOOTSTRAP_CHECKPOINT_FILENAME: Final[str] = "bootstrap_v2_checkpoint.json"
_YEAR_PARTITION_LEN: Final[int] = 4
_HASH_CHUNK_BYTES: Final[int] = 1024 * 1024
_SPACE_MULTIPLIER: Final[float] = 1.25


@dataclass(frozen=True, slots=True)
class _DomainPaths:
    state_root: Path
    lake_root: Path
    reference_db: Path
    catalog_dir: Path
    catalog_db: Path
    checkpoint_path: Path
    workstation_db: Path
    runtime_dir: Path
    locks_dir: Path
    backups_dir: Path
    journal_path: Path
    staging_lake_dir: Path
    backup_lake_dir: Path
    staging_db_dir: Path


def _resolve_paths(
    state_root: Path,
    lake_root: Path | None = None,
) -> _DomainPaths:
    root = state_root.expanduser().resolve()
    resolved_lake = (
        lake_root.expanduser().resolve() if lake_root is not None else root / "lake"
    )
    catalog_dir = root / "catalog"
    runtime_dir = root / "runtime"
    return _DomainPaths(
        state_root=root,
        lake_root=resolved_lake,
        reference_db=root / "reference" / "reference.sqlite",
        catalog_dir=catalog_dir,
        catalog_db=catalog_dir / "lake_catalog.sqlite",
        checkpoint_path=catalog_dir / _BOOTSTRAP_CHECKPOINT_FILENAME,
        workstation_db=root / "workstation" / "workstation.sqlite",
        runtime_dir=runtime_dir,
        locks_dir=runtime_dir / "locks",
        backups_dir=root / "backups",
        journal_path=runtime_dir / _JOURNAL_FILENAME,
        staging_lake_dir=resolved_lake / _STAGING_LAKE_DIRNAME,
        backup_lake_dir=resolved_lake / _BACKUP_LAKE_DIRNAME,
        staging_db_dir=runtime_dir / _STAGING_DB_DIRNAME,
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_file(path: Path) -> None:
    with path.open("rb") as fh:
        os.fsync(fh.fileno())


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst.parent / f".{dst.name}.g5.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    try:
        shutil.copyfile(src, tmp_path)
        _fsync_file(tmp_path)
        tmp_path.replace(dst)
    finally:
        tmp_path.unlink(missing_ok=True)


def _cleanup_sqlite_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        Path(f"{db_path}{suffix}").unlink(missing_ok=True)


def _write_journal(journal_path: Path, payload: dict[str, Any]) -> None:
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = journal_path.with_suffix(".json.tmp")
    tmp_path.write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2))
    _fsync_file(tmp_path)
    tmp_path.replace(journal_path)


def _read_sqlite_user_version_opt(db_path: Path) -> int | None:
    if not db_path.is_file():
        return None
    with closing(sqlite3.connect(str(db_path), timeout=30.0)) as conn:
        conn.execute("PRAGMA query_only = ON")
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row is not None else 0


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
def _acquire_exclusive_locks(paths: _DomainPaths) -> Generator[None]:
    """Fail-closed exclusive locks across server, lake, backup, waves & SQLite."""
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
                stack, mandatory, create=True, locked_paths=locked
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


def _check_incomplete_prior_migration(paths: _DomainPaths) -> None:
    if paths.journal_path.is_file():
        try:
            journal = orjson.loads(paths.journal_path.read_bytes())
        except orjson.JSONDecodeError as exc:
            msg = f"Unreadable G5D migration journal at {paths.journal_path}: {exc}"
            raise DataArchitectureMigrationError(msg) from exc
        if isinstance(journal, dict) and journal.get("status") == "in_progress":
            msg = (
                "Incomplete prior G5D migration detected "
                f"(journal={paths.journal_path}). Inspect and recover before retrying."
            )
            raise DataArchitectureMigrationError(msg)
    if paths.backup_lake_dir.is_dir() and any(paths.backup_lake_dir.rglob("*")):
        msg = (
            f"Leftover G5D rollback directory found at {paths.backup_lake_dir}. "
            "Refusing to overwrite prior migration backup state."
        )
        raise DataArchitectureMigrationError(msg)


def _check_free_space(
    paths: _DomainPaths,
    *,
    min_free_bytes: int | None,
) -> tuple[int, int]:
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


def _discover_legacy_27_partitions(
    lake_root: Path,
) -> list[tuple[Legacy27DatasetDef, str, Path]]:
    found: list[tuple[Legacy27DatasetDef, str, Path]] = []
    if not lake_root.is_dir():
        return found
    for entry in LEGACY_27_DATASETS:
        if entry.partitioned_by_year:
            ds_dir = (lake_root / entry.relative_template.format(year="0000")).parent
            if not ds_dir.is_dir():
                continue
            for path in sorted(ds_dir.glob("*.parquet")):
                stem = path.stem
                if len(stem) == _YEAR_PARTITION_LEN and stem.isdigit():
                    found.append((entry, stem, path))
        else:
            path = lake_root / entry.relative_template
            if path.is_file():
                found.append((entry, "all", path))
    return found


def _has_distinct_legacy_27_files(
    discovered: list[tuple[Legacy27DatasetDef, str, Path]],
) -> bool:
    return any(not entry.same_path_as_target for entry, _, _ in discovered)


def _all_canonical_34_files_valid(lake_root: Path) -> bool:
    if not lake_root.is_dir():
        return True
    for dataset_key, spec in LAKE_DATASET_SPECS.items():
        if spec.partitioned_by_year:
            ds_dir = spec.dataset_dir(lake_root)
            if not ds_dir.is_dir():
                continue
            files = sorted(
                p
                for p in ds_dir.glob("*.parquet")
                if len(p.stem) == _YEAR_PARTITION_LEN and p.stem.isdigit()
            )
        else:
            p = spec.partition_path(lake_root, "all")
            files = [p] if p.is_file() else []
        expected_schema = get_lake_schema(dataset_key)
        for path in files:
            actual_schema = pl.read_parquet_schema(path)
            if dict(actual_schema) != dict(expected_schema):
                return False
            raw_meta = pl.read_parquet_metadata(path)
            if validate_parquet_lineage_metadata(dataset_key, raw_meta):
                return False
    return True


def _catalog_has_legacy_or_orphan_rows(catalog_db: Path) -> bool:
    if not catalog_db.is_file():
        return False
    if _read_sqlite_user_version_opt(catalog_db) != TARGET_CATALOG_VERSION:
        return True
    canonical = set(LAKE_DATASET_SPECS)
    uri = f"{catalog_db.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=30.0)) as conn:
        for table in (
            "dataset_watermark",
            "lake_generation",
            "ingestion_run",
            "dq_anomaly",
            "historical_drift_log",
        ):
            rows = conn.execute(
                f"SELECT DISTINCT dataset_key FROM {table}"  # noqa: S608
            ).fetchall()
            if any(str(r[0]) not in canonical for r in rows):
                return True
        gen_pairs = conn.execute(
            "SELECT DISTINCT dataset_key, partition_key FROM lake_generation"
        ).fetchall()
        for ds_raw, part_raw in gen_pairs:
            ds = str(ds_raw)
            part = str(part_raw)
            spec = LAKE_DATASET_SPECS[ds]
            if (spec.partitioned_by_year and part == "all") or (
                not spec.partitioned_by_year
                and len(part) == _YEAR_PARTITION_LEN
                and part.isdigit()
            ):
                return True
    return False


def _is_already_migrated(
    paths: _DomainPaths,
    discovered: list[tuple[Legacy27DatasetDef, str, Path]],
) -> bool:
    ref_ok = (
        not paths.reference_db.is_file()
        or _read_sqlite_user_version_opt(paths.reference_db) == TARGET_REFERENCE_VERSION
    )
    ws_ok = (
        not paths.workstation_db.is_file()
        or _read_sqlite_user_version_opt(paths.workstation_db)
        == TARGET_WORKSTATION_VERSION
    )
    return (
        not _has_distinct_legacy_27_files(discovered)
        and _all_canonical_34_files_valid(paths.lake_root)
        and ref_ok
        and ws_ok
        and not _catalog_has_legacy_or_orphan_rows(paths.catalog_db)
        and not has_non_canonical_checkpoint_tokens(paths.checkpoint_path)
        and not collect_stale_lock_files(paths.locks_dir)
    )


def _create_online_pre_backup(
    paths: _DomainPaths,
    stamp: str,
) -> tuple[Path, dict[str, tuple[Path, str]]]:
    """Stage 2: SQLite Online Backup API + integrity_check + SHA-256 sidecars."""
    backup_dir = paths.backups_dir / f"g5_pre_migration_{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    backed_up: dict[str, tuple[Path, str]] = {}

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
        sha = _sha256_file(dst_path)
        sha_path = Path(f"{dst_path}.sha256")
        sha_path.write_text(f"{sha}  {dst_path.name}\n", encoding="utf-8")
        _fsync_file(dst_path)
        _fsync_file(sha_path)
        backed_up[db_name] = (dst_path, sha)

    return backup_dir, backed_up


@dataclass(slots=True)
class _SwapState:
    moved_old_lake_entries: list[str]
    moved_new_lake_entries: list[str]
    replaced_sqlite_dbs: list[str]
    checkpoint_replaced: bool
    checkpoint_existed: bool
    archived_lock_names: list[str]


def _restore_lake_entries(paths: _DomainPaths, swap_state: _SwapState) -> None:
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


def _restore_sqlite_and_aux(
    paths: _DomainPaths,
    swap_state: _SwapState,
    pre_backups: dict[str, tuple[Path, str]],
) -> None:
    db_targets = {
        "workstation": paths.workstation_db,
        "reference": paths.reference_db,
        "lake_catalog": paths.catalog_db,
    }
    sqlite_orig_dir = paths.backup_lake_dir / "sqlite_orig"
    for db_name in reversed(swap_state.replaced_sqlite_dbs):
        target_db = db_targets[db_name]
        _cleanup_sqlite_sidecars(target_db)
        orig_bak = sqlite_orig_dir / f"{db_name}.sqlite"
        if orig_bak.is_file():
            _atomic_copy_file(orig_bak, target_db)
        elif db_name in pre_backups:
            _atomic_copy_file(pre_backups[db_name][0], target_db)
        else:
            target_db.unlink(missing_ok=True)

    if swap_state.checkpoint_replaced:
        ckpt_bak = paths.backup_lake_dir / "catalog" / _BOOTSTRAP_CHECKPOINT_FILENAME
        if swap_state.checkpoint_existed and ckpt_bak.is_file():
            _atomic_copy_file(ckpt_bak, paths.checkpoint_path)
        elif not swap_state.checkpoint_existed:
            paths.checkpoint_path.unlink(missing_ok=True)

    locks_bak_dir = paths.backup_lake_dir / "locks"
    for lock_name in reversed(swap_state.archived_lock_names):
        src_lock = locks_bak_dir / lock_name
        if src_lock.is_file():
            paths.locks_dir.mkdir(parents=True, exist_ok=True)
            src_lock.replace(paths.locks_dir / lock_name)


def _rollback_all(
    paths: _DomainPaths,
    swap_state: _SwapState,
    pre_backups: dict[str, tuple[Path, str]],
    *,
    error_detail: str,
) -> None:
    """Stage 8 (failure): reverse swapped lake dirs, DBs, checkpoint & locks."""
    _restore_lake_entries(paths, swap_state)
    _restore_sqlite_and_aux(paths, swap_state, pre_backups)
    shutil.rmtree(paths.staging_lake_dir, ignore_errors=True)
    shutil.rmtree(paths.backup_lake_dir, ignore_errors=True)
    shutil.rmtree(paths.staging_db_dir, ignore_errors=True)

    _write_journal(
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


def _summarize_staged(
    staged: list[StagedPartition],
) -> tuple[DataArchitectureDatasetSummary, ...]:
    grouped: dict[str, list[StagedPartition]] = {}
    for sp in staged:
        grouped.setdefault(sp.dataset_key, []).append(sp)
    summaries: list[DataArchitectureDatasetSummary] = []
    for ds_key in sorted(grouped):
        parts = sorted(grouped[ds_key], key=lambda item: item.partition_key)
        summaries.append(
            DataArchitectureDatasetSummary(
                dataset_key=ds_key,
                source_dataset_key=parts[0].source_dataset_key,
                partitions_migrated=tuple(p.partition_key for p in parts),
                rows_written=sum(p.row_count for p in parts),
                checksums={p.partition_key: p.checksum_sha256 for p in parts},
            )
        )
    return tuple(summaries)


def _build_sqlite_plan(
    paths: _DomainPaths,
) -> tuple[SQLiteUpgradeSummary, ...]:
    ref_v = _read_sqlite_user_version_opt(paths.reference_db)
    cat_v = _read_sqlite_user_version_opt(paths.catalog_db)
    ws_v = _read_sqlite_user_version_opt(paths.workstation_db)
    return (
        SQLiteUpgradeSummary(
            db_name="reference",
            present=paths.reference_db.is_file(),
            version_before=ref_v,
            version_after=3 if paths.reference_db.is_file() else None,
            table_count_after=7 if paths.reference_db.is_file() else None,
        ),
        SQLiteUpgradeSummary(
            db_name="lake_catalog",
            present=paths.catalog_db.is_file(),
            version_before=cat_v,
            version_after=2 if paths.catalog_db.is_file() else None,
            table_count_after=6 if paths.catalog_db.is_file() else None,
        ),
        SQLiteUpgradeSummary(
            db_name="workstation",
            present=paths.workstation_db.is_file(),
            version_before=ws_v,
            version_after=7 if paths.workstation_db.is_file() else None,
            table_count_after=51 if paths.workstation_db.is_file() else None,
        ),
    )


def _maybe_inject_fault(fault_injector: FaultInjector | None, stage: str) -> None:
    if fault_injector is not None:
        fault_injector(stage)


@dataclass(frozen=True, slots=True)
class _StagedSwapBundle:
    staged_ref_db: Path
    staged_cat_db: Path
    staged_ws_db: Path
    ws_migrated: bool
    staged_ckpt: Path
    ckpt_updated: bool
    stale_locks: list[Path]


def _swap_lake_domain_entries(paths: _DomainPaths, swap_state: _SwapState) -> None:
    old_lake_bak = paths.backup_lake_dir / "lake_entries"
    old_lake_bak.mkdir(parents=True, exist_ok=True)
    reserved_names = {".writer.lock", _STAGING_LAKE_DIRNAME, _BACKUP_LAKE_DIRNAME}

    if paths.lake_root.is_dir():
        for child in sorted(paths.lake_root.iterdir(), key=lambda p: p.name):
            if child.name not in reserved_names:
                child.replace(old_lake_bak / child.name)
                swap_state.moved_old_lake_entries.append(child.name)

    if paths.staging_lake_dir.is_dir():
        for child in sorted(paths.staging_lake_dir.iterdir(), key=lambda p: p.name):
            child.replace(paths.lake_root / child.name)
            swap_state.moved_new_lake_entries.append(child.name)


def _perform_atomic_swap(
    paths: _DomainPaths,
    bundle: _StagedSwapBundle,
    swap_state: _SwapState,
) -> None:
    """Stage 6: lock-preserving domain swap inside ``lake/`` + atomic DB replacement."""
    _swap_lake_domain_entries(paths, swap_state)

    db_pairs: list[tuple[str, Path, Path]] = [
        ("reference", bundle.staged_ref_db, paths.reference_db),
        ("lake_catalog", bundle.staged_cat_db, paths.catalog_db),
    ]
    if bundle.ws_migrated and bundle.staged_ws_db.is_file():
        db_pairs.append(("workstation", bundle.staged_ws_db, paths.workstation_db))
    sqlite_orig_dir = paths.backup_lake_dir / "sqlite_orig"
    sqlite_orig_dir.mkdir(parents=True, exist_ok=True)
    for db_name, staged_db, target_db in db_pairs:
        if target_db.is_file():
            shutil.copy2(target_db, sqlite_orig_dir / f"{db_name}.sqlite")
        _cleanup_sqlite_sidecars(target_db)
        _atomic_copy_file(staged_db, target_db)
        swap_state.replaced_sqlite_dbs.append(db_name)

    if bundle.ckpt_updated and bundle.staged_ckpt.is_file():
        if paths.checkpoint_path.is_file():
            ckpt_bak = (
                paths.backup_lake_dir / "catalog" / _BOOTSTRAP_CHECKPOINT_FILENAME
            )
            ckpt_bak.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(paths.checkpoint_path, ckpt_bak)
        _atomic_copy_file(bundle.staged_ckpt, paths.checkpoint_path)
        swap_state.checkpoint_replaced = True

    if bundle.stale_locks:
        locks_bak_dir = paths.backup_lake_dir / "locks"
        locks_bak_dir.mkdir(parents=True, exist_ok=True)
        for lock_path in bundle.stale_locks:
            if lock_path.is_file():
                lock_path.replace(locks_bak_dir / lock_path.name)
                swap_state.archived_lock_names.append(lock_path.name)


def dry_run_data_architecture_migration(
    state_root: Path,
    *,
    lake_root: Path | None = None,
    min_free_bytes: int | None = None,
) -> DataArchitectureMigrationReport:
    """Inspect 27->34 table Parquet plan, 3-SQLite versions & locks read-only."""
    started = time.perf_counter()
    paths = _resolve_paths(state_root, lake_root=lake_root)

    with _acquire_exclusive_locks(paths):
        _check_incomplete_prior_migration(paths)
        free_bytes, required_bytes = _check_free_space(
            paths, min_free_bytes=min_free_bytes
        )
        discovered = _discover_legacy_27_partitions(paths.lake_root)
        sqlite_plan = _build_sqlite_plan(paths)
        if _is_already_migrated(paths, discovered):
            return DataArchitectureMigrationReport(
                status="NOOP_ALREADY_MIGRATED",
                state_root=str(paths.state_root),
                lake_root=str(paths.lake_root),
                free_bytes=free_bytes,
                required_free_bytes=required_bytes,
                source_files_found=0,
                target_files_written=0,
                total_rows_source=0,
                total_rows_target=0,
                datasets=(),
                sqlite_upgrades=sqlite_plan,
                reference_enrichment={},
                catalog_rows_updated={},
                checkpoint_updated=False,
                stale_locks_removed=0,
                doctor_ok=None,
                doctor_errors=(),
                backup_dir=None,
                duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
            )

        total_rows = 0
        grouped: dict[str, list[tuple[str, str, int]]] = {}
        for entry, part_key, src_path in discovered:
            row_cnt = int(pl.scan_parquet(src_path).select(pl.len()).collect().item())
            total_rows += row_cnt
            for target_key in entry.target_keys:
                grouped.setdefault(target_key, []).append(
                    (entry.old_key, part_key, row_cnt)
                )
        summaries = tuple(
            DataArchitectureDatasetSummary(
                dataset_key=ds_key,
                source_dataset_key=items[0][0],
                partitions_migrated=tuple(sorted(p for _, p, _ in items)),
                rows_written=sum(cnt for _, _, cnt in items),
                checksums={},
            )
            for ds_key, items in sorted(grouped.items())
        )
        stale_locks = collect_stale_lock_files(paths.locks_dir)
        return DataArchitectureMigrationReport(
            status="DRY_RUN",
            state_root=str(paths.state_root),
            lake_root=str(paths.lake_root),
            free_bytes=free_bytes,
            required_free_bytes=required_bytes,
            source_files_found=len(discovered),
            target_files_written=0,
            total_rows_source=total_rows,
            total_rows_target=total_rows,
            datasets=summaries,
            sqlite_upgrades=sqlite_plan,
            reference_enrichment={},
            catalog_rows_updated={},
            checkpoint_updated=has_non_canonical_checkpoint_tokens(
                paths.checkpoint_path
            ),
            stale_locks_removed=len(stale_locks),
            doctor_ok=None,
            doctor_errors=(),
            backup_dir=None,
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
        )


def _build_sqlite_upgrades_receipt(
    *,
    ref_v_before: int | None,
    cat_v_before: int | None,
    ws_v_before: int | None,
    ws_present: bool,
    ws_v_after: int | None,
    table_counts: dict[str, int],
    pre_backups: dict[str, tuple[Path, str]],
) -> tuple[SQLiteUpgradeSummary, ...]:
    def _bak(name: str) -> tuple[str | None, str | None]:
        if name not in pre_backups:
            return None, None
        return str(pre_backups[name][0]), pre_backups[name][1]

    ref_bak, ref_sha = _bak("reference")
    cat_bak, cat_sha = _bak("lake_catalog")
    ws_bak, ws_sha = _bak("workstation")
    return (
        SQLiteUpgradeSummary(
            db_name="reference",
            present=True,
            version_before=ref_v_before,
            version_after=TARGET_REFERENCE_VERSION,
            table_count_after=table_counts.get("reference"),
            backup_path=ref_bak,
            backup_sha256=ref_sha,
        ),
        SQLiteUpgradeSummary(
            db_name="lake_catalog",
            present=True,
            version_before=cat_v_before,
            version_after=TARGET_CATALOG_VERSION,
            table_count_after=table_counts.get("lake_catalog"),
            backup_path=cat_bak,
            backup_sha256=cat_sha,
        ),
        SQLiteUpgradeSummary(
            db_name="workstation",
            present=ws_present,
            version_before=ws_v_before,
            version_after=ws_v_after,
            table_count_after=table_counts.get("workstation"),
            backup_path=ws_bak,
            backup_sha256=ws_sha,
        ),
    )


def _prepare_staging_dirs(paths: _DomainPaths) -> None:
    for temp_dir in (
        paths.staging_lake_dir,
        paths.backup_lake_dir,
        paths.staging_db_dir,
    ):
        if temp_dir.exists():
            shutil.rmtree(temp_dir)
        temp_dir.mkdir(parents=True, exist_ok=True)


def execute_data_architecture_migration(
    state_root: Path,
    *,
    lake_root: Path | None = None,
    workstation_hooks: WorkstationMigrationHooks | None = None,
    min_free_bytes: int | None = None,
    fault_injector: FaultInjector | None = None,
) -> DataArchitectureMigrationReport:
    """Execute the 8-stage offline atomic zero-network Phase G5D migration."""
    started = time.perf_counter()
    paths = _resolve_paths(state_root, lake_root=lake_root)

    with _acquire_exclusive_locks(paths):
        _check_incomplete_prior_migration(paths)
        free_bytes, required_bytes = _check_free_space(
            paths, min_free_bytes=min_free_bytes
        )
        discovered = _discover_legacy_27_partitions(paths.lake_root)
        if _is_already_migrated(paths, discovered):
            return DataArchitectureMigrationReport(
                status="NOOP_ALREADY_MIGRATED",
                state_root=str(paths.state_root),
                lake_root=str(paths.lake_root),
                free_bytes=free_bytes,
                required_free_bytes=required_bytes,
                source_files_found=0,
                target_files_written=0,
                total_rows_source=0,
                total_rows_target=0,
                datasets=(),
                sqlite_upgrades=_build_sqlite_plan(paths),
                reference_enrichment={},
                catalog_rows_updated={},
                checkpoint_updated=False,
                stale_locks_removed=0,
                doctor_ok=True,
                doctor_errors=(),
                backup_dir=None,
                duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
            )

        ref_v_before = _read_sqlite_user_version_opt(paths.reference_db)
        cat_v_before = _read_sqlite_user_version_opt(paths.catalog_db)
        ws_v_before = _read_sqlite_user_version_opt(paths.workstation_db)
        ws_present = paths.workstation_db.is_file()

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        backup_dir, pre_backups = _create_online_pre_backup(paths, stamp)
        _write_journal(
            paths.journal_path,
            {
                "status": "in_progress",
                "started_at": datetime.now(UTC).isoformat(),
                "state_root": str(paths.state_root),
                "lake_root": str(paths.lake_root),
                "backup_dir": str(backup_dir),
                "sqlite_backups": {
                    k: {"path": str(p), "sha256": sha}
                    for k, (p, sha) in pre_backups.items()
                },
            },
        )
        _prepare_staging_dirs(paths)
        swap_state = _SwapState(
            moved_old_lake_entries=[],
            moved_new_lake_entries=[],
            replaced_sqlite_dbs=[],
            checkpoint_replaced=False,
            checkpoint_existed=paths.checkpoint_path.is_file(),
            archived_lock_names=[],
        )

        try:
            _maybe_inject_fault(fault_injector, "after_pre_backup")
            staged_ref_db = paths.staging_db_dir / "reference.sqlite"
            staged_ref_store, ref_enrichment = stage_reference_v3(
                state_root=paths.state_root,
                source_ref_db=paths.reference_db,
                staged_ref_db=staged_ref_db,
                discovered=discovered,
            )
            _maybe_inject_fault(fault_injector, "after_reference_staging")

            staged_parts, total_src_rows, total_tgt_rows = (
                stage_all_34_parquet_transforms(
                    discovered,
                    ref_store=staged_ref_store,
                    staging_root=paths.staging_lake_dir,
                    lake_root=paths.lake_root,
                )
            )
            _maybe_inject_fault(fault_injector, "after_parquet_staging")

            staged_cat_db = paths.staging_db_dir / "lake_catalog.sqlite"
            catalog_counts = stage_catalog_v2(
                source_catalog_db=paths.catalog_db,
                staged_catalog_db=staged_cat_db,
                staged_partitions=staged_parts,
                fault_injector=fault_injector,
            )
            staged_ws_db = paths.staging_db_dir / "workstation.sqlite"
            ws_migrated, _, ws_v_after = stage_workstation_v7(
                source_ws_db=paths.workstation_db,
                staged_ws_db=staged_ws_db,
                hooks=workstation_hooks,
            )
            staged_ckpt = paths.staging_db_dir / _BOOTSTRAP_CHECKPOINT_FILENAME
            ckpt_updated = stage_bootstrap_checkpoint(
                source_checkpoint=paths.checkpoint_path,
                staged_checkpoint=staged_ckpt,
                staged_partitions=staged_parts,
            )
            _maybe_inject_fault(fault_injector, "after_sqlite_staging")

            _perform_atomic_swap(
                paths,
                _StagedSwapBundle(
                    staged_ref_db=staged_ref_db,
                    staged_cat_db=staged_cat_db,
                    staged_ws_db=staged_ws_db,
                    ws_migrated=ws_migrated,
                    staged_ckpt=staged_ckpt,
                    ckpt_updated=ckpt_updated,
                    stale_locks=collect_stale_lock_files(paths.locks_dir),
                ),
                swap_state,
            )
            _maybe_inject_fault(fault_injector, "after_atomic_swap")
            _maybe_inject_fault(fault_injector, "before_doctor")

            doctor_report, table_counts, verify_errors = verify_migrated_architecture(
                state_root=paths.state_root,
                lake_root=paths.lake_root,
                workstation_present=ws_present,
            )
            if verify_errors or not doctor_report.ok:
                msg = (
                    "Inline verification failed after G5D migration: "
                    f"{list(verify_errors)}"
                )
                raise DataArchitectureMigrationError(msg)

            _maybe_inject_fault(fault_injector, "after_doctor_before_commit")
            if ws_present and workstation_hooks is not None:
                workstation_hooks.record_marker(
                    paths.workstation_db, G5_MAINTENANCE_MARKER_KEY
                )

            for temp_dir in (
                paths.staging_lake_dir,
                paths.backup_lake_dir,
                paths.staging_db_dir,
            ):
                shutil.rmtree(temp_dir, ignore_errors=True)
            _write_journal(
                paths.journal_path,
                {
                    "status": "committed",
                    "completed_at": datetime.now(UTC).isoformat(),
                    "backup_dir": str(backup_dir),
                    "source_files_found": len(discovered),
                    "target_files_written": len(staged_parts),
                    "stale_locks_removed": len(swap_state.archived_lock_names),
                    "doctor_ok": True,
                },
            )
        except Exception as exc:
            _rollback_all(
                paths,
                swap_state,
                pre_backups,
                error_detail=f"{type(exc).__name__}: {exc}",
            )
            if isinstance(exc, DataArchitectureMigrationError):
                raise
            msg = f"Data architecture migration failed and rolled back cleanly: {exc}"
            raise DataArchitectureMigrationError(msg) from exc

        return DataArchitectureMigrationReport(
            status="MIGRATED",
            state_root=str(paths.state_root),
            lake_root=str(paths.lake_root),
            free_bytes=free_bytes,
            required_free_bytes=required_bytes,
            source_files_found=len(discovered),
            target_files_written=len(staged_parts),
            total_rows_source=total_src_rows,
            total_rows_target=total_tgt_rows,
            datasets=_summarize_staged(staged_parts),
            sqlite_upgrades=_build_sqlite_upgrades_receipt(
                ref_v_before=ref_v_before,
                cat_v_before=cat_v_before,
                ws_v_before=ws_v_before,
                ws_present=ws_present,
                ws_v_after=ws_v_after,
                table_counts=table_counts,
                pre_backups=pre_backups,
            ),
            reference_enrichment=ref_enrichment,
            catalog_rows_updated=catalog_counts,
            checkpoint_updated=ckpt_updated,
            stale_locks_removed=len(swap_state.archived_lock_names),
            doctor_ok=True,
            doctor_errors=(),
            backup_dir=str(backup_dir),
            duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
        )
