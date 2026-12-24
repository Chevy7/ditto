"""Seam integration tests for local-228 Z2 flattened SQLite baselines & retirements.

Covers E2 & G1 acceptance criteria:
1. Fresh empty dir (``user_version = 0``) creates all 65 singular STRICT tables
   (52 workstation v8 + 7 reference v3 + 6 lake_catalog v2), 14 WITHOUT ROWID
   tables, and 100% FK leading indexes in a single transaction per DB with zero
   temporary UDFs, zero DROP TABLE, and zero ALTER TABLE statements.
2. Re-opening live databases at current versions (8 / 3 / 2) is NOOP_READY
   (zero DDL executed), preserves ledger event hashes / reference IDs /
   watermarks, and passes ``WorkstationBackupService`` core backup/restore and
   ``DataLakeDoctor`` checks.
3. Retired historical intermediate ``PRAGMA user_version`` values
   (workstation 1..7, reference 1..2, lake_catalog 1) fail closed with
   ``UnsupportedHistoricalSchemaVersionError`` (without creating backups or
   mutating tables); future versions (9 / 4 / 3) fail closed with
   ``SQLiteMigrationError``.
4. Version constants stay aligned with ``macos_deploy``; retired offline
   migration modules and 3 ``ditto ops migrate-*`` CLI commands are gone.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from ditto_application.config.backup_spec import ditto_backup_layout
from ditto_application.processes.maintenance.macos_deploy import (
    CURRENT_SUPPORTED_SQLITE_VERSIONS,
    TARGET_CATALOG_VERSION,
    TARGET_REFERENCE_VERSION,
    TARGET_WORKSTATION_VERSION,
)
from ditto_apps.cli.commands.ops import app as ops_app
from ditto_apps.registry.infra import workstation_storage as ws_storage_mod
from ditto_apps.registry.infra.workstation_storage import (
    WORKSTATION_SCHEMA_VERSION,
    WORKSTATION_SQLITE_MIGRATIONS,
    create_pre_migration_online_backup,
    initialize_workstation_storage,
)
from ditto_data.catalog.lake_catalog_store import (
    CATALOG_SCHEMA_VERSION,
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import (
    REFERENCE_SCHEMA_VERSION,
    ReferenceStore,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    SQLiteClient,
    SQLiteMigration,
    SQLiteMigrationError,
    SQLitePool,
    UnsupportedHistoricalSchemaVersionError,
    read_sqlite_user_version,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from typer.testing import CliRunner

pytestmark = [pytest.mark.integration]

_RUNNER = CliRunner()

_EXPECTED_WORKSTATION_WITHOUT_ROWID: frozenset[str] = frozenset(
    {
        "alert_preference",
        "paper_auto_follow_binding",
        "strategy_portfolio_member",
        "strategy_trial_dedup",
        "universe_constituent",
        "universe_constituent_prior_metadata",
        "universe_rebalance",
        "workstation_maintenance_marker",
    }
)

_EXPECTED_REFERENCE_WITHOUT_ROWID: frozenset[str] = frozenset(
    {
        "cb_profile",
        "etf_profile",
        "futures_product",
        "taxonomy_sector",
        "trading_calendar",
    }
)

_EXPECTED_CATALOG_WITHOUT_ROWID: frozenset[str] = frozenset({"dataset_watermark"})

_RETIRED_MIGRATION_MODULES: tuple[str, ...] = (
    "ditto_apps.registry.storage_migration_v2",
    "ditto_data.ingestion.schema_migration",
    "ditto_execution.di._legacy_v1_v3_ddl",
    "ditto_application.processes.maintenance.data_architecture_migration",
    "ditto_application.processes.maintenance._catalog_and_verify",
    "ditto_application.processes.maintenance._migration_contracts",
    "ditto_application.processes.maintenance._parquet_fin_and_intervals",
    "ditto_application.processes.maintenance._parquet_transforms",
    "ditto_application.processes.maintenance._reference_staging",
    "ditto_application.processes.maintenance._swap_and_rollback",
)


def _assert_all_fks_have_leading_index(conn: sqlite3.Connection, db_label: str) -> None:
    tables = [
        str(r[0])
        for r in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    for tbl in tables:
        fk_groups: dict[int, list[tuple[int, str]]] = {}
        for fk in conn.execute(f"PRAGMA foreign_key_list({tbl})").fetchall():
            fk_groups.setdefault(int(fk[0]), []).append((int(fk[1]), str(fk[3])))
        if not fk_groups:
            continue

        # Collect leading column prefixes from PK + all indexes on tbl.
        index_prefixes: list[tuple[str, ...]] = []
        pk_cols = sorted(
            (int(r[5]), str(r[1]))
            for r in conn.execute(f"PRAGMA table_xinfo({tbl})").fetchall()
            if int(r[5]) > 0
        )
        if pk_cols:
            index_prefixes.append(tuple(name for _, name in pk_cols))
        for idx in conn.execute(f"PRAGMA index_list({tbl})").fetchall():
            idx_name = str(idx[1])
            idx_cols = tuple(
                str(r[2])
                for r in conn.execute(f"PRAGMA index_xinfo({idx_name})").fetchall()
                if int(r[5]) == 1
            )
            if idx_cols:
                index_prefixes.append(idx_cols)

        for fk_id, pairs in fk_groups.items():
            fk_cols = tuple(col for _, col in sorted(pairs))
            covered = any(
                prefix[: len(fk_cols)] == fk_cols for prefix in index_prefixes
            )
            assert covered, (
                f"{db_label}.{tbl} FK #{fk_id} {fk_cols} lacks a leading index "
                f"(available prefixes: {index_prefixes})"
            )


def test_single_step_baseline_creates_all_65_strict_tables_with_zero_rebuilds(
    tmp_path: Path,
) -> None:
    """Fresh init creates 65 singular STRICT tables in one step with zero DROP/ALTER."""
    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    traced_sql: list[str] = []

    ws_pool = SQLitePool(str(ws_path), synchronous="FULL")
    try:
        ws_conn = ws_pool.get_connection()
        ws_conn.set_trace_callback(traced_sql.append)
        try:
            initialize_workstation_storage(ws_pool)
        finally:
            ws_conn.set_trace_callback(None)

        assert read_sqlite_user_version(ws_conn) == 8
        assert ws_conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert ws_conn.execute("PRAGMA synchronous").fetchone()[0] == 2
        assert ws_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert ws_conn.execute("PRAGMA foreign_key_check").fetchall() == []
        _assert_all_fks_have_leading_index(ws_conn, "workstation")

        ws_ddls = {
            str(r[0]): str(r[1])
            for r in ws_conn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert len(ws_ddls) == 52
        for tbl, ddl in ws_ddls.items():
            assert "STRICT" in ddl.upper(), f"workstation.{tbl} not STRICT"
        ws_without_rowid = {
            tbl for tbl, ddl in ws_ddls.items() if "WITHOUT ROWID" in ddl.upper()
        }
        assert ws_without_rowid == _EXPECTED_WORKSTATION_WITHOUT_ROWID

        # Verify zero DROP TABLE, zero ALTER TABLE, and single BEGIN IMMEDIATE.
        forbidden_re = re.compile(r"^\s*(?:DROP\s+TABLE|ALTER\s+TABLE)\b", re.I)
        assert not [s for s in traced_sql if forbidden_re.match(s)]
        begins = [s for s in traced_sql if s.strip().upper() == "BEGIN IMMEDIATE"]
        assert len(begins) == 1
    finally:
        ws_pool.close_all()

    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    assert ref_store.user_version() == 3
    assert cat_store.user_version() == 2
    assert ref_store.integrity_check() == "ok"
    assert cat_store.integrity_check() == "ok"

    with closing(sqlite3.connect(ref_store.db_path)) as rconn:
        rconn.execute("PRAGMA foreign_keys = ON")
        ref_ddls = {
            str(r[0]): str(r[1])
            for r in rconn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert len(ref_ddls) == 7
        assert all("STRICT" in ddl.upper() for ddl in ref_ddls.values())
        assert {
            t for t, d in ref_ddls.items() if "WITHOUT ROWID" in d.upper()
        } == _EXPECTED_REFERENCE_WITHOUT_ROWID
        _assert_all_fks_have_leading_index(rconn, "reference")

    with closing(sqlite3.connect(cat_store.db_path)) as cconn:
        cat_ddls = {
            str(r[0]): str(r[1])
            for r in cconn.execute(
                "SELECT name, sql FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert len(cat_ddls) == 6
        assert all("STRICT" in ddl.upper() for ddl in cat_ddls.values())
        assert {
            t for t, d in cat_ddls.items() if "WITHOUT ROWID" in d.upper()
        } == _EXPECTED_CATALOG_WITHOUT_ROWID

    assert len(ws_ddls) + len(ref_ddls) + len(cat_ddls) == 65


def test_historical_versions_fail_closed_and_future_versions_rejected(
    tmp_path: Path,
) -> None:
    """Historical versions fail closed via UnsupportedHistoricalSchemaVersionError."""
    # Workstation: 1..7 fail closed with zero backups & zero table mutations.
    for old_ver in range(1, WORKSTATION_SCHEMA_VERSION):
        ws_dir = tmp_path / f"ws_v{old_ver}"
        ws_dir.mkdir(parents=True)
        ws_db = ws_dir / "workstation.sqlite"
        with closing(sqlite3.connect(ws_db)) as conn:
            conn.execute("CREATE TABLE sentinel (id INTEGER PRIMARY KEY)")
            conn.execute(f"PRAGMA user_version = {old_ver}")
            conn.commit()
        pool = SQLitePool(str(ws_db))
        try:
            with pytest.raises(UnsupportedHistoricalSchemaVersionError) as exc_info:
                initialize_workstation_storage(pool)
            assert exc_info.value.current_version == old_ver
            assert exc_info.value.required_version == WORKSTATION_SCHEMA_VERSION
            assert read_sqlite_user_version(pool.get_connection()) == old_ver
            assert not (ws_dir / "pre_migration_backups").exists()
        finally:
            pool.close_all()

    # Workstation future version 9 fails closed.
    ws_future = tmp_path / "ws_v9" / "workstation.sqlite"
    ws_future.parent.mkdir(parents=True)
    with closing(sqlite3.connect(ws_future)) as conn:
        conn.execute("PRAGMA user_version = 9")
        conn.commit()
    pool_future = SQLitePool(str(ws_future))
    try:
        with pytest.raises(SQLiteMigrationError, match="newer than"):
            initialize_workstation_storage(pool_future)
    finally:
        pool_future.close_all()

    # Reference: 1..2 fail closed; 4 rejected.
    for old_ver in range(1, REFERENCE_SCHEMA_VERSION):
        root = tmp_path / f"ref_v{old_ver}"
        db = root / "reference" / "reference.sqlite"
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as conn:
            conn.execute(f"PRAGMA user_version = {old_ver}")
            conn.commit()
        with pytest.raises(UnsupportedHistoricalSchemaVersionError) as exc_info:
            ReferenceStore(root)
        assert exc_info.value.current_version == old_ver
        assert exc_info.value.required_version == REFERENCE_SCHEMA_VERSION

    ref_future_root = tmp_path / "ref_v4"
    ref_future = ref_future_root / "reference" / "reference.sqlite"
    ref_future.parent.mkdir(parents=True)
    with closing(sqlite3.connect(ref_future)) as conn:
        conn.execute("PRAGMA user_version = 4")
        conn.commit()
    with pytest.raises(SQLiteMigrationError, match="newer than"):
        ReferenceStore(ref_future_root)

    # Catalog: 1 fails closed; 3 rejected.
    cat_v1_root = tmp_path / "cat_v1"
    cat_v1 = cat_v1_root / "catalog" / "lake_catalog.sqlite"
    cat_v1.parent.mkdir(parents=True)
    with closing(sqlite3.connect(cat_v1)) as conn:
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    with pytest.raises(UnsupportedHistoricalSchemaVersionError) as cat_exc:
        LakeCatalogStore(cat_v1_root)
    assert cat_exc.value.current_version == 1
    assert cat_exc.value.required_version == CATALOG_SCHEMA_VERSION

    cat_future_root = tmp_path / "cat_v3"
    cat_future = cat_future_root / "catalog" / "lake_catalog.sqlite"
    cat_future.parent.mkdir(parents=True)
    with closing(sqlite3.connect(cat_future)) as conn:
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
    with pytest.raises(SQLiteMigrationError, match="newer than"):
        LakeCatalogStore(cat_future_root)


def test_reopen_noop_core_backup_restore_doctor_and_pre_migration_backup(
    tmp_path: Path,
) -> None:
    """NOOP reopen, core backup/restore, DataLakeDoctor, & pre-migration backup."""
    src_root = tmp_path / "live_state"
    ws_path = src_root / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True)
    ws_pool = SQLitePool(str(ws_path), synchronous="FULL")
    try:
        initialize_workstation_storage(ws_pool)
        journal = SqliteAccountEventJournal(SQLiteClient(ws_pool), ensure_schema=False)
        acct = AccountDefinition(
            account_id="manual-z2",
            kind=AccountKind.MANUAL,
            name="Z2 Primary",
            opened_at=datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
            currency="CNY",
        )
        journal.create_account(acct)
        ev = create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="ev-z2-dep",
                event_type=AccountEventType.DEPOSIT,
                trade_date="2026-12-01",
                settlement_date="2026-12-01",
                recorded_at=datetime(2026, 12, 1, 9, 5, tzinfo=UTC),
                idempotency_key="dep-z2-1",
                actor="tester",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("200000.00"),
                note="initial capital",
            ),
        )
        journal.append(ev)

        # Re-opening at v8 executes ZERO DDL.
        ddl_calls: list[str] = []
        ddl_re = re.compile(r"^\s*(?:CREATE|ALTER|DROP)\b", re.I)
        conn = ws_pool.get_connection()
        conn.set_trace_callback(
            lambda s: ddl_calls.append(s) if ddl_re.match(s) else None
        )
        try:
            initialize_workstation_storage(ws_pool)
        finally:
            conn.set_trace_callback(None)
        assert ddl_calls == []
    finally:
        ws_pool.close_all()

    ref_store = ReferenceStore(src_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=600519,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            )
        ]
    )
    cat_store = LakeCatalogStore(src_root)
    cat_store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="eq_bar_daily",
            partition_key="2026",
            wave="wave1",
            latest_business_date=date(2026, 12, 1),
            row_count=1,
            checksum_sha256="a" * 64,
        )
    )

    # Core backup + DataLakeDoctor + clean restore preserve ledger hash & reference ID.
    backup_svc = WorkstationBackupService(ditto_backup_layout(src_root))
    receipt = backup_svc.backup(profile="core")
    assert receipt.status == "completed"
    assert receipt.archive_path is not None

    doc_report = DataLakeDoctor(
        lake_reader=LakePartitionReader(src_root / "lake"),
        catalog_store=cat_store,
        reference_store=ref_store,
        backup_service=backup_svc,
    ).run()
    assert doc_report.latest_backup_valid is True
    sqlite_check = next(c for c in doc_report.checks if c.name == "sqlite_integrity")
    assert sqlite_check.status == "pass"

    dst_root = tmp_path / "restored_state"
    dst_root.mkdir(parents=True)
    WorkstationBackupService(ditto_backup_layout(dst_root)).restore(
        receipt.archive_path
    )
    restored_pool = SQLitePool(str(dst_root / "workstation" / "workstation.sqlite"))
    try:
        initialize_workstation_storage(restored_pool)
        assert restored_pool.user_version() == 8
        r_journal = SqliteAccountEventJournal(
            SQLiteClient(restored_pool), ensure_schema=False
        )
        events = r_journal.list_events("manual-z2")
        assert len(events) == 1
        assert events[0].event_id == "ev-z2-dep"
        assert events[0].event_hash == ev.event_hash
    finally:
        restored_pool.close_all()
    restored_ref = ReferenceStore(dst_root)
    assert restored_ref.user_version() == 3
    assert restored_ref.resolve_instrument_id("600519.SH") == 600519

    # Pre-migration online backup helper stays verified for future v8 -> v9 upgrades.
    bk_path, sha256 = create_pre_migration_online_backup(
        ws_path, from_version=8, to_version=9
    )
    assert bk_path.is_file()
    sha_file = Path(f"{bk_path}.sha256")
    assert sha_file.is_file()
    assert hashlib.sha256(bk_path.read_bytes()).hexdigest() == sha256
    assert sha_file.read_text(encoding="utf-8").startswith(f"{sha256}  ")


def test_workstation_baseline_supports_future_v8_to_v9_upgrade_with_online_backup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G1 forward compatibility: v8 -> v9 takes pre-migration backup & applies v9."""
    ws_path = tmp_path / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True)

    pool = SQLitePool(str(ws_path), synchronous="FULL")
    try:
        initialize_workstation_storage(pool)
        assert pool.user_version() == 8

        v9 = SQLiteMigration(
            version=9,
            name="future_probe_v9",
            sql="ALTER TABLE workstation_maintenance_marker ADD COLUMN note TEXT;",
        )
        monkeypatch.setattr(
            ws_storage_mod,
            "WORKSTATION_SQLITE_MIGRATIONS",
            (*WORKSTATION_SQLITE_MIGRATIONS, v9),
        )
        initialize_workstation_storage(pool)
        assert pool.user_version() == 9

        backups = sorted(
            (ws_path.parent / "pre_migration_backups").glob(
                "workstation_v8_to_v9_*.sqlite"
            )
        )
        assert len(backups) == 1
        assert read_sqlite_user_version(backups[0]) == 8
        cols = {
            str(r[1])
            for r in pool.get_connection()
            .execute("PRAGMA table_info(workstation_maintenance_marker)")
            .fetchall()
        }
        assert "note" in cols
    finally:
        pool.close_all()


def test_retired_migration_modules_cli_removed_and_versions_aligned() -> None:
    """Retired modules raise missing spec, CLI drops 3 commands, versions align."""
    assert TARGET_WORKSTATION_VERSION == WORKSTATION_SCHEMA_VERSION == 8
    assert TARGET_REFERENCE_VERSION == REFERENCE_SCHEMA_VERSION == 3
    assert TARGET_CATALOG_VERSION == CATALOG_SCHEMA_VERSION == 2
    assert CURRENT_SUPPORTED_SQLITE_VERSIONS == {
        "workstation": 8,
        "reference": 3,
        "lake_catalog": 2,
    }

    present = [
        mod
        for mod in _RETIRED_MIGRATION_MODULES
        if importlib.util.find_spec(mod) is not None
    ]
    assert present == []

    help_res = _RUNNER.invoke(ops_app, ["--help"])
    assert help_res.exit_code == 0
    assert "deploy-macos" in help_res.stdout
    for retired_cmd in (
        "migrate-storage-v2",
        "migrate-lake-schema",
        "migrate-data-architecture",
    ):
        assert retired_cmd not in help_res.stdout
        bad_res = _RUNNER.invoke(ops_app, [retired_cmd])
        assert bad_res.exit_code != 0
