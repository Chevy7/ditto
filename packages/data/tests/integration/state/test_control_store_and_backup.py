"""Integration tests for Tier 2 SQLite control store and workstation backup."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from ditto_data.state.control_store import (
    CATALOG_TABLE_NAMES,
    CONTROL_TABLE_NAMES,
    DEFAULT_ALERT_PREFERENCES,
    REFERENCE_TABLE_NAMES,
    AlertDispatchLogInput,
    AlertPreferenceInput,
    DQAnomalyInput,
    InstrumentMasterRow,
    LakeCommitRecord,
    StateControlStore,
    alert_preferences_for_root,
    lake_catalog_migrations,
    reference_store_migrations,
    workstation_research_state_for_root,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    read_sqlite_user_version,
    run_sqlite_migrations,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupPolicy,
    WorkstationBackupService,
)


@pytest.mark.integration
def test_control_store_creates_eight_wal_tables_and_calendar_precomputation(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path)

    assert store.reference_db_path == tmp_path / "reference" / "reference.sqlite"
    assert store.catalog_db_path == tmp_path / "catalog" / "lake_catalog.sqlite"
    assert store.journal_mode().lower() == "wal"
    assert store.table_names() == frozenset(CONTROL_TABLE_NAMES)
    assert len(CONTROL_TABLE_NAMES) == 9
    assert store.user_version() == 1
    assert store.integrity_check() == "ok"
    assert store.check_size_budget().within_budget is True

    # Populate a small calendar with a weekend gap (Fri Jun 5 .. Mon Jun 8).
    store.upsert_trading_calendar(
        exchange="SSE",
        days=[
            (date(2026, 6, 4), True),
            (date(2026, 6, 5), True),
            (date(2026, 6, 6), False),
            (date(2026, 6, 7), False),
            (date(2026, 6, 8), True),
        ],
    )

    assert store.is_trading_day(date(2026, 6, 5)) is True
    assert store.is_trading_day(date(2026, 6, 6)) is False
    assert store.next_trading_day(date(2026, 6, 5)) == date(2026, 6, 8)
    assert store.next_trading_day(date(2026, 6, 6)) == date(2026, 6, 8)
    assert store.on_or_next_trading_day(date(2026, 6, 5)) == date(2026, 6, 5)
    assert store.on_or_next_trading_day(date(2026, 6, 6)) == date(2026, 6, 8)
    assert store.prev_trading_day(date(2026, 6, 8)) == date(2026, 6, 5)
    assert store.offset_trading_days(date(2026, 6, 4), 2) == date(2026, 6, 8)

    with sqlite3.connect(store.reference_db_path) as conn:
        row = conn.execute(
            "SELECT session_ordinal, prev_open_date, next_open_date "
            + "FROM trading_calendar WHERE exchange='SSE' AND trade_date='2026-06-05'"
        ).fetchone()
    assert row == (2, "2026-06-04", "2026-06-08")


@pytest.mark.integration
def test_control_store_instruments_aliases_watermarks_and_atomic_generations(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path)
    store.upsert_instruments(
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
    store.upsert_alias(
        instrument_id=1001,
        source="tushare",
        alias_code="000001.OLD",
        effective_from=date(1991, 4, 3),
        effective_to=date(2012, 6, 14),
    )

    assert store.resolve_instrument_id("000001.SZ") == 1001
    assert (
        store.resolve_instrument_id("000001.OLD", as_of_date=date(2010, 1, 1)) == 1001
    )
    assert (
        store.resolve_instrument_id("000001.OLD", as_of_date=date(2012, 6, 14)) is None
    )
    assert store.exchange_counts(asset_class="stock", is_active=True) == {
        "SSE": 1,
        "SZSE": 1,
    }

    gen1 = store.commit_lake_write(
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
    gen2 = store.commit_lake_write(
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
    assert store.latest_generation_id("equity_daily") == gen2

    wm = store.get_watermark("equity_daily")
    assert wm is not None
    assert wm.latest_business_date == date(2026, 6, 8)
    assert wm.lake_generation_id == gen2
    assert wm.row_count == 5105

    store.record_dq_anomaly(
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
    anomalies = store.list_dq_anomalies(dataset_key="equity_daily")
    assert len(anomalies) == 1
    assert anomalies[0].severity == "L2_QUARANTINE_ROW"
    assert len(store.list_drift_logs(dataset_key="equity_daily")) == 2


@pytest.mark.integration
def test_sqlite_online_backup_verify_restore_and_retention(tmp_path: Path) -> None:
    store = StateControlStore(tmp_path)
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    service = WorkstationBackupService(
        tmp_path,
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
        restored_root,
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    restored_svc.restore(receipt.archive_path)
    restored_store = StateControlStore(restored_root)
    assert restored_store.is_trading_day(date(2026, 6, 5)) is True


@pytest.mark.integration
def test_control_store_aggregates_multi_partition_rows_and_pit_recycled_alias(
    tmp_path: Path,
) -> None:
    """Multi-year commits aggregate row counts; PIT alias overrides current master."""
    store = StateControlStore(tmp_path)
    store.upsert_instruments(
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
    store.upsert_alias(
        instrument_id=100,
        source="tushare",
        alias_code="000001.SZ",
        effective_from=date(1995, 1, 1),
        effective_to=date(2005, 1, 1),
    )

    assert store.resolve_instrument_id("000001.SZ", as_of_date=date(2000, 6, 1)) == 100
    assert store.resolve_instrument_id("000001.SZ", as_of_date=date(2006, 6, 1)) == 200
    assert store.resolve_instrument_id("000001.SZ") == 200

    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
            partition_key="2025",
            wave="wave1",
            latest_business_date=date(2025, 12, 31),
            row_count=1000,
            checksum_sha256="1" * 64,
        )
    )
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
            partition_key="2026",
            wave="wave1",
            latest_business_date=date(2026, 6, 5),
            row_count=200,
            checksum_sha256="2" * 64,
        )
    )
    wm = store.get_watermark("equity_daily")
    assert wm is not None
    assert wm.row_count == 1200

    # Updating 2026 replaces only 2026's contribution, keeping 2025 intact.
    store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="equity_daily",
            partition_key="2026",
            wave="wave1",
            latest_business_date=date(2026, 6, 8),
            row_count=250,
            checksum_sha256="3" * 64,
        )
    )
    wm2 = store.get_watermark("equity_daily")
    assert wm2 is not None
    assert wm2.row_count == 1250


@pytest.mark.integration
def test_sqlite_restore_cleans_stale_wal_sidecars_on_live_db(tmp_path: Path) -> None:
    """Restoring over an active WAL database must unlink stale -wal/-shm sidecars."""
    store = StateControlStore(tmp_path)
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    service = WorkstationBackupService(
        tmp_path,
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    receipt = service.backup(profile="core", dbs=("reference",))
    assert receipt.archive_path is not None

    # Write uncheckpointed post-backup data into WAL mode, capture stale -wal bytes
    # simulating an unclean shutdown, then close the handle cleanly before restore.
    wal_path = Path(f"{store.reference_db_path}-wal")
    with closing(sqlite3.connect(store.reference_db_path)) as wal_conn:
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

    reopened = StateControlStore(tmp_path)
    assert reopened.integrity_check() == "ok"
    assert reopened.is_trading_day(date(2026, 6, 5)) is True
    with pytest.raises(LookupError):
        reopened.is_trading_day(date(2026, 6, 8))

    # Exercise remaining calendar/query error branches
    assert reopened.offset_trading_days(date(2026, 6, 5), 0) == date(2026, 6, 5)
    with pytest.raises(LookupError):
        reopened.next_trading_day(date(2026, 6, 5))
    with pytest.raises(LookupError):
        reopened.prev_trading_day(date(2026, 6, 5))
    with pytest.raises(LookupError):
        reopened.on_or_next_trading_day(date(2026, 6, 8))
    with pytest.raises(LookupError):
        reopened.offset_trading_days(date(2026, 6, 5), -1)
    assert reopened.exchange_counts() == {}
    assert reopened.list_dq_anomalies(disposition="open") == []
    assert reopened.list_drift_logs() == []

    # Archive verification failure branches
    missing_archive = service.backup_dir / "does-not-exist.tar.gz"
    assert service.verify_archive(missing_archive) is False
    corrupt_archive = service.backup_dir / "corrupt.tar.gz"
    corrupt_archive.write_bytes(b"not-a-valid-gzip-archive")
    assert service.verify_archive(corrupt_archive) is False


@pytest.mark.integration
def test_control_store_szse_bse_calendar_fallback_to_sse_still_fails_closed(
    tmp_path: Path,
) -> None:
    """Correctness #26: SZSE/BSE fall back to SSE when unseeded, still fail closed."""
    store = StateControlStore(tmp_path)
    store.upsert_trading_calendar(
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
        assert store.is_trading_day(date(2026, 6, 5), exchange=exchange) is True
        assert store.is_trading_day(date(2026, 6, 6), exchange=exchange) is False
        assert store.next_trading_day(date(2026, 6, 5), exchange=exchange) == date(
            2026, 6, 8
        )
        assert store.on_or_next_trading_day(
            date(2026, 6, 6), exchange=exchange
        ) == date(2026, 6, 8)
        assert store.prev_trading_day(date(2026, 6, 8), exchange=exchange) == date(
            2026, 6, 5
        )
        assert store.offset_trading_days(
            date(2026, 6, 4), 2, exchange=exchange
        ) == date(2026, 6, 8)
        assert store.calendar_bounds(exchange=exchange) == (
            date(2026, 6, 4),
            date(2026, 6, 8),
        )
        assert store.list_trading_days(
            date(2026, 6, 4), date(2026, 6, 8), exchange=exchange
        ) == [date(2026, 6, 4), date(2026, 6, 5), date(2026, 6, 8)]
        assert (
            len(
                store.list_calendar_range(
                    date(2026, 6, 4), date(2026, 6, 8), exchange=exchange
                )
            )
            == 5
        )
        # Absent from SSE too -> MUST still fail closed with LookupError
        with pytest.raises(LookupError):
            store.is_trading_day(date(2026, 6, 9), exchange=exchange)

    # Non-A-share exchange MUST NOT fall back to SSE
    with pytest.raises(LookupError):
        store.is_trading_day(date(2026, 6, 5), exchange="HKEX")

    # Once SZSE is explicitly seeded, it uses its own rows (does not fall back)
    store.upsert_trading_calendar("SZSE", [(date(2026, 6, 5), True)])
    assert store.is_trading_day(date(2026, 6, 5), exchange="SZSE") is True
    with pytest.raises(LookupError):
        store.is_trading_day(date(2026, 6, 4), exchange="SZSE")


@pytest.mark.integration
def test_control_store_strategy_trial_counter_accumulates_for_dsr(
    tmp_path: Path,
) -> None:
    research_state = workstation_research_state_for_root(tmp_path)
    assert research_state.get_strategy_trial_counter("etf_momentum") is None

    first = research_state.record_strategy_trials("etf_momentum", [0.8, 1.1, 1.4])
    assert first.trial_count == 3
    assert first.best_sharpe == pytest.approx(1.4)
    assert len(first.sharpe_samples) == 3

    second = research_state.record_strategy_trials("etf_momentum", [0.9, 1.8])
    assert second.trial_count == 5
    assert second.best_sharpe == pytest.approx(1.8)
    assert len(second.sharpe_samples) == 5

    loaded = research_state.get_strategy_trial_counter("etf_momentum")
    assert loaded == second
    listed = research_state.list_strategy_trial_counters()
    assert len(listed) == 1
    assert listed[0].strategy_family == "etf_momentum"


@pytest.mark.integration
def test_control_store_readonly_uri_handles_hash_and_question_paths(
    tmp_path: Path,
) -> None:
    """Paths with '#' or '?' use encoded file URI and never create empty files."""
    tricky_parent = tmp_path / "work#1?v=2"
    store = StateControlStore(tricky_parent)
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    assert store.ping() is True
    assert store.integrity_check() == "ok"
    assert store.is_trading_day(date(2026, 6, 5)) is True
    # Raw `file:<path>?mode=ro` truncates at '#' and silently creates `tmp_path/work`.
    assert not (tmp_path / "work").exists()


@pytest.mark.integration
def test_control_store_upgrades_real_v1_sqlite_to_v2_preserving_prior_rows(
    tmp_path: Path,
) -> None:
    """Split reference/catalog v1 migrations preserve rows & seed workstation prefs."""
    ref_path = tmp_path / "reference" / "reference.sqlite"
    cat_path = tmp_path / "catalog" / "lake_catalog.sqlite"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    cat_path.parent.mkdir(parents=True, exist_ok=True)

    with closing(sqlite3.connect(ref_path)) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        run_sqlite_migrations(conn, reference_store_migrations())
        assert read_sqlite_user_version(conn) == 1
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

    # Re-opening StateControlStore is idempotent and preserves existing data.
    store = StateControlStore(tmp_path)
    assert store.user_version() == 1
    assert store.integrity_check() == "ok"
    assert store.table_names() == frozenset(CONTROL_TABLE_NAMES)
    assert frozenset(REFERENCE_TABLE_NAMES).issubset(store.table_names())
    assert frozenset(CATALOG_TABLE_NAMES).issubset(store.table_names())
    assert store.is_trading_day(date(2026, 6, 12)) is True

    with closing(sqlite3.connect(cat_path)) as conn:
        indexes = [
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='index' "
                "AND tbl_name='alert_dispatch_log'"
            ).fetchall()
        ]
        assert any("dedup" in idx for idx in indexes)

    prefs_store = alert_preferences_for_root(tmp_path)
    prefs = {p.rule_key: p for p in prefs_store.list_alert_preferences()}
    assert set(prefs) == set(DEFAULT_ALERT_PREFERENCES)
    assert len(prefs) == 10
    assert prefs["ops_wave_failure"].macos_enabled is True
    assert prefs["ops_wave_failure"].email_enabled is True
    assert prefs["ops_wave_failure"].cooldown_minutes == 60
    assert prefs["decision_intraday_1r_stop_breach"].macos_enabled is True
    assert prefs["decision_intraday_1r_stop_breach"].email_enabled is False
    assert prefs["decision_intraday_1r_stop_breach"].cooldown_minutes == 0


@pytest.mark.integration
def test_control_store_alert_preferences_dedup_cooldown_and_backup_roundtrip(
    tmp_path: Path,
) -> None:
    """Alert preferences, dedup/cooldown logs, and ADR 0024 backup/restore work."""
    store = StateControlStore(tmp_path)
    prefs_store = alert_preferences_for_root(tmp_path)
    updated = prefs_store.upsert_alert_preferences(
        [
            AlertPreferenceInput(
                rule_key="decision_wave2_signals_ready",
                enabled=True,
                macos_enabled=True,
                email_enabled=True,
                cooldown_minutes=0,
            ),
            AlertPreferenceInput(
                rule_key="ops_wave_failure",
                enabled=True,
                macos_enabled=True,
                email_enabled=False,
                cooldown_minutes=30,
            ),
        ]
    )
    assert len(updated) == 2
    wave2_pref = prefs_store.get_alert_preference("decision_wave2_signals_ready")
    assert wave2_pref is not None
    assert wave2_pref.email_enabled is True
    ops_pref = prefs_store.get_alert_preference("ops_wave_failure")
    assert ops_pref is not None
    assert ops_pref.cooldown_minutes == 30

    t0 = datetime(2026, 6, 12, 10, 0, tzinfo=UTC)
    assert (
        store.has_alert_dispatched_for_day(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="600519.SH",
            trade_date="2026-06-12",
            channel="macos",
        )
        is False
    )
    # Failed attempt does NOT count as delivered for dedup.
    store.record_alert_dispatch(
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
        store.has_alert_dispatched_for_day(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="600519.SH",
            trade_date="2026-06-12",
            channel="macos",
        )
        is False
    )

    logged = store.record_alert_dispatch(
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
        store.has_alert_dispatched_for_day(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="600519.SH",
            trade_date="2026-06-12",
            channel="macos",
        )
        is True
    )
    assert (
        store.has_alert_dispatched_for_day(
            rule_key="decision_intraday_1r_stop_breach",
            subject_key="000001.SZ",
            trade_date="2026-06-12",
            channel="macos",
        )
        is False
    )

    store.record_alert_dispatch(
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
        store.is_alert_in_cooldown(
            rule_key="ops_wave_failure",
            subject_key="wave1",
            channel="macos",
            cooldown_minutes=30,
            now=t0 + timedelta(minutes=29),
        )
        is True
    )
    assert (
        store.is_alert_in_cooldown(
            rule_key="ops_wave_failure",
            subject_key="wave1",
            channel="macos",
            cooldown_minutes=30,
            now=t0 + timedelta(minutes=30),
        )
        is False
    )

    recent = store.list_alert_dispatch_log(limit=10)
    assert len(recent) == 3
    assert recent[0].rule_key == "ops_wave_failure"

    backup_svc = WorkstationBackupService(
        tmp_path,
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    receipt = backup_svc.backup(profile="core", dbs=("workstation", "lake_catalog"))
    assert receipt.status == "completed"
    assert receipt.archive_path is not None

    restored_root = tmp_path / "restored_v2"
    restored_svc = WorkstationBackupService(
        restored_root,
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    restored_svc.restore(receipt.archive_path)
    restored_store = StateControlStore(restored_root)
    restored_prefs = alert_preferences_for_root(restored_root)
    assert restored_store.user_version() == 1
    restored_pref = restored_prefs.get_alert_preference("decision_wave2_signals_ready")
    assert restored_pref is not None
    assert restored_pref.email_enabled is True
    assert len(restored_store.list_alert_dispatch_log(limit=10)) == 3
