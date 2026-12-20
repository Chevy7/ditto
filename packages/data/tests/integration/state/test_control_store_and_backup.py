"""Integration tests for ReferenceStore, LakeCatalogStore, and workstation backup."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from ditto_data.catalog.lake_catalog_store import (
    CATALOG_TABLE_NAMES,
    AlertDispatchLogInput,
    DQAnomalyInput,
    LakeCatalogStore,
    LakeCommitRecord,
    lake_catalog_migrations,
)
from ditto_data.reference.store import (
    REFERENCE_TABLE_NAMES,
    ReferenceStore,
    reference_store_migrations,
)
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db.sqlite_migrator import (
    read_sqlite_user_version,
    run_sqlite_migrations,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupLayout,
    WorkstationBackupPolicy,
    WorkstationBackupService,
    WorkstationBackupSpec,
)

_LOCAL_BACKUP_SPEC = WorkstationBackupSpec(
    all_dbs=("workstation", "reference", "lake_catalog"),
    default_core_dbs=("workstation", "reference"),
    db_relative_paths={
        "workstation": Path("workstation/workstation.sqlite"),
        "reference": Path("reference/reference.sqlite"),
        "lake_catalog": Path("catalog/lake_catalog.sqlite"),
    },
    attachments_relpath=Path("workstation/attachments"),
    artifacts_relpath=Path("strategy-artifacts"),
    artifacts_member_prefix="strategy-artifacts",
    backup_dir_relpath=Path("backups/workstation"),
    server_lock_relpath=Path("runtime/.server.lock"),
    archive_prefix="ditto",
    env_enabled_dbs="DITTO_BACKUP_ENABLED_DBS",
    env_max_dir_bytes="DITTO_BACKUP_MAX_DIR_BYTES",
    env_min_free_bytes="DITTO_BACKUP_MIN_FREE_BYTES",
)


def _backup_layout(root: Path) -> WorkstationBackupLayout:
    return WorkstationBackupLayout(state_root=root, spec=_LOCAL_BACKUP_SPEC)


@pytest.mark.integration
def test_reference_and_catalog_stores_wal_tables_and_calendar_precomputation(
    tmp_path: Path,
) -> None:
    reference = ReferenceStore(tmp_path)
    catalog = LakeCatalogStore(tmp_path)

    assert reference.db_path == tmp_path / "reference" / "reference.sqlite"
    assert catalog.db_path == tmp_path / "catalog" / "lake_catalog.sqlite"
    assert reference.journal_mode().lower() == "wal"
    assert catalog.journal_mode().lower() == "wal"
    assert reference.table_names() == frozenset(REFERENCE_TABLE_NAMES)
    assert catalog.table_names() == frozenset(CATALOG_TABLE_NAMES)
    assert len(REFERENCE_TABLE_NAMES) == 3
    assert len(CATALOG_TABLE_NAMES) == 6
    assert reference.user_version() == 2
    assert catalog.user_version() == 1
    assert reference.integrity_check() == "ok"
    assert catalog.integrity_check() == "ok"
    assert reference.check_size_budget().within_budget is True
    assert catalog.check_size_budget().within_budget is True

    # Populate a small calendar with a weekend gap (Fri Jun 5 .. Mon Jun 8).
    reference.upsert_trading_calendar(
        exchange="SSE",
        days=[
            (date(2026, 6, 4), True),
            (date(2026, 6, 5), True),
            (date(2026, 6, 6), False),
            (date(2026, 6, 7), False),
            (date(2026, 6, 8), True),
        ],
    )

    assert reference.is_trading_day(date(2026, 6, 5)) is True
    assert reference.is_trading_day(date(2026, 6, 6)) is False
    assert reference.next_trading_day(date(2026, 6, 5)) == date(2026, 6, 8)
    assert reference.next_trading_day(date(2026, 6, 6)) == date(2026, 6, 8)
    assert reference.on_or_next_trading_day(date(2026, 6, 5)) == date(2026, 6, 5)
    assert reference.on_or_next_trading_day(date(2026, 6, 6)) == date(2026, 6, 8)
    assert reference.prev_trading_day(date(2026, 6, 8)) == date(2026, 6, 5)
    assert reference.offset_trading_days(date(2026, 6, 4), 2) == date(2026, 6, 8)

    with sqlite3.connect(reference.db_path) as conn:
        row = conn.execute(
            "SELECT session_ordinal, prev_open_date, next_open_date "
            + "FROM trading_calendar WHERE exchange='SSE' AND trade_date='2026-06-05'"
        ).fetchone()
    assert row == (2, "2026-06-04", "2026-06-08")


@pytest.mark.integration
def test_reference_and_catalog_instruments_aliases_watermarks_and_generations(
    tmp_path: Path,
) -> None:
    reference = ReferenceStore(tmp_path)
    catalog = LakeCatalogStore(tmp_path)
    reference.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
                list_date=date(1991, 4, 3),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2001,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2001, 8, 27),
                is_active=True,
            ),
        ]
    )
    reference.upsert_alias(
        instrument_id=1001,
        source="tushare",
        alias_code="000001.OLD",
        effective_from=date(1991, 4, 3),
        effective_to=date(2012, 6, 14),
    )

    assert reference.resolve_instrument_id("000001.SZ") == 1001
    assert (
        reference.resolve_instrument_id("000001.OLD", as_of_date=date(2010, 1, 1))
        == 1001
    )
    assert (
        reference.resolve_instrument_id("000001.OLD", as_of_date=date(2012, 6, 14))
        is None
    )
    assert reference.exchange_counts(asset_class="stock", is_active=True) == {
        "SSE": 1,
        "SZSE": 1,
    }

    gen1 = catalog.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
            partition_key="2026",
            wave="wave1",
            latest_business_date=date(2026, 6, 5),
            row_count=5100,
            checksum_sha256="a" * 64,
            source="tushare",
            status="ready",
            drift_counts=(5100, 0, 0),
            drift_date_range=(date(2026, 6, 5), date(2026, 6, 5)),
        )
    )
    gen2 = catalog.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
            partition_key="2026",
            wave="wave1",
            latest_business_date=date(2026, 6, 8),
            row_count=5105,
            checksum_sha256="b" * 64,
            source="tushare",
            status="ready",
            drift_counts=(5, 0, 1),
            drift_date_range=(date(2026, 6, 5), date(2026, 6, 8)),
        )
    )
    assert gen2 == gen1 + 1
    assert catalog.latest_generation_id("equity_daily") == gen2

    wm = catalog.get_watermark("equity_daily")
    assert wm is not None
    assert wm.latest_business_date == date(2026, 6, 8)
    assert wm.lake_generation_id == gen2
    assert wm.row_count == 5105

    catalog.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="equity_daily",
            trade_date=date(2026, 6, 8),
            instrument_id=1001,
            ts_code="000001.SZ",
            severity="L2_QUARANTINE_ROW",
            rule_code="ADJ_JUMP",
            reason="unexplained adj_factor jump > 0.5%",
        )
    )
    anomalies = catalog.list_dq_anomalies(dataset_key="equity_daily")
    assert len(anomalies) == 1
    assert anomalies[0].severity == "L2_QUARANTINE_ROW"
    assert len(catalog.list_drift_logs(dataset_key="equity_daily")) == 2


@pytest.mark.integration
def test_sqlite_online_backup_verify_restore_and_retention(tmp_path: Path) -> None:
    reference = ReferenceStore(tmp_path)
    reference.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    service = WorkstationBackupService(
        _backup_layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    receipt = service.backup(profile="core", dbs=("reference",))

    assert receipt.status == "completed"
    assert receipt.archive_path is not None
    assert receipt.archive_path.is_file()
    assert receipt.compressed_bytes > 0
    assert service.verify_archive(receipt.archive_path) is True

    restored_root = tmp_path / "restored"
    restored_svc = WorkstationBackupService(
        _backup_layout(restored_root),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    restored_svc.restore(receipt.archive_path)
    restored_ref = ReferenceStore(restored_root)
    assert restored_ref.is_trading_day(date(2026, 6, 5)) is True


@pytest.mark.integration
def test_catalog_aggregates_multi_partition_rows_and_pit_recycled_alias(
    tmp_path: Path,
) -> None:
    """Multi-year commits aggregate row counts; PIT alias overrides current master."""
    reference = ReferenceStore(tmp_path)
    catalog = LakeCatalogStore(tmp_path)
    reference.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=100,
                ts_code="000001.OLD",
                ticker="000001",
                name="旧实体",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
                list_date=date(1995, 1, 1),
                delist_date=date(2005, 1, 1),
                is_active=False,
            ),
            InstrumentMasterRow(
                instrument_id=200,
                ts_code="000001.SZ",
                ticker="000001",
                name="新实体",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
                list_date=date(2005, 1, 1),
                is_active=True,
            ),
        ]
    )
    reference.upsert_alias(
        instrument_id=100,
        source="tushare",
        alias_code="000001.SZ",
        effective_from=date(1995, 1, 1),
        effective_to=date(2005, 1, 1),
    )

    assert (
        reference.resolve_instrument_id("000001.SZ", as_of_date=date(2000, 6, 1)) == 100
    )
    assert (
        reference.resolve_instrument_id("000001.SZ", as_of_date=date(2006, 6, 1)) == 200
    )
    assert reference.resolve_instrument_id("000001.SZ") == 200

    catalog.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
            partition_key="2025",
            wave="wave1",
            latest_business_date=date(2025, 12, 31),
            row_count=1000,
            checksum_sha256="1" * 64,
        )
    )
    catalog.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
            partition_key="2026",
            wave="wave1",
            latest_business_date=date(2026, 6, 5),
            row_count=200,
            checksum_sha256="2" * 64,
        )
    )
    wm = catalog.get_watermark("equity_daily")
    assert wm is not None
    assert wm.row_count == 1200

    # Updating 2026 replaces only 2026's contribution, keeping 2025 intact.
    catalog.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
            partition_key="2026",
            wave="wave1",
            latest_business_date=date(2026, 6, 8),
            row_count=250,
            checksum_sha256="3" * 64,
        )
    )
    wm2 = catalog.get_watermark("equity_daily")
    assert wm2 is not None
    assert wm2.row_count == 1250


@pytest.mark.integration
def test_sqlite_restore_cleans_stale_wal_sidecars_on_live_db(tmp_path: Path) -> None:
    """Restoring over an active WAL database must unlink stale -wal/-shm sidecars."""
    reference = ReferenceStore(tmp_path)
    catalog = LakeCatalogStore(tmp_path)
    reference.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    service = WorkstationBackupService(
        _backup_layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    receipt = service.backup(profile="core", dbs=("reference",))
    assert receipt.archive_path is not None

    # Write uncheckpointed post-backup data into WAL mode, capture stale -wal bytes
    # simulating an unclean shutdown, then close the handle cleanly before restore.
    wal_path = Path(f"{reference.db_path}-wal")
    with closing(sqlite3.connect(reference.db_path)) as wal_conn:
        wal_conn.execute("PRAGMA wal_autocheckpoint=0")
        wal_conn.execute(
            "INSERT INTO trading_calendar ("
            "exchange, trade_date, is_open, prev_open_date, "
            "next_open_date, session_ordinal"
            ") VALUES ('SSE', '2026-06-08', 1, '2026-06-05', NULL, 2)"
        )
        wal_conn.commit()
        assert wal_path.exists()
        assert wal_path.stat().st_size > 0
        stale_wal_bytes = wal_path.read_bytes()
    if not wal_path.exists():
        wal_path.write_bytes(stale_wal_bytes)
    assert wal_path.exists()

    service.restore(receipt.archive_path)
    assert not wal_path.exists()

    reopened_ref = ReferenceStore(tmp_path)
    assert reopened_ref.integrity_check() == "ok"
    assert reopened_ref.is_trading_day(date(2026, 6, 5)) is True
    with pytest.raises(LookupError):
        reopened_ref.is_trading_day(date(2026, 6, 8))

    # Exercise remaining calendar/query error branches
    assert reopened_ref.offset_trading_days(date(2026, 6, 5), 0) == date(2026, 6, 5)
    with pytest.raises(LookupError):
        reopened_ref.next_trading_day(date(2026, 6, 5))
    with pytest.raises(LookupError):
        reopened_ref.prev_trading_day(date(2026, 6, 5))
    with pytest.raises(LookupError):
        reopened_ref.on_or_next_trading_day(date(2026, 6, 8))
    with pytest.raises(LookupError):
        reopened_ref.offset_trading_days(date(2026, 6, 5), -1)
    assert reopened_ref.exchange_counts() == {}
    assert catalog.list_dq_anomalies(disposition="open") == []
    assert catalog.list_drift_logs() == []

    # Archive verification failure branches
    missing_archive = service.backup_dir / "does-not-exist.tar.gz"
    assert service.verify_archive(missing_archive) is False
    corrupt_archive = service.backup_dir / "corrupt.tar.gz"
    corrupt_archive.write_bytes(b"not-a-valid-gzip-archive")
    assert service.verify_archive(corrupt_archive) is False


@pytest.mark.integration
def test_reference_store_szse_bse_calendar_fallback_to_sse_still_fails_closed(
    tmp_path: Path,
) -> None:
    """Correctness #26: SZSE/BSE fall back to SSE when unseeded, still fail closed."""
    reference = ReferenceStore(tmp_path)
    reference.upsert_trading_calendar(
        exchange="SSE",
        days=[
            (date(2026, 6, 4), True),
            (date(2026, 6, 5), True),
            (date(2026, 6, 6), False),
            (date(2026, 6, 7), False),
            (date(2026, 6, 8), True),
        ],
    )

    for exchange in ("SZSE", "BSE"):
        assert reference.is_trading_day(date(2026, 6, 5), exchange=exchange) is True
        assert reference.is_trading_day(date(2026, 6, 6), exchange=exchange) is False
        assert reference.next_trading_day(date(2026, 6, 5), exchange=exchange) == date(
            2026, 6, 8
        )
        assert reference.on_or_next_trading_day(
            date(2026, 6, 6), exchange=exchange
        ) == date(2026, 6, 8)
        assert reference.prev_trading_day(date(2026, 6, 8), exchange=exchange) == date(
            2026, 6, 5
        )
        assert reference.offset_trading_days(
            date(2026, 6, 4), 2, exchange=exchange
        ) == date(2026, 6, 8)
        assert reference.calendar_bounds(exchange=exchange) == (
            date(2026, 6, 4),
            date(2026, 6, 8),
        )
        assert reference.list_trading_days(
            date(2026, 6, 4), date(2026, 6, 8), exchange=exchange
        ) == [date(2026, 6, 4), date(2026, 6, 5), date(2026, 6, 8)]
        assert (
            len(
                reference.list_calendar_range(
                    date(2026, 6, 4), date(2026, 6, 8), exchange=exchange
                )
            )
            == 5
        )
        # Absent from SSE too -> MUST still fail closed with LookupError
        with pytest.raises(LookupError):
            reference.is_trading_day(date(2026, 6, 9), exchange=exchange)

    # Non-A-share exchange MUST NOT fall back to SSE
    with pytest.raises(LookupError):
        reference.is_trading_day(date(2026, 6, 5), exchange="HKEX")

    # Once SZSE is explicitly seeded, it uses its own rows (does not fall back)
    reference.upsert_trading_calendar("SZSE", [(date(2026, 6, 5), True)])
    assert reference.is_trading_day(date(2026, 6, 5), exchange="SZSE") is True
    with pytest.raises(LookupError):
        reference.is_trading_day(date(2026, 6, 4), exchange="SZSE")


@pytest.mark.integration
def test_reference_and_catalog_readonly_uri_handles_hash_and_question_paths(
    tmp_path: Path,
) -> None:
    """Paths with '#' or '?' use encoded file URI and never create empty files."""
    tricky_parent = tmp_path / "work#1?v=2"
    reference = ReferenceStore(tricky_parent)
    catalog = LakeCatalogStore(tricky_parent)
    reference.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    assert reference.ping() is True
    assert catalog.ping() is True
    assert reference.integrity_check() == "ok"
    assert catalog.integrity_check() == "ok"
    assert reference.is_trading_day(date(2026, 6, 5)) is True
    # Raw `file:<path>?mode=ro` truncates at '#' and silently creates `tmp_path/work`.
    assert not (tmp_path / "work").exists()


@pytest.mark.integration
def test_reference_and_catalog_migrations_idempotent_preserving_prior_rows(
    tmp_path: Path,
) -> None:
    """Split reference/catalog v1 migrations preserve rows & alert dispatch index."""
    ref_path = tmp_path / "reference" / "reference.sqlite"
    cat_path = tmp_path / "catalog" / "lake_catalog.sqlite"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    cat_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(ref_path)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        run_sqlite_migrations(conn, reference_store_migrations())
        assert read_sqlite_user_version(conn) == 2
        conn.execute(
            """
            INSERT INTO trading_calendar (
                exchange, trade_date, is_open, session_ordinal,
                prev_open_date, next_open_date
            ) VALUES ('SSE', '2026-06-12', 1, 1, NULL, NULL)
            """
        )
        conn.commit()

    with closing(sqlite3.connect(cat_path)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        run_sqlite_migrations(conn, lake_catalog_migrations())
        assert read_sqlite_user_version(conn) == 1

    # Re-opening ReferenceStore & LakeCatalogStore is idempotent and preserves data.
    reference = ReferenceStore(tmp_path)
    catalog = LakeCatalogStore(tmp_path)
    assert reference.user_version() == 2
    assert catalog.user_version() == 1
    assert reference.integrity_check() == "ok"
    assert catalog.integrity_check() == "ok"
    assert reference.table_names() == frozenset(REFERENCE_TABLE_NAMES)
    assert catalog.table_names() == frozenset(CATALOG_TABLE_NAMES)
    assert reference.is_trading_day(date(2026, 6, 12)) is True

    with closing(sqlite3.connect(cat_path)) as conn:
        indexes = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='alert_dispatch_log'"
            ).fetchall()
        ]
        assert any("dedup" in idx for idx in indexes)


@pytest.mark.integration
def test_reference_v1_to_v2_strict_migration_and_cb_repo_support(
    tmp_path: Path,
) -> None:
    """v1 -> v2 keeps rows, renames limit_pct, enforces STRICT, adds cb/repo."""
    ref_path = tmp_path / "reference" / "reference.sqlite"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    v1_only = reference_store_migrations()[:1]

    with closing(sqlite3.connect(ref_path)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        run_sqlite_migrations(conn, v1_only)
        assert read_sqlite_user_version(conn) == 1
        conn.execute(
            """
            INSERT INTO instrument_master (
                instrument_id, ts_code, ticker, name, asset_class, exchange, board,
                list_date, delist_date, is_active, etf_category, settlement_cycle,
                limit_pct, nav_lag_days, updated_at
            ) VALUES (
                1, '510300.SH', '510300', '沪深300ETF', 'etf', 'SSE', '',
                '2012-05-28', '', 1, 'broad_equity', 1, 0.10, 0,
                '2026-06-12T08:00:00+00:00'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO instrument_alias (
                instrument_id, source, alias_code, effective_from, effective_to
            ) VALUES (1, 'tushare', '510300.SH', '2012-05-28', '')
            """
        )
        conn.execute(
            """
            INSERT INTO trading_calendar (
                exchange, trade_date, is_open, session_ordinal,
                prev_open_date, next_open_date
            ) VALUES ('SSE', '2026-06-12', 1, 1, '', '')
            """
        )
        conn.commit()

    store = ReferenceStore(tmp_path)
    assert store.user_version() == 2
    assert store.integrity_check() == "ok"

    row = store.get_instrument(1)
    assert row is not None
    assert row.price_limit_rate == pytest.approx(0.10)
    assert row.board is None
    assert row.delist_date is None

    # Supports cb and repo asset classes in v2 STRICT table.
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="113050.SH",
                ticker="113050",
                name="南银转债",
                asset_class="cb",
                exchange="SSE",
                price_limit_rate=0.20,
            ),
            InstrumentMasterRow(
                instrument_id=3,
                ts_code="204001.SH",
                ticker="204001",
                name="GC001",
                asset_class="repo",
                exchange="SSE",
            ),
        ]
    )
    assert store.get_instrument(2) is not None
    assert store.get_instrument(3) is not None

    # Every reference table is STRICT, updated_at normalized to Z, and bad types fail.
    with closing(sqlite3.connect(ref_path)) as conn:
        ddls = {
            str(r[0]): str(r[1])
            for r in conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
        assert set(ddls) == set(REFERENCE_TABLE_NAMES)
        for tbl, ddl in ddls.items():
            assert "STRICT" in ddl.upper(), f"{tbl} missing STRICT: {ddl}"

        updated = conn.execute(
            "SELECT updated_at FROM instrument_master WHERE instrument_id = 1"
        ).fetchone()
        assert updated is not None
        assert str(updated[0]).endswith("Z")

        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                """
                INSERT INTO instrument_master (
                    instrument_id, ts_code, ticker, name, asset_class, exchange,
                    is_active, price_limit_rate, updated_at
                ) VALUES (
                    99, '999999.SH', '999999', 'Bad', 'stock', 'SSE',
                    1, 'not-a-float', '2026-06-12T08:00:00Z'
                )
                """
            )


@pytest.mark.integration
def test_catalog_alert_dispatch_dedup_cooldown_and_backup_roundtrip(
    tmp_path: Path,
) -> None:
    """Alert dispatch dedup/cooldown logs and ADR 0024 backup/restore work."""
    catalog = LakeCatalogStore(tmp_path)

    t0 = datetime(2026, 6, 12, 10, 0, tzinfo=UTC)
    assert (
        catalog.has_alert_dispatched_for_day(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="600519.SH",
            trade_date="2026-06-12",
            channel="macos",
        )
        is False
    )
    # Failed attempt does NOT count as delivered for dedup.
    catalog.record_alert_dispatch(
        AlertDispatchLogInput(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="600519.SH",
            trade_date="2026-06-12",
            channel="macos",
            severity="warning",
            status="failed",
            title="1R Stop Breach",
            body="transient error",
            dispatched_at=t0.isoformat(),
        )
    )
    assert (
        catalog.has_alert_dispatched_for_day(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="600519.SH",
            trade_date="2026-06-12",
            channel="macos",
        )
        is False
    )

    logged = catalog.record_alert_dispatch(
        AlertDispatchLogInput(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="600519.SH",
            trade_date="2026-06-12",
            channel="macos",
            severity="warning",
            status="sent",
            title="1R Stop Breach",
            body="600519.SH broke 1R stop",
            dispatched_at=t0.isoformat(),
        )
    )
    assert logged.dispatch_id > 0
    assert (
        catalog.has_alert_dispatched_for_day(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="600519.SH",
            trade_date="2026-06-12",
            channel="macos",
        )
        is True
    )
    assert (
        catalog.has_alert_dispatched_for_day(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="000001.SZ",
            trade_date="2026-06-12",
            channel="macos",
        )
        is False
    )

    catalog.record_alert_dispatch(
        AlertDispatchLogInput(
            rule_key="ops_wave_failure",
            subject_key="wave1",
            trade_date="2026-06-12",
            channel="macos",
            severity="error",
            status="sent",
            title="Wave 1 Failed",
            body="timeout",
            dispatched_at=t0.isoformat(),
        )
    )
    assert (
        catalog.is_alert_in_cooldown(
            rule_key="ops_wave_failure",
            subject_key="wave1",
            channel="macos",
            cooldown_minutes=30,
            now=t0 + timedelta(minutes=29),
        )
        is True
    )
    assert (
        catalog.is_alert_in_cooldown(
            rule_key="ops_wave_failure",
            subject_key="wave1",
            channel="macos",
            cooldown_minutes=30,
            now=t0 + timedelta(minutes=30),
        )
        is False
    )

    recent = catalog.list_alert_dispatch_log(limit=10)
    assert len(recent) == 3
    assert recent[0].rule_key == "ops_wave_failure"

    backup_svc = WorkstationBackupService(
        _backup_layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    receipt = backup_svc.backup(profile="core", dbs=("lake_catalog",))
    assert receipt.status == "completed"
    assert receipt.archive_path is not None

    restored_root = tmp_path / "restored_v2"
    restored_svc = WorkstationBackupService(
        _backup_layout(restored_root),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    restored_svc.restore(receipt.archive_path)
    restored_catalog = LakeCatalogStore(restored_root)
    assert restored_catalog.user_version() == 1
    assert len(restored_catalog.list_alert_dispatch_log(limit=10)) == 3
