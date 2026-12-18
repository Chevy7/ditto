"""Unit tests for SQLiteWorkstationResearchStateStore transaction safety."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path

import pytest
from ditto_data.state.control_store import (
    CustomFactorInput,
    SQLiteWorkstationResearchStateStore,
)
from ditto_platform.foundation import SQLitePool


@pytest.mark.unit
def test_record_strategy_trials_rolls_back_pooled_connection_on_corrupt_json(
    tmp_path: Path,
) -> None:
    """F5: Failed write transaction rolls back without leaking a RESERVED lock."""
    db_path = tmp_path / "workstation.sqlite"
    pool = SQLitePool(str(db_path))
    try:
        store = SQLiteWorkstationResearchStateStore(pool)
        store.init_schema()
        conn = pool.get_connection()
        with conn:
            conn.execute(
                """
                INSERT INTO strategy_trial_counter (
                    strategy_family, trial_count, sharpe_samples_json,
                    best_sharpe, updated_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                ("corrupt_family", 1, "{not valid json", 1.0, "2026-12-18T00:00:00Z"),
            )

        with pytest.raises(json.JSONDecodeError):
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
def test_concurrent_upsert_custom_factor_same_name_serializes_cleanly(
    tmp_path: Path,
) -> None:
    """F5: Concurrent factor upserts with the same name never raise IntegrityError."""
    db_path = tmp_path / "workstation.sqlite"
    pool = SQLitePool(str(db_path))
    try:
        store = SQLiteWorkstationResearchStateStore(pool)
        store.init_schema()

        workers = 4
        barrier = threading.Barrier(workers)
        results: list[str] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def _worker(idx: int) -> None:
            try:
                barrier.wait(timeout=5.0)
                row = store.upsert_custom_factor(
                    CustomFactorInput(
                        name="concurrent_mom_factor",
                        expression=f"eq.close / ts_delay(eq.close, {idx + 5}) - 1",
                        asset_class="stock",
                    )
                )
                with lock:
                    results.append(row.factor_id)
            except BaseException as exc:  # pragma: no cover - surfaced below
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(i,)) for i in range(workers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10.0)

        assert errors == []
        assert len(results) == workers
        assert len(set(results)) == 1
        assert len(store.list_custom_factors()) == 1
    finally:
        pool.close_all()
