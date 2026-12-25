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

import asyncio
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
    BASELINE_WORKSTATION_VERSION,
    CURRENT_SUPPORTED_SQLITE_VERSIONS,
    MIN_SUPPORTED_SQLITE_VERSIONS,
    TARGET_CATALOG_VERSION,
    TARGET_REFERENCE_VERSION,
    TARGET_WORKSTATION_VERSION,
)
from ditto_application.research import open_research_client
from ditto_apps.cli.commands.ops import app as ops_app
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.infra import workstation_storage as ws_storage_mod
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_apps.registry.infra.workstation_storage import (
    WORKSTATION_BASELINE_VERSION,
    WORKSTATION_SCHEMA_VERSION,
    create_pre_migration_online_backup,
    initialize_workstation_storage,
    workstation_sqlite_migrations,
)
from ditto_data.catalog.lake_catalog_store import (
    CATALOG_BASELINE_VERSION,
    CATALOG_SCHEMA_VERSION,
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_data.config import DataSourceSettings
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import (
    REFERENCE_BASELINE_VERSION,
    REFERENCE_SCHEMA_VERSION,
    ReferenceStore,
)
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    ConfigInitError,
    Environment,
    InitScope,
    SQLiteClient,
    SQLiteMigration,
    SQLiteMigrationError,
    SQLitePool,
    UnsupportedHistoricalSchemaVersionError,
    WorkstationDatabase,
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
                vendor_code="600519.SH",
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
            "workstation_sqlite_migrations",
            lambda: (*workstation_sqlite_migrations(), v9),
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
    assert (
        TARGET_WORKSTATION_VERSION
        == WORKSTATION_SCHEMA_VERSION
        == BASELINE_WORKSTATION_VERSION
        == WORKSTATION_BASELINE_VERSION
        == 8
    )
    assert (
        TARGET_REFERENCE_VERSION
        == REFERENCE_SCHEMA_VERSION
        == REFERENCE_BASELINE_VERSION
        == 3
    )
    assert (
        TARGET_CATALOG_VERSION
        == CATALOG_SCHEMA_VERSION
        == CATALOG_BASELINE_VERSION
        == 2
    )
    assert CURRENT_SUPPORTED_SQLITE_VERSIONS == {
        "workstation": 8,
        "reference": 3,
        "lake_catalog": 2,
    }
    assert MIN_SUPPORTED_SQLITE_VERSIONS == {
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


def test_startup_coordinator_and_lifespan_refuse_historical_v5_without_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B1: Startup coordinator and FastAPI lifespan never mutate historical v5 DB."""
    from ditto_apps.main import lifespan
    from ditto_apps.registry.container import make_async_app_container
    from ditto_platform.foundation import reset_for_testing
    from fastapi import FastAPI

    state_root = tmp_path / "historical_srv"
    ws_db = state_root / "workstation" / "workstation.sqlite"
    ws_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(ws_db)) as conn:
        conn.execute("CREATE TABLE risk_events (event_id TEXT PRIMARY KEY)")
        conn.execute("PRAGMA user_version = 5")
        conn.commit()
    original_bytes = ws_db.read_bytes()

    # 1. ConfigInitCoordinator (with WorkstationDb + R4RiskSchema providers) fails
    #    closed without writing singular risk_event or WAL files onto v5 DB.
    coordinator = ConfigProvider().init_coordinator(
        DataStoreSettings(data_root=state_root, state_root=state_root),
        DataSourceSettings(tushare_token="test-token"),
        Environment.TESTING,
    )
    with pytest.raises(ConfigInitError) as init_exc:
        coordinator.initialize(scope=InitScope.STARTUP, data_root=state_root)
    assert "workstation_db" in init_exc.value.failed_providers
    assert "risk_schema" in init_exc.value.failed_providers
    assert ws_db.read_bytes() == original_bytes
    assert not Path(f"{ws_db}-wal").exists()

    # 2. Full FastAPI lifespan raises UnsupportedHistoricalSchemaVersionError directly
    #    and leaves the historical v5 DB byte-for-byte untouched on disk.
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_DATA_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    for var in (
        "SQLITE_PATH",
        "DITTO_WORKSTATION_SQLITE_PATH",
    ):
        monkeypatch.delenv(var, raising=False)

    async def _enter_lifespan() -> None:
        reset_for_testing()
        runtime_app = FastAPI()
        runtime_app.state.dishka_container = make_async_app_container()
        try:
            async with lifespan(runtime_app):
                pass  # pragma: no cover - must fail before yielding
        finally:
            await runtime_app.state.dishka_container.close()
            reset_for_testing()

    with pytest.raises(UnsupportedHistoricalSchemaVersionError) as srv_exc:
        asyncio.run(_enter_lifespan())
    assert srv_exc.value.current_version == 5
    assert srv_exc.value.required_version == 8

    with closing(sqlite3.connect(ws_db)) as conn:
        tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert tables == {"risk_events"}
        assert read_sqlite_user_version(conn) == 5
    assert ws_db.read_bytes() == original_bytes
    assert not Path(f"{ws_db}-wal").exists()


def test_readonly_stores_and_research_client_fail_closed_on_wrong_versions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B2/W3: read_only=True opens and ResearchClient reject historical/future/v0."""
    # Seed valid live v8 / v3 / v2 root first -> read_only opens succeed.
    live_root = tmp_path / "live"
    ws_path = live_root / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True)
    ws_pool = SQLitePool(str(ws_path), synchronous="FULL")
    try:
        initialize_workstation_storage(ws_pool)
    finally:
        ws_pool.close_all()
    ReferenceStore(live_root)
    LakeCatalogStore(live_root)

    assert ReferenceStore(live_root, read_only=True).user_version() == 3
    assert LakeCatalogStore(live_root, read_only=True).user_version() == 2
    assert open_research_client(live_root).read_only is True

    from ditto_apps.registry.infra.init_providers import RiskSchemaInitProvider

    r4_provider = RiskSchemaInitProvider()
    assert r4_provider.check(live_root) is False
    assert r4_provider.initialize(live_root).success is True

    monkeypatch.setenv("DITTO_STATE_ROOT", str(live_root))
    monkeypatch.setenv("DITTO_DATA_ROOT", str(live_root))
    for var in (
        "SQLITE_PATH",
        "DITTO_WORKSTATION_SQLITE_PATH",
    ):
        monkeypatch.delenv(var, raising=False)
    ro_container = make_app_container(read_only_workstation=True)
    try:
        assert ro_container.get(WorkstationDatabase).pool.user_version() == 8
    finally:
        ro_container.close()

    # Historical workstation v7 rejected by read_only DI container & ResearchClient
    # (both read_only=True and read_only=False) without mutating disk.
    bad_ws_root = tmp_path / "bad_ws_v7"
    ReferenceStore(bad_ws_root)
    LakeCatalogStore(bad_ws_root)
    bad_ws = bad_ws_root / "workstation" / "workstation.sqlite"
    bad_ws.parent.mkdir(parents=True)
    with closing(sqlite3.connect(bad_ws)) as conn:
        conn.execute("CREATE TABLE legacy_only (id INTEGER PRIMARY KEY)")
        conn.execute("PRAGMA user_version = 7")
        conn.commit()
    ws_before = bad_ws.read_bytes()

    monkeypatch.setenv("DITTO_STATE_ROOT", str(bad_ws_root))
    monkeypatch.setenv("DITTO_DATA_ROOT", str(bad_ws_root))
    bad_container = make_app_container(read_only_workstation=True)
    try:
        with pytest.raises(UnsupportedHistoricalSchemaVersionError) as exc_di:
            bad_container.get(WorkstationDatabase)
        assert exc_di.value.current_version == 7
        assert exc_di.value.required_version == 8
    finally:
        bad_container.close()

    for ro_flag in (True, False):
        with pytest.raises(UnsupportedHistoricalSchemaVersionError) as exc_sdk:
            open_research_client(bad_ws_root, read_only=ro_flag)
        assert exc_sdk.value.current_version == 7
    assert bad_ws.read_bytes() == ws_before

    # Future v9 and uninitialized v0 workstation DB rejected by open_research_client.
    for ws_ver in (9, 0):
        ws_err_root = tmp_path / f"ws_sdk_v{ws_ver}"
        ReferenceStore(ws_err_root)
        LakeCatalogStore(ws_err_root)
        ws_err_db = ws_err_root / "workstation" / "workstation.sqlite"
        ws_err_db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(ws_err_db)) as conn:
            conn.execute(f"PRAGMA user_version = {ws_ver}")
            conn.commit()
        with pytest.raises(SQLiteMigrationError):
            open_research_client(ws_err_root, read_only=True)

    # Uninitialized v0 and future v9/v4/v3 rejected in read_only mode.
    for db_ver, expected_err in (
        (0, SQLiteMigrationError),
        (2, UnsupportedHistoricalSchemaVersionError),
        (4, SQLiteMigrationError),
    ):
        r_root = tmp_path / f"ref_ro_v{db_ver}"
        r_db = r_root / "reference" / "reference.sqlite"
        r_db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(r_db)) as conn:
            conn.execute(f"PRAGMA user_version = {db_ver}")
            conn.commit()
        with pytest.raises(expected_err):
            ReferenceStore(r_root, read_only=True)

    for db_ver, expected_err in (
        (0, SQLiteMigrationError),
        (1, UnsupportedHistoricalSchemaVersionError),
        (3, SQLiteMigrationError),
    ):
        c_root = tmp_path / f"cat_ro_v{db_ver}"
        c_db = c_root / "catalog" / "lake_catalog.sqlite"
        c_db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(c_db)) as conn:
            conn.execute(f"PRAGMA user_version = {db_ver}")
            conn.commit()
        with pytest.raises(expected_err):
            LakeCatalogStore(c_root, read_only=True)


def test_r4_init_provider_and_writable_research_client_never_poison_disk(
    tmp_path: Path,
) -> None:
    """Missing DB for R4 provider and legacy v0/v7 DBs for SDK never mutate disk."""
    from ditto_apps.registry.infra.init_providers import RiskSchemaInitProvider

    # 1. RiskSchemaInitProvider never creates a poisoned 3-table v0 DB when absent.
    missing_root = tmp_path / "missing_ws_for_r4"
    r4_missing = RiskSchemaInitProvider().initialize(missing_root)
    assert r4_missing.success is False
    assert not (missing_root / "workstation" / "workstation.sqlite").exists()

    # 2. Writable ResearchClient rejects non-empty legacy v0 workstation DB with
    #    zero disk mutation and zero reference/catalog creation.
    legacy_v0_root = tmp_path / "sdk_legacy_v0"
    legacy_v0_db = legacy_v0_root / "workstation" / "workstation.sqlite"
    legacy_v0_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(legacy_v0_db)) as conn:
        conn.execute("CREATE TABLE legacy_universe (id INTEGER PRIMARY KEY)")
        conn.commit()
    legacy_v0_bytes = legacy_v0_db.read_bytes()
    with pytest.raises(SQLiteMigrationError, match="non-empty unversioned"):
        open_research_client(legacy_v0_root, read_only=False)
    assert legacy_v0_db.read_bytes() == legacy_v0_bytes
    assert not Path(f"{legacy_v0_db}-wal").exists()
    assert not (legacy_v0_root / "reference" / "reference.sqlite").exists()
    assert not (legacy_v0_root / "catalog" / "lake_catalog.sqlite").exists()

    # 3. Writable ResearchClient rejects historical v7 workstation DB before touching
    #    reference or lake_catalog stores.
    iso_v7_root = tmp_path / "sdk_isolated_v7"
    iso_v7_db = iso_v7_root / "workstation" / "workstation.sqlite"
    iso_v7_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(iso_v7_db)) as conn:
        conn.execute("PRAGMA user_version = 7")
        conn.commit()
    with pytest.raises(UnsupportedHistoricalSchemaVersionError):
        open_research_client(iso_v7_root, read_only=False)
    assert not (iso_v7_root / "reference" / "reference.sqlite").exists()
    assert not (iso_v7_root / "catalog" / "lake_catalog.sqlite").exists()

    # 4. Writable ResearchClient rejects historical lake_catalog v1 without creating
    #    reference.sqlite first.
    iso_cat_root = tmp_path / "sdk_isolated_cat_v1"
    iso_cat_db = iso_cat_root / "catalog" / "lake_catalog.sqlite"
    iso_cat_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(iso_cat_db)) as conn:
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    with pytest.raises(UnsupportedHistoricalSchemaVersionError):
        open_research_client(iso_cat_root, read_only=False)
    assert not (iso_cat_root / "reference" / "reference.sqlite").exists()


def test_pre_z4_v8_workstation_upgrades_ledger_event_ticker_column_with_backup(
    tmp_path: Path,
) -> None:
    """Pre-Z4 v8 workstation DB rebuilds ledger_event.ticker with online backup."""
    ws_dir = tmp_path / "pre_z4_v8"
    ws_dir.mkdir(parents=True)
    ws_db = ws_dir / "workstation.sqlite"

    # Build a v8 DB then downgrade ledger_event.ticker to pre-Z4 $.ts_code expression.
    init_pool = SQLitePool(str(ws_db), synchronous="FULL")
    try:
        initialize_workstation_storage(init_pool)
    finally:
        init_pool.close_all()

    with closing(sqlite3.connect(ws_db)) as conn:
        conn.executescript(
            """
            PRAGMA foreign_keys = OFF;
            DROP TABLE ledger_event;
            CREATE TABLE ledger_event (
                event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                account_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
                trade_date TEXT GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.trade_date')
                ) STORED,
                event_type TEXT GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.event_type')
                ) STORED,
                instrument_id INTEGER GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.instrument_id')
                ) STORED,
                ticker TEXT GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.ts_code')
                ) STORED,
                FOREIGN KEY (account_id) REFERENCES ledger_account(account_id),
                UNIQUE (account_id, idempotency_key)
            ) STRICT;
            PRAGMA foreign_keys = ON;
            """
        )
        conn.execute(
            "INSERT INTO ledger_account VALUES (?, ?, ?, ?, ?)",
            ("acct-pre-z4", "manual", "Pre Z4", "2026-01-01T00:00:00+00:00", "CNY"),
        )
        conn.execute(
            "INSERT INTO ledger_event "
            "(event_id, account_id, idempotency_key, event_hash, payload_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "ev-legacy",
                "acct-pre-z4",
                "idem-legacy",
                "hash-legacy",
                '{"trade_date":"2026-01-05","event_type":"buy",'
                '"instrument_id":101,"ts_code":"600519.SH"}',
            ),
        )
        conn.commit()

    upgrade_pool = SQLitePool(str(ws_db), synchronous="FULL")
    try:
        initialize_workstation_storage(upgrade_pool)
        uconn = upgrade_pool.get_connection()
        ddl = str(
            uconn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type = 'table' AND name = 'ledger_event'"
            ).fetchone()[0]
        )
        assert "$.ticker" in ddl
        uconn.execute(
            "INSERT INTO ledger_event "
            "(event_id, account_id, idempotency_key, event_hash, payload_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                "ev-post-z4",
                "acct-pre-z4",
                "idem-post-z4",
                "hash-post-z4",
                '{"trade_date":"2026-01-06","event_type":"sell",'
                '"instrument_id":101,"ticker":"600519.SH"}',
            ),
        )
        uconn.commit()
        rows = uconn.execute(
            "SELECT event_id, ticker FROM ledger_event ORDER BY event_seq"
        ).fetchall()
        assert [(str(r[0]), str(r[1])) for r in rows] == [
            ("ev-legacy", "600519.SH"),
            ("ev-post-z4", "600519.SH"),
        ]
    finally:
        upgrade_pool.close_all()

    backups = list(
        (ws_dir / "pre_migration_backups").glob("workstation_v8_to_v8_*.sqlite")
    )
    assert len(backups) == 1


def test_pre_z5_v3_reference_sqlite_handles_readonly_and_backfills_par_value(
    tmp_path: Path,
) -> None:
    """Z5/G1: pre-Z5 v3 reference.sqlite opens read-only & upgrades par_value."""
    state_root = tmp_path / "pre_z5_ref"
    ref_dir = state_root / "reference"
    ref_dir.mkdir(parents=True)
    ref_db = ref_dir / "reference.sqlite"

    # Build a pre-Z5 v3 reference.sqlite whose `instrument` table lacks `par_value`
    from pathlib import Path as _Path

    schema_sql = (
        _Path("packages/data/src/ditto_data/reference/reference_schema.sql")
        .read_text(encoding="utf-8")
        .replace(
            "    par_value REAL NOT NULL DEFAULT 1.0 CHECK (par_value > 0.0),\n",
            "",
        )
    )
    with closing(sqlite3.connect(ref_db)) as conn:
        conn.executescript(schema_sql)
        conn.executemany(
            """
            INSERT INTO instrument (
                instrument_id, vendor_code, ticker, name, asset_class, exchange,
                board, market_region, currency, list_date, delist_date,
                is_active, updated_at
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?,
                'CN', 'CNY', '2010-01-04', NULL, 1, '2026-01-01T00:00:00Z'
            )
            """,
            [
                (101, "601899.SH", "601899", "紫金矿业", "stock", "SSE", "main"),
                (102, "603993.SH", "603993", "洛阳钼业", "stock", "SSE", "main"),
                (103, "600519.SH", "600519", "贵州茅台", "stock", "SSE", "main"),
            ],
        )
        conn.execute("PRAGMA user_version = 3")
        conn.commit()

    # 1. Read-only open on un-upgraded v3 file succeeds and derives statutory par_value
    ro_store = ReferenceStore(state_root=state_root, read_only=True)
    inst_101 = ro_store.get_instrument(101)
    assert inst_101 is not None
    assert inst_101.par_value == pytest.approx(0.1)
    assert [r.par_value for r in ro_store.list_instruments()] == [
        pytest.approx(0.1),
        pytest.approx(0.2),
        pytest.approx(1.0),
    ]

    # 2. Read-write open creates backup, adds par_value column & backfills keeping v3
    rw_store = ReferenceStore(state_root=state_root)
    assert rw_store.user_version() == 3
    assert (ref_dir / "reference.sqlite.pre_par_value.bak").is_file()
    with closing(sqlite3.connect(ref_db)) as conn:
        rows = conn.execute(
            "SELECT vendor_code, par_value FROM instrument ORDER BY instrument_id"
        ).fetchall()
    assert rows == [
        ("601899.SH", pytest.approx(0.1)),
        ("603993.SH", pytest.approx(0.2)),
        ("600519.SH", pytest.approx(1.0)),
    ]

    # 3. Explicit par_value=1.0 override on 601899.SH survives reopen (NOOP_READY)
    from ditto_data.reference import InstrumentRegistrationSpec

    rw_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="601899.SH",
                ticker="601899",
                name="紫金矿业",
                asset_class="stock",
                exchange="SSE",
                board="main",
                par_value=1.0,
            )
        ]
    )
    reopened = ReferenceStore(state_root=state_root)
    reopened_101 = reopened.get_instrument(101)
    assert reopened_101 is not None
    assert reopened_101.par_value == pytest.approx(1.0)

    # 4. Non-finite par_value (+inf / NaN) rejected fail-closed without poisoning DB
    for bad_par in (float("inf"), float("nan")):
        with pytest.raises(ValueError, match="par_value"):
            reopened.register_instruments(
                [
                    InstrumentRegistrationSpec(
                        asset_class="stock",
                        vendor_code="600000.SH",
                        exchange="SSE",
                        par_value=bad_par,
                    )
                ]
            )
        with pytest.raises(ValueError, match="par_value"):
            reopened.register_instruments(
                [
                    {
                        "asset_class": "stock",
                        "vendor_code": "600000.SH",
                        "exchange": "SSE",
                        "par_value": str(bad_par),
                    }
                ]
            )
    assert len(reopened.list_instruments()) == 3
