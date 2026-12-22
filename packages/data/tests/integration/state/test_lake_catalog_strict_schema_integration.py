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
    lake_catalog_migrations,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    read_sqlite_user_version,
    run_sqlite_migrations,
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
def test_catalog_migration_cleans_orphans_and_reconciles_watermarks(
    tmp_path: Path,
) -> None:
    """v1 -> v2 drops ts_code, cleans both orphan kinds, and reconciles watermarks."""
    cat_db = tmp_path / "catalog" / "lake_catalog.sqlite"
    cat_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(cat_db)) as conn:
        run_sqlite_migrations(conn, lake_catalog_migrations()[:1])
        assert read_sqlite_user_version(conn) == 1
        conn.execute(
            """
            INSERT INTO lake_generations (
                lake_generation_id, dataset_key, partition_key, row_count,
                checksum_sha256, source, committed_at
            ) VALUES
                (10, 'idx_valuation_daily', '2026', 120, 'year_sha',
                 'tushare', '2026-06-12T00:00:00Z'),
                (11, 'idx_valuation_daily', 'all', 50, 'orphan_all_sha',
                 'tushare', '2026-06-12T01:00:00Z'),
                (12, 'corp_dividend_events', 'all', 80, 'single_sha',
                 'tushare', '2026-06-12T00:00:00Z'),
                (13, 'corp_dividend_events', '2026', 15, 'orphan_year_sha',
                 'tushare', '2026-06-12T01:00:00Z'),
                (14, 'eq_bars_daily', 'all', 30, 'lone_orphan_all_sha',
                 'tushare', '2026-06-12T01:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO dataset_watermarks (
                dataset_key, wave, latest_business_date, row_count,
                lake_generation_id, status, source, degraded_reason,
                optional_skip, updated_at
            ) VALUES
                ('idx_valuation_daily', 'wave1', '2026-06-12', 170,
                 11, 'ready', 'tushare', NULL, 0, '2026-06-12T09:30:00Z'),
                ('corp_dividend_events', 'wave2', '2026-06-12', 95,
                 13, 'ready', 'tushare', NULL, 0, '2026-06-12T09:30:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO ingestion_runs (
                run_id, wave, dataset_key, target_date, status, source,
                rows_fetched, rows_written, duration_ms, error_message,
                started_at, finished_at
            ) VALUES (
                'run-1', 'wave1', 'idx_valuation_daily', '2026-06-12', 'success',
                'tushare', 120, 120, 42.5, NULL,
                '2026-06-12T09:30:00Z', '2026-06-12T09:30:01Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO dq_anomalies (
                anomaly_id, dataset_key, trade_date, instrument_id, ts_code,
                severity, rule_code, reason, disposition, detected_at, resolved_at
            ) VALUES (
                5, 'eq_bars_daily', '2026-06-12', 100001, '600519.SH',
                'L2_QUARANTINE_ROW', 'ADJ_SUSPECT_JUMP', 'jump', 'open',
                '2026-06-12T10:00:00Z', NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO historical_drift_log (
                drift_id, dataset_key, partition_key, business_date_min,
                business_date_max, rows_added, rows_removed, rows_modified,
                sample_keys_json, recorded_at
            ) VALUES (
                3, 'eq_bars_daily', '2026', '2026-06-10', '2026-06-12',
                1, 0, 2, 'NOT_VALID_JSON', '2026-06-12T10:00:00Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO alert_dispatch_log (
                dispatch_id, rule_key, subject_key, trade_date, channel,
                severity, status, title, body, dispatched_at
            ) VALUES (
                7, 'wave_failure', 'wave1', '2026-06-12', 'webhook',
                'critical', 'sent', 'Wave1', 'Body', '2026-06-12T10:00:00Z'
            )
            """
        )
        conn.commit()

    store = LakeCatalogStore(tmp_path)
    assert store.user_version() == 2
    assert store.integrity_check() == "ok"

    # Yearly orphan 'all' and single-file orphan '2026' are both pruned.
    assert store.partition_generations("idx_valuation_daily") == {"2026": 10}
    assert store.partition_generations("corp_dividend_events") == {"all": 12}
    assert store.partition_generations("eq_bars_daily") == {}

    # Watermark row_count and lake_generation_id reconciled to surviving partitions.
    wm_idx = store.get_watermark("idx_valuation_daily")
    assert wm_idx is not None
    assert wm_idx.row_count == 120
    assert wm_idx.lake_generation_id == 10

    wm_div = store.get_watermark("corp_dividend_events")
    assert wm_div is not None
    assert wm_div.row_count == 80
    assert wm_div.lake_generation_id == 12

    runs = store.list_ingestion_runs(dataset_key="idx_valuation_daily")
    assert len(runs) == 1
    assert runs[0].run_id == "run-1"

    anomalies = store.list_dq_anomalies(dataset_key="eq_bars_daily")
    assert len(anomalies) == 1
    assert anomalies[0].anomaly_id == 5
    assert anomalies[0].instrument_id == 100001
    assert not hasattr(anomalies[0], "ts_code")

    drifts = store.list_drift_logs(dataset_key="eq_bars_daily")
    assert len(drifts) == 1
    assert drifts[0].sample_keys == ()

    alerts = store.list_alert_dispatch_log(rule_key="wave_failure")
    assert len(alerts) == 1
    assert alerts[0].dispatch_id == 7

    # AUTOINCREMENT sequences advance strictly past migrated max IDs.
    new_gen = store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="corp_dividend_events",
            partition_key="all",
            wave="wave1",
            latest_business_date=date(2026, 6, 13),
            row_count=85,
            checksum_sha256="new_sha",
        )
    )
    assert new_gen > 12
    new_anom_id = store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bars_daily",
            trade_date=date(2026, 6, 13),
            instrument_id=100001,
            severity="L1_REJECT_WRITE",
            rule_code="TEST",
            reason="after migration",
            disposition="open",
        )
    )
    assert new_anom_id > 5
