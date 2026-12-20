"""Regression tests for reference.sqlite v2 STRICT migration."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest
from ditto_data.reference.store import ReferenceStore, reference_store_migrations
from ditto_platform.foundation.db.sqlite_migrator import run_sqlite_migrations


@pytest.mark.unit
def test_reference_v2_migration_normalizes_non_utc_offset_timestamps(
    tmp_path: Path,
) -> None:
    """Non-UTC offsets like +08:00 / -05:00 convert to valid UTC ...Z timestamps."""
    ref_db = tmp_path / "reference" / "reference.sqlite"
    ref_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(ref_db))
    try:
        run_sqlite_migrations(conn, reference_store_migrations()[:1])
        conn.execute(
            """
            INSERT INTO instrument_master (
                instrument_id, ts_code, ticker, name, asset_class, exchange,
                board, list_date, is_active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                600519,
                "600519.SH",
                "600519",
                "贵州茅台",
                "stock",
                "SSE",
                "main",
                "2001-08-27",
                1,
                "2026-06-01T15:30:00+08:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO instrument_master (
                instrument_id, ts_code, ticker, name, asset_class, exchange,
                board, list_date, is_active, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                510300,
                "510300.SH",
                "510300",
                "沪深300ETF",
                "etf",
                "SSE",
                "etf",
                "2012-05-28",
                1,
                "2026-06-01T10:00:00-05:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()

    _ = ReferenceStore(tmp_path)
    check_conn = sqlite3.connect(str(ref_db))
    try:
        rows = dict(
            check_conn.execute(
                "SELECT instrument_id, updated_at FROM instrument_master"
            ).fetchall()
        )
        assert rows[600519] == "2026-06-01T07:30:00Z"
        assert rows[510300] == "2026-06-01T15:00:00Z"
        for ts in rows.values():
            parsed = datetime.fromisoformat(ts)
            assert parsed.tzinfo == UTC
    finally:
        check_conn.close()
