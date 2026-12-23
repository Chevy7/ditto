"""Unit tests for SQLiteStrategyTrialCounterStore transaction safety."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from ditto_platform.foundation import SQLitePool
from ditto_strategy.storage.sqlite.trial_counter import SQLiteStrategyTrialCounterStore


@pytest.mark.unit
def test_record_strategy_trials_rolls_back_pooled_connection_on_corrupt_json(
    tmp_path: Path,
) -> None:
    """F5: Failed write transaction rolls back without leaking a RESERVED lock."""
    db_path = tmp_path / "workstation.sqlite"
    pool = SQLitePool(str(db_path))
    try:
        store = SQLiteStrategyTrialCounterStore(pool)
        store.init_schema()
        conn = pool.get_connection()
        # v6 STRICT CHECK(json_valid(...)) rejects invalid JSON natively at write time.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO strategy_trial_counter (
                    strategy_family, trial_count, sharpe_samples_json,
                    best_sharpe, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                ("corrupt_family", 1, "{not valid json", 1.0, "2026-12-18T00:00:00Z"),
            )

        # Valid JSON with non-numeric payload triggers rollback without lock leak.
        with conn:
            conn.execute(
                """
                INSERT INTO strategy_trial_counter (
                    strategy_family, trial_count, sharpe_samples_json,
                    best_sharpe, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                ("corrupt_family", 1, '["bad-float"]', 1.0, "2026-12-18T00:00:00Z"),
            )

        with pytest.raises(ValueError):
            store.record_strategy_trials("corrupt_family", [1.5])

        assert conn.in_transaction is False

        # Independent connection with zero busy wait must acquire write lock cleanly.
        other = sqlite3.connect(str(db_path), timeout=0.0, isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute("ROLLBACK")
        finally:
            other.close()

        # Subsequent healthy write on the same pooled connection also succeeds.
        ok = store.record_strategy_trials("healthy_family", [1.2])
        assert ok.trial_count == 1
        assert conn.in_transaction is False
    finally:
        pool.close_all()


@pytest.mark.unit
def test_strategy_trial_counter_accumulates_for_dsr(tmp_path: Path) -> None:
    """SQLiteStrategyTrialCounterStore accumulates counts and Sharpe samples."""
    store = SQLiteStrategyTrialCounterStore(tmp_path / "workstation.sqlite")
    assert store.get_strategy_trial_counter("etf_momentum") is None

    first = store.record_strategy_trials("etf_momentum", [0.8, 1.1, 1.4])
    assert first.trial_count == 3
    assert first.best_sharpe == pytest.approx(1.4)
    assert len(first.sharpe_samples) == 3

    second = store.record_strategy_trials("etf_momentum", [0.9, 1.8])
    assert second.trial_count == 5
    assert second.best_sharpe == pytest.approx(1.8)
    assert len(second.sharpe_samples) == 5

    loaded = store.get_strategy_trial_counter("etf_momentum")
    assert loaded == second
    listed = store.list_strategy_trial_counters()
    assert len(listed) == 1
    assert listed[0].strategy_family == "etf_momentum"


@pytest.mark.unit
def test_idempotent_recording_dedups_in_batch_and_rolls_back_atomically(
    tmp_path: Path,
) -> None:
    """In-batch & cross-call duplicates increment 0; failed txn rolls back dedup too."""
    import json

    from ditto_strategy.trial_counter import TrialDedupEntry

    db_path = tmp_path / "workstation.sqlite"
    store = SQLiteStrategyTrialCounterStore(db_path)

    # Empty / read-only record=False path on fresh family returns 0 without writes.
    noop = store.record_strategy_trials_idempotent(
        "wf_family",
        (TrialDedupEntry("k1", "fp1", 1.1),),
        trial_scope="walk_forward_design",
        record=False,
    )
    assert noop.newly_recorded_count == 0
    assert noop.duplicate_count == 0
    assert noop.counter.trial_count == 0
    assert store.get_strategy_trial_counter("wf_family") is None

    # In-batch duplicate key is collapsed to 1 insert and counted in duplicate_count.
    batch = store.record_strategy_trials_idempotent(
        "wf_family",
        (
            TrialDedupEntry("k1", "fp1", 1.1),
            TrialDedupEntry("k1", "fp1", 1.1),
            TrialDedupEntry("k2", "fp2", 1.6),
        ),
        trial_scope="walk_forward_design",
    )
    assert batch.newly_recorded_count == 2
    assert batch.duplicate_count == 1
    assert batch.counter.trial_count == 2
    assert batch.counter.best_sharpe == pytest.approx(1.6)

    # Re-submitting same keys increments 0.
    replay = store.record_strategy_trials_idempotent(
        "wf_family",
        (TrialDedupEntry("k1", "fp1", 9.9), TrialDedupEntry("k2", "fp2", 9.9)),
        trial_scope="walk_forward_design",
    )
    assert replay.newly_recorded_count == 0
    assert replay.duplicate_count == 2
    assert replay.counter.trial_count == 2
    assert replay.counter.best_sharpe == pytest.approx(1.6)

    # Validation errors on blank family / blank dedup key.
    with pytest.raises(ValueError, match="strategy_family"):
        store.record_strategy_trials_idempotent("   ", (), trial_scope="candidate")
    with pytest.raises(ValueError, match="dedup_key"):
        store.record_strategy_trials_idempotent(
            "wf_family",
            (TrialDedupEntry("  ", "fp", 0.5),),
            trial_scope="candidate",
        )

    # Same-transaction rollback: corrupt counter row aborts BOTH dedup & counter!
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "UPDATE strategy_trial_counter SET sharpe_samples_json = '[\"bad\"]' "
            "WHERE strategy_family = 'wf_family'"
        )
        conn.commit()
    with pytest.raises(ValueError):
        store.record_strategy_trials_idempotent(
            "wf_family",
            (TrialDedupEntry("k3_should_rollback", "fp3", 2.0),),
            trial_scope="walk_forward_design",
        )
    with sqlite3.connect(db_path) as conn:
        leaked = conn.execute(
            "SELECT COUNT(*) FROM strategy_trial_dedup "
            "WHERE dedup_key = 'k3_should_rollback'"
        ).fetchone()[0]
        assert leaked == 0
        # Restore valid JSON for reset test below.
        conn.execute(
            "UPDATE strategy_trial_counter SET sharpe_samples_json = '[1.1, 1.6]' "
            "WHERE strategy_family = 'wf_family'"
        )
        conn.commit()

    # Audit snapshot + atomic reset clears both counter & dedup tables.
    archive_dir = tmp_path / "reset_archives"
    audit = store.reset_strategy_trial_counters(
        archive_dir=archive_dir, reason="unit_test_reset"
    )
    assert audit.cleared_counter_count == 1
    assert audit.cleared_dedup_count == 2
    assert audit.archived_snapshot_path is not None
    assert audit.archived_snapshot_path.is_file()
    snap = json.loads(audit.archived_snapshot_path.read_text(encoding="utf-8"))
    assert snap["reason"] == "unit_test_reset"
    assert snap["cleared_counter_count"] == 1
    assert snap["cleared_dedup_count"] == 2
    assert snap["counters"][0]["strategy_family"] == "wf_family"
    assert store.list_strategy_trial_counters() == []


@pytest.mark.unit
def test_trial_counter_store_read_only_mode_blocks_writes_and_creation(
    tmp_path: Path,
) -> None:
    """read_only=True fails closed on missing DB and blocks all write operations."""
    from ditto_strategy.trial_counter import TrialDedupEntry

    missing_db = tmp_path / "missing" / "workstation.sqlite"
    with pytest.raises(FileNotFoundError):
        SQLiteStrategyTrialCounterStore(missing_db, read_only=True)
    assert not missing_db.exists()
    assert not missing_db.parent.exists()

    rw_db = tmp_path / "populated" / "workstation.sqlite"
    rw_store = SQLiteStrategyTrialCounterStore(rw_db, read_only=False)
    rw_store.record_strategy_trials_idempotent(
        "ro_family",
        (TrialDedupEntry("ro:k1", "fp1", 1.3),),
        trial_scope="candidate",
    )

    ro_store = SQLiteStrategyTrialCounterStore(rw_db, read_only=True)
    row = ro_store.get_strategy_trial_counter("ro_family")
    assert row is not None
    assert row.trial_count == 1
    assert len(ro_store.list_strategy_trial_counters()) == 1

    with pytest.raises(PermissionError):
        ro_store.init_schema()
    with pytest.raises(PermissionError):
        ro_store.record_strategy_trials("ro_family", [1.5])
    with pytest.raises(PermissionError):
        ro_store.record_strategy_trials_idempotent(
            "ro_family",
            (TrialDedupEntry("ro:k2", "fp2", 1.5),),
            trial_scope="candidate",
        )
    with pytest.raises(PermissionError):
        ro_store.reset_strategy_trial_counters()
