"""Tests for SQLite Pool."""

import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest
from ditto_platform.foundation import SQLitePool


class TestSQLitePool:
    """Test cases for SQLitePool."""

    def setup_method(self) -> None:
        """Set up test environment."""
        self.temp_dir = TemporaryDirectory()
        self.db_path = Path(self.temp_dir.name) / "test.db"
        # Get schema path
        # Test file: packages/data/tests/integration/runtime/test_sqlite_pool_integration.py  # noqa: E501
        # Schema file: packages/data/src/ditto_data/scripts/schema.sql
        current_file = Path(__file__)
        self.schema_path = (
            current_file.parent.parent.parent.parent
            / "src"
            / "ditto_data"
            / "scripts"
            / "schema.sql"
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

        # Verify the returned type is sqlite3.Connection
        # Type should be inferred correctly by pyright without runtime cast
        assert isinstance(conn, sqlite3.Connection)

    def test_get_connection_is_thread_local(self) -> None:
        """Test get_connection returns thread-local connection."""
        self.pool = SQLitePool(str(self.db_path))
        conn1 = self.pool.get_connection()
        conn2 = self.pool.get_connection()

        # Same thread should return same connection
        assert conn1 is conn2

    def test_connection_has_row_factory(self) -> None:
        """Test connection has row_factory set for dict-like access."""
        self.pool = SQLitePool(str(self.db_path))
        conn = self.pool.get_connection()

        # Row factory should be set for sqlite3.Row
        assert conn.row_factory is not None

    def test_init_schema_creates_tables(self) -> None:
        """Test init_schema creates all 26 business & risk control-plane tables."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        tables = self.pool.execute(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()

        table_names = {row["name"] for row in tables}
        expected_tables = {
            # User-defined universes (5)
            "universe",
            "universe_constituent",
            "universe_membership_observation",
            "universe_constituent_prior_metadata",
            "universe_rebalance",
            # Strategy control-plane (4)
            "strategy_spec",
            "strategy_artifact",
            "strategy_run",
            "strategy_run_checkpoint",
            # Derived runtime (10)
            "derived_spec",
            "derived_version",
            "derived_run",
            "derived_partition",
            "derived_checkpoint",
            "derived_dependency",
            "derived_state",
            "compiled_expression_cache",
            "compiled_expression_operator",
            "derived_spec_operator",
            # Research control-plane (4)
            "research_spine_spec",
            "research_dataset_spec",
            "research_spine_snapshot",
            "research_dataset_snapshot",
            # R4 risk persistence (3, enrolled in metadata.sqlite v1 baseline)
            "risk_events",
            "risk_state_snapshots",
            "daily_risk_reports",
        }
        assert len(expected_tables) == 26
        assert table_names == expected_tables

        # Legacy data-plane tables migrated to Tier 2 StateControlStore / Tier 1 Lake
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
        self.pool.init_schema()  # Should not fail

        # Tables should still exist
        tables = self.pool.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
        assert len(tables) > 0

    def test_init_schema_tolerates_legacy_strategy_run_table(self) -> None:
        """Shared schema init should not fail before strategy migrations run."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        conn = self.pool.get_connection()
        conn.executescript(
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
            );
            """
        )
        conn.commit()

        self.pool.init_schema()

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
            "idx_constituent_current",
            "idx_constituent_pit",
            "idx_rebalance_date",
            "idx_spec_strategy_id",
            "idx_strategy_run_status",
            "idx_derived_run_lookup",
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
        assert len(rows) == 26
        assert self.pool.execute("SELECT * FROM universe").fetchall() == []

    def test_commit_method_works(self) -> None:
        """Test commit method works on business tables."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        self.pool.execute(
            "INSERT INTO universe (universe_id, name, description, universe_type) "
            "VALUES (?, ?, ?, ?)",
            ["u_core", "Core Watchlist", "Test universe", "custom"],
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
            "INSERT INTO universe (universe_id, name, description, universe_type) "
            "VALUES (?, ?, ?, ?)",
            ["u_rollback", "Transient Universe", None, "custom"],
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

        # After close, connection should be reset
        # Note: In thread-local pattern, we can't directly test connection closure
        # but we can verify the pool is still functional with a new connection
        new_conn = self.pool.get_connection()
        assert new_conn is not None

    def test_foreign_key_constraint_enforced(self) -> None:
        """Test that foreign key constraints are enforced on universe_constituent."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        self.pool.execute(
            "INSERT INTO universe (universe_id, name, universe_type) VALUES (?, ?, ?)",
            ["u_valid", "Valid Universe", "custom"],
        )
        self.pool.commit()

        with pytest.raises(sqlite3.IntegrityError):
            self.pool.execute(
                "INSERT INTO universe_constituent "
                "(universe_id, instrument_id, effective_from) "
                "VALUES (?, ?, ?)",
                ["u_missing", 1_000_001, "2024-01-01"],
            )

    def test_foreign_key_constraint_allows_valid_constituent(self) -> None:
        """Test that foreign key constraints allow valid universe constituents."""
        self.pool = SQLitePool(str(self.db_path), schema_path=self.schema_path)
        self.pool.init_schema()

        self.pool.execute(
            "INSERT INTO universe (universe_id, name, universe_type) VALUES (?, ?, ?)",
            ["u_valid", "Valid Universe", "custom"],
        )
        self.pool.commit()

        self.pool.execute(
            "INSERT INTO universe_constituent "
            "(universe_id, instrument_id, effective_from, weight, source, "
            "source_ticker) VALUES (?, ?, ?, ?, ?, ?)",
            ["u_valid", 1_000_001, "2024-01-01", 1.0, "tushare", "000001.SZ"],
        )
        self.pool.commit()

        rows = self.pool.execute(
            "SELECT COUNT(*) as count FROM universe_constituent WHERE universe_id = ?",
            ["u_valid"],
        ).fetchall()
        assert rows[0]["count"] == 1


def test_runtime_provider_closes_all_worker_thread_connections(tmp_path: Path) -> None:
    """RuntimeProvider teardown must invoke pool.close_all() across worker threads."""
    import threading

    from ditto_data.config.data_store import DataStoreSettings
    from ditto_data.di.runtime import RuntimeProvider

    settings = DataStoreSettings(data_root=tmp_path)
    provider = RuntimeProvider()
    gen = provider.sqlite_pool(settings)
    pool = next(gen)
    worker_conns: list[sqlite3.Connection] = []

    def _open_in_worker() -> None:
        worker_conns.append(pool.get_connection())

    thread = threading.Thread(target=_open_in_worker)
    thread.start()
    thread.join(timeout=5.0)
    assert len(worker_conns) == 1

    # Exhaust provider generator to run teardown.
    with pytest.raises(StopIteration):
        next(gen)

    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        worker_conns[0].execute("SELECT 1")
