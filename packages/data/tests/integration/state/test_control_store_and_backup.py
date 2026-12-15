"""Integration tests for Tier 2 SQLite control store and workstation backup."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from ditto_data.state.control_store import (
    CONTROL_TABLE_NAMES,
    DQAnomalyInput,
    InstrumentMasterRow,
    LakeCommitRecord,
    StateControlStore,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupPolicy,
    WorkstationBackupService,
)


@pytest.mark.integration
def test_control_store_creates_eight_wal_tables_and_calendar_precomputation(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path / "state")

    assert store.db_path == tmp_path / "state" / "ditto.sqlite"
    assert store.journal_mode().lower() == "wal"
    assert store.table_names() == frozenset(CONTROL_TABLE_NAMES)
    assert len(CONTROL_TABLE_NAMES) == 10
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

    with sqlite3.connect(store.db_path) as conn:
        row = conn.execute(
            "SELECT session_ordinal, prev_open_date, next_open_date "
            + "FROM trading_calendar WHERE exchange='SSE' AND trade_date='2026-06-05'"
        ).fetchone()
    assert row == (2, "2026-06-04", "2026-06-08")


@pytest.mark.integration
def test_control_store_instruments_aliases_watermarks_and_atomic_generations(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path / "state")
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
    store = StateControlStore(tmp_path / "state")
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    service = WorkstationBackupService(
        tmp_path,
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    receipt = service.backup(profile="core", dbs=("ditto",))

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
    restored_store = StateControlStore(restored_root / "state")
    assert restored_store.is_trading_day(date(2026, 6, 5)) is True


@pytest.mark.integration
def test_control_store_aggregates_multi_partition_rows_and_pit_recycled_alias(
    tmp_path: Path,
) -> None:
    """Multi-year commits aggregate row counts; PIT alias overrides current master."""
    store = StateControlStore(tmp_path / "state")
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
    store = StateControlStore(tmp_path / "state")
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    service = WorkstationBackupService(
        tmp_path,
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    receipt = service.backup(profile="core", dbs=("ditto",))
    assert receipt.archive_path is not None

    # Write uncheckpointed post-backup data into WAL mode, capture stale -wal bytes
    # simulating an unclean shutdown, then close the handle cleanly before restore.
    wal_path = Path(f"{store.db_path}-wal")
    with closing(sqlite3.connect(store.db_path)) as wal_conn:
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

    reopened = StateControlStore(tmp_path / "state")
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
    store = StateControlStore(tmp_path / "state")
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
    store = StateControlStore(tmp_path / "state")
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


@pytest.mark.integration
def test_control_store_readonly_uri_handles_hash_and_question_paths(
    tmp_path: Path,
) -> None:
    """Paths with '#' or '?' use encoded file URI and never create empty files."""
    tricky_parent = tmp_path / "work#1?v=2"
    store = StateControlStore(tricky_parent / "state")
    store.upsert_trading_calendar("SSE", [(date(2026, 6, 5), True)])

    assert store.ping() is True
    assert store.integrity_check() == "ok"
    assert store.is_trading_day(date(2026, 6, 5)) is True
    # Raw `file:<path>?mode=ro` truncates at '#' and silently creates `tmp_path/work`.
    assert not (tmp_path / "work").exists()
