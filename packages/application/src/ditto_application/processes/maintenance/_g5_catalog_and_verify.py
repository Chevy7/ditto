"""Stages 5-7: Catalog v2, Workstation v7, checkpoint/lock cleanup & inline Doctor."""

from __future__ import annotations

import contextlib
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import orjson
from ditto_data.catalog.lake_catalog_store import (
    CATALOG_TABLE_NAMES,
    LakeCatalogStore,
    lake_catalog_migrations,
)
from ditto_data.ingestion.doctor import DataLakeDoctor, DoctorReport
from ditto_data.lake.layout import LAKE_DATASET_SPECS, get_lake_dataset_spec
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import REFERENCE_TABLE_NAMES, ReferenceStore
from ditto_platform.foundation.db.sqlite_migrator import run_sqlite_migrations

from ditto_application.processes.maintenance._g5_contracts import (
    LEGACY_27_TO_CANONICAL_34,
    RETIRED_PRE_G1_KEYS,
    DataArchitectureMigrationError,
    FaultInjector,
    StagedPartition,
    WorkstationMigrationHooks,
)

__all__ = [
    "EXPECTED_WORKSTATION_V7_TABLE_COUNT",
    "collect_stale_lock_files",
    "has_non_canonical_checkpoint_tokens",
    "stage_bootstrap_checkpoint",
    "stage_catalog_v2",
    "stage_workstation_v7",
    "verify_migrated_architecture",
]

EXPECTED_WORKSTATION_V7_TABLE_COUNT: Final[int] = 51
TARGET_REFERENCE_VERSION: Final[int] = 3
TARGET_CATALOG_VERSION: Final[int] = 2
TARGET_WORKSTATION_VERSION: Final[int] = 7
_YEAR_PARTITION_LEN: Final[int] = 4
_LOCK_FILE_RE: Final[re.Pattern[str]] = re.compile(
    r"^lake_write_(.+)_(all|\d{4})\.lock$"
)
_STRICT_DDL_RE: Final[re.Pattern[str]] = re.compile(
    r"\)\s*STRICT(\s*,\s*WITHOUT\s+ROWID)?\s*$", re.IGNORECASE
)

_HISTORY_TABLES: Final[tuple[str, ...]] = (
    "ingestion_run",
    "dq_anomaly",
    "historical_drift_log",
)

_ALL_LEGACY_PRIMARY_MAP: Final[dict[str, str]] = {
    **RETIRED_PRE_G1_KEYS,
    **{
        old: targets[0]
        for old, targets in LEGACY_27_TO_CANONICAL_34.items()
        if old != targets[0]
    },
}


def _read_user_version(db_path: Path) -> int:
    with closing(sqlite3.connect(str(db_path), timeout=30.0)) as conn:
        conn.execute("PRAGMA query_only = ON")
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row is not None else 0


def _table_ddls(conn: sqlite3.Connection) -> dict[str, str]:
    return {
        str(r[0]): str(r[1] or "")
        for r in conn.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }


def _is_strict_ddl(ddl: str) -> bool:
    return bool(_STRICT_DDL_RE.search(ddl.strip()))


def _rewrite_catalog_history_and_generations(
    conn: sqlite3.Connection,
    staged_by_ds: dict[str, list[StagedPartition]],
    now_iso: str,
    counts: dict[str, int],
) -> dict[str, int]:
    for table in _HISTORY_TABLES:
        for old_key, new_key in _ALL_LEGACY_PRIMARY_MAP.items():
            cur = conn.execute(
                f"UPDATE {table} SET dataset_key = ? WHERE dataset_key = ?",  # noqa: S608
                (new_key, old_key),
            )
            counts[table] += max(0, cur.rowcount)

    # Clear all legacy/orphan generation rows and replace migrated dataset generations
    # with authoritative staged checksums and exact row counts.
    canonical_keys = set(LAKE_DATASET_SPECS)
    existing_gen_keys = {
        str(r[0])
        for r in conn.execute(
            "SELECT DISTINCT dataset_key FROM lake_generation"
        ).fetchall()
    }
    keys_to_clear = (existing_gen_keys - canonical_keys) | set(staged_by_ds)
    for ds_key in sorted(keys_to_clear):
        cur = conn.execute(
            "DELETE FROM lake_generation WHERE dataset_key = ?",
            (ds_key,),
        )
        counts["lake_generation"] += max(0, cur.rowcount)

    # Also prune any remaining orphan partition keys on canonical untouched datasets.
    for ds_key, spec in LAKE_DATASET_SPECS.items():
        if spec.partitioned_by_year:
            cur = conn.execute(
                "DELETE FROM lake_generation "
                "WHERE dataset_key = ? AND partition_key = 'all'",
                (ds_key,),
            )
        else:
            cur = conn.execute(
                "DELETE FROM lake_generation "
                "WHERE dataset_key = ? AND partition_key GLOB '[0-9][0-9][0-9][0-9]'",
                (ds_key,),
            )
        counts["lake_generation"] += max(0, cur.rowcount)

    latest_gen_by_ds: dict[str, int] = {}
    for ds_key in sorted(staged_by_ds):
        for sp in sorted(staged_by_ds[ds_key], key=lambda item: item.partition_key):
            cur = conn.execute(
                """
                INSERT INTO lake_generation (
                    dataset_key, partition_key, row_count, checksum_sha256,
                    source, committed_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    ds_key,
                    sp.partition_key,
                    sp.row_count,
                    sp.checksum_sha256,
                    "migrate_data_architecture",
                    now_iso,
                ),
            )
            if cur.lastrowid is not None:
                latest_gen_by_ds[ds_key] = int(cur.lastrowid)
            counts["lake_generation"] += 1
    return latest_gen_by_ds


def _rebuild_catalog_watermarks(
    conn: sqlite3.Connection,
    staged_by_ds: dict[str, list[StagedPartition]],
    latest_gen_by_ds: dict[str, int],
    now_iso: str,
) -> int:
    existing_rows = conn.execute("SELECT * FROM dataset_watermark").fetchall()
    old_wm_by_key = {str(r["dataset_key"]): dict(r) for r in existing_rows}

    # Remove every non-canonical legacy dataset watermark.
    canonical_keys = set(LAKE_DATASET_SPECS)
    for key in sorted(set(old_wm_by_key) - canonical_keys):
        conn.execute("DELETE FROM dataset_watermark WHERE dataset_key = ?", (key,))

    updated = 0
    for ds_key in sorted(staged_by_ds):
        parts = staged_by_ds[ds_key]
        if not parts:
            continue
        spec = get_lake_dataset_spec(ds_key)
        src_key = parts[0].source_dataset_key
        old_wm = old_wm_by_key.get(src_key) or old_wm_by_key.get(ds_key)

        row_count = sum(p.row_count for p in parts)
        biz_dates = [
            p.max_business_date for p in parts if p.max_business_date is not None
        ]
        fallback_biz = old_wm["latest_business_date"] if old_wm is not None else None
        latest_biz = max(biz_dates).isoformat() if biz_dates else fallback_biz
        gen_id = latest_gen_by_ds.get(ds_key, 0)

        # Freshly migrated & validated partitions are authoritative 'ready' unless
        # an explicit 1-to-1 source watermark carried a non-fatal 'degraded' badge.
        is_split_or_new = len(LEGACY_27_TO_CANONICAL_34.get(src_key, ())) > 1
        old_status = str(old_wm["status"]) if old_wm is not None else "ready"
        status = (
            old_status
            if (not is_split_or_new and old_status in {"ready", "degraded"})
            else "ready"
        )
        degraded_reason = (
            old_wm["degraded_reason"]
            if (status == "degraded" and old_wm is not None)
            else None
        )
        source_name = (
            str(old_wm["source"])
            if old_wm is not None and old_wm.get("source")
            else "tushare"
        )
        opt_skip = int(old_wm["optional_skip"]) if old_wm is not None else 0

        conn.execute(
            """
            INSERT INTO dataset_watermark (
                dataset_key, wave, latest_business_date, row_count,
                lake_generation_id, status, source, degraded_reason,
                optional_skip, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(dataset_key) DO UPDATE SET
                wave = excluded.wave,
                latest_business_date = excluded.latest_business_date,
                row_count = excluded.row_count,
                lake_generation_id = excluded.lake_generation_id,
                status = excluded.status,
                source = excluded.source,
                degraded_reason = excluded.degraded_reason,
                optional_skip = excluded.optional_skip,
                updated_at = excluded.updated_at
            """,
            (
                ds_key,
                spec.wave,
                latest_biz,
                row_count,
                gen_id,
                status,
                source_name,
                degraded_reason,
                opt_skip,
                now_iso,
            ),
        )
        updated += 1
    return updated


def stage_catalog_v2(
    *,
    source_catalog_db: Path,
    staged_catalog_db: Path,
    staged_partitions: list[StagedPartition],
    fault_injector: FaultInjector | None = None,
) -> dict[str, int]:
    """Upgrade a staging ``lake_catalog.sqlite`` to v2 and rewrite 34-table metadata."""
    counts: dict[str, int] = {
        "lake_generation": 0,
        "dataset_watermark": 0,
        "ingestion_run": 0,
        "dq_anomaly": 0,
        "historical_drift_log": 0,
    }
    staged_catalog_db.parent.mkdir(parents=True, exist_ok=True)
    if source_catalog_db.is_file():
        with (
            closing(sqlite3.connect(str(source_catalog_db), timeout=30.0)) as src_conn,
            closing(sqlite3.connect(str(staged_catalog_db), timeout=30.0)) as dst_conn,
        ):
            src_conn.backup(dst_conn)

    staged_by_ds: dict[str, list[StagedPartition]] = {}
    for sp in staged_partitions:
        staged_by_ds.setdefault(sp.dataset_key, []).append(sp)

    now_iso = datetime.now(UTC).isoformat()
    conn = sqlite3.connect(str(staged_catalog_db), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        run_sqlite_migrations(conn, lake_catalog_migrations())
        conn.execute("BEGIN IMMEDIATE")
        try:
            latest_gen_by_ds = _rewrite_catalog_history_and_generations(
                conn, staged_by_ds, now_iso, counts
            )
            counts["dataset_watermark"] = _rebuild_catalog_watermarks(
                conn, staged_by_ds, latest_gen_by_ds, now_iso
            )
            if fault_injector is not None:
                fault_injector("before_catalog_commit")
            conn.execute("COMMIT")
        except Exception:
            with contextlib.suppress(sqlite3.Error):
                conn.execute("ROLLBACK")
            raise
        integrity = [
            str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()
        ]
        if integrity != ["ok"]:
            msg = f"Staged lake_catalog.sqlite v2 integrity_check failed: {integrity}"
            raise DataArchitectureMigrationError(msg)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    return counts


def stage_workstation_v7(
    *,
    source_ws_db: Path,
    staged_ws_db: Path,
    hooks: WorkstationMigrationHooks | None,
) -> tuple[bool, int | None, int | None]:
    """Upgrade a staging copy of ``workstation.sqlite`` to v7 via injected hook."""
    if not source_ws_db.is_file():
        return False, None, None
    version_before = _read_user_version(source_ws_db)
    if hooks is None:
        if version_before == TARGET_WORKSTATION_VERSION:
            return True, version_before, version_before
        msg = (
            f"workstation.sqlite is at user_version={version_before} (< 7) "
            "but no WorkstationMigrationHooks were provided"
        )
        raise DataArchitectureMigrationError(msg)

    staged_ws_db.parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(str(source_ws_db), timeout=30.0)) as src_conn,
        closing(sqlite3.connect(str(staged_ws_db), timeout=30.0)) as dst_conn,
    ):
        src_conn.backup(dst_conn)

    version_after = hooks.migrate_to_v7(staged_ws_db)
    if version_after != TARGET_WORKSTATION_VERSION:
        msg = (
            f"workstation.sqlite migration returned user_version={version_after}, "
            "expected 7"
        )
        raise DataArchitectureMigrationError(msg)

    with closing(sqlite3.connect(str(staged_ws_db), timeout=30.0)) as conn:
        integrity = [
            str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()
        ]
        if integrity != ["ok"]:
            msg = f"Staged workstation.sqlite v7 integrity_check failed: {integrity}"
            raise DataArchitectureMigrationError(msg)
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            msg = (
                f"Staged workstation.sqlite v7 foreign_key_check failed: "
                f"{len(fk_errors)} violation(s)"
            )
            raise DataArchitectureMigrationError(msg)
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    return True, version_before, version_after


def _extract_checkpoint_tokens(payload: dict[str, object]) -> list[str]:
    tokens: list[str] = []
    for key in ("completed", "completed_partitions"):
        raw = payload.get(key)
        if isinstance(raw, list):
            tokens.extend(str(item) for item in raw if isinstance(item, str))
    return tokens


def has_non_canonical_checkpoint_tokens(checkpoint_path: Path) -> bool:
    """Return True if ``bootstrap_v2_checkpoint.json`` has any non-34-table token."""
    if not checkpoint_path.is_file():
        return False
    try:
        payload = orjson.loads(checkpoint_path.read_bytes())
    except orjson.JSONDecodeError:
        return False
    if not isinstance(payload, dict):
        return False
    canonical = set(LAKE_DATASET_SPECS)
    tokens = _extract_checkpoint_tokens(payload)
    if "completed_partitions" in payload and "completed" not in payload:
        return True
    for tok in tokens:
        ds = tok.split(":", 1)[0]
        if ds not in canonical:
            return True
    return False


def _translate_checkpoint_token(
    token: str,
    staged_parts_by_ds: dict[str, set[str]],
) -> list[str]:
    parts = token.split(":", 1)
    ds = parts[0]
    rest = parts[1] if len(parts) > 1 else ""
    if ds in RETIRED_PRE_G1_KEYS:
        # Explicitly drop retired pre-G1 tokens (equity_*, smart_*, etc.).
        return []
    mapped = LEGACY_27_TO_CANONICAL_34.get(ds)
    if mapped is None:
        return [token] if ds in LAKE_DATASET_SPECS else []

    emitted: list[str] = []
    first_part = rest.split(":", 1)[0] if rest else ""
    for new_ds in mapped:
        ds_parts = staged_parts_by_ds.get(new_ds, set())
        spec = get_lake_dataset_spec(new_ds)
        if ds == "fin_statements_pit":
            emitted.extend(f"{new_ds}:{yr}" for yr in sorted(ds_parts))
        elif spec.partitioned_by_year:
            if (
                len(first_part) == _YEAR_PARTITION_LEN
                and first_part.isdigit()
                and first_part in ds_parts
            ):
                emitted.append(f"{new_ds}:{rest}")
            elif not first_part and ds_parts:
                emitted.extend(f"{new_ds}:{yr}" for yr in sorted(ds_parts))
        elif "all" in ds_parts or not ds_parts:
            if rest and first_part == "all":
                emitted.append(f"{new_ds}:{rest}")
            else:
                emitted.append(f"{new_ds}:all")
    return emitted


def stage_bootstrap_checkpoint(
    *,
    source_checkpoint: Path,
    staged_checkpoint: Path,
    staged_partitions: list[StagedPartition],
) -> bool:
    """Rewrite ``bootstrap_v2_checkpoint.json`` into canonical 34-table tokens."""
    if not source_checkpoint.is_file():
        return False
    raw_obj = orjson.loads(source_checkpoint.read_bytes())
    if not isinstance(raw_obj, dict):
        return False

    staged_parts_by_ds: dict[str, set[str]] = {}
    for sp in staged_partitions:
        staged_parts_by_ds.setdefault(sp.dataset_key, set()).add(sp.partition_key)

    original_tokens = _extract_checkpoint_tokens(raw_obj)
    translated: list[str] = []
    for token in original_tokens:
        translated.extend(_translate_checkpoint_token(token, staged_parts_by_ds))

    # Ensure newly synthesized datasets (e.g. ref_security_status_intervals,
    # ref_margin_eligibility_intervals) with staged partitions are recorded.
    covered_pairs = {
        (tok.split(":", 2)[0], tok.split(":", 2)[1] if ":" in tok else "")
        for tok in translated
    }
    for sp in staged_partitions:
        if (sp.dataset_key, sp.partition_key) not in covered_pairs:
            translated.append(f"{sp.dataset_key}:{sp.partition_key}")
            covered_pairs.add((sp.dataset_key, sp.partition_key))

    normalized = sorted(dict.fromkeys(translated))
    changed = (
        normalized != sorted(dict.fromkeys(original_tokens))
        or "completed_partitions" in raw_obj
        or "completed" not in raw_obj
    )
    if not changed:
        return False

    staged_checkpoint.parent.mkdir(parents=True, exist_ok=True)
    payload = {"completed": normalized}
    staged_checkpoint.write_bytes(orjson.dumps(payload, option=orjson.OPT_INDENT_2))
    return True


def collect_stale_lock_files(locks_dir: Path) -> list[Path]:
    """Return ``runtime/locks/lake_write_*.lock`` files for retired non-34 tables."""
    if not locks_dir.is_dir():
        return []
    canonical = set(LAKE_DATASET_SPECS)
    stale: list[Path] = []
    for path in sorted(locks_dir.glob("lake_write_*.lock")):
        match = _LOCK_FILE_RE.match(path.name)
        if match is None:
            continue
        ds_key = match.group(1)
        if ds_key not in canonical:
            stale.append(path)
    return stale


def _verify_sqlite_db(
    db_path: Path,
    *,
    db_name: str,
    expected_version: int,
    expected_tables: frozenset[str] | None,
    expected_table_count: int | None,
    check_foreign_keys: bool = True,
) -> tuple[int, list[str]]:
    errors: list[str] = []
    if not db_path.is_file():
        return 0, [f"{db_name}: database file missing at {db_path}"]
    with closing(sqlite3.connect(str(db_path), timeout=30.0)) as conn:
        conn.execute("PRAGMA query_only = ON")
        uv_row = conn.execute("PRAGMA user_version").fetchone()
        uv = int(uv_row[0]) if uv_row is not None else 0
        if uv != expected_version:
            errors.append(f"{db_name}: user_version={uv}, expected {expected_version}")
        integrity = [
            str(r[0]) for r in conn.execute("PRAGMA integrity_check").fetchall()
        ]
        if integrity != ["ok"]:
            errors.append(f"{db_name}: PRAGMA integrity_check={integrity}")
        if check_foreign_keys:
            fk_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                errors.append(
                    f"{db_name}: PRAGMA foreign_key_check found "
                    f"{len(fk_rows)} violation(s)"
                )

        ddls = _table_ddls(conn)
        actual_tables = frozenset(ddls)
        if expected_tables is not None and actual_tables != expected_tables:
            missing = sorted(expected_tables - actual_tables)
            extra = sorted(actual_tables - expected_tables)
            errors.append(
                f"{db_name}: table set mismatch (missing={missing}, extra={extra})"
            )
        if (
            expected_table_count is not None
            and len(actual_tables) != expected_table_count
        ):
            errors.append(
                f"{db_name}: expected {expected_table_count} tables, "
                f"found {len(actual_tables)}"
            )
        non_strict = sorted(
            name for name, ddl in ddls.items() if not _is_strict_ddl(ddl)
        )
        if non_strict:
            errors.append(f"{db_name}: non-STRICT tables found: {non_strict}")
        return len(actual_tables), errors


def _verify_catalog_contents(catalog_db: Path) -> list[str]:
    errors: list[str] = []
    canonical = set(LAKE_DATASET_SPECS)
    with closing(sqlite3.connect(str(catalog_db), timeout=30.0)) as conn:
        conn.execute("PRAGMA query_only = ON")
        wm_keys = {
            str(r[0])
            for r in conn.execute(
                "SELECT dataset_key FROM dataset_watermark"
            ).fetchall()
        }
        unknown_wm = sorted(wm_keys - canonical)
        if unknown_wm:
            errors.append(f"lake_catalog: unknown dataset_watermark keys: {unknown_wm}")
        gen_pairs = conn.execute(
            "SELECT DISTINCT dataset_key, partition_key FROM lake_generation"
        ).fetchall()
        orphan_gens: list[str] = []
        for ds_raw, part_raw in gen_pairs:
            ds = str(ds_raw)
            part = str(part_raw)
            if ds not in canonical:
                orphan_gens.append(f"{ds}:{part}")
                continue
            spec = LAKE_DATASET_SPECS[ds]
            is_orphan = (spec.partitioned_by_year and part == "all") or (
                not spec.partitioned_by_year
                and len(part) == _YEAR_PARTITION_LEN
                and part.isdigit()
            )
            if is_orphan:
                orphan_gens.append(f"{ds}:{part}")
        if orphan_gens:
            errors.append(
                f"lake_catalog: orphan lake_generation partitions: {orphan_gens[:10]}"
            )
    return errors


def verify_migrated_architecture(
    *,
    state_root: Path,
    lake_root: Path,
    workstation_present: bool,
) -> tuple[DoctorReport, dict[str, int], tuple[str, ...]]:
    """Run inline ``DataLakeDoctor`` (8 checks) + 3-SQLite strict verification."""
    doctor_report = DataLakeDoctor(
        lake_reader=LakePartitionReader(lake_root),
        catalog_store=LakeCatalogStore(state_root),
        reference_store=ReferenceStore(state_root),
    ).run()

    errors: list[str] = list(doctor_report.parquet_errors)
    if not doctor_report.ok:
        for item in doctor_report.checks:
            if item.status == "fail":
                errors.append(f"doctor.{item.name}: {item.detail}")

    table_counts: dict[str, int] = {}
    ref_cnt, ref_errs = _verify_sqlite_db(
        state_root / "reference" / "reference.sqlite",
        db_name="reference.sqlite",
        expected_version=3,
        expected_tables=frozenset(REFERENCE_TABLE_NAMES),
        expected_table_count=len(REFERENCE_TABLE_NAMES),
    )
    table_counts["reference"] = ref_cnt
    errors.extend(ref_errs)

    cat_db = state_root / "catalog" / "lake_catalog.sqlite"
    cat_cnt, cat_errs = _verify_sqlite_db(
        cat_db,
        db_name="lake_catalog.sqlite",
        expected_version=2,
        expected_tables=frozenset(CATALOG_TABLE_NAMES),
        expected_table_count=len(CATALOG_TABLE_NAMES),
    )
    table_counts["lake_catalog"] = cat_cnt
    errors.extend(cat_errs)
    if not cat_errs:
        errors.extend(_verify_catalog_contents(cat_db))

    if workstation_present:
        ws_cnt, ws_errs = _verify_sqlite_db(
            state_root / "workstation" / "workstation.sqlite",
            db_name="workstation.sqlite",
            expected_version=7,
            expected_tables=None,
            expected_table_count=EXPECTED_WORKSTATION_V7_TABLE_COUNT,
        )
        table_counts["workstation"] = ws_cnt
        errors.extend(ws_errs)

    return doctor_report, table_counts, tuple(dict.fromkeys(errors))
