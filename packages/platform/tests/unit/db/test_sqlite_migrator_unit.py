"""Unit tests for the zero-dependency PRAGMA user_version SQLite migrator."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from ditto_platform.foundation.db import sqlite_migrator as migrator_mod
from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    SQLiteMigrationError,
    UnsupportedHistoricalSchemaVersionError,
    read_sqlite_user_version,
    run_sqlite_migrations,
    split_sql_statements,
    validate_sqlite_schema_version_for_open,
    validate_sqlite_version_bounds,
    verify_sqlite_schema_version,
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


@pytest.mark.unit
def test_concurrent_migrations_recheck_user_version_inside_transaction(
    tmp_path: Path,
) -> None:
    """Two concurrent openers applying non-idempotent v2 must execute v2 once."""
    db_path = tmp_path / "concurrent.sqlite"
    v1 = SQLiteMigration(
        version=1,
        name="init",
        sql="CREATE TABLE items (id INTEGER PRIMARY KEY);",
    )
    with sqlite3.connect(db_path) as init_conn:
        init_conn.execute("PRAGMA journal_mode = WAL")
        run_sqlite_migrations(init_conn, (v1,))

    v2 = SQLiteMigration(
        version=2,
        name="add_note",
        sql="ALTER TABLE items ADD COLUMN note TEXT NOT NULL DEFAULT 'ok';",
    )
    barrier = threading.Barrier(2)
    applied_all: list[tuple[int, ...]] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def _worker() -> None:
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            barrier.wait(timeout=5.0)
            res = run_sqlite_migrations(conn, (v1, v2))
            with lock:
                applied_all.append(res.applied_versions)
        except Exception as exc:  # pragma: no cover - asserted empty below
            with lock:
                errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=_worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert errors == []
    assert sorted(applied_all) == [(), (2,)]
    assert read_sqlite_user_version(db_path) == 2


@pytest.mark.unit
def test_sqlite_migrator_validation_escaping_tx_and_integrity_guards(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Validation, quote escaping, active-tx guard, recheck & quick_check."""
    from ditto_platform.foundation.db import sqlite_migrator as sm_mod

    with pytest.raises(ValueError, match=">= 1"):
        SQLiteMigration(version=0, name="bad", sql="SELECT 1;")
    with pytest.raises(ValueError, match="non-empty"):
        SQLiteMigration(version=1, name="   ", sql="SELECT 1;")
    with pytest.raises(ValueError, match="exactly one"):
        SQLiteMigration(version=1, name="neither")
    with pytest.raises(ValueError, match="exactly one"):
        SQLiteMigration(
            version=1,
            name="both",
            sql="SELECT 1;",
            apply=lambda _conn: None,
        )

    escaped = split_sql_statements(
        "CREATE TABLE t (x TEXT DEFAULT 'it''s;ok'); "
        "INSERT INTO t VALUES ('unterminated"
    )
    assert len(escaped) == 2
    assert "'it''s;ok'" in escaped[0]

    v1 = SQLiteMigration(
        version=1,
        name="init",
        sql="CREATE TABLE items (id INTEGER PRIMARY KEY);",
    )
    db_path = tmp_path / "guards.sqlite"
    with sqlite3.connect(db_path) as conn:
        with pytest.raises(SQLiteMigrationError, match="must not be empty"):
            run_sqlite_migrations(conn, ())

        # Active transaction must fail closed before switching isolation_level.
        conn.execute("CREATE TABLE scratch (id INTEGER)")
        conn.execute("INSERT INTO scratch VALUES (1)")
        assert conn.in_transaction is True
        with pytest.raises(SQLiteMigrationError, match="transaction is already active"):
            run_sqlite_migrations(conn, (v1,))
        conn.rollback()

        # Concurrent writer bumps user_version > target_version before BEGIN IMMEDIATE.
        calls = {"count": 0}
        orig_read = sm_mod.read_sqlite_user_version

        def _bump_on_recheck(target: sqlite3.Connection | Path) -> int:
            calls["count"] += 1
            return 9 if calls["count"] == 2 else orig_read(target)

        monkeypatch.setattr(sm_mod, "read_sqlite_user_version", _bump_on_recheck)
        with pytest.raises(SQLiteMigrationError, match="newer than supported"):
            run_sqlite_migrations(conn, (v1,))
        monkeypatch.setattr(sm_mod, "read_sqlite_user_version", orig_read)

        # Post-migration PRAGMA quick_check failure fails closed.
        monkeypatch.setattr(sm_mod, "_verify_quick_check", lambda _c: False)
        with pytest.raises(SQLiteMigrationError, match="quick_check failed"):
            run_sqlite_migrations(conn, (v1,))


@pytest.mark.unit
def test_migration_disable_foreign_keys_rebuilds_table_and_checks_fk_before_commit(
    tmp_path: Path,
) -> None:
    """Explicit disable_foreign_keys=True rebuilds tables and checks FK integrity."""
    from contextlib import closing

    db_path = tmp_path / "fk_rebuild.sqlite"
    v1 = SQLiteMigration(
        version=1,
        name="fk_v1",
        sql=(
            "CREATE TABLE parent (id INTEGER PRIMARY KEY, label TEXT NOT NULL);"
            "CREATE TABLE child (id INTEGER PRIMARY KEY, parent_id INTEGER NOT NULL "
            "REFERENCES parent(id));"
            "INSERT INTO parent VALUES (1, 'p1');"
            "INSERT INTO child VALUES (10, 1);"
        ),
    )
    v2_ok = SQLiteMigration(
        version=2,
        name="rebuild_parent_v2",
        disable_foreign_keys=True,
        sql=(
            "CREATE TABLE parent_new (id INTEGER PRIMARY KEY, label TEXT NOT NULL, "
            "extra TEXT NOT NULL DEFAULT 'v2');"
            "INSERT INTO parent_new (id, label) SELECT id, label FROM parent;"
            "DROP TABLE parent;"
            "ALTER TABLE parent_new RENAME TO parent;"
        ),
    )
    with closing(sqlite3.connect(db_path)) as conn:
        res = run_sqlite_migrations(conn, (v1, v2_ok))
        assert res.current_version == 2
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("SELECT id, label, extra FROM parent").fetchall() == [
            (1, "p1", "v2")
        ]

    # A disable_foreign_keys migration that leaves a dangling FK MUST roll back!
    bad_db = tmp_path / "fk_broken.sqlite"
    v2_bad = SQLiteMigration(
        version=2,
        name="orphan_child_v2",
        disable_foreign_keys=True,
        sql="DELETE FROM parent WHERE id = 1;",
    )
    with closing(sqlite3.connect(bad_db)) as conn:
        run_sqlite_migrations(conn, (v1,))
        with pytest.raises(SQLiteMigrationError, match="foreign_key_check"):
            run_sqlite_migrations(conn, (v1, v2_bad))
        assert read_sqlite_user_version(conn) == 1
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM parent").fetchone()[0] == 1


@pytest.mark.unit
def test_baseline_schema_applies_in_one_step_and_rejects_historical_versions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Single-step baseline (0 -> v8) succeeds, v8 is noop, v1..v7 fail closed."""
    from ditto_platform.foundation.db import sqlite_migrator as sm_mod

    baseline_v8 = SQLiteMigration(
        version=8,
        name="workstation_strict_baseline_v8",
        sql=(
            "CREATE TABLE IF NOT EXISTS item ("
            "  item_id INTEGER PRIMARY KEY,"
            "  label TEXT NOT NULL"
            ") STRICT;"
        ),
    )

    # 1. Fresh empty DB (user_version == 0) jumps directly to v8 in one step.
    fresh_db = tmp_path / "fresh.sqlite"
    with sqlite3.connect(fresh_db) as conn:
        first = run_sqlite_migrations(conn, (baseline_v8,))
        assert first.previous_version == 0
        assert first.current_version == 8
        assert first.applied_versions == (8,)
        assert first.integrity_ok is True
        assert read_sqlite_user_version(conn) == 8
        conn.execute("INSERT INTO item (item_id, label) VALUES (1, 'live')")
        conn.commit()

        # 2. Re-opening at v8 is a zero-DDL NOOP_READY.
        second = run_sqlite_migrations(conn, (baseline_v8,))
        assert second.previous_version == 8
        assert second.current_version == 8
        assert second.applied_versions == ()
        assert conn.execute("SELECT item_id, label FROM item").fetchall() == [
            (1, "live")
        ]

    # 3. Any historical intermediate version (1..7) fails closed with typed error.
    for old_version in (1, 5, 7):
        old_db = tmp_path / f"historical_v{old_version}.sqlite"
        with sqlite3.connect(old_db) as conn:
            conn.execute("CREATE TABLE legacy_tbl (id INTEGER PRIMARY KEY)")
            conn.execute(f"PRAGMA user_version = {old_version}")
            conn.commit()

            with pytest.raises(UnsupportedHistoricalSchemaVersionError) as exc_info:
                run_sqlite_migrations(conn, (baseline_v8,))
            assert isinstance(exc_info.value, SQLiteMigrationError)
            assert exc_info.value.current_version == old_version
            assert exc_info.value.required_version == 8
            # Database remains completely untouched.
            assert read_sqlite_user_version(conn) == old_version
            tables = {
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
            assert tables == {"legacy_tbl"}

    # 4. Future version (> target) still fails closed with SQLiteMigrationError.
    future_db = tmp_path / "future_v9.sqlite"
    with sqlite3.connect(future_db) as conn:
        conn.execute("PRAGMA user_version = 9")
        conn.commit()
        with pytest.raises(SQLiteMigrationError, match="newer than"):
            run_sqlite_migrations(conn, (baseline_v8,))

    # 5. Concurrent TOCTOU re-check inside BEGIN IMMEDIATE also rejects intermediate.
    race_db = tmp_path / "race_v5.sqlite"
    with sqlite3.connect(race_db) as conn:
        calls = {"count": 0}
        orig_read = sm_mod.read_sqlite_user_version

        def _jump_to_historical(target: sqlite3.Connection | Path) -> int:
            calls["count"] += 1
            return 5 if calls["count"] == 2 else orig_read(target)

        monkeypatch.setattr(sm_mod, "read_sqlite_user_version", _jump_to_historical)
        with pytest.raises(UnsupportedHistoricalSchemaVersionError) as race_exc:
            run_sqlite_migrations(conn, (baseline_v8,))
        assert race_exc.value.current_version == 5
        assert race_exc.value.required_version == 8
        monkeypatch.setattr(sm_mod, "read_sqlite_user_version", orig_read)


@pytest.mark.unit
def test_baseline_supports_future_sequential_upgrades_and_rejects_gaps(
    tmp_path: Path,
) -> None:
    """Flattened baseline v8 supports contiguous future v8 -> v9 upgrades cleanly."""
    v8 = SQLiteMigration(
        version=8,
        name="baseline_v8",
        sql=(
            "CREATE TABLE IF NOT EXISTS item ("
            "  item_id INTEGER PRIMARY KEY,"
            "  label TEXT NOT NULL"
            ") STRICT;"
        ),
    )
    v9 = SQLiteMigration(
        version=9,
        name="add_note_v9",
        sql="ALTER TABLE item ADD COLUMN note TEXT;",
    )
    v10_gap = SQLiteMigration(version=10, name="gap_v10", sql="SELECT 1;")

    # Gap (v8, v10) fails closed.
    gap_db = tmp_path / "gap.sqlite"
    with sqlite3.connect(gap_db) as conn:
        with pytest.raises(SQLiteMigrationError, match="contiguous"):
            run_sqlite_migrations(conn, (v8, v10_gap))

    # Fresh DB (0 -> 8 -> 9) applies both in order.
    fresh_db = tmp_path / "fresh_v9.sqlite"
    with sqlite3.connect(fresh_db) as conn:
        res = run_sqlite_migrations(conn, (v8, v9))
        assert res.applied_versions == (8, 9)
        assert res.current_version == 9
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(item)").fetchall()}
        assert cols == {"item_id", "label", "note"}

    # Existing v8 DB upgrades sequentially to v9 without re-running v8.
    existing_db = tmp_path / "existing_v8.sqlite"
    with sqlite3.connect(existing_db) as conn:
        run_sqlite_migrations(conn, (v8,))
        conn.execute("INSERT INTO item (item_id, label) VALUES (42, 'kept')")
        conn.commit()

        up = run_sqlite_migrations(conn, (v8, v9))
        assert up.previous_version == 8
        assert up.current_version == 9
        assert up.applied_versions == (9,)
        assert conn.execute("SELECT item_id, label, note FROM item").fetchall() == [
            (42, "kept", None)
        ]


@pytest.mark.unit
def test_migrator_rejects_negative_version_nonempty_v0_and_enforces_readonly_verify(
    tmp_path: Path,
) -> None:
    """Negative user_version, non-empty v0, and read-only verify all fail closed."""
    v8 = SQLiteMigration(
        version=8,
        name="baseline_v8",
        sql="CREATE TABLE IF NOT EXISTS item (id INTEGER PRIMARY KEY) STRICT;",
    )
    v9 = SQLiteMigration(
        version=9,
        name="upgrade_v9",
        sql="ALTER TABLE item ADD COLUMN tag TEXT;",
    )

    # 1. Negative user_version (-1) fails closed with typed historical error.
    neg_db = tmp_path / "neg.sqlite"
    with sqlite3.connect(neg_db) as conn:
        conn.execute("PRAGMA user_version = -1")
        conn.commit()
        with pytest.raises(UnsupportedHistoricalSchemaVersionError) as neg_exc:
            run_sqlite_migrations(conn, (v8,))
        assert neg_exc.value.current_version == -1
        assert neg_exc.value.required_version == 8
        assert read_sqlite_user_version(conn) == -1

    # 2. Non-empty user_version = 0 DB fails closed for baseline_version > 1.
    dirty_v0 = tmp_path / "dirty_v0.sqlite"
    with sqlite3.connect(dirty_v0) as conn:
        conn.execute("CREATE TABLE legacy_universe (universe_id TEXT PRIMARY KEY)")
        conn.commit()
        with pytest.raises(SQLiteMigrationError, match="non-empty unversioned"):
            run_sqlite_migrations(conn, (v8,))
        assert read_sqlite_user_version(conn) == 0
        with pytest.raises(SQLiteMigrationError, match="non-empty unversioned"):
            validate_sqlite_schema_version_for_open(dirty_v0, (v8,))
        with pytest.raises(SQLiteMigrationError, match="non-empty unversioned"):
            validate_sqlite_schema_version_for_open(conn, (v8,))

    # 3. verify_sqlite_schema_version checks exact target version read-only.
    ro_db = tmp_path / "ro_verify.sqlite"
    with sqlite3.connect(ro_db) as conn:
        # Uninitialized v0 rejected.
        with pytest.raises(SQLiteMigrationError, match="uninitialized"):
            verify_sqlite_schema_version(conn, (v8,))

        # Apply v8 -> verify(v8) passes, verify(v8, v9) rejects (needs upgrade).
        run_sqlite_migrations(conn, (v8,))
        assert verify_sqlite_schema_version(conn, (v8,)) == 8
        assert verify_sqlite_schema_version(ro_db, (v8,)) == 8
        with pytest.raises(SQLiteMigrationError, match="requires upgrade"):
            verify_sqlite_schema_version(conn, (v8, v9))

        # Historical v5 and negative -1 rejected; future v9 rejected.
        conn.execute("PRAGMA user_version = 5")
        conn.commit()
        with pytest.raises(UnsupportedHistoricalSchemaVersionError):
            verify_sqlite_schema_version(ro_db, (v8,))
        conn.execute("PRAGMA user_version = -1")
        conn.commit()
        with pytest.raises(UnsupportedHistoricalSchemaVersionError):
            verify_sqlite_schema_version(ro_db, (v8,))
        conn.execute("PRAGMA user_version = 9")
        conn.commit()
        with pytest.raises(SQLiteMigrationError, match="newer than"):
            verify_sqlite_schema_version(ro_db, (v8,))


@pytest.mark.unit
def test_concurrent_first_open_single_step_baseline_applies_once(
    tmp_path: Path,
) -> None:
    """Two concurrent openers at v0 apply single-step v8 baseline exactly once."""
    db_path = tmp_path / "concurrent_v8.sqlite"
    v8 = SQLiteMigration(
        version=8,
        name="baseline_v8",
        sql="CREATE TABLE item (id INTEGER PRIMARY KEY) STRICT;",
    )
    with sqlite3.connect(db_path) as init_conn:
        init_conn.execute("PRAGMA journal_mode = WAL")

    barrier = threading.Barrier(2)
    applied_all: list[tuple[int, ...]] = []
    errors: list[Exception] = []
    lock = threading.Lock()

    def _worker() -> None:
        conn = sqlite3.connect(db_path, timeout=10.0)
        try:
            barrier.wait(timeout=5.0)
            res = run_sqlite_migrations(conn, (v8,))
            with lock:
                applied_all.append(res.applied_versions)
        except Exception as exc:  # pragma: no cover - asserted empty below
            with lock:
                errors.append(exc)
        finally:
            conn.close()

    threads = [threading.Thread(target=_worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10.0)

    assert errors == []
    assert sorted(applied_all) == [(), (8,)]
    assert read_sqlite_user_version(db_path) == 8


@pytest.mark.unit
def test_concurrent_first_open_toctou_interleaving_and_version_bounds_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Deterministic TOCTOU check: commit 0->8 after initial v0 read never fails."""
    v8 = SQLiteMigration(
        version=8,
        name="baseline_v8",
        sql="CREATE TABLE item (id INTEGER PRIMARY KEY) STRICT;",
    )

    # 1. run_sqlite_migrations: Opener B commits 0->8 right after Opener A's
    #    initial unlocked PRAGMA user_version read returns 0.
    db_mig = tmp_path / "toctou_mig.sqlite"
    with sqlite3.connect(db_mig) as init_conn:
        init_conn.execute("PRAGMA journal_mode = WAL")

    orig_read = migrator_mod.read_sqlite_user_version
    triggered_mig = False

    def _interleave_mig(target: sqlite3.Connection | Path) -> int:
        nonlocal triggered_mig
        ver = orig_read(target)
        if not triggered_mig and ver == 0:
            triggered_mig = True
            with sqlite3.connect(db_mig) as conn_b:
                res_b = run_sqlite_migrations(conn_b, (v8,))
                assert res_b.applied_versions == (8,)
        return ver

    monkeypatch.setattr(migrator_mod, "read_sqlite_user_version", _interleave_mig)
    with sqlite3.connect(db_mig) as conn_a:
        res_a = run_sqlite_migrations(conn_a, (v8,))
    assert triggered_mig is True
    assert res_a.current_version == 8
    assert res_a.applied_versions == ()
    monkeypatch.setattr(migrator_mod, "read_sqlite_user_version", orig_read)

    # 2. validate_sqlite_schema_version_for_open(Path): Opener B commits 0->8 in WAL
    #    mode AFTER Opener A reads user_version=0 inside its BEGIN DEFERRED snapshot,
    #    and BEFORE Opener A queries sqlite_master — single snapshot sees empty v0.
    db_val = tmp_path / "toctou_val.sqlite"
    with sqlite3.connect(db_val) as init_conn:
        init_conn.execute("PRAGMA journal_mode = WAL")

    triggered_val = False

    def _interleave_val(target: sqlite3.Connection | Path) -> int:
        nonlocal triggered_val
        ver = orig_read(target)
        if not triggered_val and ver == 0:
            triggered_val = True
            with sqlite3.connect(db_val) as conn_b:
                res_b = run_sqlite_migrations(conn_b, (v8,))
                assert res_b.applied_versions == (8,)
        return ver

    monkeypatch.setattr(migrator_mod, "read_sqlite_user_version", _interleave_val)
    assert validate_sqlite_schema_version_for_open(db_val, (v8,)) == 0
    assert triggered_val is True
    monkeypatch.setattr(migrator_mod, "read_sqlite_user_version", orig_read)

    # 3. validate_sqlite_version_bounds: writer_no_migrate distinguishes live v8
    #    needing v9 upgrade from retired historical v1..v7, and checks active tx path.
    assert read_sqlite_user_version(db_val) == 8
    with pytest.raises(SQLiteMigrationError, match="requires upgrade"):
        validate_sqlite_version_bounds(
            db_val,
            baseline_version=8,
            target_version=9,
            mode="writer_no_migrate",
        )
    with sqlite3.connect(db_val) as active_conn:
        active_conn.execute("BEGIN")
        assert (
            validate_sqlite_version_bounds(
                active_conn,
                baseline_version=8,
                target_version=8,
                mode="read_only",
            )
            == 8
        )
        active_conn.rollback()
