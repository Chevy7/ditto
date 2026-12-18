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


def test_runtime_provider_upgrades_legacy_v0_metadata_db_with_old_strategy_tables(
    tmp_path: Path,
) -> None:
    """Legacy v0 metadata.sqlite missing strategy tables columns upgrades cleanly."""
    from contextlib import closing

    from ditto_data.config.data_store import DataStoreSettings
    from ditto_data.di.runtime import RuntimeProvider

    db_path = tmp_path / "metadata" / "metadata.sqlite"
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
        conn.execute(
            "INSERT INTO strategy_run (run_id, strategy_id, status) "
            "VALUES ('run-legacy-1', 'strat-1', 'completed')"
        )
        conn.execute(
            "INSERT INTO strategy_run_checkpoint "
            "(run_id, strategy_id, completed_trade_date, nav) "
            "VALUES ('run-legacy-1', 'strat-1', '2026-06-05', 1.15)"
        )
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0

    settings = DataStoreSettings(data_root=tmp_path, sqlite_path=db_path)
    provider = RuntimeProvider()
    gen = provider.sqlite_pool(settings)
    pool = next(gen)
    try:
        conn = pool.get_connection()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3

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

        # Existing legacy rows preserved with default values for new columns.
        row = conn.execute(
            "SELECT strategy_id, parent_run_id, progress_pct, config_json "
            "FROM strategy_run WHERE run_id = 'run-legacy-1'"
        ).fetchone()
        assert tuple(row) == ("strat-1", "", 0.0, "")
        cp_row = conn.execute(
            "SELECT nav, account_state_hash, runtime_state_json "
            "FROM strategy_run_checkpoint WHERE run_id = 'run-legacy-1'"
        ).fetchone()
        assert tuple(cp_row) == (1.15, "", "")
    finally:
        with pytest.raises(StopIteration):
            next(gen)


def test_runtime_provider_rebuilds_legacy_universe_constituent_fk_preserving_children(
    tmp_path: Path,
) -> None:
    """Legacy v0 metadata.sqlite with FK(instrument_id)->instrument rebuilds cleanly."""
    from contextlib import closing

    from ditto_data.config.data_store import DataStoreSettings
    from ditto_data.di.runtime import RuntimeProvider

    db_path = tmp_path / "metadata" / "metadata.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE instrument (instrument_id INTEGER PRIMARY KEY);
            CREATE TABLE universe (
                universe_id     TEXT PRIMARY KEY,
                name            TEXT NOT NULL,
                description     TEXT,
                universe_type   TEXT NOT NULL,
                source_ref      TEXT,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP
            );
            CREATE TABLE universe_constituent (
                universe_id     TEXT NOT NULL,
                instrument_id   INTEGER NOT NULL,
                effective_from  DATE NOT NULL,
                effective_to    DATE,
                weight          REAL DEFAULT 1.0,
                source          TEXT,
                source_ticker   TEXT,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (universe_id, instrument_id, effective_from),
                FOREIGN KEY (universe_id) REFERENCES universe(universe_id),
                FOREIGN KEY (instrument_id) REFERENCES instrument(instrument_id)
            );
            CREATE TABLE universe_membership_observation (
                universe_id TEXT NOT NULL,
                instrument_id INTEGER NOT NULL,
                effective_from DATE NOT NULL,
                known_at TEXT,
                known_at_source TEXT,
                effective_to_known_at TEXT,
                effective_to_known_at_source TEXT,
                roster_asof DATE,
                same_day_history TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY (universe_id, instrument_id, effective_from),
                FOREIGN KEY (universe_id, instrument_id, effective_from)
                    REFERENCES universe_constituent(
                        universe_id, instrument_id, effective_from
                    )
                    ON DELETE CASCADE,
                CHECK ((known_at IS NULL) = (known_at_source IS NULL)),
                CHECK (
                    (effective_to_known_at IS NULL)
                    = (effective_to_known_at_source IS NULL)
                ),
                CHECK (
                    known_at IS NOT NULL
                    OR effective_to_known_at IS NOT NULL
                    OR roster_asof IS NOT NULL
                ),
                CHECK (
                    json_valid(same_day_history)
                    AND json_type(same_day_history) = 'array'
                )
            );
            CREATE TABLE universe_constituent_prior_metadata (
                universe_id TEXT NOT NULL,
                instrument_id INTEGER NOT NULL,
                membership_from DATE NOT NULL,
                effective_to DATE NOT NULL,
                weight REAL,
                source TEXT,
                source_ticker TEXT,
                PRIMARY KEY (universe_id, instrument_id, membership_from, effective_to),
                FOREIGN KEY (universe_id, instrument_id, membership_from)
                    REFERENCES universe_constituent(
                        universe_id, instrument_id, effective_from
                    )
                    ON DELETE CASCADE,
                CHECK (effective_to > membership_from)
            );
            INSERT INTO instrument (instrument_id) VALUES (101);
            INSERT INTO universe (universe_id, name, universe_type)
            VALUES ('u_hs300', 'HS300', 'index');
            INSERT INTO universe_constituent (
                universe_id, instrument_id, effective_from,
                weight, source, source_ticker
            )
            VALUES ('u_hs300', 101, '2026-01-01', 1.0, 'tushare', '000001.SZ');
            INSERT INTO universe_membership_observation (
                universe_id, instrument_id, effective_from, known_at, known_at_source
            )
            VALUES (
                'u_hs300', 101, '2026-01-01', '2026-01-01T00:00:00Z', 'index_weight'
            );
            INSERT INTO universe_constituent_prior_metadata (
                universe_id, instrument_id, membership_from, effective_to,
                weight, source, source_ticker
            )
            VALUES (
                'u_hs300', 101, '2026-01-01', '2026-06-01',
                0.5, 'tushare', '000001.SZ'
            );
            """
        )
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0

    settings = DataStoreSettings(data_root=tmp_path, sqlite_path=db_path)
    provider = RuntimeProvider()
    gen = provider.sqlite_pool(settings)
    pool = next(gen)
    try:
        conn = pool.get_connection()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        fk_tables = {
            str(r[2]).lower()
            for r in conn.execute("PRAGMA foreign_key_list(universe_constituent)")
        }
        assert fk_tables == {"universe"}
        assert (
            conn.execute("SELECT COUNT(*) FROM universe_constituent").fetchone()[0] == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM universe_membership_observation"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM universe_constituent_prior_metadata"
            ).fetchone()[0]
            == 1
        )
        indexes = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='universe_constituent' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert {"idx_constituent_current", "idx_constituent_pit"} <= indexes

        # Lake v2 instrument_ids absent from dead legacy instrument table must succeed.
        conn.execute(
            "INSERT INTO universe_constituent "
            "(universe_id, instrument_id, effective_from, weight) "
            "VALUES ('u_hs300', 999999, '2026-02-01', 1.0)"
        )
        # Child ON DELETE CASCADE must remain enforced after rebuild.
        conn.execute(
            "DELETE FROM universe_constituent "
            "WHERE universe_id = 'u_hs300' AND instrument_id = 101"
        )
        conn.commit()
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM universe_membership_observation"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM universe_constituent_prior_metadata"
            ).fetchone()[0]
            == 0
        )
    finally:
        with pytest.raises(StopIteration):
            next(gen)

    # Validate post-migration shape directly against schema.sql with empty allowlist.
    schema_path = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "ditto_data"
        / "scripts"
        / "schema.sql"
    )
    strict_pool = SQLitePool(
        str(db_path),
        schema_path=schema_path,
        validate_schema_shape=True,
    )
    try:
        strict_pool._validate_schema_shape(
            strict_pool.get_connection(),
            schema_path.read_text(encoding="utf-8"),
        )
    finally:
        strict_pool.close_all()


def test_runtime_provider_migrates_already_v1_legacy_universe_constituent_fk(
    tmp_path: Path,
) -> None:
    """Already-v1 DB carrying legacy FK(instrument_id)->instrument upgrades to v2."""
    from contextlib import closing

    from ditto_data.config.data_store import DataStoreSettings
    from ditto_data.di.runtime import RuntimeProvider

    db_path = tmp_path / "metadata" / "metadata.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE instrument (instrument_id INTEGER PRIMARY KEY);
            CREATE TABLE universe (
                universe_id     TEXT PRIMARY KEY,
                name            TEXT NOT NULL,
                description     TEXT,
                universe_type   TEXT NOT NULL,
                source_ref      TEXT,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP
            );
            CREATE TABLE universe_constituent (
                universe_id     TEXT NOT NULL,
                instrument_id   INTEGER NOT NULL,
                effective_from  DATE NOT NULL,
                effective_to    DATE,
                weight          REAL DEFAULT 1.0,
                source          TEXT,
                source_ticker   TEXT,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (universe_id, instrument_id, effective_from),
                FOREIGN KEY (universe_id) REFERENCES universe(universe_id),
                FOREIGN KEY (instrument_id) REFERENCES instrument(instrument_id)
            );
            CREATE TABLE universe_membership_observation (
                universe_id TEXT NOT NULL,
                instrument_id INTEGER NOT NULL,
                effective_from DATE NOT NULL,
                known_at TEXT,
                known_at_source TEXT,
                effective_to_known_at TEXT,
                effective_to_known_at_source TEXT,
                roster_asof DATE,
                same_day_history TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY (universe_id, instrument_id, effective_from),
                FOREIGN KEY (universe_id, instrument_id, effective_from)
                    REFERENCES universe_constituent(
                        universe_id, instrument_id, effective_from
                    )
                    ON DELETE CASCADE,
                CHECK ((known_at IS NULL) = (known_at_source IS NULL)),
                CHECK (
                    (effective_to_known_at IS NULL)
                    = (effective_to_known_at_source IS NULL)
                ),
                CHECK (
                    known_at IS NOT NULL
                    OR effective_to_known_at IS NOT NULL
                    OR roster_asof IS NOT NULL
                ),
                CHECK (
                    json_valid(same_day_history)
                    AND json_type(same_day_history) = 'array'
                )
            );
            CREATE TABLE universe_constituent_prior_metadata (
                universe_id TEXT NOT NULL,
                instrument_id INTEGER NOT NULL,
                membership_from DATE NOT NULL,
                effective_to DATE NOT NULL,
                weight REAL,
                source TEXT,
                source_ticker TEXT,
                PRIMARY KEY (universe_id, instrument_id, membership_from, effective_to),
                FOREIGN KEY (universe_id, instrument_id, membership_from)
                    REFERENCES universe_constituent(
                        universe_id, instrument_id, effective_from
                    )
                    ON DELETE CASCADE,
                CHECK (effective_to > membership_from)
            );
            INSERT INTO instrument (instrument_id) VALUES (101);
            INSERT INTO universe (universe_id, name, universe_type)
            VALUES ('u_hs300', 'HS300', 'index');
            INSERT INTO universe_constituent (
                universe_id, instrument_id, effective_from,
                weight, source, source_ticker
            )
            VALUES ('u_hs300', 101, '2026-01-01', 1.0, 'tushare', '000001.SZ');
            INSERT INTO universe_membership_observation (
                universe_id, instrument_id, effective_from, known_at, known_at_source
            )
            VALUES (
                'u_hs300', 101, '2026-01-01', '2026-01-01T00:00:00Z', 'index_weight'
            );
            INSERT INTO universe_constituent_prior_metadata (
                universe_id, instrument_id, membership_from, effective_to,
                weight, source, source_ticker
            )
            VALUES (
                'u_hs300', 101, '2026-01-01', '2026-06-01',
                0.5, 'tushare', '000001.SZ'
            );
            PRAGMA user_version = 1;
            """
        )
        conn.commit()

    settings = DataStoreSettings(data_root=tmp_path, sqlite_path=db_path)
    provider = RuntimeProvider()
    gen = provider.sqlite_pool(settings)
    pool = next(gen)
    try:
        conn = pool.get_connection()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        fk_tables = {
            str(r[2]).lower()
            for r in conn.execute("PRAGMA foreign_key_list(universe_constituent)")
        }
        assert fk_tables == {"universe"}
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM universe_membership_observation"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM universe_constituent_prior_metadata"
            ).fetchone()[0]
            == 1
        )
        conn.execute(
            "INSERT INTO universe_constituent "
            "(universe_id, instrument_id, effective_from, weight) "
            "VALUES ('u_hs300', 777777, '2026-03-01', 1.0)"
        )
        conn.execute(
            "DELETE FROM universe_constituent "
            "WHERE universe_id = 'u_hs300' AND instrument_id = 101"
        )
        conn.commit()
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM universe_membership_observation"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM universe_constituent_prior_metadata"
            ).fetchone()[0]
            == 0
        )
    finally:
        with pytest.raises(StopIteration):
            next(gen)


def test_runtime_provider_rejects_non_fk_universe_constituent_drift_on_v0(
    tmp_path: Path,
) -> None:
    """Non-FK drift on v0 universe_constituent fails closed without bumping version."""
    from contextlib import closing

    from ditto_data.config.data_store import DataStoreSettings
    from ditto_data.di.runtime import RuntimeProvider

    db_path = tmp_path / "metadata" / "metadata.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(
            """
            CREATE TABLE universe (
                universe_id     TEXT PRIMARY KEY,
                name            TEXT NOT NULL,
                description     TEXT,
                universe_type   TEXT NOT NULL,
                source_ref      TEXT,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at      TIMESTAMP
            );
            CREATE TABLE universe_constituent (
                universe_id     TEXT NOT NULL,
                instrument_id   INTEGER NOT NULL,
                effective_from  DATE NOT NULL,
                effective_to    DATE,
                weight          REAL DEFAULT 1.0,
                source          TEXT,
                created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (universe_id, instrument_id, effective_from),
                FOREIGN KEY (universe_id) REFERENCES universe(universe_id)
            );
            """
        )
        conn.commit()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0

    settings = DataStoreSettings(data_root=tmp_path, sqlite_path=db_path)
    provider = RuntimeProvider()
    gen = provider.sqlite_pool(settings)
    with pytest.raises(ValueError, match="Database schema drift detected"):
        next(gen)

    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0


def test_runtime_provider_upgrades_v2_to_v3_strategy_portfolios(
    tmp_path: Path,
) -> None:
    """Upgrading metadata.sqlite v2 -> v3 adds strategy_portfolios & preserves data."""
    from contextlib import closing
    from importlib.resources import files

    from ditto_data.config.data_store import DataStoreSettings
    from ditto_data.di.runtime import RuntimeProvider

    db_path = tmp_path / "metadata" / "metadata.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    schema_sql = (files("ditto_data.scripts") / "schema.sql").read_text(
        encoding="utf-8"
    )
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(schema_sql)
        conn.execute(
            "INSERT INTO universe (universe_id, name, universe_type) "
            "VALUES ('u_keep', 'Keep', 'index')"
        )
        conn.execute("PRAGMA user_version = 2")
        conn.commit()

    settings = DataStoreSettings(data_root=tmp_path, sqlite_path=db_path)
    provider = RuntimeProvider()
    gen = provider.sqlite_pool(settings)
    pool = next(gen)
    try:
        conn = pool.get_connection()
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1

        # Existing v2 data is preserved intact.
        assert (
            conn.execute(
                "SELECT name FROM universe WHERE universe_id = 'u_keep'"
            ).fetchone()[0]
            == "Keep"
        )

        # New v3 tables exist with expected columns & FK cascade.
        sp_cols = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(strategy_portfolios)")
        }
        assert {
            "portfolio_id",
            "name",
            "weighting_mode",
            "rebalance_sync_mode",
            "status",
            "created_at",
            "updated_at",
        } <= sp_cols

        spm_cols = {
            str(r[1])
            for r in conn.execute("PRAGMA table_info(strategy_portfolio_members)")
        }
        assert {"portfolio_id", "strategy_id", "fixed_weight", "enabled"} <= spm_cols

        # Invalid weighting_mode rejected by CHECK constraint.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO strategy_portfolios ("
                "portfolio_id, name, weighting_mode, rebalance_sync_mode, "
                "status, created_at, updated_at"
                ") VALUES ("
                "'p-bad', 'Bad', 'invalid_mode', 'unified', 'active', "
                "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
            )

        # ON DELETE CASCADE removes member rows when parent portfolio is deleted.
        conn.execute(
            "INSERT INTO strategy_portfolios ("
            "portfolio_id, name, weighting_mode, rebalance_sync_mode, "
            "status, created_at, updated_at"
            ") VALUES ("
            "'p-1', 'Core Dual', 'fixed', 'unified', 'active', "
            "'2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO strategy_portfolio_members "
            "(portfolio_id, strategy_id, fixed_weight, enabled) "
            "VALUES ('p-1', 'strat-a', 0.5, 1), ('p-1', 'strat-b', 0.5, 1)"
        )
        conn.commit()
        conn.execute("DELETE FROM strategy_portfolios WHERE portfolio_id = 'p-1'")
        conn.commit()
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM strategy_portfolio_members "
                "WHERE portfolio_id = 'p-1'"
            ).fetchone()[0]
            == 0
        )
    finally:
        with pytest.raises(StopIteration):
            next(gen)
