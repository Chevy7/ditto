"""Unit tests for SQLiteStrategySpecReader/Writer purity, upgrade, and atomicity."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest
from ditto_platform.foundation import SQLitePool
from ditto_strategy.errors import CorruptMutationReceiptError
from ditto_strategy.models import StrategySpecRecord
from ditto_strategy.storage.sqlite.strategy_spec_store import (
    SQLiteStrategySpecReader,
    SQLiteStrategySpecWriter,
)


def _record(strategy_id: str = "s1", version: int = 1) -> StrategySpecRecord:
    return StrategySpecRecord(
        strategy_id=strategy_id,
        name=f"Strategy {strategy_id} v{version}",
        spec_json={"template": "etf_rotation", "params": {"top_k": version}},
        spec_hash=f"{version:064x}",
        version=version,
        parent_version=None if version == 1 else version - 1,
        created_at="2026-06-05T00:00:00Z",
        tags=("etf",),
    )


def test_reader_preserves_caller_transaction_and_supports_readonly_and_empty_db(
    tmp_path: Path,
) -> None:
    empty_pool = SQLitePool(str(tmp_path / "empty.db"))
    empty_reader = SQLiteStrategySpecReader(empty_pool)
    assert empty_reader.list_specs() == []
    assert empty_reader.get_spec("s1") is None
    assert empty_reader.list_versions("s1") == []
    assert empty_reader.get_version_state("s1", 1) is None
    assert empty_reader.get_active_pointer("s1") is None
    assert empty_reader.get_active_snapshot("s1") is None
    assert empty_reader.get_mutation_receipt("evt-missing") is None
    # Confirm empty reader created zero tables.
    tables = (
        empty_pool.get_connection()
        .execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        .fetchall()
    )
    assert tables == []
    empty_pool.close_all()

    db_path = tmp_path / "readonly.db"
    rw_pool = SQLitePool(str(db_path))
    writer = SQLiteStrategySpecWriter(rw_pool)
    writer.init_schema()
    writer.save(_record("s1", 1), state="draft")
    writer.activate_version("s1", 1, updated_at="2026-06-05T01:00:00Z")

    # Verify reader methods never implicitly commit an open caller transaction.
    conn = rw_pool.get_connection()
    conn.execute("CREATE TABLE scratch_tx (id INT)")
    rw_pool.commit()
    conn.execute("INSERT INTO scratch_tx (id) VALUES (999)")
    assert conn.in_transaction is True

    rw_reader = SQLiteStrategySpecReader(rw_pool)
    assert len(rw_reader.list_specs()) == 1
    assert rw_reader.get_spec("s1", 1) is not None
    assert len(rw_reader.list_versions("s1")) == 1
    assert rw_reader.get_version_state("s1", 1) == "published"
    assert rw_reader.get_active_pointer("s1") is not None
    assert rw_reader.get_active_snapshot("s1") is not None
    assert rw_reader.get_mutation_receipt("evt-none") is None
    assert conn.in_transaction is True
    conn.rollback()
    assert conn.execute("SELECT COUNT(*) FROM scratch_tx").fetchone()[0] == 0
    rw_pool.close_all()

    # Verify reader succeeds against a SQLite ?mode=ro pool.
    ro_pool = SQLitePool(str(db_path), read_only=True)
    ro_reader = SQLiteStrategySpecReader(ro_pool)
    assert len(ro_reader.list_specs()) == 1
    snap = ro_reader.get_active_snapshot("s1")
    assert snap is not None
    assert snap.pointer.active_version == 1
    assert snap.record.version == 1
    assert ro_reader.get_version_state("s1", 1) == "published"
    ro_pool.close_all()


def test_pre3c_governance_schema_reads_and_upgrades_without_losing_state(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "pre3c.db"
    raw = sqlite3.connect(str(db_path))
    raw.executescript(
        """
        CREATE TABLE strategy_spec (
            strategy_id TEXT NOT NULL,
            version INT NOT NULL,
            name TEXT NOT NULL,
            spec_json TEXT NOT NULL,
            spec_hash TEXT NOT NULL DEFAULT '',
            parent_version INT,
            tags TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (strategy_id, version)
        );
        CREATE TABLE strategy_version_state (
            strategy_id TEXT NOT NULL,
            version INT NOT NULL,
            state TEXT NOT NULL,
            review_outcome TEXT NOT NULL,
            state_revision INT NOT NULL,
            PRIMARY KEY (strategy_id, version)
        );
        CREATE TABLE strategy_active_pointer (
            strategy_id TEXT PRIMARY KEY,
            active_version INT NOT NULL,
            pointer_revision INT NOT NULL,
            activation_event_id TEXT NOT NULL
        );
        INSERT INTO strategy_spec VALUES (
            'seed_etf', 1, 'Seed v1', '{"template":"etf_rotation"}', '', NULL, '[]', ''
        );
        INSERT INTO strategy_spec VALUES (
            'seed_etf', 2, 'Seed v2', '{"template":"etf_rotation"}', '', 1, '[]', ''
        );
        INSERT INTO strategy_version_state VALUES
            ('seed_etf', 1, 'published', 'approved', 2),
            ('seed_etf', 2, 'deprecated', 'approved', 3);
        INSERT INTO strategy_active_pointer VALUES ('seed_etf', 1, 4, 'evt-legacy-1');
        """
    )
    raw.commit()
    raw.close()

    # Pure read-only access before migration succeeds cleanly.
    ro_pool = SQLitePool(str(db_path), read_only=True)
    ro_reader = SQLiteStrategySpecReader(ro_pool)
    ptr = ro_reader.get_active_pointer("seed_etf")
    assert ptr is not None
    assert ptr.active_version == 1
    assert ptr.pointer_revision == 4
    assert ro_reader.get_version_state("seed_etf", 1) == "published"
    assert ro_reader.get_version_state("seed_etf", 2) == "archived"
    snap = ro_reader.get_active_snapshot("seed_etf")
    assert snap is not None
    assert snap.record.version == 1
    ro_pool.close_all()

    # Writer.init_schema migrates pointer table & backfills version state cleanly.
    rw_pool = SQLitePool(str(db_path))
    writer = SQLiteStrategySpecWriter(rw_pool)
    writer.init_schema()
    reader = SQLiteStrategySpecReader(rw_pool)
    assert reader.get_version_state("seed_etf", 1) == "published"
    assert reader.get_version_state("seed_etf", 2) == "archived"
    writer.save(_record("seed_etf", 3), state="draft")
    upgraded_ptr = writer.activate_version(
        "seed_etf", 3, updated_at="2026-06-05T02:00:00Z"
    )
    assert upgraded_ptr.active_version == 3
    assert upgraded_ptr.pointer_revision == 5
    with pytest.raises(ValueError, match="archived"):
        writer.activate_version("seed_etf", 2)
    rw_pool.close_all()


def test_activate_version_is_atomic_under_concurrency_and_idempotent(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "atomic_activate.db"
    pool = SQLitePool(str(db_path))
    writer = SQLiteStrategySpecWriter(pool)
    writer.init_schema()
    writer.save(_record("s1", 1), state="draft")
    writer.save(_record("s1", 2), state="draft")
    first = writer.activate_version("s1", 1, updated_at="2026-06-05T00:00:00Z")
    assert first.pointer_revision == 1
    assert pool.get_connection().in_transaction is False

    # Idempotent re-activation leaves revision unchanged and closes tx cleanly.
    again = writer.activate_version("s1", 1, updated_at="2026-06-05T00:01:00Z")
    assert again.pointer_revision == 1
    assert pool.get_connection().in_transaction is False

    # Two concurrent threads activating v2 advance pointer_revision strictly once.
    barrier = threading.Barrier(2)
    results: list[int] = []
    errors: list[BaseException] = []

    def _activate() -> None:
        thread_pool = SQLitePool(str(db_path))
        thread_writer = SQLiteStrategySpecWriter(thread_pool)
        try:
            barrier.wait()
            ptr = thread_writer.activate_version(
                "s1", 2, updated_at="2026-06-05T00:02:00Z"
            )
            results.append(ptr.pointer_revision)
        except BaseException as exc:
            errors.append(exc)
        finally:
            thread_pool.close_all()

    t1 = threading.Thread(target=_activate)
    t2 = threading.Thread(target=_activate)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert errors == []
    assert results == [2, 2]
    final_ptr = SQLiteStrategySpecReader(pool).get_active_pointer("s1")
    assert final_ptr is not None
    assert final_ptr.active_version == 2
    assert final_ptr.pointer_revision == 2
    pool.close_all()


def test_corrupt_mutation_receipt_fails_closed(tmp_path: Path) -> None:
    pool = SQLitePool(str(tmp_path / "receipt.db"))
    writer = SQLiteStrategySpecWriter(pool)
    writer.init_schema()
    conn = pool.get_connection()
    conn.execute(
        """
        INSERT INTO strategy_mutation_receipt (
            event_id, strategy_id, operation_id, request_hash,
            version, receipt_json, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("evt-list", "s1", "op", "hash", 1, "[]", "2026-06-05T00:00:00Z"),
    )
    conn.execute(
        """
        INSERT INTO strategy_mutation_receipt (
            event_id, strategy_id, operation_id, request_hash,
            version, receipt_json, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("evt-bad", "s1", "op", "hash", 1, "{broken", "2026-06-05T00:00:00Z"),
    )
    pool.commit()

    reader = SQLiteStrategySpecReader(pool)
    with pytest.raises(CorruptMutationReceiptError):
        reader.get_mutation_receipt("evt-list")
    with pytest.raises(CorruptMutationReceiptError):
        reader.get_mutation_receipt("evt-bad")
    pool.close_all()
