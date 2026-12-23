"""Multi-thread tests for SQLitePool.close_all()."""

import queue
import threading
from pathlib import Path
from typing import Any, cast

import pytest
from ditto_platform.foundation.db import SQLitePool


@pytest.mark.unit
@pytest.mark.serial
class TestSQLitePoolCloseAll:
    """Tests for SQLitePool.close_all method."""

    def test_close_all_closes_all_thread_connections(self, tmp_path: Path) -> None:
        """close_all should close connections from all threads."""
        db_path = tmp_path / "test.db"
        pool = SQLitePool(str(db_path))
        pool.get_connection()
        pool.close_all()

        worker_count = 5
        release_workers = threading.Event()
        worker_results: queue.Queue[int | Exception] = queue.Queue()

        def get_conn_in_thread() -> None:
            try:
                conn = pool.get_connection()
                worker_results.put(id(conn))
                release_workers.wait(timeout=5.0)
            except Exception as exc:
                worker_results.put(exc)

        # Keep worker threads alive after connection creation so close_all()
        # sees the live thread-local connections it is expected to close.
        threads = [
            threading.Thread(target=get_conn_in_thread) for _ in range(worker_count)
        ]
        for t in threads:
            t.start()
        try:
            worker_connection_ids: list[int] = []
            for _ in threads:
                try:
                    result = worker_results.get(timeout=10.0)
                except queue.Empty as exc:
                    raise AssertionError(
                        "timed out waiting for worker SQLite connection"
                    ) from exc

                if isinstance(result, Exception):
                    raise AssertionError(
                        "worker failed to create connection"
                    ) from result
                worker_connection_ids.append(result)

            assert len(worker_connection_ids) == worker_count
            assert len(set(worker_connection_ids)) == worker_count

            # Main thread also gets a connection after workers are concurrently alive.
            main_conn = pool.get_connection()

            # Verify we have 6 distinct connections total (5 workers + main).
            assert id(main_conn) not in worker_connection_ids
            assert pool._connection_count == worker_count + 1

            # Close all connections
            pool.close_all()

            # Verify connection count is reset
            assert pool._connection_count == 0

            # Verify: all connections tracking list is cleared
            assert len(pool._all_connections) == 0
        finally:
            release_workers.set()
            pool.close_all()
            for t in threads:
                t.join(timeout=5.0)

        assert all(not t.is_alive() for t in threads)

    def test_close_all_allows_reconnecting_after_close(self, tmp_path: Path) -> None:
        """After close_all, new connections can be created."""
        db_path = tmp_path / "test.db"
        pool = SQLitePool(str(db_path))

        # Create a connection
        pool.get_connection()
        assert pool._connection_count == 1

        # Close all
        pool.close_all()
        assert pool._connection_count == 0

        # Should be able to get a new connection
        pool.get_connection()
        assert pool._connection_count == 1

        # Cleanup
        pool.close_all()

    def test_close_all_when_no_connections(self, tmp_path: Path) -> None:
        """close_all should be safe when no connections exist."""
        db_path = tmp_path / "test.db"
        pool = SQLitePool(str(db_path))

        # Should not raise when no connections
        pool.close_all()
        assert pool._connection_count == 0

    def test_close_all_idempotent(self, tmp_path: Path) -> None:
        """Calling close_all multiple times should be safe."""
        db_path = tmp_path / "test.db"
        pool = SQLitePool(str(db_path))

        pool.get_connection()
        pool.close_all()
        pool.close_all()  # Second call should not raise

    def test_synchronous_policy_readback_and_short_lived_thread_release(
        self, tmp_path: Path
    ) -> None:
        """FULL/NORMAL PRAGMA holds across threads; 24 short threads release cleanly."""
        import gc

        full_pool = SQLitePool(str(tmp_path / "ws_full.sqlite"), synchronous="FULL")
        normal_pool = SQLitePool(
            str(tmp_path / "cat_normal.sqlite"), synchronous="NORMAL"
        )
        try:
            full_modes: list[int] = []
            normal_modes: list[int] = []

            def _probe_full() -> None:
                full_modes.append(full_pool.synchronous_mode())

            def _probe_normal() -> None:
                normal_modes.append(normal_pool.synchronous_mode())

            for _ in range(24):
                t1 = threading.Thread(target=_probe_full)
                t2 = threading.Thread(target=_probe_normal)
                t1.start()
                t2.start()
                t1.join(timeout=5.0)
                t2.join(timeout=5.0)

            gc.collect()
            assert len(full_modes) == 24
            assert set(full_modes) == {2}
            assert len(normal_modes) == 24
            assert set(normal_modes) == {1}
            assert full_pool.active_connection_count == 0
            assert normal_pool.active_connection_count == 0

            with pytest.raises(ValueError, match="Invalid SQLite synchronous mode"):
                SQLitePool(str(tmp_path / "bad.sqlite"), synchronous=cast(Any, "OFF"))
        finally:
            full_pool.close_all()
            normal_pool.close_all()

    def test_close_all_handles_closed_connections_gracefully(
        self, tmp_path: Path
    ) -> None:
        """close_all should handle already-closed connections without error."""
        db_path = tmp_path / "test.db"
        pool = SQLitePool(str(db_path))

        # Get a connection
        pool.get_connection()

        # Manually close it (simulate external close)
        conn = pool._local.conn
        conn.close()

        # close_all should still work without raising
        pool.close_all()
        assert pool._connection_count == 0

    def test_close_removes_connection_from_tracking_list_and_tolerates_close_all(
        self, tmp_path: Path
    ) -> None:
        """SQLitePool.close() must not leak closed connections in _all_connections."""
        db_path = tmp_path / "test_close_leak.db"
        pool = SQLitePool(str(db_path))

        for _ in range(5):
            pool.get_connection()
            assert len(pool._all_connections) == 1
            pool.close()
            assert len(pool._all_connections) == 0
            assert pool._connection_count == 0

        # Calling close() after close_all() must be safe when thread-local conn is None.
        pool.get_connection()
        pool.close_all()
        pool.close()
        assert len(pool._all_connections) == 0
        assert pool._connection_count == 0

    def test_get_connection_close_all_race_keeps_count_and_handles_consistent(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Concurrent close_all() during connect must not leak handles or drift."""
        import sqlite3 as sqlite3_mod

        pool = SQLitePool(str(tmp_path / "race.db"), synchronous="FULL")
        entered_connect = threading.Event()
        close_done = threading.Event()
        orig_connect = sqlite3_mod.connect
        first_call = True

        def _racy_connect(*args: Any, **kwargs: Any) -> sqlite3_mod.Connection:
            nonlocal first_call
            conn = orig_connect(*args, **kwargs)
            if first_call:
                first_call = False
                entered_connect.set()
                assert close_done.wait(timeout=5.0)
            return conn

        monkeypatch.setattr(sqlite3_mod, "connect", _racy_connect)

        errors: list[BaseException] = []

        def _worker() -> None:
            try:
                conn = pool.get_connection()
                assert int(conn.execute("PRAGMA synchronous").fetchone()[0]) == 2
            except BaseException as exc:  # pragma: no cover - assertion guard
                errors.append(exc)

        t = threading.Thread(target=_worker)
        t.start()
        assert entered_connect.wait(timeout=5.0)
        pool.close_all()
        close_done.set()
        t.join(timeout=5.0)

        assert not errors
        assert pool.active_connection_count == pool._connection_count
        pool.close_all()
        assert pool.active_connection_count == 0
        assert pool._connection_count == 0
