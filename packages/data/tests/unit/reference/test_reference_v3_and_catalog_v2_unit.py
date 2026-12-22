"""Tests for reference.sqlite v3 (7 singular STRICT tables) & lake_catalog.sqlite v2."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from ditto_data.reference.store import (
    REFERENCE_TABLE_NAMES,
    ReferenceStore,
    reference_store_migrations,
)
from ditto_kernel.reference import (
    CbProfileRow,
    EtfProfileRow,
    FuturesProductRow,
    InstrumentMasterRow,
    ReferenceReaderPort,
    TaxonomySectorRow,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    read_sqlite_user_version,
    run_sqlite_migrations,
)


def _explain_details(
    conn: sqlite3.Connection, sql: str, params: tuple[object, ...] = ()
) -> str:
    rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
    return " | ".join(str(r[3]) for r in rows)


@pytest.mark.unit
def test_reference_v3_fresh_schema_strict_without_rowid_and_query_plans(
    tmp_path: Path,
) -> None:
    """Fresh reference.sqlite reaches v3 with 7 singular STRICT tables and indexes."""
    store = ReferenceStore(tmp_path)
    assert isinstance(store, ReferenceReaderPort)
    assert store.user_version() == 3
    assert store.integrity_check() == "ok"

    expected_tables = frozenset(
        {
            "instrument",
            "etf_profile",
            "cb_profile",
            "futures_product",
            "taxonomy_sector",
            "instrument_alias",
            "trading_calendar",
        }
    )
    assert frozenset(REFERENCE_TABLE_NAMES) == expected_tables
    assert store.table_names() == expected_tables

    expected_without_rowid = {
        "etf_profile",
        "cb_profile",
        "futures_product",
        "taxonomy_sector",
        "trading_calendar",
    }

    with closing(sqlite3.connect(store.db_path)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        ddls = {
            str(r[0]): str(r[1])
            for r in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert set(ddls) == expected_tables
        for tbl, ddl in ddls.items():
            upper = ddl.upper()
            assert "STRICT" in upper, f"{tbl} missing STRICT: {ddl}"
            if tbl in expected_without_rowid:
                assert "WITHOUT ROWID" in upper, f"{tbl} missing WITHOUT ROWID: {ddl}"

        indexes = {
            str(r[0])
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index'"
            ).fetchall()
        }
        assert "idx_instrument_alias_lookup" not in indexes
        assert "idx_instrument_alias_instrument_effective" in indexes
        assert "idx_etf_profile_underlying" in indexes
        assert "idx_cb_profile_underlying" in indexes
        assert "idx_futures_product_spot" in indexes
        assert "idx_taxonomy_sector_parent" in indexes

        # Verify EXPLAIN QUERY PLAN hits FK leading / clustered / partial indexes.
        assert "idx_instrument_alias_instrument_effective" in _explain_details(
            conn,
            "SELECT * FROM instrument_alias "
            "WHERE instrument_id = ? AND effective_from >= ?",
            (1, "2020-01-01"),
        )
        assert "PRIMARY KEY" in _explain_details(
            conn,
            "SELECT * FROM etf_profile WHERE instrument_id = ?",
            (1,),
        )
        assert "idx_etf_profile_underlying" in _explain_details(
            conn,
            "SELECT * FROM etf_profile WHERE underlying_index_id = ?",
            (300001,),
        )
        assert "idx_cb_profile_underlying" in _explain_details(
            conn,
            "SELECT * FROM cb_profile WHERE underlying_instrument_id = ?",
            (100001,),
        )
        assert "idx_futures_product_spot" in _explain_details(
            conn,
            "SELECT * FROM futures_product WHERE spot_instrument_id = ?",
            (300001,),
        )
        # Seed realistic taxonomy_sector hierarchy + ANALYZE for partial index plan.
        conn.executemany(
            """
            INSERT INTO taxonomy_sector (
                taxonomy, sector_code, sector_name, level, parent_code, is_active
            ) VALUES (?, ?, ?, ?, ?, 1)
            """,
            [
                ("sw_2021", f"80{i:04d}", f"S{i}", 2, f"80{i % 20:04d}")
                for i in range(200)
            ],
        )
        conn.execute("ANALYZE")
        assert "idx_taxonomy_sector_parent" in _explain_details(
            conn,
            "SELECT * FROM taxonomy_sector "
            "WHERE taxonomy = ? AND parent_code = ? AND parent_code IS NOT NULL",
            ("sw_2021", "800001"),
        )
        assert "PRIMARY KEY" in _explain_details(
            conn,
            "SELECT * FROM trading_calendar WHERE exchange = ? AND trade_date = ?",
            ("SSE", "2026-06-12"),
        )
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.unit
def test_reference_v2_to_v3_migration_preserves_ids_and_splits_etf_profile(
    tmp_path: Path,
) -> None:
    """v2 -> v3 keeps all IDs, extracts etf_profile, and drops instrument_master."""
    ref_db = tmp_path / "reference" / "reference.sqlite"
    ref_db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(ref_db)) as conn:
        run_sqlite_migrations(conn, reference_store_migrations()[:2])
        assert read_sqlite_user_version(conn) == 2
        conn.execute(
            """
            INSERT INTO instrument_master (
                instrument_id, ts_code, ticker, name, asset_class, exchange, board,
                list_date, delist_date, is_active, etf_category, settlement_cycle,
                price_limit_rate, nav_lag_days, updated_at
            ) VALUES
                (100001, '600519.SH', '600519', '贵州茅台', 'stock', 'SSE', 'main',
                 '2001-08-27', NULL, 1, NULL, NULL, NULL, NULL,
                 '2026-06-01T08:00:00Z'),
                (200001, '510300.SH', '510300', '沪深300ETF', 'etf', 'SSE', 'etf',
                 '2012-05-28', NULL, 1, 'broad_equity', 1, 0.10, 0,
                 '2026-06-01T08:00:00Z'),
                (200002, '513100.SH', '513100', '纳指ETF', 'etf', 'SSE', 'etf',
                 '2013-05-15', NULL, 1, 'qdii', 0, 0.10, 2,
                 '2026-06-01T08:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO instrument_alias (
                instrument_id, source, alias_code, effective_from, effective_to
            ) VALUES (100001, 'tushare', '600519.SH', '2001-08-27', NULL)
            """
        )
        conn.execute(
            """
            INSERT INTO trading_calendar (
                exchange, trade_date, is_open, session_ordinal,
                prev_open_date, next_open_date
            ) VALUES ('SSE', '2026-06-12', 1, 1, NULL, NULL)
            """
        )
        conn.commit()

    store = ReferenceStore(tmp_path)
    assert store.user_version() == 3
    assert store.integrity_check() == "ok"

    stock = store.get_instrument(100001)
    assert stock is not None
    assert stock.instrument_id == 100001
    assert stock.vendor_code == "600519.SH"
    assert stock.market_region == "CN"
    assert stock.currency == "CNY"
    assert stock.etf_category is None

    etf = store.get_instrument(200002)
    assert etf is not None
    assert etf.instrument_id == 200002
    assert etf.etf_category == "qdii"
    assert etf.settlement_cycle == 0
    assert etf.price_limit_rate == pytest.approx(0.10)
    assert etf.nav_lag_days == 2

    profile = store.get_etf_profile(200002)
    assert profile == EtfProfileRow(
        instrument_id=200002,
        etf_category="qdii",
        settlement_days=0,
        price_limit_rate=0.10,
        nav_lag_days=2,
        underlying_index_id=None,
    )
    assert store.get_etf_profile(100001) is None
    assert store.resolve_instrument_id("600519.SH") == 100001
    assert store.is_trading_day(date(2026, 6, 12)) is True

    with closing(sqlite3.connect(ref_db)) as conn:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.unit
def test_reference_v3_ten_asset_classes_profiles_and_o1_cache_invalidation(
    tmp_path: Path,
) -> None:
    """All 10 asset classes, orthogonal profiles, deterministic IDs & O(1) cache."""
    store = ReferenceStore(tmp_path)

    # Seed existing stock first (preserve exact ID).
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=100001,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=300001,
                ts_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="CSI",
            ),
        ]
    )

    # Deterministic registration across all remaining 8 asset classes (10 total).
    specs = [
        ("etf", "510300.SH", "510300", "沪深300ETF", "SSE", "CN", "CNY"),
        ("cb", "113050.SH", "113050", "南银转债", "SSE", "CN", "CNY"),
        ("repo", "204001.SH", "204001", "GC001", "SSE", "CN", "CNY"),
        ("futures", "IF.CFX", "IF", "沪深300股指期货", "CFFEX", "CN", "CNY"),
        ("futures", "CL=F", "CL", "WTI原油期货", "NYMEX", "US", "USD"),
        ("fx", "USDCNH", "USDCNH", "离岸人民币", "OTC", "GLOBAL", "USD"),
        ("commodity", "XAUUSD", "XAUUSD", "伦敦现货黄金", "OTC", "GLOBAL", "USD"),
        ("crypto", "BTCUSDT", "BTCUSDT", "比特币", "BINANCE", "GLOBAL", "USDT"),
        ("rate", "CN10Y", "CN10Y", "10年期中债收益率", "CCDC", "CN", "CNY"),
    ]
    assigned_first = store.register_instruments(
        [
            {
                "asset_class": ac,
                "vendor_code": vc,
                "ticker": tk,
                "name": nm,
                "exchange": ex,
                "market_region": mr,
                "currency": cur,
            }
            for ac, vc, tk, nm, ex, mr, cur in specs
        ]
    )
    assigned_second = store.register_instruments(
        [
            {
                "asset_class": ac,
                "vendor_code": vc,
                "ticker": tk,
                "name": nm,
                "exchange": ex,
                "market_region": mr,
                "currency": cur,
            }
            for ac, vc, tk, nm, ex, mr, cur in reversed(specs)
        ]
    )
    assert assigned_first == assigned_second
    assert all(iid > 300001 for iid in assigned_first.values())
    assert len(set(assigned_first.values())) == len(specs)

    # Populate all 4 orthogonal profile/dictionary tables.
    etf_id = assigned_first["510300.SH"]
    cb_id = assigned_first["113050.SH"]
    if_id = assigned_first["IF.CFX"]
    cl_id = assigned_first["CL=F"]

    store.upsert_etf_profiles(
        [
            EtfProfileRow(
                instrument_id=etf_id,
                etf_category="broad_equity",
                settlement_days=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
                underlying_index_id=300001,
            )
        ]
    )
    store.upsert_cb_profiles(
        [
            CbProfileRow(
                instrument_id=cb_id,
                underlying_instrument_id=100001,
                par_value=100.0,
                issue_size_cny=20_000_000_000.0,
                maturity_date=date(2029, 6, 15),
                convert_start_date=date(2023, 12, 21),
                convert_end_date=date(2029, 6, 14),
                initial_convert_price=10.10,
            )
        ]
    )
    store.upsert_futures_products(
        [
            FuturesProductRow(
                product_code="IF",
                instrument_id=if_id,
                spot_instrument_id=300001,
                exchange="CFFEX",
                contract_multiplier=300.0,
                default_margin_ratio=0.12,
            ),
            # Nullable spot_instrument_id for physical futures without spot row.
            FuturesProductRow(
                product_code="CL",
                instrument_id=cl_id,
                spot_instrument_id=None,
                exchange="NYMEX",
                contract_multiplier=1000.0,
                default_margin_ratio=0.08,
            ),
        ]
    )
    store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_2021",
                sector_code="801120",
                sector_name="食品饮料",
                level=1,
                parent_code=None,
            ),
            TaxonomySectorRow(
                taxonomy="sw_2021",
                sector_code="801125",
                sector_name="白酒II",
                level=2,
                parent_code="801120",
            ),
        ]
    )

    # O(1) snapshot reads.
    summary = store.get_instrument_summary(cb_id)
    assert summary is not None
    assert summary.asset_class == "cb"
    assert summary.ticker == "113050"
    assert set(store.get_instrument_summaries([100001, cb_id])) == {100001, cb_id}
    etf_prof = store.get_etf_profile(etf_id)
    assert etf_prof is not None
    assert etf_prof.underlying_index_id == 300001
    cb_prof = store.get_cb_profile(cb_id)
    assert cb_prof is not None
    assert cb_prof.underlying_instrument_id == 100001
    assert cb_prof.maturity_date == date(2029, 6, 15)
    assert store.get_futures_product("IF") is not None
    cl_prod = store.get_futures_product("CL")
    assert cl_prod is not None
    assert cl_prod.spot_instrument_id is None
    assert len(store.list_futures_products()) == 2
    assert store.get_taxonomy_sector("sw_2021", "801125") is not None
    assert len(store.list_taxonomy_sectors(taxonomy="sw_2021")) == 2

    # Mutating via store invalidates O(1) cache immediately.
    store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_2021",
                sector_code="801125",
                sector_name="白酒",
                level=2,
                parent_code="801120",
            )
        ]
    )
    updated_sector = store.get_taxonomy_sector("sw_2021", "801125")
    assert updated_sector is not None
    assert updated_sector.sector_name == "白酒"


@pytest.mark.unit
def test_first_trading_day_strictly_after_friday_weekend_and_holiday(
    tmp_path: Path,
) -> None:
    """Friday, weekend, and multi-day holidays map strictly to post-holiday open day."""
    store = ReferenceStore(tmp_path)
    # Regular weekend: Fri 2026-06-05 -> Mon 2026-06-08.
    # Multi-day National Day holiday: Wed 2026-09-30 open, Oct 1..7 closed,
    # Thu 2026-10-08 open.
    store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 6, 4), True),
            (date(2026, 6, 5), True),
            (date(2026, 6, 6), False),
            (date(2026, 6, 7), False),
            (date(2026, 6, 8), True),
            (date(2026, 6, 9), True),
            (date(2026, 9, 30), True),
            (date(2026, 10, 1), False),
            (date(2026, 10, 2), False),
            (date(2026, 10, 3), False),
            (date(2026, 10, 4), False),
            (date(2026, 10, 5), False),
            (date(2026, 10, 6), False),
            (date(2026, 10, 7), False),
            (date(2026, 10, 8), True),
            (date(2026, 10, 9), True),
        ],
    )

    # Friday / Saturday / Sunday -> Monday 2026-06-08 (zero Friday/Saturday drift).
    assert store.first_trading_day_strictly_after(date(2026, 6, 5)) == date(2026, 6, 8)
    assert store.first_trading_day_strictly_after(date(2026, 6, 6)) == date(2026, 6, 8)
    assert store.first_trading_day_strictly_after(date(2026, 6, 7)) == date(2026, 6, 8)
    # Monday -> Tuesday.
    assert store.first_trading_day_strictly_after(date(2026, 6, 8)) == date(2026, 6, 9)

    # Multi-day holiday: pre-holiday Wed and every closed holiday day -> Thu 2026-10-08.
    for day_num in range(30, 31):
        assert store.first_trading_day_strictly_after(date(2026, 9, day_num)) == date(
            2026, 10, 8
        )
    for day_num in range(1, 8):
        assert store.first_trading_day_strictly_after(date(2026, 10, day_num)) == date(
            2026, 10, 8
        )

    # Fail closed beyond calendar right boundary.
    with pytest.raises(LookupError):
        store.first_trading_day_strictly_after(date(2026, 10, 9))
    with pytest.raises(LookupError):
        store.first_trading_day_strictly_after(date(2026, 10, 10))

    # offset_trading_days (+2 from Fri = Tue; +2 from Wed before holiday = Fri Oct 9).
    assert store.offset_trading_days(date(2026, 6, 5), 2) == date(2026, 6, 9)
    assert store.offset_trading_days(date(2026, 9, 30), 2) == date(2026, 10, 9)


@pytest.mark.unit
def test_catalog_v2_fresh_schema_strict_without_rowid_and_partial_index(
    tmp_path: Path,
) -> None:
    """Fresh lake_catalog.sqlite reaches v2 with 6 singular STRICT tables."""
    from ditto_data.catalog.lake_catalog_store import (
        CATALOG_TABLE_NAMES,
        LakeCatalogStore,
    )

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


@pytest.mark.unit
def test_catalog_v1_to_v2_migration_preserves_rows_drops_ts_code_and_cleans_orphan_all(
    tmp_path: Path,
) -> None:
    """v1 -> v2 migrates 6 tables, drops ts_code, cleans JSON & orphan 'all'."""
    from ditto_data.catalog.lake_catalog_store import (
        DQAnomalyInput,
        LakeCatalogStore,
        LakeCommitRecord,
        lake_catalog_migrations,
    )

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
                (10, 'idx_valuation_daily', 'all', 50, 'orphan_sha',
                 'tushare', '2026-01-01T00:00:00Z'),
                (11, 'idx_valuation_daily', '2026', 120, 'year_sha',
                 'tushare', '2026-06-12T00:00:00Z'),
                (12, 'corp_dividend_events', 'all', 80, 'single_sha',
                 'tushare', '2026-06-12T00:00:00Z')
            """
        )
        conn.execute(
            """
            INSERT INTO dataset_watermarks (
                dataset_key, wave, latest_business_date, row_count,
                lake_generation_id, status, source, degraded_reason,
                optional_skip, updated_at
            ) VALUES (
                'idx_valuation_daily', 'wave1', '2026-06-12', 120,
                11, 'ready', 'tushare', NULL, 0, '2026-06-12T09:30:00Z'
            )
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

    # Orphan 'all' pruned for yearly dataset; single-file 'all' kept.
    assert store.partition_generations("idx_valuation_daily") == {"2026": 11}
    assert store.partition_generations("corp_dividend_events") == {"all": 12}

    wm = store.get_watermark("idx_valuation_daily")
    assert wm is not None
    assert wm.row_count == 120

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
