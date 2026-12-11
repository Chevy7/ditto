"""Tests for Data Layer v2 WaveScheduler, Bootstrap, Doctor, and SystemDataHealth."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_application.data_lake_waves import WAVE_DEFINITIONS
from ditto_application.processes.ingestion.bootstrap_v2 import (
    BootstrapSources,
    DataLakeBootstrapV2,
)
from ditto_application.processes.ingestion.doctor_v2 import DataLakeDoctorV2
from ditto_application.processes.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_data.ingestion.guards import EmptySuspectError, FuyaoEmergencyFallbackGuard
from ditto_data.lake import LakePartitionWriter
from ditto_data.state import InstrumentMasterRow, SQLiteBackupService, StateControlStore


def _sample_equity_daily(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [day, day],
            "ts_code": ["000001.SZ", "600519.SH"],
            "board": ["MAIN", "MAIN"],
            "open": [10.0, 1500.0],
            "high": [10.5, 1520.0],
            "low": [9.8, 1490.0],
            "close": [10.2, 1510.0],
            "pre_close": [10.0, 1500.0],
            "volume": [1000.0, 200.0],
            "amount": [10200.0, 302000.0],
            "adj_factor": [1.0, 1.0],
            "up_limit": [11.0, 1650.0],
            "down_limit": [9.0, 1350.0],
            "limit_rule": ["NORMAL", "NORMAL"],
            "is_suspended": [False, False],
            "is_st": [False, False],
            "is_limit_up": [False, False],
            "is_limit_down": [False, False],
            "is_one_word_limit": [False, False],
            "adj_status": ["OK", "OK"],
            "source": ["tushare", "tushare"],
        }
    )


def _sample_cn_bond(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "indicator_code": ["CN_BOND_YIELD_10Y"],
            "obs_date": [day],
            "period_end": [day],
            "available_date": [day],
            "value": [0.0152],
            "frequency": ["daily"],
            "source": ["eastmoney"],
        }
    )


@pytest.mark.unit
def test_wave_scheduler_isolates_failure_and_triggers_wave2_and_wave3_backup(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path / "state")
    store.upsert_trading_calendar(
        "SSE", [(date(2026, 6, 4), True), (date(2026, 6, 5), True)]
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    backup = SQLiteBackupService(
        db_path=store.db_path, backup_dir=tmp_path / "state" / "backups"
    )

    eod_signals: list[date] = []

    def _failing_daily_basic(_day: date) -> WaveTaskPayload:
        raise EmptySuspectError(
            dataset_key="equity_daily_basic",
            target_date=date(2026, 6, 5),
            row_count=0,
            baseline_row_count=5000,
            reason="zero_rows_on_open_trading_day",
        )

    scheduler = DataLakeWaveScheduler(
        control_store=store,
        lake_writer=writer,
        backup_service=backup,
        task_handlers={
            "equity_daily": lambda d: WaveTaskPayload(
                frame=_sample_equity_daily(d), partition_key=str(d.year)
            ),
            "equity_daily_basic": _failing_daily_basic,
            "macro_cn_macro": lambda d: WaveTaskPayload(
                frame=_sample_cn_bond(d), partition_key="all"
            ),
            "equity_moneyflow": lambda d: WaveTaskPayload(
                frame=pl.DataFrame(
                    {
                        "instrument_id": [1],
                        "trade_date": [d],
                        "ts_code": ["000001.SZ"],
                        "source_caliber": ["tushare"],
                        "buy_elg_amount": [1e6],
                        "sell_elg_amount": [5e5],
                        "buy_lg_amount": [2e6],
                        "sell_lg_amount": [1e6],
                        "buy_md_amount": [1e6],
                        "sell_md_amount": [1e6],
                        "buy_sm_amount": [5e5],
                        "sell_sm_amount": [5e5],
                        "net_mf_amount": [1.5e6],
                        "net_mf_vol": [1000.0],
                        "net_amount": [1.5e6],
                        "net_amount_rate": [0.03],
                        "source": ["tushare"],
                    }
                ),
                partition_key=str(d.year),
            ),
        },
        on_eod_signal_ready=eod_signals.append,
    )

    assert set(WAVE_DEFINITIONS) == {
        "wave4",
        "wave1",
        "wave2",
        "wave3",
        "weekly",
        "monthly",
    }

    # Wave 1: equity_daily_basic fails; sibling tables must still succeed.
    wave1 = scheduler.run_wave("wave1", target_date=date(2026, 6, 5))
    assert "equity_daily_basic" in wave1.failed_datasets
    wm_eq = store.get_watermark("equity_daily")
    assert wm_eq is not None
    assert wm_eq.latest_business_date == date(2026, 6, 5)
    wm_bond = store.get_watermark("macro_cn_macro")
    assert wm_bond is not None
    assert wm_bond.latest_business_date == date(2026, 6, 5)
    wm_basic = store.get_watermark("equity_daily_basic")
    assert wm_basic is not None
    assert wm_basic.status == "empty_suspect"

    # Wave 2 triggers 20:20 EOD signal callback when Wave 2 tasks succeed
    wave2 = scheduler.run_wave("wave2", target_date=date(2026, 6, 5))
    assert wave2.triggered_downstream_signal is True
    assert eod_signals == [date(2026, 6, 5)]

    # Wave 3 creates online SQLite hot backup
    wave3 = scheduler.run_wave("wave3", target_date=date(2026, 6, 5))
    assert wave3.backup_created is True
    assert len(backup.list_backups()) == 1

    # Doctor checks pass for integrity, size < 50MB, backup validity, Parquet schemas
    doctor = DataLakeDoctorV2(
        lake_root=lake_root, control_store=store, backup_service=backup
    )
    doc_report = doctor.run()
    assert doc_report.sqlite_integrity == "ok"
    assert doc_report.sqlite_within_budget is True
    assert doc_report.latest_backup_valid is True
    assert doc_report.parquet_files_checked >= 3
    assert doc_report.parquet_errors == ()

    # SystemDataHealthQueryService projects affected uses, watermarks, waves, anomalies
    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    health_svc = SystemDataHealthQueryService(
        lake_root=lake_root,
        control_store=store,
        fallback_guard=fallback_guard,
    )
    health = health_svc.get_data_health()
    assert health.sqlite_within_budget is True
    assert len(health.datasets) == 26
    assert (
        "backtest" in health.affected_uses or "factor_screening" in health.affected_uses
    )
    assert any(w.wave == "wave1" for w in health.waves)


@pytest.mark.unit
def test_bootstrap_v2_resumes_from_completed_year_checkpoints(tmp_path: Path) -> None:
    store = StateControlStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    backup = SQLiteBackupService(
        db_path=store.db_path, backup_dir=tmp_path / "state" / "backups"
    )
    doctor = DataLakeDoctorV2(
        lake_root=lake_root, control_store=store, backup_service=backup
    )

    fetched_years: list[tuple[str, int]] = []

    def _fetch_year(dataset_key: str, year: int) -> pl.DataFrame:
        fetched_years.append((dataset_key, year))
        if year == 2025 and len(fetched_years) == 2:
            raise RuntimeError("transient network drop on 2025")
        return _sample_equity_daily(date(year, 6, 5))

    bootstrap = DataLakeBootstrapV2(
        control_store=store,
        lake_writer=writer,
        doctor=doctor,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [
                (date(2024, 6, 5), True),
                (date(2025, 6, 5), True),
            ],
            instrument_fetcher=lambda: [
                InstrumentMasterRow(
                    instrument_id=1,
                    ts_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    board="MAIN",
                )
            ],
            yearly_dataset_fetcher=_fetch_year,
            dataset_keys=("equity_daily",),
        ),
    )

    # First run completes 2024 then fails on 2025
    with pytest.raises(RuntimeError, match="transient network drop"):
        bootstrap.run(start_year=2024, end_year=2025)

    # Resume run MUST skip 2024 (already checkpointed!) and only fetch 2025
    report = bootstrap.run(start_year=2024, end_year=2025)
    assert report.ok is True
    assert fetched_years == [
        ("equity_daily", 2024),
        ("equity_daily", 2025),
        ("equity_daily", 2025),
    ]
    assert report.completed_partitions == 2
