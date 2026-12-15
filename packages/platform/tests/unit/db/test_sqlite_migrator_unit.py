"""Unit tests for the zero-dependency PRAGMA user_version SQLite migrator."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    SQLiteMigrationError,
    read_sqlite_user_version,
    run_sqlite_migrations,
    split_sql_statements,
)


@pytest.mark.unit
def test_sequential_migrations_upgrade_fresh_db_and_are_idempotent(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "app.sqlite"
    migrations = (
        SQLiteMigration(
            version=1,
            name="initial_items",
            sql="""
            PRAGMA foreign_keys = ON;
            -- Create base items table
            CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY,
                label TEXT NOT NULL DEFAULT 'a;b'
            );
            CREATE INDEX IF NOT EXISTS idx_items_label ON items(label);
            """,
        ),
        SQLiteMigration(
            version=2,
            name="add_audit_trigger_and_column",
            sql="""
            ALTER TABLE items ADD COLUMN updated_at TEXT;
            CREATE TABLE IF NOT EXISTS item_audit (
                item_id INTEGER NOT NULL,
                note TEXT NOT NULL
            );
            CREATE TRIGGER IF NOT EXISTS trg_items_insert
            AFTER INSERT ON items
            BEGIN
                INSERT INTO item_audit(item_id, note) VALUES (NEW.id, 'inserted;ok');
            END;
            """,
        ),
    )

    with sqlite3.connect(db_path) as conn:
        first = run_sqlite_migrations(conn, migrations)
        assert first.previous_version == 0
        assert first.current_version == 2
        assert first.applied_versions == (1, 2)
        assert first.integrity_ok is True
        assert read_sqlite_user_version(conn) == 2

        conn.execute("INSERT INTO items(id, label) VALUES (1, 'alpha')")
        conn.commit()
        audit_rows = conn.execute("SELECT item_id, note FROM item_audit").fetchall()
        assert audit_rows == [(1, "inserted;ok")]

        # Idempotent re-entry performs zero changes
        second = run_sqlite_migrations(conn, migrations)
        assert second.previous_version == 2
        assert second.current_version == 2
        assert second.applied_versions == ()


@pytest.mark.unit
def test_migration_failure_rolls_back_atomically_and_blocks_partial_schema(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "rollback.sqlite"
    v1 = SQLiteMigration(
        version=1,
        name="baseline",
        sql="CREATE TABLE IF NOT EXISTS ledger (id INTEGER PRIMARY KEY, amount REAL);",
    )
    bad_v2 = SQLiteMigration(
        version=2,
        name="broken_v2",
        sql="""
        CREATE TABLE partial_table (id INTEGER PRIMARY KEY);
        ALTER TABLE ledger ADD COLUMN currency TEXT DEFAULT 'CNY';
        INSERT INTO non_existent_table VALUES (1);
        """,
    )

    with sqlite3.connect(db_path) as conn:
        run_sqlite_migrations(conn, (v1,))
        conn.execute("INSERT INTO ledger(id, amount) VALUES (1, 100.0)")
        conn.commit()
        assert read_sqlite_user_version(conn) == 1

        with pytest.raises(SQLiteMigrationError, match="v2"):
            run_sqlite_migrations(conn, (v1, bad_v2))

        # Both DDL and PRAGMA user_version must have rolled back atomically
        assert read_sqlite_user_version(conn) == 1
        tables = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        assert "partial_table" not in tables
        columns = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(ledger)").fetchall()
        }
        assert "currency" not in columns
        assert conn.execute("SELECT id, amount FROM ledger").fetchall() == [(1, 100.0)]


@pytest.mark.unit
def test_migrator_rejects_future_database_version_and_invalid_sequences(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "future.sqlite"
    v1 = SQLiteMigration(
        version=1,
        name="v1",
        sql="CREATE TABLE IF NOT EXISTS t (id INTEGER PRIMARY KEY);",
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA user_version = 5")
        conn.commit()
        with pytest.raises(SQLiteMigrationError, match="newer than"):
            run_sqlite_migrations(conn, (v1,))

    fresh_path = tmp_path / "invalid.sqlite"
    with sqlite3.connect(fresh_path) as conn:
        with pytest.raises(SQLiteMigrationError, match="contiguous"):
            run_sqlite_migrations(
                conn,
                (
                    v1,
                    SQLiteMigration(version=3, name="gap", sql="SELECT 1;"),
                ),
            )


@pytest.mark.unit
def test_legacy_unversioned_db_upgrades_to_v1_and_v2_preserving_data(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY, balance REAL)")
        conn.execute("INSERT INTO accounts VALUES ('acct-1', 50000.0)")
        conn.commit()
        assert read_sqlite_user_version(conn) == 0

        migrations = (
            SQLiteMigration(
                version=1,
                name="baseline",
                sql=(
                    "CREATE TABLE IF NOT EXISTS accounts "
                    "(id TEXT PRIMARY KEY, balance REAL);"
                ),
            ),
            SQLiteMigration(
                version=2,
                name="add_tag",
                sql="ALTER TABLE accounts ADD COLUMN tag TEXT NOT NULL DEFAULT 'core';",
            ),
        )
        res = run_sqlite_migrations(conn, migrations)
        assert res.applied_versions == (1, 2)
        assert read_sqlite_user_version(conn) == 2
        row = conn.execute("SELECT id, balance, tag FROM accounts").fetchone()
        assert row == ("acct-1", 50000.0, "core")


@pytest.mark.unit
def test_split_sql_statements_ignores_comments_and_handles_triggers() -> None:
    script = """
    /* block comment; with semicolon */
    -- line comment; with semicolon
    PRAGMA foreign_keys = ON;
    CREATE TABLE a (x TEXT DEFAULT 'hello;world');
    CREATE TRIGGER trg AFTER INSERT ON a BEGIN SELECT 1; SELECT 2; END;
    """
    stmts = split_sql_statements(script)
    assert len(stmts) == 2
    assert stmts[0].startswith("CREATE TABLE a")
    assert stmts[1].startswith("CREATE TRIGGER trg")
