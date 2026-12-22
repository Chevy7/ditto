"""
Stop-window migration from legacy 3-DB layout to ADR 0024 five-domain layout.

Migrates a stopped Ditto workstation state root from:
  - ``trading/trading.sqlite``
  - ``state/ditto.sqlite``
  - ``metadata/metadata.sqlite`` (filtering out retired v1 zombie tables)
  - ``state/attachments/``, ``state/*.json``
into the ADR 0024 five-domain layout:
  - ``workstation/workstation.sqlite`` + ``workstation/attachments/``
  - ``reference/reference.sqlite``
  - ``catalog/lake_catalog.sqlite`` + ``catalog/bootstrap_v2_checkpoint.json``
  - ``runtime/scheduler_state.json``, ``runtime/fallback_source_state.json``

Legacy directories (``trading/``, ``state/``, ``metadata/``) are left completely
untouched as a read-only rollback snapshot.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from ditto_data.catalog.lake_catalog_store import (
    CATALOG_TABLE_NAMES,
    lake_catalog_migrations,
)
from ditto_data.reference.store import (
    REFERENCE_TABLE_NAMES,
    reference_store_migrations,
)
from ditto_platform.foundation import SQLiteMigration, SQLitePool, run_sqlite_migrations

from ditto_apps.errors import AppsError
from ditto_apps.registry.infra.workstation_storage import (
    WORKSTATION_SQLITE_MIGRATIONS,
    record_workstation_maintenance_marker,
)

_LEGACY_USER_BACKFILL_MARKER: Final[str] = "legacy_user_backfill_v1"

__all__ = [
    "DITTO_TO_WORKSTATION_TABLES",
    "StorageMigrationError",
    "StorageMigrationLockError",
    "StorageMigrationReport",
    "StorageMigrationTargetExistsError",
    "dry_run_storage_migration_v2",
    "execute_storage_migration_v2",
    "migrate_workstation_db_to_v7",
    "record_workstation_maintenance_marker_on_path",
]

DITTO_TO_WORKSTATION_TABLES: Final[tuple[str, ...]] = (
    "alert_preferences",
    "strategy_trial_counter",
    "signal_vetoes",
    "custom_factors",
    "external_alpha_signals",
)

_AUXILIARY_FILE_MAP: Final[tuple[tuple[str, str], ...]] = (
    ("state/bootstrap_v2_checkpoint.json", "catalog/bootstrap_v2_checkpoint.json"),
    ("state/scheduler_state.json", "runtime/scheduler_state.json"),
    ("state/fallback_source_state.json", "runtime/fallback_source_state.json"),
    ("state/trial_dedup_keys.json", "workstation/trial_dedup_keys.json"),
)
_COPY_BATCH_SIZE: Final[int] = 2000
_INTERNAL_WORKSTATION_TABLES: Final[frozenset[str]] = frozenset(
    {"workstation_maintenance_markers", "workstation_maintenance_marker"}
)
_LEGACY_REFERENCE_TABLES: Final[tuple[str, ...]] = (
    "instrument_master",
    "instrument_alias",
    "trading_calendar",
)
_LEGACY_REFERENCE_RENAMES: Final[dict[str, str]] = {
    "instrument_master": "instrument",
}
_LEGACY_CATALOG_TABLES: Final[tuple[str, ...]] = (
    "lake_generations",
    "dataset_watermarks",
    "ingestion_runs",
    "dq_anomalies",
    "historical_drift_log",
    "alert_dispatch_log",
)
_LEGACY_CATALOG_RENAMES: Final[dict[str, str]] = {
    "lake_generations": "lake_generation",
    "dataset_watermarks": "dataset_watermark",
    "ingestion_runs": "ingestion_run",
    "dq_anomalies": "dq_anomaly",
}


class StorageMigrationError(AppsError):
    """Base error for ADR 0024 stop-window storage migration."""


class StorageMigrationLockError(StorageMigrationError):
    """Raised when an active server, scheduler wave, or SQLite writer lock exists."""


class StorageMigrationTargetExistsError(StorageMigrationError):
    """Raised when any target ADR 0024 SQLite database already exists."""


@dataclass(frozen=True, slots=True)
class StorageMigrationReport:
    """Structured inventory / execution receipt for ``migrate-storage-v2``."""

    mode: str
    state_root: str
    legacy_sources_bytes: dict[str, int]
    target_dbs_bytes: dict[str, int]
    workstation_tables_rows: dict[str, int]
    reference_tables_rows: dict[str, int]
    catalog_tables_rows: dict[str, int]
    skipped_legacy_metadata_tables: dict[str, int]
    auxiliary_files: tuple[str, ...]
    attachment_files_copied: int
    existing_targets: tuple[str, ...] = ()
    legacy_preserved: bool = True

    def to_dict(self) -> dict[str, object]:
        """Serialize report to a JSON-ready dictionary."""
        return {
            "mode": self.mode,
            "state_root": self.state_root,
            "legacy_sources_bytes": dict(self.legacy_sources_bytes),
            "target_dbs_bytes": dict(self.target_dbs_bytes),
            "workstation_tables_rows": dict(self.workstation_tables_rows),
            "reference_tables_rows": dict(self.reference_tables_rows),
            "catalog_tables_rows": dict(self.catalog_tables_rows),
            "skipped_legacy_metadata_tables": dict(self.skipped_legacy_metadata_tables),
            "skipped_legacy_metadata_total_rows": sum(
                self.skipped_legacy_metadata_tables.values()
            ),
            "auxiliary_files": list(self.auxiliary_files),
            "attachment_files_copied": self.attachment_files_copied,
            "existing_targets": list(self.existing_targets),
            "legacy_preserved": self.legacy_preserved,
        }


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _sqlite_size_with_sidecars(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = path.with_name(f"{path.name}{suffix}")
        try:
            total += candidate.stat().st_size
        except OSError:
            continue
    return total


def _open_readonly(path: Path) -> sqlite3.Connection:
    resolved = path.expanduser().resolve(strict=True)
    conn = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _list_tables(conn: sqlite3.Connection) -> set[str]:
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _table_columns(conn: sqlite3.Connection, table_name: str) -> list[str]:
    quoted = _quote_ident(table_name)
    return [str(row[1]) for row in conn.execute(f"PRAGMA table_info({quoted})")]


def _table_pk_columns(conn: sqlite3.Connection, table_name: str) -> list[str]:
    quoted = _quote_ident(table_name)
    pk_entries = [
        (int(row[5]), str(row[1]))
        for row in conn.execute(f"PRAGMA table_info({quoted})")
        if int(row[5]) > 0
    ]
    pk_entries.sort(key=lambda item: item[0])
    return [col for _, col in pk_entries]


def _count_rows(conn: sqlite3.Connection, table_name: str) -> int:
    quoted = _quote_ident(table_name)
    # Table names originate in sqlite_master and are identifier-escaped above.
    row = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()  # noqa: S608
    return int(row[0]) if row is not None else 0


def _canonical_workstation_tables() -> frozenset[str]:
    pool = SQLitePool(":memory:")
    try:
        run_sqlite_migrations(pool.get_connection(), WORKSTATION_SQLITE_MIGRATIONS[:5])
        return (
            frozenset(_list_tables(pool.get_connection()))
            - _INTERNAL_WORKSTATION_TABLES
        )
    finally:
        pool.close_all()


def _acquire_exclusive_flock(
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
        raise StorageMigrationLockError(
            f"Unable to open runtime lock {resolved}: {exc}"
        ) from exc
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(fd)
        raise StorageMigrationLockError(
            f"Active lock detected at {resolved}; stop Ditto server/scheduler "
            "before running migrate-storage-v2"
        ) from exc
    except OSError as exc:
        os.close(fd)
        raise StorageMigrationLockError(f"Unable to lock {resolved}: {exc}") from exc

    def _release(file_desc: int = fd) -> None:
        try:
            fcntl.flock(file_desc, fcntl.LOCK_UN)
        finally:
            os.close(file_desc)

    stack.callback(_release)
    locked_paths.add(resolved)


@contextmanager
def _hold_migration_locks(
    state_root: Path,
    legacy_dbs: tuple[Path, ...],
) -> Generator[None]:
    """Acquire and hold server, backup, restore, lake, and wave locks end-to-end."""
    with ExitStack() as stack:
        locked_paths: set[Path] = set()
        for path in (
            state_root / "backups" / "workstation_restore.lock",
            state_root / "backups" / "workstation_backup.lock",
            state_root / "runtime" / ".server.lock",
            state_root / "lake" / ".writer.lock",
        ):
            _acquire_exclusive_flock(
                stack,
                path,
                create=True,
                locked_paths=locked_paths,
            )

        optional_locks: list[Path] = [state_root / "state" / ".server.lock"]
        for directory in (state_root / "runtime", state_root / "state"):
            if directory.is_dir():
                optional_locks.extend(sorted(directory.glob("wave_*.lock")))
        for candidate in optional_locks:
            _acquire_exclusive_flock(
                stack,
                candidate,
                create=False,
                locked_paths=locked_paths,
            )

        for db_path in legacy_dbs:
            if not db_path.exists():
                continue
            conn = sqlite3.connect(str(db_path), timeout=0.0, isolation_level=None)
            try:
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    conn.execute("ROLLBACK")
                except sqlite3.OperationalError as exc:
                    raise StorageMigrationLockError(
                        f"Active SQLite writer lock detected on {db_path}: {exc}"
                    ) from exc
            finally:
                conn.close()

        yield


def _online_backup_sqlite(source: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(_open_readonly(source)) as src,
        closing(sqlite3.connect(str(dest))) as dst,
    ):
        src.backup(dst)


def _load_existing_pk_filter(
    src_conn: sqlite3.Connection,
    dst_conn: sqlite3.Connection,
    table_name: str,
    common_cols: list[str],
    *,
    source_label: str,
) -> tuple[set[tuple[object, ...]], tuple[int, ...]]:
    pk_cols = _table_pk_columns(dst_conn, table_name)
    if not pk_cols or not all(col in common_cols for col in pk_cols):
        if _count_rows(src_conn, table_name) > 0:
            raise StorageMigrationError(
                f"Cannot merge overlapping non-keyed table {source_label}.{table_name}"
            )
        return set(), ()
    quoted_table = _quote_ident(table_name)
    quoted_pks = ", ".join(_quote_ident(col) for col in pk_cols)
    # Table and PK column names originate in sqlite_master / PRAGMA table_info.
    existing_pks = {
        tuple(row)
        for row in dst_conn.execute(
            f"SELECT {quoted_pks} FROM {quoted_table}"  # noqa: S608
        )
    }
    pk_indices = tuple(common_cols.index(col) for col in pk_cols)
    return existing_pks, pk_indices


def _filter_copy_batch(
    raw_batch: list[sqlite3.Row],
    common_cols: list[str],
    *,
    existing_pks: set[tuple[object, ...]],
    pk_indices: tuple[int, ...],
    portfolio_col_idx: int | None,
    skip_portfolio_ids: frozenset[str] | None,
) -> list[tuple[object, ...]]:
    rows_to_insert: list[tuple[object, ...]] = []
    for row in raw_batch:
        values = tuple(row[col] for col in common_cols)
        if (
            portfolio_col_idx is not None
            and skip_portfolio_ids is not None
            and str(values[portfolio_col_idx]) in skip_portfolio_ids
        ):
            continue
        if pk_indices and tuple(values[idx] for idx in pk_indices) in existing_pks:
            continue
        rows_to_insert.append(values)
    return rows_to_insert


def _copy_table_rows_strict(
    src_conn: sqlite3.Connection,
    dst_conn: sqlite3.Connection,
    table_name: str,
    *,
    source_label: str,
    skip_portfolio_ids: frozenset[str] | None = None,
) -> int:
    """Stream rows in bounded batches with strict INSERT and exact row-count checks."""
    src_cols = _table_columns(src_conn, table_name)
    dst_cols = _table_columns(dst_conn, table_name)
    common_cols = [col for col in dst_cols if col in src_cols]
    if not common_cols:
        return 0

    quoted_table = _quote_ident(table_name)
    quoted_cols = ", ".join(_quote_ident(col) for col in common_cols)
    placeholders = ", ".join("?" for _ in common_cols)
    # Table and column names originate in sqlite_master / PRAGMA table_info.
    insert_sql = f"INSERT INTO {quoted_table} ({quoted_cols}) VALUES ({placeholders})"  # noqa: S608

    dst_before = _count_rows(dst_conn, table_name)
    existing_pks: set[tuple[object, ...]] = set()
    pk_indices: tuple[int, ...] = ()
    if dst_before > 0:
        existing_pks, pk_indices = _load_existing_pk_filter(
            src_conn,
            dst_conn,
            table_name,
            common_cols,
            source_label=source_label,
        )

    portfolio_col_idx = (
        common_cols.index("portfolio_id")
        if skip_portfolio_ids and "portfolio_id" in common_cols
        else None
    )

    # Table and column names come from sqlite_master / PRAGMA table_info.
    cursor = src_conn.execute(
        f"SELECT {quoted_cols} FROM {quoted_table}"  # noqa: S608
    )
    expected_inserted = 0
    while raw_batch := cursor.fetchmany(_COPY_BATCH_SIZE):
        rows_to_insert = _filter_copy_batch(
            raw_batch,
            common_cols,
            existing_pks=existing_pks,
            pk_indices=pk_indices,
            portfolio_col_idx=portfolio_col_idx,
            skip_portfolio_ids=skip_portfolio_ids,
        )
        if not rows_to_insert:
            continue
        try:
            dst_conn.executemany(insert_sql, rows_to_insert)
        except sqlite3.Error as exc:
            raise StorageMigrationError(
                f"Failed copying {source_label}.{table_name} without silent drop: {exc}"
            ) from exc
        expected_inserted += len(rows_to_insert)

    dst_after = _count_rows(dst_conn, table_name)
    if dst_after != dst_before + expected_inserted:
        raise StorageMigrationError(
            f"Row-count mismatch after copying {source_label}.{table_name}: "
            f"expected {dst_before + expected_inserted}, got {dst_after}"
        )
    return expected_inserted


def _verify_sqlite_integrity(path: Path, *, check_foreign_keys: bool = True) -> None:
    with closing(_open_readonly(path)) as conn:
        integrity_rows = [
            str(row[0]) for row in conn.execute("PRAGMA integrity_check").fetchall()
        ]
        if integrity_rows != ["ok"]:
            raise StorageMigrationError(
                f"PRAGMA integrity_check failed for {path.name}: {integrity_rows}"
            )
        if check_foreign_keys:
            fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                raise StorageMigrationError(
                    f"PRAGMA foreign_key_check failed for {path.name}: "
                    f"{len(fk_rows)} violation(s)"
                )


def _legacy_paths(state_root: Path) -> tuple[Path, Path, Path]:
    return (
        state_root / "trading" / "trading.sqlite",
        state_root / "state" / "ditto.sqlite",
        state_root / "metadata" / "metadata.sqlite",
    )


def _target_paths(state_root: Path) -> tuple[Path, Path, Path]:
    return (
        state_root / "workstation" / "workstation.sqlite",
        state_root / "reference" / "reference.sqlite",
        state_root / "catalog" / "lake_catalog.sqlite",
    )


def _count_attachment_files(attachments_dir: Path) -> int:
    if not attachments_dir.is_dir():
        return 0
    return sum(1 for item in attachments_dir.rglob("*") if item.is_file())


def _inventory_ditto_db(
    legacy_ditto: Path,
    ws_rows: dict[str, int],
) -> tuple[dict[str, int], dict[str, int]]:
    ref_rows: dict[str, int] = {}
    cat_rows: dict[str, int] = {}
    if not legacy_ditto.exists():
        return ref_rows, cat_rows
    with closing(_open_readonly(legacy_ditto)) as conn:
        ditto_tables = _list_tables(conn)
        for tbl in sorted(set(_LEGACY_REFERENCE_TABLES) & ditto_tables):
            ref_rows[tbl] = _count_rows(conn, tbl)
        for tbl in sorted(set(_LEGACY_CATALOG_TABLES) & ditto_tables):
            cat_rows[tbl] = _count_rows(conn, tbl)
        for tbl in DITTO_TO_WORKSTATION_TABLES:
            if tbl in ditto_tables:
                ws_rows[tbl] = max(ws_rows.get(tbl, 0), _count_rows(conn, tbl))
    return ref_rows, cat_rows


def _inventory_legacy_sources(
    *,
    legacy_trading: Path,
    legacy_ditto: Path,
    legacy_meta: Path,
    canonical_ws_tables: frozenset[str],
) -> tuple[dict[str, int], dict[str, int], dict[str, int], dict[str, int]]:
    ws_rows: dict[str, int] = {}
    skipped_meta: dict[str, int] = {}

    if legacy_trading.exists():
        with closing(_open_readonly(legacy_trading)) as conn:
            for tbl in sorted(_list_tables(conn)):
                ws_rows[tbl] = _count_rows(conn, tbl)

    ref_rows, cat_rows = _inventory_ditto_db(legacy_ditto, ws_rows)

    if legacy_meta.exists():
        with closing(_open_readonly(legacy_meta)) as conn:
            for tbl in sorted(_list_tables(conn)):
                count = _count_rows(conn, tbl)
                if tbl in canonical_ws_tables:
                    ws_rows[tbl] = max(ws_rows.get(tbl, 0), count)
                else:
                    skipped_meta[tbl] = count

    return ws_rows, ref_rows, cat_rows, skipped_meta


def dry_run_storage_migration_v2(state_root: Path) -> StorageMigrationReport:
    """Read-only inventory of legacy sources, active tables, and skipped v1 tables."""
    root = state_root.expanduser().resolve(strict=False)
    legacy_trading, legacy_ditto, legacy_meta = _legacy_paths(root)
    target_ws, target_ref, target_cat = _target_paths(root)
    canonical_ws_tables = _canonical_workstation_tables()

    legacy_bytes = {
        "trading": _sqlite_size_with_sidecars(legacy_trading),
        "ditto": _sqlite_size_with_sidecars(legacy_ditto),
        "metadata": _sqlite_size_with_sidecars(legacy_meta),
    }
    existing_targets = tuple(
        rel
        for rel, path in (
            ("workstation/workstation.sqlite", target_ws),
            ("reference/reference.sqlite", target_ref),
            ("catalog/lake_catalog.sqlite", target_cat),
        )
        if path.exists()
    )
    ws_rows, ref_rows, cat_rows, skipped_meta = _inventory_legacy_sources(
        legacy_trading=legacy_trading,
        legacy_ditto=legacy_ditto,
        legacy_meta=legacy_meta,
        canonical_ws_tables=canonical_ws_tables,
    )
    aux_files = tuple(
        f"{src} -> {dst}" for src, dst in _AUXILIARY_FILE_MAP if (root / src).is_file()
    )
    attachment_count = _count_attachment_files(root / "state" / "attachments")

    return StorageMigrationReport(
        mode="dry_run",
        state_root=str(root),
        legacy_sources_bytes=legacy_bytes,
        target_dbs_bytes={
            "workstation": _sqlite_size_with_sidecars(target_ws),
            "reference": _sqlite_size_with_sidecars(target_ref),
            "lake_catalog": _sqlite_size_with_sidecars(target_cat),
        },
        workstation_tables_rows=dict(sorted(ws_rows.items())),
        reference_tables_rows=dict(sorted(ref_rows.items())),
        catalog_tables_rows=dict(sorted(cat_rows.items())),
        skipped_legacy_metadata_tables=dict(sorted(skipped_meta.items())),
        auxiliary_files=aux_files,
        attachment_files_copied=attachment_count,
        existing_targets=existing_targets,
        legacy_preserved=True,
    )


def _copy_ditto_user_tables_into(
    legacy_ditto: Path,
    dst_conn: sqlite3.Connection,
    target_tables: set[str],
) -> None:
    if not legacy_ditto.exists():
        return
    with closing(_open_readonly(legacy_ditto)) as ditto_conn:
        ditto_tables = _list_tables(ditto_conn)
        with dst_conn:
            for tbl in DITTO_TO_WORKSTATION_TABLES:
                if tbl in ditto_tables and tbl in target_tables:
                    _copy_table_rows_strict(
                        ditto_conn,
                        dst_conn,
                        tbl,
                        source_label="state/ditto.sqlite",
                    )


def _copy_active_metadata_tables_into(
    legacy_meta: Path,
    dst_conn: sqlite3.Connection,
    target_tables: set[str],
    *,
    existing_portfolio_ids: frozenset[str],
) -> dict[str, int]:
    skipped_meta: dict[str, int] = {}
    if not legacy_meta.exists():
        return skipped_meta
    with closing(_open_readonly(legacy_meta)) as meta_conn:
        meta_tables = _list_tables(meta_conn)
        dst_conn.execute("PRAGMA foreign_keys = OFF")
        try:
            with dst_conn:
                for tbl in sorted(meta_tables):
                    if tbl in target_tables and tbl not in _INTERNAL_WORKSTATION_TABLES:
                        _copy_table_rows_strict(
                            meta_conn,
                            dst_conn,
                            tbl,
                            source_label="metadata/metadata.sqlite",
                            skip_portfolio_ids=(
                                existing_portfolio_ids
                                if tbl == "strategy_portfolio_members"
                                else None
                            ),
                        )
                    else:
                        skipped_meta[tbl] = _count_rows(meta_conn, tbl)
        finally:
            dst_conn.execute("PRAGMA foreign_keys = ON")
    return skipped_meta


def _stage_workstation_db(
    *,
    stage_ws: Path,
    legacy_trading: Path,
    legacy_ditto: Path,
    legacy_meta: Path,
) -> tuple[dict[str, int], dict[str, int]]:
    expected_trading_counts: dict[str, int] = {}
    if legacy_trading.exists():
        with closing(_open_readonly(legacy_trading)) as trading_conn:
            for tbl in _list_tables(trading_conn):
                expected_trading_counts[tbl] = _count_rows(trading_conn, tbl)
        _online_backup_sqlite(legacy_trading, stage_ws)

    pool = SQLitePool(str(stage_ws))
    try:
        dst_conn = pool.get_connection()
        run_sqlite_migrations(dst_conn, WORKSTATION_SQLITE_MIGRATIONS[:5])
        target_tables = _list_tables(dst_conn)
        existing_portfolio_ids = frozenset(
            str(row[0])
            for row in dst_conn.execute("SELECT portfolio_id FROM strategy_portfolios")
        )
        _copy_ditto_user_tables_into(legacy_ditto, dst_conn, target_tables)
        skipped_meta = _copy_active_metadata_tables_into(
            legacy_meta,
            dst_conn,
            target_tables,
            existing_portfolio_ids=existing_portfolio_ids,
        )
        v5_rows = {
            tbl: _count_rows(dst_conn, tbl) for tbl in sorted(_list_tables(dst_conn))
        }
        for tbl, expected in expected_trading_counts.items():
            if v5_rows.get(tbl, 0) < expected:
                raise StorageMigrationError(
                    f"Row-count loss for workstation.sqlite.{tbl}: "
                    f"expected >= {expected}, got {v5_rows.get(tbl, 0)}"
                )
        run_sqlite_migrations(dst_conn, WORKSTATION_SQLITE_MIGRATIONS)
        with dst_conn:
            record_workstation_maintenance_marker(
                dst_conn, _LEGACY_USER_BACKFILL_MARKER
            )
        ws_rows = {
            tbl: _count_rows(dst_conn, tbl) for tbl in sorted(_list_tables(dst_conn))
        }
        dst_conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        pool.close_all()

    _verify_sqlite_integrity(stage_ws, check_foreign_keys=True)
    return ws_rows, skipped_meta


def _stage_split_ditto_db(
    *,
    stage_db: Path,
    legacy_ditto: Path,
    source_tables: tuple[str, ...],
    expected_tables: tuple[str, ...],
    table_renames: dict[str, str],
    migrations: tuple[SQLiteMigration, ...],
) -> dict[str, int]:
    stage_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(stage_db))
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        # Legacy ditto.sqlite predates v2+/v3 renames (instrument_master -> instrument):
        # stage at v1, copy rows verbatim, then apply all subsequent migrations.
        run_sqlite_migrations(conn, migrations[:1])

        expected_counts: dict[str, int] = {}
        if legacy_ditto.exists():
            with closing(_open_readonly(legacy_ditto)) as src_conn:
                src_tables = _list_tables(src_conn)
                conn.execute("PRAGMA foreign_keys = OFF")
                try:
                    with conn:
                        for tbl in sorted(source_tables):
                            target_tbl = table_renames.get(tbl, tbl)
                            if tbl in src_tables:
                                src_count = _count_rows(src_conn, tbl)
                                expected_counts[target_tbl] = src_count
                                _copy_table_rows_strict(
                                    src_conn,
                                    conn,
                                    tbl,
                                    source_label="state/ditto.sqlite",
                                )
                                copied_count = _count_rows(conn, tbl)
                                if copied_count != src_count:
                                    msg = (
                                        f"Copy row-count mismatch for "
                                        f"{stage_db.name}.{tbl}: "
                                        f"expected {src_count}, got {copied_count}"
                                    )
                                    raise StorageMigrationError(msg)
                            else:
                                expected_counts[target_tbl] = 0
                finally:
                    conn.execute("PRAGMA foreign_keys = ON")

        if len(migrations) > 1:
            run_sqlite_migrations(conn, migrations)

        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        actual_counts = {tbl: _count_rows(conn, tbl) for tbl in sorted(expected_tables)}
        for tbl, expected in expected_counts.items():
            actual = actual_counts[tbl]
            # catalog v2 prunes orphan partition_key rows in lake_generation.
            if tbl == "lake_generation" and actual <= expected:
                continue
            if actual != expected:
                raise StorageMigrationError(
                    f"Row-count mismatch for {stage_db.name}.{tbl}: "
                    f"expected {expected}, got {actual}"
                )
    finally:
        conn.close()

    _verify_sqlite_integrity(stage_db, check_foreign_keys=True)
    return actual_counts


def _cleanup_sqlite_sidecars(db_path: Path) -> None:
    for suffix in ("-wal", "-shm"):
        db_path.with_name(f"{db_path.name}{suffix}").unlink(missing_ok=True)


def _fsync_file(path: Path) -> None:
    with path.open("rb") as fh:
        os.fsync(fh.fileno())


def _atomic_copy_file(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst`` via fsynced sibling temp file + atomic replace."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = (
        dst.parent / f".{dst.name}.migrate.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )
    try:
        shutil.copyfile(src, tmp_path)
        _fsync_file(tmp_path)
        shutil.copystat(src, tmp_path)
        tmp_path.replace(dst)
    finally:
        tmp_path.unlink(missing_ok=True)


def _copy_auxiliary_and_attachments(
    root: Path,
    *,
    published_paths: list[Path],
) -> tuple[tuple[str, ...], int]:
    copied_aux: list[str] = []
    for src_rel, dst_rel in _AUXILIARY_FILE_MAP:
        src_path = root / src_rel
        dst_path = root / dst_rel
        if src_path.is_file() and not dst_path.exists():
            _atomic_copy_file(src_path, dst_path)
            published_paths.append(dst_path)
            copied_aux.append(f"{src_rel} -> {dst_rel}")

    attachment_files_copied = 0
    legacy_attachments = root / "state" / "attachments"
    target_attachments = root / "workstation" / "attachments"
    if legacy_attachments.is_dir():
        target_attachments.mkdir(parents=True, exist_ok=True)
        for src_file in sorted(legacy_attachments.rglob("*")):
            if not src_file.is_file():
                continue
            dst_file = target_attachments / src_file.relative_to(legacy_attachments)
            if not dst_file.exists():
                _atomic_copy_file(src_file, dst_file)
                published_paths.append(dst_file)
                attachment_files_copied += 1
    return tuple(copied_aux), attachment_files_copied


def _check_existing_targets(
    target_ws: Path,
    target_ref: Path,
    target_cat: Path,
) -> None:
    existing_targets = tuple(
        rel
        for rel, path in (
            ("workstation/workstation.sqlite", target_ws),
            ("reference/reference.sqlite", target_ref),
            ("catalog/lake_catalog.sqlite", target_cat),
        )
        if path.exists()
    )
    if existing_targets:
        raise StorageMigrationTargetExistsError(
            "Target ADR 0024 database(s) already exist (refusing overwrite): "
            + ", ".join(existing_targets)
        )


def execute_storage_migration_v2(state_root: Path) -> StorageMigrationReport:
    """Execute fail-closed stop-window migration to ADR 0024 five-domain layout."""
    root = state_root.expanduser().resolve(strict=False)
    legacy_trading, legacy_ditto, legacy_meta = _legacy_paths(root)
    target_ws, target_ref, target_cat = _target_paths(root)

    if not any(path.exists() for path in (legacy_trading, legacy_ditto, legacy_meta)):
        raise StorageMigrationError(
            f"No legacy SQLite databases found under {root} "
            "(expected trading/trading.sqlite, state/ditto.sqlite, or "
            "metadata/metadata.sqlite)"
        )

    _check_existing_targets(target_ws, target_ref, target_cat)

    with _hold_migration_locks(root, (legacy_trading, legacy_ditto, legacy_meta)):
        # Re-verify under held exclusive locks to prevent concurrent publish races.
        _check_existing_targets(target_ws, target_ref, target_cat)

        legacy_bytes = {
            "trading": _sqlite_size_with_sidecars(legacy_trading),
            "ditto": _sqlite_size_with_sidecars(legacy_ditto),
            "metadata": _sqlite_size_with_sidecars(legacy_meta),
        }

        stage_dir = (
            root / f".migrate-storage-v2-stage-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        )
        stage_dir.mkdir(parents=True, exist_ok=False)
        published_dbs: list[Path] = []
        published_extras: list[Path] = []
        try:
            stage_ws = stage_dir / "workstation.sqlite"
            stage_ref = stage_dir / "reference.sqlite"
            stage_cat = stage_dir / "lake_catalog.sqlite"

            ref_rows = _stage_split_ditto_db(
                stage_db=stage_ref,
                legacy_ditto=legacy_ditto,
                source_tables=_LEGACY_REFERENCE_TABLES,
                expected_tables=REFERENCE_TABLE_NAMES,
                table_renames=_LEGACY_REFERENCE_RENAMES,
                migrations=reference_store_migrations(),
            )
            ws_rows, skipped_meta = _stage_workstation_db(
                stage_ws=stage_ws,
                legacy_trading=legacy_trading,
                legacy_ditto=legacy_ditto,
                legacy_meta=legacy_meta,
            )
            cat_rows = _stage_split_ditto_db(
                stage_db=stage_cat,
                legacy_ditto=legacy_ditto,
                source_tables=_LEGACY_CATALOG_TABLES,
                expected_tables=CATALOG_TABLE_NAMES,
                table_renames=_LEGACY_CATALOG_RENAMES,
                migrations=lake_catalog_migrations(),
            )

            # Ensure clean, fsynced single-file DBs before atomic rename.
            for staged in (stage_ws, stage_ref, stage_cat):
                _cleanup_sqlite_sidecars(staged)
                _fsync_file(staged)

            for dst_path in (target_ws, target_ref, target_cat):
                dst_path.parent.mkdir(parents=True, exist_ok=True)
            (root / "runtime").mkdir(parents=True, exist_ok=True)

            try:
                for staged, target in (
                    (stage_ws, target_ws),
                    (stage_ref, target_ref),
                    (stage_cat, target_cat),
                ):
                    staged.replace(target)
                    published_dbs.append(target)

                copied_aux, attachment_files_copied = _copy_auxiliary_and_attachments(
                    root,
                    published_paths=published_extras,
                )
            except BaseException:
                for extra_path in reversed(published_extras):
                    extra_path.unlink(missing_ok=True)
                for db_path in reversed(published_dbs):
                    db_path.unlink(missing_ok=True)
                    _cleanup_sqlite_sidecars(db_path)
                raise
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)

    return StorageMigrationReport(
        mode="executed",
        state_root=str(root),
        legacy_sources_bytes=legacy_bytes,
        target_dbs_bytes={
            "workstation": _sqlite_size_with_sidecars(target_ws),
            "reference": _sqlite_size_with_sidecars(target_ref),
            "lake_catalog": _sqlite_size_with_sidecars(target_cat),
        },
        workstation_tables_rows=ws_rows,
        reference_tables_rows=ref_rows,
        catalog_tables_rows=cat_rows,
        skipped_legacy_metadata_tables=skipped_meta,
        auxiliary_files=copied_aux,
        attachment_files_copied=attachment_files_copied,
        existing_targets=(),
        legacy_preserved=True,
    )


def migrate_workstation_db_to_v7(db_path: Path) -> int:
    """Apply ordered ``WORKSTATION_SQLITE_MIGRATIONS`` up to v7 on ``db_path``."""
    pool = SQLitePool(str(db_path))
    try:
        conn = pool.get_connection()
        run_sqlite_migrations(conn, WORKSTATION_SQLITE_MIGRATIONS)
        row = conn.execute("PRAGMA user_version").fetchone()
        version = int(row[0]) if row is not None else 0
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return version
    finally:
        pool.close_all()


def record_workstation_maintenance_marker_on_path(
    db_path: Path,
    marker_key: str,
) -> None:
    """Persist ``marker_key`` into ``workstation_maintenance_marker`` on ``db_path``."""
    pool = SQLitePool(str(db_path))
    try:
        conn = pool.get_connection()
        with conn:
            record_workstation_maintenance_marker(conn, marker_key)
    finally:
        pool.close_all()
