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
