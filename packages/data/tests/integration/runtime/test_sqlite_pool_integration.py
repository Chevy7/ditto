"""Tests for SQLite Pool and standalone Data-layer Dishka container wiring."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from dishka import Provider, Scope, make_container, provide
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.di import get_data_providers
from ditto_data.di.runtime import RuntimeProvider
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_platform.foundation import SQLitePool


class TestSQLitePool:
    """Test cases for SQLitePool."""

    def setup_method(self) -> None:
        """Set up test environment."""
        self.temp_dir = TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        self.schema_path = (
            Path(__file__).resolve().parents[5]
            / "apps"
            / "backend"
            / "src"
            / "ditto_apps"
            / "registry"
            / "infra"
            / "workstation_schema.sql"
        )

    def teardown_method(self) -> None:
        """Clean up test environment."""
        try:
            if hasattr(self, "pool"):
                self.pool.close()
        except Exception:
            pass
        self.temp_dir.cleanup()

    def test_get_connection_returns_connection(self) -> None:
        """Test get_connection returns a valid connection."""
        self.pool = SQLitePool(str(self.db_path))
        conn = self.pool.get_connection()

        assert conn is not None
        assert hasattr(conn, "execute")

    def test_get_connection_returns_correct_type(self) -> None:
        """Test get_connection returns sqlite3.Connection without runtime cast."""
        self.pool = SQLitePool(str(self.db_path))
        conn = self.pool.get_connection()

        assert isinstance(conn, sqlite3.Connection)

    def test_get_connection_is_thread_local(self) -> None:
        """Test get_connection returns thread-local connection."""
        self.pool = SQLitePool(str(self.db_path))
        conn1 = self.pool.get_connection()
        conn2 = self.pool.get_connection()

        assert conn1 is conn2

    def test_connection_has_row_factory(self) -> None:
        """Test connection has row_factory set for dict-like access."""
        self.pool = SQLitePool(str(self.db_path))
        conn = self.pool.get_connection()

        assert conn.row_factory is not None

    def test_init_schema_creates_tables(self) -> None:
        """Test init_schema creates workstation v8 STRICT singular baseline tables."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        tables = self.pool.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()

        table_names = {row["name"] for row in tables}
        assert len(table_names) == 52
        expected_core_tables = {
            # Repatriated user-authored tables
            "strategy_trial_counter",
            "strategy_trial_dedup",
            "signal_veto",
            "custom_factor",
            "external_alpha_signal",
            # User-defined universes
            "universe",
            "universe_constituent",
            "universe_membership_observation",
            "universe_constituent_prior_metadata",
            "universe_rebalance",
            # Strategy & backtest control-plane
            "strategy_spec",
            "backtest_artifact",
            "backtest_run",
            "backtest_run_checkpoint",
            # Research control-plane
            "research_spine_spec",
            "research_dataset_spec",
            "research_spine_snapshot",
            "research_dataset_snapshot",
            # Risk persistence
            "risk_event",
            "risk_state_snapshot",
            "daily_risk_report",
            # Ledger & execution
            "ledger_account",
            "ledger_event",
            "execution_audit",
        }
        assert expected_core_tables <= table_names

        # Legacy data-plane tables live in ReferenceStore / LakeCatalogStore / Lake
        for legacy_table in (
            "instrument",
            "instrument_mapping",
            "instrument_id_sequence",
            "trading_calendar",
            "freeze_point",
            "price_limit_config",
            "index_weight",
        ):
            assert legacy_table not in table_names

    def test_init_schema_idempotent(self) -> None:
        """Test init_schema can be called multiple times safely."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()
        self.pool.init_schema()

        tables = self.pool.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        assert len(tables) > 0

    def test_init_schema_creates_business_indexes(self) -> None:
        """Test init_schema creates required business control-plane indexes."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        rows = self.pool.execute(
            "SELECT name FROM sqlite_master WHERE type='index' "
            "AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        index_names = {row["name"] for row in rows}

        assert {
            "idx_universe_constituent_current",
            "idx_universe_constituent_pit",
            "idx_strategy_spec_state",
            "idx_backtest_run_status",
            "idx_strategy_trial_dedup_family_scope",
            "idx_research_dataset_snapshot_lookup",
        } <= index_names

    def test_execute_method_works(self) -> None:
        """Test execute method works for basic operations."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        rows = self.pool.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        assert len(rows) == 52
        assert self.pool.execute("SELECT * FROM universe").fetchall() == []

    def test_commit_method_works(self) -> None:
        """Test commit method works on business tables."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        self.pool.execute(
            "INSERT INTO universe "
            "(universe_id, name, description, universe_type, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                "u_core",
                "Core Watchlist",
                "Test universe",
                "custom",
                "2026-01-01T00:00:00Z",
            ],
        )
        self.pool.commit()

        row = self.pool.execute(
            "SELECT * FROM universe WHERE universe_id = ?", ["u_core"]
        ).fetchone()
        assert row is not None
        assert row["name"] == "Core Watchlist"
        assert row["universe_type"] == "custom"

    def test_rollback_method_works(self) -> None:
        """Test rollback method discards uncommitted writes."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        self.pool.execute("BEGIN")
        self.pool.execute(
            "INSERT INTO universe "
            "(universe_id, name, description, universe_type, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                "u_rollback",
                "Transient Universe",
                None,
                "custom",
                "2026-01-01T00:00:00Z",
            ],
        )
        self.pool.rollback()

        row = self.pool.execute(
            "SELECT * FROM universe WHERE universe_id = ?", ["u_rollback"]
        ).fetchone()
        assert row is None

    def test_close_method_works(self) -> None:
        """Test close method closes connection."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        conn = self.pool.get_connection()
        assert conn is not None

        self.pool.close()

        new_conn = self.pool.get_connection()
        assert new_conn is not None

    def test_foreign_key_constraint_enforced(self) -> None:
        """Test that foreign key constraints are enforced on universe_constituent."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        self.pool.execute(
            "INSERT INTO universe (universe_id, name, universe_type, created_at) "
            "VALUES (?, ?, ?, ?)",
            ["u_valid", "Valid Universe", "custom", "2026-01-01T00:00:00Z"],
        )
        self.pool.commit()

        with pytest.raises(sqlite3.IntegrityError):
            self.pool.execute(
                "INSERT INTO universe_constituent "
                "(universe_id, instrument_id, effective_from, created_at) "
                "VALUES (?, ?, ?, ?)",
                ["u_missing", 1_000_001, "2024-01-01", "2026-01-01T00:00:00Z"],
            )

    def test_foreign_key_constraint_allows_valid_constituent(self) -> None:
        """Test that foreign key constraints allow valid universe constituents."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        self.pool.execute(
            "INSERT INTO universe (universe_id, name, universe_type, created_at) "
            "VALUES (?, ?, ?, ?)",
            ["u_valid", "Valid Universe", "custom", "2026-01-01T00:00:00Z"],
        )
        self.pool.commit()

        self.pool.execute(
            "INSERT INTO universe_constituent "
            "(universe_id, instrument_id, effective_from, weight, source, "
            "source_ticker, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                "u_valid",
                1_000_001,
                "2024-01-01",
                1.0,
                "tushare",
                "000001.SZ",
                "2026-01-01T00:00:00Z",
            ],
        )
        self.pool.commit()

        rows = self.pool.execute(
            "SELECT COUNT(*) as count FROM universe_constituent WHERE universe_id = ?",
            ["u_valid"],
        ).fetchall()
        assert rows[0]["count"] == 1


@pytest.mark.integration
def test_runtime_provider_file_lock_manager_uses_runtime_locks_dir(
    tmp_path: Path,
) -> None:
    """RuntimeProvider binds FileLockManager to <state_root>/runtime/locks."""
    settings = DataStoreSettings(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    provider = RuntimeProvider()
    lock_manager = provider.file_lock_manager(settings)
    assert lock_manager.lock_dir == settings.resolved_locks_dir
    assert lock_manager.lock_dir == tmp_path / "state" / "runtime" / "locks"


@pytest.mark.integration
def test_standalone_data_providers_resolve_lake_stores_when_workstation_is_v5(
    tmp_path: Path,
) -> None:
    """Standalone get_data_providers() resolves Lake/Reference/Catalog stores cleanly
    with zero SQLiteMigrationError even when workstation.sqlite is already at v5."""
    state_root = tmp_path / "state"
    data_root = tmp_path / "data"
    ws_path = state_root / "workstation" / "workstation.sqlite"
    ws_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(ws_path)) as conn:
        conn.execute("PRAGMA user_version = 5")
        conn.commit()

    settings = DataStoreSettings(data_root=data_root, state_root=state_root)

    class _SettingsProvider(Provider):
        scope = Scope.APP

        @provide
        def data_store_settings(self) -> DataStoreSettings:
            return settings

    container = make_container(
        _SettingsProvider(),
        *get_data_providers(),
        skip_validation=True,
    )
    try:
        reference_store = container.get(ReferenceStore)
        catalog_store = container.get(LakeCatalogStore)
        reader = container.get(LakePartitionReader)
        writer = container.get(LakePartitionWriter)
        query_service = container.get(LakeQueryService)

        assert reference_store.db_path == state_root / "reference" / "reference.sqlite"
        assert catalog_store.db_path == state_root / "catalog" / "lake_catalog.sqlite"
        assert reader.lake_root == data_root / "lake"
        assert isinstance(writer, LakePartitionWriter)
        assert isinstance(query_service, LakeQueryService)

        # workstation.sqlite stays untouched at PRAGMA user_version = 5
        with closing(sqlite3.connect(ws_path)) as conn:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == 5
    finally:
        container.close()
