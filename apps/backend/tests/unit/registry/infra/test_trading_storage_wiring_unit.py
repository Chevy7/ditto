"""Dedicated trading recovery-unit composition contract."""

from __future__ import annotations

from pathlib import Path

from ditto_apps.registry.container import make_app_container
from ditto_execution.di import ExecutionDatabase, ExecutionSQLiteClient
from ditto_platform.foundation import SQLiteClient


def test_app_container_binds_execution_database_to_trading_store(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))

    container = make_app_container()
    try:
        database = container.get(ExecutionDatabase)
        location = (
            database.pool.get_connection().execute("PRAGMA database_list").fetchone()[2]
        )
    finally:
        container.close()

    expected_ws = (tmp_path / "workstation/workstation.sqlite").resolve()
    assert Path(location).resolve() == expected_ws


def test_app_container_honors_explicit_trading_sqlite_override(
    monkeypatch,
    tmp_path: Path,
) -> None:
    override = tmp_path / "acceptance" / "q4-account-acceptance.sqlite3"
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "default-data"))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.setenv("DITTO_TRADING_SQLITE_PATH", str(override))

    container = make_app_container()
    try:
        database = container.get(ExecutionDatabase)
        location = (
            database.pool.get_connection().execute("PRAGMA database_list").fetchone()[2]
        )
    finally:
        container.close()

    assert Path(location).resolve() == override.resolve()


def test_app_container_keeps_data_and_execution_sqlite_clients_distinct(
    monkeypatch,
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


def test_app_container_workstation_backup_honors_custom_trading_path(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """DI container binds one WorkstationBackupService with custom workstation path."""
    from datetime import date

    from ditto_application.processes.ingestion.doctor_v2 import DataLakeDoctorV2
    from ditto_application.processes.ingestion.system_v2_actions import (
        SystemV2OperatorActions,
    )
    from ditto_application.processes.ingestion.wave_scheduler import (
        DataLakeWaveScheduler,
    )
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupService,
        latest_workstation_backup_receipt,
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
        _ = container.get(ExecutionDatabase)
        assert custom_workstation.is_file()

        backup_svc = container.get(WorkstationBackupService)
        doctor = container.get(DataLakeDoctorV2)
        actions = container.get(SystemV2OperatorActions)
        scheduler = container.get(DataLakeWaveScheduler)

        assert backup_svc.db_path("workstation") == custom_workstation.resolve()

        # 1. /system operator action delegates to WorkstationBackupService (core)
        receipt = actions.backup_sqlite()
        assert receipt.status == "completed"
        assert receipt.included_dbs == ("workstation", "reference")
        assert receipt.archive_path is not None
        assert receipt.archive_path.is_file()
        assert latest_workstation_backup_receipt(state_root) is not None

        # 2. DataLakeDoctorV2 inspects the SAME archive & receipt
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


def test_trading_storage_skips_duplicate_executescript_ddl_after_migration(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """After trading.sqlite v1 migration, providers skip duplicate executescript DDL."""
    from ditto_execution.audit import ExecutionAuditService
    from ditto_execution.contracts import BrokerEventDataPort
    from ditto_execution.paper.session import PaperSessionStorePort
    from ditto_execution.storage.sqlite.reconciliation import SQLiteRepairWorkflowStore
    from ditto_portfolio.account_ledger import AccountEventJournalPort

    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

    container = make_app_container()
    try:
        db = container.get(ExecutionDatabase)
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
    monkeypatch,
    tmp_path: Path,
) -> None:
    """DITTO_BACKUP_ENABLED_DBS=lake_catalog keeps workstation + reference in core."""
    import sqlite3
    from collections import namedtuple

    from ditto_application.processes.ingestion.v2_cli_facade import (
        run_v2_cli_core_backup,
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
        state_root,
        disk_usage_fn=lambda _: usage(total=1 << 40, used=0, free=50 * 1024**3),
    )

    receipt = run_v2_cli_core_backup(svc, enabled_dbs=("lake_catalog",))

    assert receipt.status == "completed"
    assert receipt.included_dbs == ("workstation", "reference", "lake_catalog")


def test_v2_cli_backup_fails_closed_when_explicit_trading_sqlite_path_missing(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """Missing explicit DITTO_WORKSTATION_SQLITE_PATH must raise backup error."""
    import pytest
    from ditto_application.processes.ingestion.v2_cli_facade import (
        run_v2_cli_core_backup,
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
        tmp_path,
        db_paths={
            "workstation": missing_workstation,
            "reference": tmp_path / "reference" / "reference.sqlite",
            "lake_catalog": tmp_path / "catalog" / "lake_catalog.sqlite",
        },
    )
    with pytest.raises(WorkstationBackupError, match="missing"):
        run_v2_cli_core_backup(svc, explicit_workstation_path=True)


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
            "SELECT COUNT(*) FROM strategy_specs_v3 WHERE strategy_id = 'strat-d1-rpo0'"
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


def _assert_d1_restored_trading_db(restored_db: Path) -> None:
    from ditto_data.state.control_store import SQLiteAlertPreferencesStore
    from ditto_platform.foundation.db import SQLitePool
    from ditto_strategy.spec_v3.portfolio_store import SQLiteStrategyPortfolioStore
    from ditto_strategy.spec_v3.store import (
        SQLiteScreenerV2Store,
        SQLiteStrategySpecV3Store,
    )

    restored_pool = SQLitePool(str(restored_db))
    try:
        assert restored_pool.user_version() == 5
        r_prefs = SQLiteAlertPreferencesStore(restored_pool).get_alert_preference(
            "p1_trailing_stop"
        )
        assert r_prefs is not None
        assert r_prefs.cooldown_minutes == 45
        assert r_prefs.macos_enabled is False
        assert r_prefs.email_enabled is True

        r_spec = SQLiteStrategySpecV3Store(restored_pool).get("strat-d1-rpo0")
        assert r_spec is not None
        assert r_spec.name == "D1 RPO0 Strategy"

        r_port = SQLiteStrategyPortfolioStore(restored_pool).get("sp-d1-rpo0")
        assert r_port is not None
        assert r_port.rebalance_sync_mode == "independent"
        assert len(r_port.members) == 2

        r_scr = SQLiteScreenerV2Store(
            restored_pool, filters_pool=restored_pool
        ).get_watched_filter("scr-d1-rpo0")
        assert r_scr is not None
        assert r_scr.name == "D1 Watched Screen"
    finally:
        restored_pool.close_all()


def test_d1_user_authored_tables_live_in_trading_sqlite_and_survive_core_backup_restore(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """D1: User-authored tables bind to workstation.sqlite v5 & survive core DR."""
    from datetime import UTC, date, datetime

    from ditto_data.state.control_store import (
        AlertPreferenceInput,
        AlertPreferencesStorePort,
        StateControlStore,
    )
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupService,
    )
    from ditto_strategy.spec_v3.models import (
        AlphaRankingBlock,
        StrategySpecV3,
        UniverseMaskBlock,
    )
    from ditto_strategy.spec_v3.portfolio_store import (
        SQLiteStrategyPortfolioStore,
        StrategyPortfolio,
        StrategyPortfolioMember,
    )
    from ditto_strategy.spec_v3.screener import ScreenerRunSnapshot, ScreenerSpec
    from ditto_strategy.spec_v3.store import (
        SQLiteScreenerV2Store,
        SQLiteStrategySpecV3Store,
    )

    state_root = tmp_path / "workstation_root"
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    now = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
    spec = StrategySpecV3(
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
        assert container.get(ExecutionDatabase).pool.user_version() == 5
        _ = container.get(StateControlStore)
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
        container.get(SQLiteStrategySpecV3Store).save(spec)
        container.get(SQLiteStrategyPortfolioStore).create(portfolio)
        scr_store = container.get(SQLiteScreenerV2Store)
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
    restore_receipt = WorkstationBackupService(sandbox_root).restore(
        receipt.archive_path
    )
    assert restore_receipt.restored_dbs == ("workstation", "reference")
    _assert_d1_restored_trading_db(sandbox_root / "workstation" / "workstation.sqlite")


def _seed_legacy_d1_dbs(state_root: Path) -> None:
    import sqlite3
    from datetime import UTC, datetime

    from ditto_platform.foundation.db import SQLitePool
    from ditto_strategy.spec_v3.models import (
        AlphaRankingBlock,
        StrategySpecV3,
        UniverseMaskBlock,
    )
    from ditto_strategy.spec_v3.portfolio_store import (
        SQLiteStrategyPortfolioStore,
        StrategyPortfolio,
        StrategyPortfolioMember,
    )
    from ditto_strategy.spec_v3.screener import ScreenerSpec
    from ditto_strategy.spec_v3.store import (
        SQLiteScreenerV2Store,
        SQLiteStrategySpecV3Store,
    )

    (state_root / "metadata").mkdir(parents=True, exist_ok=True)
    (state_root / "state").mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(state_root / "state" / "ditto.sqlite") as conn:
        conn.execute(
            """
            CREATE TABLE alert_preferences (
                rule_key TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL,
                macos_enabled INTEGER NOT NULL,
                email_enabled INTEGER NOT NULL,
                cooldown_minutes INTEGER NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO alert_preferences (
                rule_key, enabled, macos_enabled, email_enabled,
                cooldown_minutes, updated_at
            ) VALUES (
                'p0_disk_space_breaker', 1, 1, 0, 15, '2026-12-10T08:00:00+00:00'
            )
            """
        )
        conn.commit()
    now = datetime(2026, 12, 10, 8, 0, tzinfo=UTC)
    meta_pool = SQLitePool(str(state_root / "metadata" / "metadata.sqlite"))
    try:
        spec_store = SQLiteStrategySpecV3Store(meta_pool)
        spec_store.init_schema()
        spec_store.save(
            StrategySpecV3(
                strategy_id="strat-legacy-1",
                version=1,
                name="Legacy Strat",
                universe=UniverseMaskBlock(asset_class="stock"),
                alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
                created_at=now,
                updated_at=now,
            )
        )
        port_store = SQLiteStrategyPortfolioStore(meta_pool)
        port_store.init_schema()
        port_store.create(
            StrategyPortfolio(
                portfolio_id="sp-legacy-1",
                name="Legacy Portfolio",
                weighting_mode="fixed",
                rebalance_sync_mode="unified",
                status="active",
                members=(
                    StrategyPortfolioMember(
                        strategy_id="strat-legacy-1", fixed_weight=0.5, enabled=True
                    ),
                    StrategyPortfolioMember(
                        strategy_id="strat-legacy-2", fixed_weight=0.5, enabled=True
                    ),
                ),
                created_at=now,
                updated_at=now,
            )
        )
        scr_store = SQLiteScreenerV2Store(meta_pool)
        scr_store.init_schema()
        scr_store.upsert_watched_filter(
            ScreenerSpec(
                screener_id="scr-legacy-1",
                name="Legacy Filter",
                universe=UniverseMaskBlock(asset_class="stock"),
                alpha=AlphaRankingBlock(composite_expression="cs_zscore(ret_20d)"),
            ),
            updated_at=now,
        )
    finally:
        meta_pool.close_all()


def test_d1_legacy_backfill_migrates_without_overwriting_newer_trading_rows(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """D1: Legacy rows in ditto/metadata backfill once without clobbering trading."""
    from ditto_data.state.control_store import (
        AlertPreferenceInput,
        AlertPreferencesStorePort,
    )
    from ditto_strategy.spec_v3.portfolio_store import SQLiteStrategyPortfolioStore
    from ditto_strategy.spec_v3.store import (
        SQLiteScreenerV2Store,
        SQLiteStrategySpecV3Store,
    )

    state_root = tmp_path / "legacy_workstation"
    _seed_legacy_d1_dbs(state_root)
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

    c1 = make_app_container()
    try:
        prefs1 = c1.get(AlertPreferencesStorePort)
        p0 = prefs1.get_alert_preference("p0_disk_space_breaker")
        assert p0 is not None
        assert p0.cooldown_minutes == 15
        assert p0.email_enabled is False

        assert c1.get(SQLiteStrategySpecV3Store).get("strat-legacy-1") is not None
        assert c1.get(SQLiteStrategyPortfolioStore).get("sp-legacy-1") is not None
        assert (
            c1.get(SQLiteScreenerV2Store).get_watched_filter("scr-legacy-1") is not None
        )

        prefs1.upsert_alert_preferences(
            [
                AlertPreferenceInput(
                    rule_key="p0_disk_space_breaker",
                    enabled=True,
                    macos_enabled=True,
                    email_enabled=True,
                    cooldown_minutes=90,
                )
            ]
        )
    finally:
        c1.close()

    # Second startup must NOT overwrite trading.sqlite's newer row with legacy data.
    c2 = make_app_container()
    try:
        p0_after = c2.get(AlertPreferencesStorePort).get_alert_preference(
            "p0_disk_space_breaker"
        )
        assert p0_after is not None
        assert p0_after.cooldown_minutes == 90
        assert p0_after.email_enabled is True
    finally:
        c2.close()


def test_f1_legacy_backfill_marker_prevents_resurrection_and_weight_corruption(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """F1: Deleting user rows or editing portfolio members survives restarts."""
    import sqlite3
    from datetime import UTC, date, datetime

    from ditto_data.state.control_store import SQLiteWorkstationResearchStateStore
    from ditto_platform.foundation import SQLitePool
    from ditto_strategy.spec_v3.portfolio_store import (
        SQLiteStrategyPortfolioStore,
        StrategyPortfolio,
        StrategyPortfolioMember,
    )

    state_root = tmp_path / "f1_workstation"
    _seed_legacy_d1_dbs(state_root)
    with sqlite3.connect(state_root / "state" / "ditto.sqlite") as conn:
        conn.executescript(
            """
            CREATE TABLE custom_factors (
                factor_id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE,
                expression TEXT NOT NULL,
                asset_class TEXT NOT NULL,
                category TEXT NOT NULL,
                description TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                last_ic REAL,
                last_icir REAL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE signal_vetoes (
                veto_id TEXT PRIMARY KEY,
                signal_id TEXT NOT NULL,
                strategy_id TEXT NOT NULL,
                signal_date TEXT NOT NULL,
                instrument_id INTEGER NOT NULL,
                ts_code TEXT NOT NULL,
                direction TEXT NOT NULL,
                signal_weight REAL NOT NULL,
                reference_price REAL NOT NULL,
                veto_reason_code TEXT NOT NULL,
                veto_tags_json TEXT NOT NULL,
                note TEXT NOT NULL,
                account_id TEXT,
                created_at TEXT NOT NULL
            );
            """
        )
        conn.execute(
            "INSERT INTO custom_factors VALUES "
            "('cf-legacy', 'legacy_mom', 'eq.close', 'stock', 'custom', '', '[]', "
            "NULL, NULL, '2026-12-10T00:00:00Z', '2026-12-10T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO signal_vetoes VALUES "
            "('v-legacy', 'sig-1', 'strat-legacy-1', '2026-12-10', 1001, '000001.SZ', "
            "'buy', 0.2, 10.5, 'overextended', '[]', '', NULL, '2026-12-10T00:00:00Z')"
        )
        conn.commit()

    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("SQLITE_PATH", raising=False)

    # Boot 1: initial backfill imports custom_factors, signal_vetoes, and sp-legacy-1.
    c1 = make_app_container()
    try:
        research1 = SQLiteWorkstationResearchStateStore(c1.get(SQLitePool))
        assert research1.get_custom_factor("cf-legacy") is not None
        assert research1.delete_custom_factor("cf-legacy") is True
        assert (
            research1.delete_signal_vetoes(
                signal_date=date(2026, 12, 10),
                instrument_id=1001,
            )
            == 1
        )
        p_store1 = c1.get(SQLiteStrategyPortfolioStore)
        existing = p_store1.get("sp-legacy-1")
        assert existing is not None
        updated = StrategyPortfolio(
            portfolio_id=existing.portfolio_id,
            name=existing.name,
            weighting_mode="fixed",
            rebalance_sync_mode=existing.rebalance_sync_mode,
            status=existing.status,
            members=(
                StrategyPortfolioMember(
                    strategy_id="strat-legacy-2",
                    fixed_weight=0.6,
                    enabled=True,
                ),
                StrategyPortfolioMember(
                    strategy_id="strat-legacy-3",
                    fixed_weight=0.4,
                    enabled=True,
                ),
            ),
            created_at=existing.created_at,
            updated_at=datetime(2026, 12, 11, 8, 0, tzinfo=UTC),
        )
        p_store1.update(updated)
    finally:
        c1.close()

    # Boot 2: legacy DBs still on disk -> deleted rows stay gone & weights sum to 1.0.
    c2 = make_app_container()
    try:
        research2 = SQLiteWorkstationResearchStateStore(c2.get(SQLitePool))
        assert research2.get_custom_factor("cf-legacy") is None
        assert research2.list_signal_vetoes() == []
        p_after = c2.get(SQLiteStrategyPortfolioStore).get("sp-legacy-1")
        assert p_after is not None
        assert [(m.strategy_id, m.fixed_weight) for m in p_after.members] == [
            ("strat-legacy-2", 0.6),
            ("strat-legacy-3", 0.4),
        ]
    finally:
        c2.close()
