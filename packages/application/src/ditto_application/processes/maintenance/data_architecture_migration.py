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
6. ``AtomicSwapDirectories`` — journaled, volume-local, lock-preserving swap
7. ``InlineDoctorVerification`` — full 8-check ``DataLakeDoctor``, PK audit,
   watermark completeness & 3-SQLite STRICT audit
8. ``Committed / AutomaticRollback`` — maintenance marker or byte-for-byte rollback
"""

from __future__ import annotations

import shutil
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
from ditto_data.catalog.lake_catalog_store import CATALOG_TABLE_NAMES
from ditto_data.lake.contracts import validate_parquet_lineage_metadata
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.schemas import get_lake_schema
from ditto_data.reference.store import REFERENCE_TABLE_NAMES

from ditto_application.processes.maintenance._catalog_and_verify import (
    EXPECTED_WORKSTATION_V7_TABLE_COUNT,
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
from ditto_application.processes.maintenance._migration_contracts import (
    ALL_LEGACY_PRIMARY_MAP,
    DEFAULT_MIN_FREE_BYTES,
    G5_MAINTENANCE_MARKER_KEY,
    LEGACY_27_DATASETS,
    YEAR_PARTITION_LEN,
    DataArchitectureDatasetSummary,
    DataArchitectureMigrationError,
    DataArchitectureMigrationLockError,
    DataArchitectureMigrationReport,
    DataArchitectureMigrationSpaceError,
    DiscoveredPartition,
    DomainPaths,
    FaultInjector,
    MigrationStatus,
    SqliteBackupReceipt,
    SQLiteUpgradeSummary,
    StagedPartition,
    SwapState,
    WorkstationMigrationHooks,
    is_orphan_partition_key,
    read_sqlite_user_version_opt,
)
from ditto_application.processes.maintenance._parquet_transforms import (
    stage_all_34_parquet_transforms,
)
from ditto_application.processes.maintenance._reference_staging import (
    stage_reference_v3,
)
from ditto_application.processes.maintenance._swap_and_rollback import (
    BOOTSTRAP_CHECKPOINT_FILENAME,
    StagedSwapBundle,
    acquire_exclusive_locks,
    check_free_space,
    check_incomplete_prior_migration,
    create_online_pre_backup,
    perform_atomic_swap,
    prepare_staging_dirs,
    resolve_domain_paths,
    rollback_all,
    write_journal,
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

_SAME_PATH_CANONICAL_KEYS: frozenset[str] = frozenset(
    entry.old_key for entry in LEGACY_27_DATASETS if entry.same_path_as_target
)


def _discover_legacy_27_partitions(lake_root: Path) -> list[DiscoveredPartition]:
    found: list[DiscoveredPartition] = []
    if not lake_root.is_dir():
        return found
    for entry in LEGACY_27_DATASETS:
        if entry.partitioned_by_year:
            ds_dir = (lake_root / entry.relative_template.format(year="0000")).parent
            if not ds_dir.is_dir():
                continue
            for path in sorted(ds_dir.glob("*.parquet")):
                stem = path.stem
                if len(stem) == YEAR_PARTITION_LEN and stem.isdigit():
                    found.append(DiscoveredPartition(entry, stem, path))
        else:
            path = lake_root / entry.relative_template
            if path.is_file():
                found.append(DiscoveredPartition(entry, "all", path))
    return found


def _list_canonical_datasets_on_disk(lake_root: Path) -> set[str]:
    present: set[str] = set()
    if not lake_root.is_dir():
        return present
    for dataset_key, spec in LAKE_DATASET_SPECS.items():
        if spec.partitioned_by_year:
            ds_dir = spec.dataset_dir(lake_root)
            if ds_dir.is_dir() and any(
                len(p.stem) == YEAR_PARTITION_LEN and p.stem.isdigit()
                for p in ds_dir.glob("*.parquet")
            ):
                present.add(dataset_key)
        elif spec.partition_path(lake_root, "all").is_file():
            present.add(dataset_key)
    return present


def _has_distinct_legacy_27_files(discovered: list[DiscoveredPartition]) -> bool:
    return any(not item.entry.same_path_as_target for item in discovered)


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
                if len(p.stem) == YEAR_PARTITION_LEN and p.stem.isdigit()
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
    if read_sqlite_user_version_opt(catalog_db) != TARGET_CATALOG_VERSION:
        return True
    canonical = set(LAKE_DATASET_SPECS)
    legacy_keys = set(ALL_LEGACY_PRIMARY_MAP)
    with closing(sqlite3.connect(str(catalog_db), timeout=30.0)) as conn:
        conn.execute("PRAGMA query_only = ON")
        for table in ("dataset_watermark", "lake_generation"):
            rows = conn.execute(
                f"SELECT DISTINCT dataset_key FROM {table}"  # noqa: S608
            ).fetchall()
            if any(str(r[0]) not in canonical for r in rows):
                return True
        # History tables may hold operational keys ('eod_signal', 'instrument_master');
        # only known retired/legacy lake dataset keys indicate pending migration.
        for table in ("ingestion_run", "dq_anomaly", "historical_drift_log"):
            rows = conn.execute(
                f"SELECT DISTINCT dataset_key FROM {table}"  # noqa: S608
            ).fetchall()
            if any(str(r[0]) in legacy_keys for r in rows):
                return True
        gen_pairs = conn.execute(
            "SELECT DISTINCT dataset_key, partition_key FROM lake_generation"
        ).fetchall()
        for ds_raw, part_raw in gen_pairs:
            if is_orphan_partition_key(str(ds_raw), str(part_raw)):
                return True
    return False


def _is_already_migrated(
    paths: DomainPaths,
    discovered: list[DiscoveredPartition],
) -> bool:
    ref_ok = (
        not paths.reference_db.is_file()
        or read_sqlite_user_version_opt(paths.reference_db) == TARGET_REFERENCE_VERSION
    )
    ws_ok = (
        not paths.workstation_db.is_file()
        or read_sqlite_user_version_opt(paths.workstation_db)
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


def _classify_lake_migration_mode(
    lake_root: Path,
    discovered: list[DiscoveredPartition],
) -> tuple[bool, set[str]]:
    """
    Determine whether Parquet lake directories should be transformed and swapped.

    - Legacy 27-table lake (no canonical non-same-path 34-table datasets) -> swap=True.
    - Already-canonical 34-table lake (mixed state with pending SQLite/checkpoint/locks)
      -> swap=False so existing 34 canonical Parquet datasets are preserved intact.
    - Simultaneous coexistence of legacy-only AND canonical non-same-path files ->
      fail closed to prevent silent data loss.
    """
    has_legacy_only = _has_distinct_legacy_27_files(discovered)
    canonical_present = _list_canonical_datasets_on_disk(lake_root)
    canonical_distinct = canonical_present - _SAME_PATH_CANONICAL_KEYS

    if has_legacy_only and canonical_distinct:
        msg = (
            "Mixed legacy 27-table and canonical 34-table Parquet directories "
            f"detected in {lake_root} (canonical={sorted(canonical_distinct)[:5]}). "
            "Refusing to run destructive swap; reconcile lake layout first."
        )
        raise DataArchitectureMigrationError(msg)

    if not has_legacy_only and canonical_distinct:
        if not _all_canonical_34_files_valid(lake_root):
            msg = (
                f"Lake {lake_root} already uses 34-table layout but failed canonical "
                "schema/lineage validation; run DataLakeDoctor before retrying."
            )
            raise DataArchitectureMigrationError(msg)
        return False, canonical_present

    return bool(discovered), canonical_present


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


def _build_sqlite_plan(paths: DomainPaths) -> tuple[SQLiteUpgradeSummary, ...]:
    ref_v = read_sqlite_user_version_opt(paths.reference_db)
    cat_v = read_sqlite_user_version_opt(paths.catalog_db)
    ws_v = read_sqlite_user_version_opt(paths.workstation_db)
    return (
        SQLiteUpgradeSummary(
            db_name="reference",
            present=paths.reference_db.is_file(),
            version_before=ref_v,
            version_after=TARGET_REFERENCE_VERSION
            if paths.reference_db.is_file()
            else None,
            table_count_after=len(REFERENCE_TABLE_NAMES)
            if paths.reference_db.is_file()
            else None,
        ),
        SQLiteUpgradeSummary(
            db_name="lake_catalog",
            present=paths.catalog_db.is_file(),
            version_before=cat_v,
            version_after=TARGET_CATALOG_VERSION
            if paths.catalog_db.is_file()
            else None,
            table_count_after=len(CATALOG_TABLE_NAMES)
            if paths.catalog_db.is_file()
            else None,
        ),
        SQLiteUpgradeSummary(
            db_name="workstation",
            present=paths.workstation_db.is_file(),
            version_before=ws_v,
            version_after=TARGET_WORKSTATION_VERSION
            if paths.workstation_db.is_file()
            else None,
            table_count_after=EXPECTED_WORKSTATION_V7_TABLE_COUNT
            if paths.workstation_db.is_file()
            else None,
        ),
    )


def _build_sqlite_upgrades_receipt(
    *,
    ref_v_before: int | None,
    cat_v_before: int | None,
    ws_v_before: int | None,
    ws_present: bool,
    ws_v_after: int | None,
    table_counts: dict[str, int],
    pre_backups: dict[str, SqliteBackupReceipt],
) -> tuple[SQLiteUpgradeSummary, ...]:
    def _bak(name: str) -> tuple[str | None, str | None]:
        receipt = pre_backups.get(name)
        return (
            (str(receipt.path), receipt.sha256) if receipt is not None else (None, None)
        )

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


def _finalize_committed_migration(
    paths: DomainPaths,
    *,
    backup_dir: Path,
    lake_inputs_count: int,
    staged_parts_count: int,
    stale_locks_count: int,
) -> None:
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
            "status": "committed",
            "completed_at": datetime.now(UTC).isoformat(),
            "backup_dir": str(backup_dir),
            "source_files_found": lake_inputs_count,
            "target_files_written": staged_parts_count,
            "stale_locks_removed": stale_locks_count,
            "doctor_ok": True,
        },
    )


def _record_swap_plan_journal(
    paths: DomainPaths,
    journal_base: dict[str, object],
    *,
    swap_lake: bool,
    staged_parts: list[StagedPartition],
    ws_migrated: bool,
    ckpt_updated: bool,
    stale_locks: list[Path],
) -> None:
    write_journal(
        paths.journal_path,
        {
            **journal_base,
            "stage": "swapping",
            "swap_plan": {
                "swap_lake": swap_lake,
                "staged_datasets": sorted({sp.dataset_key for sp in staged_parts}),
                "sqlite_dbs": [
                    db
                    for db, active in (
                        ("reference", True),
                        ("lake_catalog", True),
                        ("workstation", ws_migrated),
                    )
                    if active
                ],
                "checkpoint_updated": ckpt_updated,
                "stale_locks": [p.name for p in stale_locks],
            },
        },
    )


def _build_noop_report(
    paths: DomainPaths,
    *,
    free_bytes: int,
    required_bytes: int,
    started: float,
    doctor_ok: bool | None,
) -> DataArchitectureMigrationReport:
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
        doctor_ok=doctor_ok,
        doctor_errors=(),
        backup_dir=None,
        duration_ms=round((time.perf_counter() - started) * 1000.0, 2),
    )


def _build_initial_journal(
    paths: DomainPaths,
    backup_dir: Path,
    pre_backups: dict[str, SqliteBackupReceipt],
) -> dict[str, object]:
    return {
        "status": "in_progress",
        "stage": "staged_backup",
        "started_at": datetime.now(UTC).isoformat(),
        "state_root": str(paths.state_root),
        "lake_root": str(paths.lake_root),
        "backup_dir": str(backup_dir),
        "sqlite_backups": {
            k: {"path": str(rec.path), "sha256": rec.sha256}
            for k, rec in pre_backups.items()
        },
    }


def _assert_verified_architecture(
    paths: DomainPaths,
    *,
    ws_present: bool,
    expected_datasets: set[str],
) -> dict[str, int]:
    doctor_report, table_counts, verify_errors = verify_migrated_architecture(
        state_root=paths.state_root,
        lake_root=paths.lake_root,
        workstation_present=ws_present,
        expected_datasets=expected_datasets,
    )
    if verify_errors or not doctor_report.ok:
        msg = f"Inline verification failed after G5D migration: {list(verify_errors)}"
        raise DataArchitectureMigrationError(msg)
    return table_counts


def _maybe_inject_fault(fault_injector: FaultInjector | None, stage: str) -> None:
    if fault_injector is not None:
        fault_injector(stage)


def dry_run_data_architecture_migration(
    state_root: Path,
    *,
    lake_root: Path | None = None,
    min_free_bytes: int | None = None,
) -> DataArchitectureMigrationReport:
    """Inspect 27->34 table Parquet plan, 3-SQLite versions & locks read-only."""
    started = time.perf_counter()
    paths = resolve_domain_paths(state_root, lake_root=lake_root)

    with acquire_exclusive_locks(paths, create_locks=False):
        check_incomplete_prior_migration(paths)
        free_bytes, required_bytes = check_free_space(
            paths, min_free_bytes=min_free_bytes
        )
        discovered = _discover_legacy_27_partitions(paths.lake_root)
        sqlite_plan = _build_sqlite_plan(paths)
        if _is_already_migrated(paths, discovered):
            return _build_noop_report(
                paths,
                free_bytes=free_bytes,
                required_bytes=required_bytes,
                started=started,
                doctor_ok=None,
            )

        swap_lake, _ = _classify_lake_migration_mode(paths.lake_root, discovered)
        plan_items = discovered if swap_lake else []
        total_rows = 0
        grouped: dict[str, list[tuple[str, str, int]]] = {}
        for item in plan_items:
            row_cnt = int(pl.scan_parquet(item.path).select(pl.len()).collect().item())
            total_rows += row_cnt
            for target_key in item.entry.target_keys:
                grouped.setdefault(target_key, []).append(
                    (item.entry.old_key, item.partition_key, row_cnt)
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
            source_files_found=len(plan_items),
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
    paths = resolve_domain_paths(state_root, lake_root=lake_root)

    with acquire_exclusive_locks(paths, create_locks=True):
        check_incomplete_prior_migration(paths)
        free_bytes, required_bytes = check_free_space(
            paths, min_free_bytes=min_free_bytes
        )
        discovered = _discover_legacy_27_partitions(paths.lake_root)
        if _is_already_migrated(paths, discovered):
            return _build_noop_report(
                paths,
                free_bytes=free_bytes,
                required_bytes=required_bytes,
                started=started,
                doctor_ok=True,
            )

        swap_lake, pre_canonical_datasets = _classify_lake_migration_mode(
            paths.lake_root, discovered
        )
        lake_inputs = discovered if swap_lake else []
        versions_before = (
            read_sqlite_user_version_opt(paths.reference_db),
            read_sqlite_user_version_opt(paths.catalog_db),
            read_sqlite_user_version_opt(paths.workstation_db),
        )
        ws_present = paths.workstation_db.is_file()

        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        backup_dir, pre_backups = create_online_pre_backup(paths, stamp)
        journal_base = _build_initial_journal(paths, backup_dir, pre_backups)
        write_journal(paths.journal_path, journal_base)
        prepare_staging_dirs(paths)
        swap_state = SwapState(checkpoint_existed=paths.checkpoint_path.is_file())

        try:
            _maybe_inject_fault(fault_injector, "after_pre_backup")
            staged_ref_db = paths.staging_db_dir / "reference.sqlite"
            staged_ref_store, ref_enrichment = stage_reference_v3(
                state_root=paths.state_root,
                source_ref_db=paths.reference_db,
                staged_ref_db=staged_ref_db,
                discovered=lake_inputs,
            )
            _maybe_inject_fault(fault_injector, "after_reference_staging")

            staged_parts, total_src_rows, total_tgt_rows = (
                stage_all_34_parquet_transforms(
                    lake_inputs,
                    ref_store=staged_ref_store,
                    staging_root=paths.staging_lake_dir,
                    lake_root=paths.lake_root,
                )
                if swap_lake
                else ([], 0, 0)
            )
            _maybe_inject_fault(fault_injector, "after_parquet_staging")

            staged_cat_db = paths.staging_db_dir / "lake_catalog.sqlite"
            staged_ws_db = paths.staging_db_dir / "workstation.sqlite"
            staged_ckpt = paths.staging_db_dir / BOOTSTRAP_CHECKPOINT_FILENAME
            catalog_counts = stage_catalog_v2(
                source_catalog_db=paths.catalog_db,
                staged_catalog_db=staged_cat_db,
                staged_partitions=staged_parts,
                fault_injector=fault_injector,
            )
            ws_migrated, _, ws_v_after = stage_workstation_v7(
                source_ws_db=paths.workstation_db,
                staged_ws_db=staged_ws_db,
                hooks=workstation_hooks,
            )
            ckpt_updated = stage_bootstrap_checkpoint(
                source_checkpoint=paths.checkpoint_path,
                staged_checkpoint=staged_ckpt,
                staged_partitions=staged_parts,
            )
            _maybe_inject_fault(fault_injector, "after_sqlite_staging")

            stale_locks = collect_stale_lock_files(paths.locks_dir)
            _record_swap_plan_journal(
                paths,
                journal_base,
                swap_lake=swap_lake,
                staged_parts=staged_parts,
                ws_migrated=ws_migrated,
                ckpt_updated=ckpt_updated,
                stale_locks=stale_locks,
            )

            perform_atomic_swap(
                paths,
                StagedSwapBundle(
                    swap_lake=swap_lake,
                    staged_ref_db=staged_ref_db,
                    staged_cat_db=staged_cat_db,
                    staged_ws_db=staged_ws_db,
                    ws_migrated=ws_migrated,
                    staged_ckpt=staged_ckpt,
                    ckpt_updated=ckpt_updated,
                    stale_locks=stale_locks,
                ),
                swap_state,
            )
            _maybe_inject_fault(fault_injector, "after_atomic_swap")
            _maybe_inject_fault(fault_injector, "before_doctor")

            table_counts = _assert_verified_architecture(
                paths,
                ws_present=ws_present,
                expected_datasets=(
                    {sp.dataset_key for sp in staged_parts}
                    if swap_lake
                    else pre_canonical_datasets
                ),
            )

            _maybe_inject_fault(fault_injector, "after_doctor_before_commit")
            if ws_present and workstation_hooks is not None:
                workstation_hooks.record_marker(
                    paths.workstation_db, G5_MAINTENANCE_MARKER_KEY
                )

            _finalize_committed_migration(
                paths,
                backup_dir=backup_dir,
                lake_inputs_count=len(lake_inputs),
                staged_parts_count=len(staged_parts),
                stale_locks_count=len(swap_state.archived_lock_names),
            )
        except Exception as exc:
            rollback_all(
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
            source_files_found=len(lake_inputs),
            target_files_written=len(staged_parts),
            total_rows_source=total_src_rows,
            total_rows_target=total_tgt_rows,
            datasets=_summarize_staged(staged_parts),
            sqlite_upgrades=_build_sqlite_upgrades_receipt(
                ref_v_before=versions_before[0],
                cat_v_before=versions_before[1],
                ws_v_before=versions_before[2],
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
