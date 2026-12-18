"""ConfigProvider init coordinator wiring tests."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_data.config import DataSourceSettings
from ditto_data.config.data_store import DataStoreSettings
from ditto_features.config import FeatureArtifactStoreSettings
from ditto_platform.foundation import ConfigInitError, Environment, InitScope


def test_config_provider_init_coordinator_creates_feature_artifact_dirs(
    tmp_path: Path,
) -> None:
    """Startup data-root init includes features-owned artifact directories."""
    data_root = tmp_path / "data"
    coordinator = ConfigProvider().init_coordinator(
        DataStoreSettings(data_root=data_root),
        FeatureArtifactStoreSettings(data_root=data_root),
        DataSourceSettings(tushare_token="resolved-test-token"),
        Environment.TESTING,
    )

    results = coordinator.initialize(
        scope=InitScope.STARTUP,
        data_root=data_root,
        fail_fast=False,
    )

    assert results["data_root"].success
    assert (data_root / "features" / "technical" / "price").is_dir()
    assert (data_root / "factors" / "factors_narrow").is_dir()
    assert results["data_source_validation"].success
    assert results["workstation_db"].success
    assert results["r4_risk_schema"].success

    database = data_root / "workstation" / "workstation.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert {
        "risk_events",
        "risk_state_snapshots",
        "daily_risk_reports",
    } <= tables
    assert not (data_root / "metadata" / "metadata.sqlite").exists()


def test_config_provider_prevents_readiness_with_production_documentation_token(
    tmp_path: Path,
) -> None:
    """Composition must wire the production environment into source readiness."""
    data_root = tmp_path / "data"
    coordinator = ConfigProvider().init_coordinator(
        DataStoreSettings(data_root=data_root),
        FeatureArtifactStoreSettings(data_root=data_root),
        DataSourceSettings(tushare_token="your_token_here"),
        Environment.PRODUCTION,
    )

    with pytest.raises(ConfigInitError) as raised:
        coordinator.initialize(
            scope=InitScope.STARTUP,
            data_root=data_root,
        )

    assert raised.value.failed_providers == ["data_source_validation"]
    assert raised.value.details == {
        "data_source_validation": "TUSHARE_TOKEN is a documentation placeholder"
    }


def test_workstation_db_init_provider_backfills_legacy_v0_columns_and_index(
    tmp_path: Path,
) -> None:
    """WorkstationDbInitProvider must run v5 migrations and preserve legacy tables."""
    from ditto_apps.registry.infra.init_providers import WorkstationDbInitProvider

    data_root = tmp_path / "data"
    db_path = data_root / "workstation" / "workstation.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE strategy_run (
                run_id            TEXT PRIMARY KEY,
                strategy_id       TEXT NOT NULL,
                strategy_version  TEXT NOT NULL DEFAULT '',
                mode              TEXT NOT NULL DEFAULT 'backtest',
                status            TEXT NOT NULL DEFAULT 'pending',
                started_at        TEXT NOT NULL DEFAULT '',
                completed_at      TEXT NOT NULL DEFAULT '',
                error_message     TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE strategy_run_checkpoint (
                run_id               TEXT PRIMARY KEY,
                strategy_id          TEXT NOT NULL,
                strategy_version     TEXT NOT NULL DEFAULT '',
                mode                 TEXT NOT NULL DEFAULT 'backtest',
                completed_trade_date TEXT NOT NULL,
                resume_from          TEXT,
                completed_days       INTEGER NOT NULL DEFAULT 0,
                total_days           INTEGER NOT NULL DEFAULT 0,
                nav                  REAL NOT NULL DEFAULT 0.0,
                order_count          INTEGER NOT NULL DEFAULT 0,
                fill_count           INTEGER NOT NULL DEFAULT 0,
                updated_at           TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0

    result = WorkstationDbInitProvider().initialize(data_root)
    assert result.success is True, result.message

    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
        run_cols = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(strategy_run)")
        }
        assert {
            "parent_run_id",
            "progress_pct",
            "current_step",
            "completed_days",
            "total_days",
            "config_json",
        } <= run_cols
        cp_cols = {
            str(row[1])
            for row in conn.execute("PRAGMA table_info(strategy_run_checkpoint)")
        }
        assert {
            "account_state_json",
            "account_state_hash",
            "settlement_state_json",
            "settlement_state_hash",
            "runtime_state_json",
            "runtime_state_hash",
        } <= cp_cols
        indexes = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'"
            )
        }
        assert "idx_strategy_run_parent_run_id" in indexes


def test_init_coordinator_respects_workstation_and_sqlite_path_overrides(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """F6: ConfigInitCoordinator must initialize override DB, never a decoy DB."""
    from ditto_apps.registry.container import make_app_container
    from ditto_platform.foundation import ConfigInitCoordinator, InitScope

    for env_var in ("SQLITE_PATH", "DITTO_WORKSTATION_SQLITE_PATH"):
        state_root = tmp_path / env_var.lower()
        custom_db = tmp_path / f"override_{env_var.lower()}.sqlite"
        monkeypatch.setenv("DITTO_ENV", "testing")
        monkeypatch.setenv("TUSHARE_TOKEN", "test-override-token")
        monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
        monkeypatch.delenv("SQLITE_PATH", raising=False)
        monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
        monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
        monkeypatch.setenv(env_var, str(custom_db))

        container = make_app_container()
        try:
            coordinator = container.get(ConfigInitCoordinator)
            results = coordinator.initialize(
                scope=InitScope.STARTUP,
                data_root=state_root,
            )
            assert results["workstation_db"].success is True
            assert results["r4_risk_schema"].success is True
        finally:
            container.close()

        assert custom_db.is_file()
        assert not (state_root / "workstation" / "workstation.sqlite").exists()
        with closing(sqlite3.connect(custom_db)) as conn:
            assert int(conn.execute("PRAGMA user_version").fetchone()[0]) == 5
            tables = {
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            assert {"risk_events", "account_journal_events"} <= tables
