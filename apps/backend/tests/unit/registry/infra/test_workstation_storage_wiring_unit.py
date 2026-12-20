"""ADR 0024 Workstation storage wiring, dual-directory separation, and backups."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from dishka import make_container
from ditto_application.config.backup_spec import (
    ditto_backup_layout,
    latest_ditto_backup_receipt,
)
from ditto_apps.config.runtime import (
    RuntimePaths,
    override_data_root,
    override_state_root,
)
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_apps.registry.infra.workstation_storage import (
    WorkstationStorageProvider,
    initialize_workstation_storage,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.di import get_data_providers
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.metadata_service import MetadataService
from ditto_execution.di import ExecutionSQLiteClient
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import (
    FileLockManager,
    SQLiteClient,
    SQLitePool,
    WorkstationDatabase,
)


def test_app_container_binds_workstation_database_to_workstation_store(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))

    container = make_app_container()
    try:
        database = container.get(WorkstationDatabase)
        location = (
            database.pool.get_connection().execute("PRAGMA database_list").fetchone()[2]
        )
    finally:
        container.close()

    expected_ws = (tmp_path / "workstation/workstation.sqlite").resolve()
    assert Path(location).resolve() == expected_ws


def test_app_container_honors_explicit_trading_sqlite_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    override = tmp_path / "acceptance" / "q4-account-acceptance.sqlite3"
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "default-data"))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.setenv("DITTO_TRADING_SQLITE_PATH", str(override))

    container = make_app_container()
    try:
        database = container.get(WorkstationDatabase)
        location = (
            database.pool.get_connection().execute("PRAGMA database_list").fetchone()[2]
        )
    finally:
        container.close()

    assert Path(location).resolve() == override.resolve()


def test_app_container_consolidates_data_and_execution_sqlite_clients(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """ADR 0024 consolidates SQLiteClient & ExecutionSQLiteClient on workstation DB."""
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))

    container = make_app_container()
    try:
        data_client = container.get(SQLiteClient)
        execution_client = container.get(ExecutionSQLiteClient)
        data_location = data_client.conn.execute("PRAGMA database_list").fetchone()[2]
        execution_location = execution_client.conn.execute(
            "PRAGMA database_list"
        ).fetchone()[2]
    finally:
        container.close()

    expected = (tmp_path / "workstation/workstation.sqlite").resolve()
    assert Path(data_location).resolve() == expected
    assert Path(execution_location).resolve() == expected
    assert not (tmp_path / "metadata/metadata.sqlite").exists()


def test_app_container_workstation_backup_honors_custom_workstation_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """DI container binds one WorkstationBackupService with custom workstation path."""
    from ditto_application.processes.ingestion.system_actions import (
        SystemOperatorActions,
    )
    from ditto_data.ingestion.doctor import DataLakeDoctor
    from ditto_data.ingestion.wave_scheduler import (
        DataLakeWaveScheduler,
    )
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupService,
    )

    state_root = tmp_path / "workstation_root"
    custom_workstation = tmp_path / "external_ledger" / "custom-workstation.sqlite"
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_WORKSTATION_SQLITE_PATH", str(custom_workstation))
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    container = make_app_container()
    try:
        # Ensure workstation DB file exists at the custom override path.
        _ = container.get(WorkstationDatabase)
        assert custom_workstation.is_file()

        backup_svc = container.get(WorkstationBackupService)
        doctor = container.get(DataLakeDoctor)
        actions = container.get(SystemOperatorActions)
        scheduler = container.get(DataLakeWaveScheduler)

        assert backup_svc.db_path("workstation") == custom_workstation.resolve()

        # 1. /system operator action delegates to WorkstationBackupService (core)
        receipt = actions.backup_sqlite()
        assert receipt.status == "completed"
        assert receipt.included_dbs == ("workstation", "reference")
        assert receipt.archive_path is not None
        assert receipt.archive_path.is_file()
        assert latest_ditto_backup_receipt(state_root) is not None

        # 2. DataLakeDoctor inspects the SAME archive & receipt
        doc_report = doctor.run()
        assert doc_report.ok is True
        assert doc_report.latest_backup_valid is True
        backup_check = next(
            c for c in doc_report.checks if c.name == "sqlite_latest_backup"
        )
        assert backup_check.status == "pass"

        # 3. Wave 3 invokes the SAME WorkstationBackupService (dedups unchanged archive)
        wave3 = scheduler.run_wave(
            "wave3", target_date=date(2026, 6, 5), only_datasets=()
        )
        assert wave3.backup_created is True
        assert wave3.backup_status == "skipped_unchanged"
        assert wave3.backup_path == str(receipt.archive_path)
    finally:
        container.close()


def test_workstation_storage_skips_duplicate_executescript_ddl_after_migration(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """After v5 migration, providers skip duplicate executescript DDL."""
    from ditto_execution.audit import ExecutionAuditService
    from ditto_execution.contracts import BrokerEventDataPort
    from ditto_execution.paper.session import PaperSessionStorePort
    from ditto_execution.storage.sqlite.reconciliation import SQLiteRepairWorkflowStore
    from ditto_portfolio.account_ledger import AccountEventJournalPort

    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

    container = make_app_container()
    try:
        db = container.get(WorkstationDatabase)
        assert db.schema_initialized is True

        scripts_called: list[str] = []
        orig_executescript = ExecutionSQLiteClient.executescript

        def _spy_executescript(self: ExecutionSQLiteClient, sql: str) -> None:
            scripts_called.append(sql)
            orig_executescript(self, sql)

        monkeypatch.setattr(ExecutionSQLiteClient, "executescript", _spy_executescript)

        _ = container.get(ExecutionAuditService)
        _ = container.get(SQLiteRepairWorkflowStore)
        _ = container.get(AccountEventJournalPort)
        _ = container.get(PaperSessionStorePort)
        _ = container.get(BrokerEventDataPort)

        assert scripts_called == []
    finally:
        container.close()


def test_v2_cli_backup_keeps_the_ledger_when_the_env_adds_databases(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """DITTO_BACKUP_ENABLED_DBS=lake_catalog keeps workstation + reference in core."""
    import sqlite3
    from collections import namedtuple

    from ditto_application.processes.ingestion.cli_facade import (
        run_cli_core_backup,
    )
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupService,
    )

    state_root = tmp_path / "state_root"
    for relative in (
        "workstation/workstation.sqlite",
        "reference/reference.sqlite",
        "catalog/lake_catalog.sqlite",
    ):
        path = state_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
            conn.commit()
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "lake_catalog")
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    usage = namedtuple("usage", "total used free")
    svc = WorkstationBackupService(
        ditto_backup_layout(state_root),
        disk_usage_fn=lambda _: usage(total=1 << 40, used=0, free=50 * 1024**3),
    )

    receipt = run_cli_core_backup(svc, enabled_dbs=("lake_catalog",))

    assert receipt.status == "completed"
    assert receipt.included_dbs == ("workstation", "reference", "lake_catalog")


def test_v2_cli_backup_fails_closed_when_explicit_workstation_sqlite_path_missing(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Missing explicit DITTO_WORKSTATION_SQLITE_PATH must raise backup error."""
    from ditto_application.processes.ingestion.cli_facade import (
        run_cli_core_backup,
    )
    from ditto_apps.cli.commands.data import app as data_cli_app
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupError,
        WorkstationBackupService,
    )
    from typer.testing import CliRunner

    data_root = tmp_path / "data"
    state_root = tmp_path / "state"
    missing_workstation = tmp_path / "custom" / "missing-workstation.sqlite"
    assert not missing_workstation.exists()

    monkeypatch.setenv("DITTO_WORKSTATION_SQLITE_PATH", str(missing_workstation))
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    # 1. CLI `ditto data backup` fails closed with WorkstationBackupError.
    runner = CliRunner()
    with pytest.raises(WorkstationBackupError, match="missing"):
        runner.invoke(
            data_cli_app,
            [
                "backup",
                "--data-root",
                str(data_root),
                "--state-root",
                str(state_root),
            ],
            catch_exceptions=False,
        )

    # 2. Direct facade with explicit_workstation_path=True fails closed.
    svc = WorkstationBackupService(
        ditto_backup_layout(tmp_path),
        db_paths={
            "workstation": missing_workstation,
            "reference": tmp_path / "reference" / "reference.sqlite",
            "lake_catalog": tmp_path / "catalog" / "lake_catalog.sqlite",
        },
    )
    with pytest.raises(WorkstationBackupError, match="missing"):
        run_cli_core_backup(svc, explicit_workstation_path=True)


def _assert_d1_physical_sqlite_placement(state_root: Path) -> None:
    import sqlite3

    ws_db = state_root / "workstation" / "workstation.sqlite"
    assert not (state_root / "metadata" / "metadata.sqlite").exists()
    with sqlite3.connect(ws_db) as t_conn:
        assert t_conn.execute(
            "SELECT cooldown_minutes FROM alert_preferences "
            "WHERE rule_key = 'p1_trailing_stop'"
        ).fetchone() == (45,)
        assert t_conn.execute(
            "SELECT COUNT(*) FROM strategy_specs WHERE strategy_id = 'strat-d1-rpo0'"
        ).fetchone() == (1,)
        assert t_conn.execute(
            "SELECT COUNT(*) FROM strategy_portfolios WHERE portfolio_id = 'sp-d1-rpo0'"
        ).fetchone() == (1,)
        assert t_conn.execute(
            "SELECT COUNT(*) FROM screener_watched_filters "
            "WHERE screener_id = 'scr-d1-rpo0'"
        ).fetchone() == (1,)
        assert t_conn.execute(
            "SELECT COUNT(*) FROM screener_saved_runs WHERE run_id = 'run-d1-meta-only'"
        ).fetchone() == (1,)


def _assert_d1_restored_workstation_db(restored_db: Path) -> None:
    from ditto_application.processes.alerts.preferences_store import (
        SQLiteAlertPreferencesStore,
    )
    from ditto_strategy.specs.portfolio_store import SQLiteStrategyPortfolioStore
    from ditto_strategy.specs.store import (
        SQLiteScreenerStore,
        SQLiteStrategySpecStore,
    )

    restored_pool = SQLitePool(str(restored_db))
    try:
        assert restored_pool.user_version() == 6
        r_prefs = SQLiteAlertPreferencesStore(restored_pool).get_alert_preference(
            "p1_trailing_stop"
        )
        assert r_prefs is not None
        assert r_prefs.cooldown_minutes == 45
        assert r_prefs.macos_enabled is False
        assert r_prefs.email_enabled is True

        r_spec = SQLiteStrategySpecStore(restored_pool).get("strat-d1-rpo0")
        assert r_spec is not None
        assert r_spec.name == "D1 RPO0 Strategy"

        r_port = SQLiteStrategyPortfolioStore(restored_pool).get("sp-d1-rpo0")
        assert r_port is not None
        assert r_port.rebalance_sync_mode == "independent"
        assert len(r_port.members) == 2

        r_scr = SQLiteScreenerStore(
            restored_pool, filters_pool=restored_pool
        ).get_watched_filter("scr-d1-rpo0")
        assert r_scr is not None
        assert r_scr.name == "D1 Watched Screen"
    finally:
        restored_pool.close_all()


def test_d1_user_authored_tables_survive_core_backup_restore(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """D1: User-authored tables bind to workstation.sqlite v5 & survive core DR."""
    from datetime import UTC, datetime

    from ditto_application.processes.alerts.preferences_store import (
        AlertPreferenceInput,
        AlertPreferencesStorePort,
    )
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupService,
    )
    from ditto_strategy.specs.models import (
        AlphaRankingBlock,
        StrategySpec,
        UniverseMaskBlock,
    )
    from ditto_strategy.specs.portfolio_store import (
        SQLiteStrategyPortfolioStore,
        StrategyPortfolio,
        StrategyPortfolioMember,
    )
    from ditto_strategy.specs.screener import ScreenerRunSnapshot, ScreenerSpec
    from ditto_strategy.specs.store import (
        SQLiteScreenerStore,
        SQLiteStrategySpecStore,
    )

    state_root = tmp_path / "workstation_root"
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    now = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
    spec = StrategySpec(
        strategy_id="strat-d1-rpo0",
        version=1,
        name="D1 RPO0 Strategy",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
        created_at=now,
        updated_at=now,
    )
    portfolio = StrategyPortfolio(
        portfolio_id="sp-d1-rpo0",
        name="D1 Core Blend",
        weighting_mode="fixed",
        rebalance_sync_mode="independent",
        status="active",
        members=(
            StrategyPortfolioMember(
                strategy_id="strat-d1-rpo0", fixed_weight=0.6, enabled=True
            ),
            StrategyPortfolioMember(
                strategy_id="strat-d1-rpo0-b", fixed_weight=0.4, enabled=True
            ),
        ),
        created_at=now,
        updated_at=now,
    )
    watched_filter = ScreenerSpec(
        screener_id="scr-d1-rpo0",
        name="D1 Watched Screen",
        universe=UniverseMaskBlock(asset_class="stock"),
        alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
    )
    run_snap = ScreenerRunSnapshot(
        run_id="run-d1-meta-only",
        screener_id="scr-d1-rpo0",
        screener_name="D1 Watched Screen",
        spec_hash=watched_filter.spec_hash,
        trade_date=date(2026, 12, 16),
        as_of_phase="POST_CLOSE",
        candidates=(),
        created_at=now,
    )

    container = make_app_container()
    try:
        assert container.get(WorkstationDatabase).pool.user_version() == 6
        _ = container.get(ReferenceStore)
        container.get(AlertPreferencesStorePort).upsert_alert_preferences(
            [
                AlertPreferenceInput(
                    rule_key="p1_trailing_stop",
                    enabled=True,
                    macos_enabled=False,
                    email_enabled=True,
                    cooldown_minutes=45,
                )
            ]
        )
        container.get(SQLiteStrategySpecStore).save(spec)
        container.get(SQLiteStrategyPortfolioStore).create(portfolio)
        scr_store = container.get(SQLiteScreenerStore)
        scr_store.upsert_watched_filter(watched_filter, updated_at=now)
        scr_store.save_run(run_snap)

        _assert_d1_physical_sqlite_placement(state_root)
        receipt = container.get(WorkstationBackupService).backup(profile="core")
        assert receipt.status == "completed"
        assert receipt.included_dbs == ("workstation", "reference")
        assert receipt.archive_path is not None
    finally:
        container.close()

    sandbox_root = tmp_path / "dr_sandbox"
    sandbox_root.mkdir(parents=True, exist_ok=True)
    restore_receipt = WorkstationBackupService(
        ditto_backup_layout(sandbox_root)
    ).restore(receipt.archive_path)
    assert restore_receipt.restored_dbs == ("workstation", "reference")
    _assert_d1_restored_workstation_db(
        sandbox_root / "workstation" / "workstation.sqlite"
    )


def _assert_dual_root_isolation(dir_a: Path, dir_b: Path) -> None:
    """Verify dir_a owns Parquet lake ONLY and dir_b owns all 3 SQLite DBs + locks."""
    assert list((dir_a / "lake").rglob("*.parquet")), "expected Parquet under dirA/lake"
    assert not (dir_b / "lake").exists(), "dirB/lake must NOT be created"

    assert (dir_b / "workstation" / "workstation.sqlite").is_file()
    assert (dir_b / "reference" / "reference.sqlite").is_file()
    assert (dir_b / "catalog" / "lake_catalog.sqlite").is_file()
    assert (dir_b / "runtime" / "locks" / "dual_root_probe.lock").is_file()

    assert list(dir_a.rglob("*.sqlite*")) == []
    assert not (dir_a / "runtime").exists()
    # Only LakePartitionWriter's lake/.writer.lock may live inside dirA/lake;
    # all FileLockManager locks stay strictly under dirB/runtime/locks.
    assert [p.relative_to(dir_a).as_posix() for p in dir_a.rglob("*.lock")] == [
        "lake/.writer.lock"
    ]


def test_dual_directory_separation_isolates_parquet_lake_from_sqlite_and_locks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """--data-root (dirA) holds Parquet lake; --state-root (dirB) holds DBs + locks."""
    dir_a = (tmp_path / "external_data_root").resolve()
    dir_b = (tmp_path / "local_state_root").resolve()
    config_root = (tmp_path / "config").resolve()
    cache_root = (tmp_path / "cache").resolve()
    for path in (dir_a, dir_b, config_root, cache_root):
        path.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(config_root))
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache_root))
    for var in (
        "DITTO_DATA_ROOT",
        "DITTO_STATE_ROOT",
        "DITTO_WORKSTATION_SQLITE_PATH",
        "DITTO_TRADING_SQLITE_PATH",
        "SQLITE_PATH",
    ):
        monkeypatch.delenv(var, raising=False)

    with override_data_root(dir_a), override_state_root(dir_b):
        container = make_app_container()
        try:
            paths = container.get(RuntimePaths)
            assert (paths.data_root, paths.state_root) == (dir_a, dir_b)

            settings = container.get(DataStoreSettings)
            assert settings.resolved_data_root == dir_a
            assert settings.resolved_state_root == dir_b
            assert settings.resolved_lake_root == dir_a / "lake"
            assert settings.resolved_locks_dir == dir_b / "runtime" / "locks"

            # Touch all 3 active SQLite databases via DI container
            assert container.get(WorkstationDatabase).pool.user_version() == 6
            ref_store = container.get(ReferenceStore)
            cat_store = container.get(LakeCatalogStore)
            ref_store.upsert_trading_calendar("SSE", [(date(2026, 6, 1), True)])
            ref_store.upsert_instruments(
                [
                    InstrumentMasterRow(
                        instrument_id=100001,
                        ts_code="000001.SZ",
                        ticker="000001",
                        name="平安银行",
                        asset_class="stock",
                        exchange="SZSE",
                        board="main",
                        list_date=date(2010, 1, 1),
                        is_active=True,
                    )
                ]
            )

            # Write and read one Lake Parquet partition
            writer = container.get(LakePartitionWriter)
            bars = pl.DataFrame(
                {
                    "instrument_id": [100001],
                    "ticker": ["000001.SZ"],
                    "trade_date": [date(2026, 6, 1)],
                    "open": [10.0],
                    "high": [10.5],
                    "low": [9.8],
                    "close": [10.2],
                    "pre_close": [10.0],
                    "volume": [100_000.0],
                    "amount": [1_020_000.0],
                    "adj_factor": [1.0],
                    "up_limit": [11.0],
                    "down_limit": [9.0],
                    "limit_rule": ["main_10pct"],
                    "board": ["main"],
                    "is_suspended": [False],
                    "is_st": [False],
                    "is_limit_up": [False],
                    "is_limit_down": [False],
                    "is_one_word_limit": [False],
                    "adj_status": ["OK"],
                    "source": ["test"],
                }
            )
            writer.write_partition("eq_bars_daily", bars, partition_key="2026")

            queried = container.get(LakeQueryService).query(
                "eq_bars_daily",
                clock=QueryClock.post_close(date(2026, 6, 1)),
                instrument_ids=[100001],
            )
            assert queried.height == 1
            assert float(queried["close"][0]) == pytest.approx(10.2)
            assert cat_store.get_watermark("eq_bars_daily") is not None

            # Acquire a FileLockManager lock
            with container.get(FileLockManager).acquire("dual_root_probe"):
                assert (dir_b / "runtime" / "locks" / "dual_root_probe.lock").is_file()
        finally:
            container.close()

    _assert_dual_root_isolation(dir_a, dir_b)


def test_standalone_get_data_providers_opens_v5_workstation_without_error(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Standalone get_data_providers() works cleanly against a v5 workstation.sqlite."""
    state_root = tmp_path / "v5_state"
    ws_path = state_root / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    seed_pool = SQLitePool(str(ws_path))
    try:
        initialize_workstation_storage(seed_pool)
        assert seed_pool.user_version() == 6
    finally:
        seed_pool.close_all()

    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("SQLITE_PATH", raising=False)

    container = make_container(
        ConfigProvider(),
        WorkstationStorageProvider(),
        *get_data_providers(),
    )
    try:
        client = container.get(SQLiteClient)
        assert int(client.conn.execute("PRAGMA user_version").fetchone()[0]) == 6
        assert isinstance(container.get(ReferenceStore), ReferenceStore)
        assert isinstance(container.get(LakeCatalogStore), LakeCatalogStore)
        assert isinstance(container.get(MetadataService), MetadataService)
        assert isinstance(container.get(FileLockManager), FileLockManager)
    finally:
        container.close()
