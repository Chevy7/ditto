"""Integration tests for lake_catalog.sqlite singular STRICT schema & migration."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from ditto_data.catalog.lake_catalog_store import (
    CATALOG_TABLE_NAMES,
    DQAnomalyInput,
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    UnsupportedHistoricalSchemaVersionError,
    read_sqlite_user_version,
)


def _explain_details(
    conn: sqlite3.Connection,
    sql: str,
    params: tuple[object, ...] = (),
) -> str:
    rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
    return " | ".join(str(r[3]) for r in rows)


@pytest.mark.integration
def test_catalog_fresh_schema_strict_without_rowid_and_partial_index(
    tmp_path: Path,
) -> None:
    """Fresh lake_catalog.sqlite reaches v2 with 6 singular STRICT tables."""
    store = LakeCatalogStore(tmp_path)
    assert store.user_version() == 2
    assert store.integrity_check() == "ok"

    expected_tables = frozenset(
        {
            "lake_generation",
            "dataset_watermark",
            "ingestion_run",
            "dq_anomaly",
            "historical_drift_log",
            "alert_dispatch_log",
        }
    )
    assert frozenset(CATALOG_TABLE_NAMES) == expected_tables
    assert store.table_names() == expected_tables

    with closing(sqlite3.connect(store.db_path)) as conn:
        ddls = {
            str(r[0]): str(r[1])
            for r in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert set(ddls) == expected_tables
        for tbl, ddl in ddls.items():
            assert "STRICT" in ddl.upper(), f"{tbl} missing STRICT: {ddl}"
        assert "WITHOUT ROWID" in ddls["dataset_watermark"].upper()

        dq_cols = {
            str(r[1]) for r in conn.execute("PRAGMA table_info(dq_anomaly)").fetchall()
        }
        assert "ts_code" not in dq_cols
        assert "instrument_id" in dq_cols

        # STRICT type enforcement + json_valid check on historical_drift_log.
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO lake_generation (
                    dataset_key, partition_key, row_count, checksum_sha256,
                    source, committed_at
                ) VALUES (
                    'eq_bars_daily', '2026', 'not-an-int',
                    'abc', 'tushare', '2026-06-12T00:00:00Z'
                )
                """
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO historical_drift_log (
                    dataset_key, partition_key, sample_keys_json, recorded_at
                ) VALUES (
                    'eq_bars_daily', '2026', '{invalid-json', '2026-06-12T00:00:00Z'
                )
                """
            )

        # Verify EXPLAIN QUERY PLAN hits latest index, PK, and Partial Index.
        assert "idx_lake_generation_latest" in _explain_details(
            conn,
            "SELECT * FROM lake_generation "
            "WHERE dataset_key = ? AND partition_key = ? "
            "ORDER BY lake_generation_id DESC LIMIT 1",
            ("eq_bars_daily", "2026"),
        )
        assert "PRIMARY KEY" in _explain_details(
            conn,
            "SELECT * FROM dataset_watermark WHERE dataset_key = ?",
            ("eq_bars_daily",),
        )
        assert "idx_dq_anomaly_open" in _explain_details(
            conn,
            "SELECT * FROM dq_anomaly "
            "WHERE disposition = 'open' AND severity = ? "
            "ORDER BY detected_at DESC",
            ("L1_REJECT_WRITE",),
        )


@pytest.mark.integration
def test_catalog_rejects_v1_historical_and_reopens_v2_preserving_rows(
    tmp_path: Path,
) -> None:
    """Historical v1 fails closed; reopening v2 preserves rows & AUTOINCREMENT."""
    old_root = tmp_path / "historical_v1"
    old_cat_db = old_root / "catalog" / "lake_catalog.sqlite"
    old_cat_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(old_cat_db)) as conn:
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
        assert read_sqlite_user_version(conn) == 1

    with pytest.raises(UnsupportedHistoricalSchemaVersionError) as exc_info:
        LakeCatalogStore(old_root)
    assert exc_info.value.current_version == 1
    assert exc_info.value.required_version == 2
    assert read_sqlite_user_version(old_cat_db) == 1

    # Fresh v2 store persists rows and preserves them + sequences across reopen.
    live_root = tmp_path / "live_v2"
    store = LakeCatalogStore(live_root)
    gen_id = store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="corp_dividend_events",
            partition_key="all",
            wave="wave1",
            latest_business_date=date(2026, 6, 12),
            row_count=80,
            checksum_sha256="single_sha",
        )
    )
    anom_id = store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=date(2026, 6, 12),
            instrument_id=100001,
            severity="L2_QUARANTINE_ROW",
            rule_code="ADJ_SUSPECT_JUMP",
            reason="jump",
            disposition="open",
        )
    )

    reopened = LakeCatalogStore(live_root)
    assert reopened.user_version() == 2
    assert reopened.integrity_check() == "ok"
    assert reopened.partition_generations("corp_dividend_events") == {"all": gen_id}
    anomalies = reopened.list_dq_anomalies(dataset_key="eq_bar_daily")
    assert len(anomalies) == 1
    assert anomalies[0].anomaly_id == anom_id
    assert anomalies[0].instrument_id == 100001

    new_gen = reopened.commit_lake_write(
        LakeCommitRecord(
            dataset_key="corp_dividend_events",
            partition_key="all",
            wave="wave1",
            latest_business_date=date(2026, 6, 13),
            row_count=85,
            checksum_sha256="new_sha",
        )
    )
    assert new_gen > gen_id
    new_anom_id = reopened.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=date(2026, 6, 13),
            instrument_id=100001,
            severity="L1_REJECT_WRITE",
            rule_code="TEST",
            reason="after reopen",
            disposition="open",
        )
    )
    assert new_anom_id > anom_id
