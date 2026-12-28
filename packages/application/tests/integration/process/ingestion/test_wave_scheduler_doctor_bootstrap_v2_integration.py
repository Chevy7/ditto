"""Integration tests for Data Layer v2 WaveScheduler, Bootstrap, Doctor, and Health."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import polars as pl
import pytest
from ditto_application.config.backup_spec import (
    ditto_backup_layout,
)
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.system_actions import (
    SystemOperatorActions,
)
from ditto_application.queries.system_data_health import (
    DATASET_AFFECTED_USES,
    SystemDataHealthQueryService,
)
from ditto_data.catalog.lake_catalog_store import (
    IngestionRunInput,
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_data.di.lake import LakeDataProvider
from ditto_data.ingestion.bootstrap import (
    BootstrapSources,
    DataLakeBootstrap,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.guards import (
    EmptySuspectError,
    EmptySuspectRetryConfig,
    FuyaoEmergencyFallbackGuard,
    run_with_empty_suspect_retries,
)
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_data.ingestion.waves import WAVE_DEFINITIONS
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.exceptions import DataError
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupPolicy,
    WorkstationBackupService,
)


def _sample_equity_daily(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "instrument_id": [1, 2],
            "trade_date": [day, day],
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
            "adj_status": ["OK", "OK"],
        }
    )


def _sample_cn_bond(day: date) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "indicator_code": ["CN_BOND_YIELD_10Y"],
            "obs_date": [day],
            "period_end_date": [day],
            "available_date": [day],
            "value": [0.0152],
            "frequency": ["daily"],
        }
    )


@pytest.mark.integration
def test_wave_scheduler_isolates_failure_recovers_health_and_verifies_checksums(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = ReferenceStore(tmp_path), LakeCatalogStore(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE", [(date(2026, 6, 4), True), (date(2026, 6, 5), True)]
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    backup = WorkstationBackupService(
        ditto_backup_layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )

    def _run_core_ditto_backup():
        return backup.backup(profile="core", dbs=("reference",))

    eod_signals: list[date] = []
    fail_basic = True

    def _daily_basic_handler(day: date) -> WaveTaskPayload:
        if fail_basic:
            # Simulates guard already recording EMPTY_SUSPECT under fuyao_fallback
            run_with_empty_suspect_retries(
                pl.DataFrame,
                config=EmptySuspectRetryConfig(
                    dataset_key="eq_valuation_daily",
                    wave="wave1",
                    target_date=day,
                    baseline_row_count=5000,
                    is_open_trading_day=True,
                    source="fuyao_fallback",
                    max_attempts=1,
                    backoff_seconds=0.0,
                ),
                catalog_store=cat_store,
            )
        return WaveTaskPayload(
            frame=pl.DataFrame(
                {
                    "instrument_id": [1, 2],
                    "trade_date": [day, day],
                    "pe": [8.5, 28.0],
                    "pe_ttm": [8.1, 27.5],
                    "pb": [0.75, 9.2],
                    "ps": [1.4, 12.0],
                    "ps_ttm": [1.35, 11.8],
                    "dividend_yield": [0.045, 0.03],
                    "dividend_yield_ttm": [0.048, 0.032],
                    "total_market_cap": [2e11, 2e12],
                    "float_market_cap": [1.8e11, 1.9e12],
                    "free_float_shares": [1.5e10, 1.2e9],
                    "free_float_turnover_rate": [0.02, 0.005],
                    "volume_ratio": [1.2, 1.0],
                }
            ),
            partition_key=str(day.year),
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        backup_service=_run_core_ditto_backup,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_sample_equity_daily(d), partition_key=str(d.year)
            ),
            "eq_valuation_daily": _daily_basic_handler,
            "macro_cn_indicator_vintages": lambda d: WaveTaskPayload(
                frame=_sample_cn_bond(d), partition_key="all"
            ),
            "eq_moneyflow_daily": lambda d: WaveTaskPayload(
                frame=pl.DataFrame(
                    {
                        "instrument_id": [1],
                        "trade_date": [d],
                        "source_caliber": ["tushare"],
                        "buy_elg_amount": [1e6],
                        "sell_elg_amount": [5e5],
                        "buy_lg_amount": [2e6],
                        "sell_lg_amount": [1e6],
                        "buy_md_amount": [1e6],
                        "sell_md_amount": [1e6],
                        "buy_sm_amount": [5e5],
                        "sell_sm_amount": [5e5],
                        "net_amount": [1.5e6],
                        "net_amount_rate": [0.03],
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
    assert set(DATASET_AFFECTED_USES) == set(LAKE_DATASET_SPECS)

    # Wave 1: equity_daily_basic fails; sibling tables must still succeed.
    wave1 = scheduler.run_wave("wave1", target_date=date(2026, 6, 5))
    assert "eq_valuation_daily" in wave1.failed_datasets
    wm_eq = cat_store.get_watermark("eq_bar_daily")
    assert wm_eq is not None
    assert wm_eq.latest_business_date == date(2026, 6, 5)
    wm_basic = cat_store.get_watermark("eq_valuation_daily")
    assert wm_basic is not None
    assert wm_basic.status == "empty_suspect"
    assert wm_basic.source == "fuyao_fallback"
    # Guard already recorded -> scheduler must NOT duplicate dq_anomalies or runs!
    basic_anomalies = cat_store.list_dq_anomalies(dataset_key="eq_valuation_daily")
    assert len(basic_anomalies) == 1
    assert basic_anomalies[0].severity == "L1_REJECT_WRITE"
    basic_runs = cat_store.list_ingestion_runs(dataset_key="eq_valuation_daily")
    assert len(basic_runs) == 1

    # Recovery rerun: once equity_daily_basic succeeds, wave1 latest_status recovers!
    fail_basic = False
    wave1_recover = scheduler.run_wave("wave1", target_date=date(2026, 6, 5))
    assert wave1_recover.failed_datasets == ()
    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    health_svc = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=fallback_guard,
    )
    health_after_recover = health_svc.get_data_health()
    wave1_summary = next(w for w in health_after_recover.waves if w.wave == "wave1")
    assert wave1_summary.latest_status == "success"
    assert wave1_summary.last_run_at is not None

    # Also verify unrecorded EmptySuspectError raised directly by handler uses L1
    def _direct_empty(_day: date) -> WaveTaskPayload:
        raise EmptySuspectError(
            dataset_key="idx_bar_daily",
            target_date=date(2026, 6, 5),
            row_count=0,
            baseline_row_count=100,
            reason="zero_rows",
            source="tushare",
            recorded_in_store=False,
        )

    scheduler_direct = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        backup_service=_run_core_ditto_backup,
        task_handlers={"idx_bar_daily": _direct_empty},
    )
    scheduler_direct.run_single_dataset(
        "idx_bar_daily", target_date=date(2026, 6, 5), wave="wave1"
    )
    idx_anomalies = cat_store.list_dq_anomalies(dataset_key="idx_bar_daily")
    assert len(idx_anomalies) == 1
    assert idx_anomalies[0].severity == "L1_REJECT_WRITE"

    # Wave 2 triggers 20:20 EOD signal callback when Wave 2 tasks succeed
    wave2 = scheduler.run_wave("wave2", target_date=date(2026, 6, 5))
    assert wave2.triggered_downstream_signal is True
    assert eod_signals == [date(2026, 6, 5)]

    # Wave 3 creates online workstation hot backup
    wave3 = scheduler.run_wave("wave3", target_date=date(2026, 6, 5))
    assert wave3.backup_created is True
    assert len(backup.list_archives()) == 1


@pytest.mark.integration
def test_operator_actions_date_range_refetch_and_doctor_checksum_detection(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE", [(date(2026, 6, 4), True), (date(2026, 6, 5), True)]
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
            ),
        ]
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    backup = WorkstationBackupService(
        ditto_backup_layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path)
    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        backup_service=lambda: backup.backup(profile="core", dbs=("reference",)),
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=_sample_equity_daily(d), partition_key=str(d.year)
            ),
            "macro_cn_indicator_vintages": lambda d: WaveTaskPayload(
                frame=_sample_cn_bond(d), partition_key="all"
            ),
        },
    )
    doctor = DataLakeDoctor(
        lake_reader=reader,
        reference_store=ref_store,
        catalog_store=cat_store,
        backup_service=backup,
    )
    actions = SystemOperatorActions(
        wave_scheduler=scheduler,
        doctor=doctor,
        backup_service=backup,
        fallback_guard=fallback_guard,
    )

    # Seed bond file + backup + range refetch equity_daily across 2 days
    scheduler.run_single_dataset(
        "macro_cn_indicator_vintages", target_date=date(2026, 6, 5)
    )
    backup.backup(profile="core", dbs=("reference",))
    range_outcome = actions.refetch_dataset(
        dataset_key="eq_bar_daily",
        target_date=date(2026, 6, 5),
        start_date=date(2026, 6, 4),
        end_date=date(2026, 6, 5),
    )
    assert range_outcome.status == "success"
    assert range_outcome.rows_written == 4
    with pytest.raises(AppProcessError, match="end_date"):
        actions.refetch_dataset(
            dataset_key="eq_bar_daily",
            target_date=date(2026, 6, 5),
            start_date=date(2026, 6, 6),
            end_date=date(2026, 6, 4),
        )

    doc_report = doctor.run()
    assert doc_report.ok is True
    assert doc_report.sqlite_integrity == "ok"
    assert doc_report.sqlite_within_budget is True
    assert doc_report.latest_backup_valid is True
    assert doc_report.parquet_files_checked >= 2
    assert doc_report.parquet_errors == ()

    # Silently corrupt a Parquet file -> doctor SHA-256 checksum check MUST catch!
    bond_file = lake_root / "macro" / "cn_indicator_vintages.parquet"
    bond_file.write_bytes(bond_file.read_bytes() + b"\x00")
    corrupt_report = doctor.run()
    assert corrupt_report.ok is False
    assert any(
        "checksum" in err or "cn_indicator_vintages" in err
        for err in corrupt_report.parquet_errors
    )


@pytest.mark.integration
def test_bootstrap_v2_resumes_and_never_checkpoints_empty_partitions(
    tmp_path: Path,
) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    backup = WorkstationBackupService(
        ditto_backup_layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    doctor = DataLakeDoctor(
        lake_reader=reader,
        reference_store=ref_store,
        catalog_store=cat_store,
        backup_service=backup,
    )

    fetched_years: list[tuple[str, int]] = []
    return_empty_2025 = True

    def _fetch_year(dataset_key: str, year: int) -> pl.DataFrame:
        fetched_years.append((dataset_key, year))
        if year == 2025 and return_empty_2025:
            return pl.DataFrame()
        return _sample_equity_daily(date(year, 6, 5))

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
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
                    vendor_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    board="MAIN",
                ),
                InstrumentMasterRow(
                    instrument_id=2,
                    vendor_code="600519.SH",
                    ticker="600519",
                    name="贵州茅台",
                    asset_class="stock",
                    exchange="SSE",
                    board="MAIN",
                ),
            ],
            yearly_dataset_fetcher=_fetch_year,
            dataset_keys=("eq_bar_daily",),
        ),
    )

    # First run writes 2024, gets empty frame for 2025 -> 2025 MUST NOT be checkpointed!
    first_report = bootstrap.run(start_year=2024, end_year=2025)
    assert first_report.completed_partitions == 1
    assert not first_report.ok
    assert [
        (item.dataset_key, item.year) for item in first_report.failed_partitions
    ] == [("eq_bar_daily", 2025)]
    assert first_report.healed_partitions == 0
    assert cat_store.load_bootstrap_checkpoint() == {"eq_bar_daily:2024"}

    # Second run skips 2024 and retries 2025 once upstream recovers!
    return_empty_2025 = False
    second_report = bootstrap.run(start_year=2024, end_year=2025)
    assert second_report.ok is True
    assert fetched_years == [
        ("eq_bar_daily", 2024),
        ("eq_bar_daily", 2025),
        ("eq_bar_daily", 2025),
    ]
    assert second_report.completed_partitions == 2
    assert second_report.skipped_from_checkpoint == 1


@pytest.mark.integration
def test_di_provider_state_paths_match_cli_layout(tmp_path: Path) -> None:
    """Dishka DI LakeDataProvider and AppLakeProvider align workstation layout."""
    from ditto_application.providers.lake import AppLakeProvider
    from ditto_data.config import DataStoreSettings

    provider = LakeDataProvider()
    app_provider = AppLakeProvider()
    data_root = tmp_path / "data_root"
    settings = DataStoreSettings(data_root=data_root)
    ref_store = provider.reference_store(settings)
    cat_store = provider.lake_catalog_store(settings)
    backup = app_provider.workstation_backup_service(ref_store, cat_store, settings)
    fallback = provider.fallback_guard(settings)

    assert ref_store.db_path == data_root / "reference" / "reference.sqlite"
    assert cat_store.db_path == data_root / "catalog" / "lake_catalog.sqlite"
    assert backup.backup_dir == data_root / "backups" / "workstation"
    assert fallback.state_path == data_root / "runtime" / "fallback_source_state.json"


@pytest.mark.integration
def test_doctor_v2_fails_closed_when_latest_workstation_backup_receipt_failed(
    tmp_path: Path,
) -> None:
    """Doctor must surface failed workstation backup receipts (e.g., disk breaker)."""
    from typing import NamedTuple

    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupSpaceError,
    )

    class _LowDisk(NamedTuple):
        total: int
        used: int
        free: int

    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    reader = LakePartitionReader(lake_root=tmp_path / "data" / "lake")
    backup = WorkstationBackupService(
        ditto_backup_layout(tmp_path),
        disk_usage_fn=lambda _: _LowDisk(100 * 1024**3, 99 * 1024**3, 512 * 1024**2),
    )
    with pytest.raises(WorkstationBackupSpaceError):
        backup.backup(profile="core", dbs=("reference",))

    doctor = DataLakeDoctor(
        lake_reader=reader,
        reference_store=ref_store,
        catalog_store=cat_store,
        backup_service=backup,
    )
    report = doctor.run()
    assert report.ok is False
    assert report.latest_backup_valid is False
    backup_check = next(c for c in report.checks if c.name == "sqlite_latest_backup")
    assert backup_check.status == "fail"
    assert "failed" in backup_check.detail.lower()


@pytest.mark.integration
def test_doctor_v2_reports_invalid_backup_for_corrupt_sqlite_and_missing_manifest_key(
    tmp_path: Path,
) -> None:
    """Doctor returns latest_backup_valid=False (not crash) on malformed archives."""
    import hashlib
    import io
    import json
    import tarfile

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    reader = LakePartitionReader(lake_root=tmp_path / "data" / "lake")
    backup = WorkstationBackupService(ditto_backup_layout(tmp_path))
    backup.backup_dir.mkdir(parents=True, exist_ok=True)
    doctor = DataLakeDoctor(
        lake_reader=reader,
        reference_store=ref_store,
        catalog_store=cat_store,
        backup_service=backup,
    )

    def _write_archive(name: str, files_map: dict[str, bytes]) -> Path:
        arc = backup.backup_dir / name
        with tarfile.open(arc, "w:gz") as tar:
            for member_name, raw in files_map.items():
                info = tarfile.TarInfo(name=member_name)
                info.size = len(raw)
                tar.addfile(info, io.BytesIO(raw))
        digest = hashlib.sha256(arc.read_bytes()).hexdigest()
        Path(f"{arc}.sha256").write_text(f"{digest}  {arc.name}\n", encoding="utf-8")
        return arc

    # Case 1: valid sidecar + corrupt non-SQLite bytes matching file_sha256
    corrupt_bytes = b"not-a-valid-sqlite-file" * 32
    corrupt_sha = f"sha256:{hashlib.sha256(corrupt_bytes).hexdigest()}"
    _write_archive(
        "ditto-core-20260612T220000Z.tar.gz",
        {
            "manifest.json": json.dumps(
                {
                    "profile": "core",
                    "databases": [
                        {
                            "name": "ditto",
                            "relative_path": "state/ditto.sqlite",
                            "archive_member": "dbs/ditto.sqlite",
                            "file_sha256": corrupt_sha,
                            "logical_sha256": "sha256:x",
                        }
                    ],
                    "attachments": [],
                    "artifacts": [],
                    "combined_logical_sha256": "sha256:x",
                }
            ).encode("utf-8"),
            "dbs/ditto.sqlite": corrupt_bytes,
        },
    )
    report1 = doctor.run()
    assert report1.ok is False
    assert report1.latest_backup_valid is False

    # Case 2: newer valid-sidecar archive whose manifest DB entry omits "file_sha256"
    _write_archive(
        "ditto-core-20260613T220000Z.tar.gz",
        {
            "manifest.json": json.dumps(
                {
                    "profile": "core",
                    "databases": [
                        {
                            "name": "ditto",
                            "relative_path": "state/ditto.sqlite",
                            "archive_member": "dbs/ditto.sqlite",
                            "logical_sha256": "sha256:x",
                        }
                    ],
                    "attachments": [],
                    "artifacts": [],
                    "combined_logical_sha256": "sha256:x",
                }
            ).encode("utf-8"),
            "dbs/ditto.sqlite": ref_store.db_path.read_bytes(),
        },
    )
    report2 = doctor.run()
    assert report2.ok is False
    assert report2.latest_backup_valid is False


@pytest.mark.integration
def test_wave_scheduler_edge_paths_bootstrap_all_and_app_provider(
    tmp_path: Path,
) -> None:
    """Cover unknown dataset, optional_skip, callback failure, and AppLakeProvider."""
    from typing import cast

    from ditto_application.processes.execution.wave2_signal_automation import (
        Wave2EodSignalAutomation,
    )
    from ditto_application.providers.lake import (
        AppLakeProvider,
        WaveSchedulerSignalContext,
    )
    from ditto_application.queries.metadata import MetadataQueryFacade
    from ditto_data.config import DataSourceSettings, DataStoreSettings
    from ditto_data.services.lake_market import LakeMarketReader
    from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider

    provider = LakeDataProvider()
    settings = DataStoreSettings(data_root=tmp_path / "data_root")
    ref_store, cat_store = (
        provider.reference_store(settings),
        provider.lake_catalog_store(settings),
    )
    reader = provider.lake_partition_reader(settings)
    cache = provider.lake_hot_cache(reader, cat_store)
    writer = provider.lake_partition_writer(settings, cat_store)
    lake_query = provider.lake_query_service(cache, ref_store)
    fallback = provider.fallback_guard(settings)
    bond = provider.cn_bond_yield_provider()
    assert isinstance(bond, CnBondYieldProvider)

    app_provider = AppLakeProvider()
    backup = app_provider.workstation_backup_service(ref_store, cat_store, settings)
    lake_market = app_provider.lake_market_reader(lake_query, ref_store, cat_store)
    assert isinstance(lake_market, LakeMarketReader)
    doc = app_provider.data_lake_doctor(reader, ref_store, cat_store, backup)
    from unittest.mock import create_autospec

    from ditto_strategy.specs.store import SQLiteEodSignalStore, SQLiteStrategySpecStore

    strategies = create_autospec(SQLiteStrategySpecStore, instance=True)
    signals = create_autospec(SQLiteEodSignalStore, instance=True)
    from ditto_data.di.sources import build_lake_source_registry

    wave_sources = app_provider.wave_scheduler_sources(
        bond, DataSourceSettings(), fallback, build_lake_source_registry()
    )
    sched = app_provider.data_lake_wave_scheduler(
        ref_store,
        cat_store,
        writer,
        reader,
        backup,
        wave_sources,
        WaveSchedulerSignalContext(
            eod_signal_automation=cast(Wave2EodSignalAutomation, object()),
            strategy_store=strategies,
            signal_store=signals,
        ),
    )
    _ = app_provider.system_operator_actions(
        sched,
        doc,
        backup,
        fallback,
        app_provider.bootstrap_execution_config(
            doc, ref_store, cat_store, writer, reader, wave_sources, settings
        ),
    )
    _ = app_provider.system_data_health_query(
        ref_store,
        cat_store,
        fallback,
        DataSourceSettings(),
        reader,
        strategy_store=strategies,
        signal_store=signals,
        backup=backup,
    )
    _ = app_provider.watchlist_quotes_query(
        lake_market,
        cast(MetadataQueryFacade, object()),
    )

    def _boom_callback(_day: date) -> None:
        msg = "downstream offline"
        raise RuntimeError(msg)

    def _raise_err(_day: date) -> WaveTaskPayload:
        msg = "upstream timeout"
        raise RuntimeError(msg)

    edge_sched = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        backup_service=backup,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=pl.DataFrame(),
                partition_key="2026",
                optional_skip=True,
                degraded_reason="proxy_unsupported",
            ),
            "macro_cn_indicator_vintages": _raise_err,
            "eq_moneyflow_daily": lambda d: WaveTaskPayload(
                frame=pl.DataFrame(),
                partition_key="2026",
                optional_skip=True,
            ),
        },
        on_eod_signal_ready=_boom_callback,
    )
    bad = edge_sched.run_single_dataset(
        "nonexistent_table", target_date=date(2026, 6, 5)
    )
    assert bad.status == "failed"

    skip_res = edge_sched.run_single_dataset(
        "eq_bar_daily", target_date=date(2026, 6, 5)
    )
    assert skip_res.status == "skipped"

    err_res = edge_sched.run_single_dataset(
        "macro_cn_indicator_vintages", target_date=date(2026, 6, 5)
    )
    assert err_res.status == "failed"

    w2 = edge_sched.run_wave("wave2", target_date=date(2026, 6, 5))
    assert w2.triggered_downstream_signal is False

    # Bootstrap non-yearly ("all") dataset + reset_checkpoint + inverted years
    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doc,
        sources=BootstrapSources(
            calendar_fetcher=lambda: [(date(2026, 6, 5), True)],
            instrument_fetcher=lambda: [],
            yearly_dataset_fetcher=lambda _k, _y: _sample_cn_bond(date(2026, 6, 5)),
            dataset_keys=("macro_cn_indicator_vintages",),
        ),
    )
    with pytest.raises(DataError, match="end_year"):
        bootstrap.run(start_year=2026, end_year=2025)
    r1 = bootstrap.run(start_year=2026, end_year=2026, reset_checkpoint=True)
    assert r1.completed_partitions == 1
    r2 = bootstrap.run(start_year=2026, end_year=2026)
    assert r2.skipped_from_checkpoint == 1


@pytest.mark.integration
@pytest.mark.pit
def test_bootstrap_v2_partitions_financial_raw_by_f_ann_date_year(
    tmp_path: Path,
) -> None:
    """FY2023 annual reports announced in 2024-04 land in 2024.parquet."""
    from ditto_data.lake.cache import LakeHotCache
    from ditto_data.lake.query_service import LakeQueryService
    from ditto_data.quality.lake_dq_gate import LakeDQGateService
    from ditto_kernel.query_clock import QueryClock

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)
    backup = WorkstationBackupService(
        ditto_backup_layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    doctor = DataLakeDoctor(
        lake_reader=reader,
        reference_store=ref_store,
        catalog_store=cat_store,
        backup_service=backup,
    )

    def _fetch_fin(dataset_key: str, year: int) -> pl.DataFrame:
        assert dataset_key == "fin_statement_vintages"
        if year != 2023:
            return pl.DataFrame()
        return pl.DataFrame(
            {
                "instrument_id": [1],
                "period_end_date": [date(2023, 12, 31)],
                "first_ann_date": [date(2024, 4, 20)],
                "ann_date": [date(2024, 4, 20)],
                "available_date": [date(2024, 4, 22)],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [1.5e11],
                "operating_profit": [4.0e10],
                "net_profit_parent": [3.5e10],
                "basic_eps": [1.85],
                "total_assets": [5.0e12],
                "total_liabilities": [4.5e12],
                "parent_equity": [5.0e11],
                "operating_cash_flow": [6.0e10],
            }
        )

    bootstrap = DataLakeBootstrap(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        doctor=doctor,
        dq_gate=LakeDQGateService(catalog_store=cat_store),
        sources=BootstrapSources(
            calendar_fetcher=lambda: [
                (date(2024, 4, 19), True),
                (date(2024, 4, 20), False),
                (date(2024, 4, 21), False),
                (date(2024, 4, 22), True),
                (date(2024, 5, 1), False),
                (date(2024, 5, 6), True),
            ],
            instrument_fetcher=lambda: [
                InstrumentMasterRow(
                    instrument_id=1,
                    vendor_code="000001.SZ",
                    ticker="000001",
                    name="平安银行",
                    asset_class="stock",
                    exchange="SZSE",
                    board="MAIN",
                )
            ],
            yearly_dataset_fetcher=_fetch_fin,
            dataset_keys=("fin_statement_vintages",),
        ),
    )

    report = bootstrap.run(start_year=2023, end_year=2023)
    assert report.completed_partitions == 1
    assert reader.list_partitions("fin_statement_vintages") == ("2024",)

    queried = lake_query.query(
        "fin_statement_vintages",
        clock=QueryClock.post_close(date(2024, 5, 1)),
        start_date=date(2024, 1, 1),
        end_date=date(2024, 5, 1),
    )
    assert queried.height == 1
    assert queried["period_end_date"].to_list() == [date(2023, 12, 31)]
    assert queried["first_ann_date"].to_list() == [date(2024, 4, 20)]


@pytest.mark.integration
def test_wave_scheduler_passes_prior_day_frame_to_dq_gate_for_cross_day_adj_scan(
    tmp_path: Path,
) -> None:
    """Wave1 single-day ingestion catches adj_factor reset via prior_frame."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    d1, d2 = date(2026, 6, 4), date(2026, 6, 5)
    ref_store.upsert_trading_calendar("SSE", [(d1, True), (d2, True)])
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)

    def _day_bars(day: date) -> WaveTaskPayload:
        if day == d1:
            df = _sample_equity_daily(d1).with_columns(
                pl.Series("adj_factor", [2.5, 1.5]),
                pl.Series("open", [10.0, 20.0]),
                pl.Series("high", [10.2, 20.4]),
                pl.Series("low", [9.9, 19.8]),
                pl.Series("close", [10.0, 20.0]),
                pl.Series("pre_close", [10.0, 20.0]),
                pl.Series("amount", [10000.0, 4000.0]),
                pl.Series("up_limit", [11.0, 22.0]),
                pl.Series("down_limit", [9.0, 18.0]),
            )
            return WaveTaskPayload(frame=df, partition_key="2026")
        # Day 2: inst 1 has unexplained adj_factor anchor reset 2.5 -> 1.0
        # (pre_close == prev close == 10.0, no ex-dividend);
        # inst 2 has legitimate ex-dividend (adj 1.5 -> 1.65, +10%, and
        # prev_close / pre_close = 20.0 / 18.1818 = 1.10)!
        df = _sample_equity_daily(d2).with_columns(
            pl.Series("adj_factor", [1.0, 1.65]),
            pl.Series("open", [10.0, 18.2]),
            pl.Series("high", [10.2, 18.5]),
            pl.Series("low", [9.9, 18.0]),
            pl.Series("close", [10.1, 18.2]),
            pl.Series("pre_close", [10.0, 18.1818]),
            pl.Series("amount", [10100.0, 3640.0]),
            pl.Series("up_limit", [11.0, 20.0]),
            pl.Series("down_limit", [9.0, 16.36]),
        )
        return WaveTaskPayload(frame=df, partition_key="2026")

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={"eq_bar_daily": _day_bars},
    )
    out1 = scheduler.run_single_dataset("eq_bar_daily", target_date=d1)
    assert out1.status == "success"
    out2 = scheduler.run_single_dataset("eq_bar_daily", target_date=d2)
    assert out2.status in {"success", "degraded"}

    persisted = reader.read_partition("eq_bar_daily", "2026").filter(
        pl.col("trade_date") == d2
    )
    status_by_id = dict(
        zip(
            persisted["instrument_id"].to_list(),
            persisted["adj_status"].to_list(),
            strict=True,
        )
    )
    assert status_by_id[1] == "SUSPECT_JUMP"
    assert status_by_id[2] == "OK"
    anomalies = cat_store.list_instrument_dq_anomalies(1, disposition="quarantined")
    assert any(row["rule_code"] == "ADJ_SUSPECT_JUMP" for row in anomalies)


def test_system_data_health_degrades_when_trading_calendar_unseeded(
    tmp_path: Path,
) -> None:
    """Empty lake and unseeded calendar must never report overall_status='healthy'."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    health_svc = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=fallback_guard,
    )

    unseeded = health_svc.get_data_health()
    assert unseeded.service_alive is True
    assert unseeded.lake_initialized is False
    assert unseeded.overall_status == "degraded"
    assert unseeded.latest_available_date is None
    assert unseeded.recommended_action == "bootstrap_lake"
    assert "trading_calendar_unseeded" in unseeded.affected_uses
    assert {u.use_key for u in unseeded.use_readiness} == {
        "market_watch",
        "selection",
        "factor_research",
        "next_day_signals",
        "review",
    }
    assert all(u.status == "not_initialized" for u in unseeded.use_readiness)

    # Calendar seeded alone with 26 pending tables MUST still stay degraded!
    ref_store.upsert_trading_calendar("SSE", [(date(2026, 12, 16), True)])
    cal_only = health_svc.get_data_health()
    assert cal_only.service_alive is True
    assert cal_only.lake_initialized is False
    assert cal_only.overall_status == "degraded"
    assert "trading_calendar_unseeded" not in cal_only.affected_uses
    assert all(u.status == "not_initialized" for u in cal_only.use_readiness)


@pytest.mark.integration
def test_system_data_health_use_readiness_transitions_partial_ready_and_blocked(
    tmp_path: Path,
) -> None:
    """Use-level readiness tracks partial lake, full core readiness, and core blocks."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    day = date(2026, 6, 5)
    ref_store.upsert_trading_calendar("SSE", [(day, True)])
    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    health_svc = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=fallback_guard,
    )

    def _seed_ready(dataset_key: str) -> None:
        spec = LAKE_DATASET_SPECS[dataset_key]
        cat_store.commit_lake_write(
            LakeCommitRecord(
                dataset_key=dataset_key,
                partition_key=str(day.year) if spec.partitioned_by_year else "all",
                wave=spec.wave,
                latest_business_date=day,
                row_count=100,
                checksum_sha256="abc123",
                source="tushare",
                status="ready",
            )
        )

    # 1. Partial lake: seed market_watch required tables (+ core rate_cn_yield_daily)
    for ds in (
        "eq_bar_daily",
        "etf_bar_daily",
        "idx_bar_daily",
        "macro_cn_indicator_vintages",
    ):
        _seed_ready(ds)
    missing_rate = health_svc.get_data_health()
    missing_rate_uses = {u.use_key: u for u in missing_rate.use_readiness}
    assert missing_rate_uses["market_watch"].status == "not_initialized"
    assert "rate_cn_yield_daily" in missing_rate_uses["market_watch"].missing_datasets
    _seed_ready("rate_cn_yield_daily")
    partial = health_svc.get_data_health()
    by_use = {u.use_key: u for u in partial.use_readiness}
    assert partial.service_alive is True
    assert partial.lake_initialized is False
    assert partial.overall_status == "degraded"
    assert partial.latest_available_date == day
    assert by_use["market_watch"].status == "ready"
    assert by_use["market_watch"].latest_available_date == day
    assert by_use["market_watch"].recovery_action is None
    assert by_use["factor_research"].status == "not_initialized"
    assert by_use["factor_research"].latest_available_date is None
    assert "fin_metric_vintages" in by_use["factor_research"].missing_datasets
    assert by_use["factor_research"].recovery_action is not None

    # 2. Full core datasets ready + auxiliary optional_skip -> overall healthy
    for ds in (
        "eq_valuation_daily",
        "fin_statement_vintages",
        "fin_metric_vintages",
        "idx_valuation_daily",
    ):
        _seed_ready(ds)
    cat_store.record_ingestion_run(
        IngestionRunInput(
            wave="wave2",
            dataset_key="eq_chip_distribution_daily",
            target_date=day,
            status="skipped",
            source="tushare",
            error_message="tushare_permission_denied: 403",
            update_watermark_status="optional_skip",
            optional_skip=True,
        )
    )
    ready = health_svc.get_data_health()
    assert ready.service_alive is True
    assert ready.lake_initialized is True
    assert ready.overall_status == "healthy"
    assert ready.affected_uses == ()
    assert ready.recommended_action is None
    assert ready.latest_available_date == day
    assert all(u.status == "ready" for u in ready.use_readiness)

    # 3. Fallback active -> overall degraded with restore_primary_source recommendation
    fallback_guard.set_enabled(True, reason="maintenance")
    fb_view = health_svc.get_data_health()
    assert fb_view.overall_status == "degraded"
    assert fb_view.recommended_action == "restore_primary_source"
    assert all(u.status == "degraded" for u in fb_view.use_readiness)
    fallback_guard.set_enabled(False, reason="recovered")

    # 4. Core dataset failure -> critical & dependent uses blocked with refetch action
    cat_store.record_ingestion_run(
        IngestionRunInput(
            wave="wave1",
            dataset_key="eq_bar_daily",
            target_date=day,
            status="empty_suspect",
            source="tushare",
            error_message="EMPTY_SUSPECT: 0 rows",
            update_watermark_status="empty_suspect",
        )
    )
    blocked = health_svc.get_data_health()
    assert blocked.service_alive is True
    assert blocked.overall_status == "critical"
    assert blocked.recommended_action == "refetch:eq_bar_daily"
    blocked_by_use = {u.use_key: u for u in blocked.use_readiness}
    assert blocked_by_use["market_watch"].status == "blocked"
    assert blocked_by_use["market_watch"].latest_available_date is None
    assert blocked_by_use["market_watch"].recovery_action == "refetch:eq_bar_daily"


@pytest.mark.integration
def test_wave_scheduler_empty_suspect_retries_and_baseline_drop_guard(
    tmp_path: Path,
) -> None:
    """High-cardinality open-day 0-row or >30% drops retry 3x and fail closed."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    d1 = date(2026, 6, 4)  # open
    d2 = date(2026, 6, 5)  # open
    d_closed = date(2026, 6, 6)  # closed Saturday
    ref_store.upsert_trading_calendar(
        "SSE", [(d1, True), (d2, True), (d_closed, False)]
    )
    writer = LakePartitionWriter(
        lake_root=tmp_path / "data" / "lake", catalog_store=cat_store
    )

    def _n_rows(day: date, n: int) -> pl.DataFrame:
        return pl.DataFrame(
            {
                "instrument_id": list(range(1, n + 1)),
                "trade_date": [day] * n,
                "open": [10.0] * n,
                "high": [10.5] * n,
                "low": [9.8] * n,
                "close": [10.2] * n,
                "pre_close": [10.0] * n,
                "volume": [1000.0] * n,
                "amount": [10200.0] * n,
                "adj_factor": [1.0] * n,
                "up_limit": [11.0] * n,
                "down_limit": [9.0] * n,
                "limit_rule": ["main_10pct"] * n,
                "is_suspended": [False] * n,
                "adj_status": ["OK"] * n,
            }
        )

    calls: list[date] = []
    mode = "empty"

    def _handler(day: date) -> WaveTaskPayload:
        calls.append(day)
        if mode == "empty":
            return WaveTaskPayload(
                frame=_n_rows(day, 0),
                partition_key=str(day.year),
            )
        if mode == "full":
            return WaveTaskPayload(
                frame=_n_rows(day, 10),
                partition_key=str(day.year),
            )
        # mode == "drop": 5 rows vs single-day baseline 10 (50% drop > 30%)
        return WaveTaskPayload(
            frame=_n_rows(day, 5),
            partition_key=str(day.year),
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={"eq_bar_daily": _handler},
    ).with_empty_suspect_policy(max_attempts=3, backoff_seconds=0.0)

    # 1. Open trading day with 0 rows -> retries 3x, fails closed, no watermark date
    out_empty = scheduler.run_single_dataset("eq_bar_daily", target_date=d1)
    assert out_empty.status == "empty_suspect"
    assert len(calls) == 3
    wm = cat_store.get_watermark("eq_bar_daily")
    assert wm is not None
    assert wm.status == "empty_suspect"
    assert wm.latest_business_date is None
    assert any(
        a.rule_code == "EMPTY_SUSPECT" and a.severity == "L1_REJECT_WRITE"
        for a in cat_store.list_dq_anomalies(dataset_key="eq_bar_daily")
    )

    # 2. Closed day with 0 rows -> passes without EMPTY_SUSPECT retry
    calls.clear()
    out_closed = scheduler.run_single_dataset("eq_bar_daily", target_date=d_closed)
    assert out_closed.status == "success"
    assert len(calls) == 1

    # 3. Healthy Day 1 (10 rows) -> advances watermark to d1; Day 2 with 5 rows ->
    # 50% drop vs single-day baseline 10 triggers 3 retries & preserves d1 watermark!
    mode = "full"
    calls.clear()
    out_d1 = scheduler.run_single_dataset("eq_bar_daily", target_date=d1)
    assert out_d1.status == "success"
    assert len(calls) == 1

    mode = "drop"
    calls.clear()
    out_drop = scheduler.run_single_dataset("eq_bar_daily", target_date=d2)
    assert out_drop.status == "empty_suspect"
    assert len(calls) == 3
    wm_after = cat_store.get_watermark("eq_bar_daily")
    assert wm_after is not None
    assert wm_after.status == "empty_suspect"
    assert wm_after.latest_business_date == d1


@pytest.mark.integration
def test_wave_scheduler_optional_skip_logs_l3_and_unblocks_wave2_signal(
    tmp_path: Path,
) -> None:
    """Permission-skipped auxiliary table logs L3 and unblocks Wave 2 signals."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    day = date(2026, 6, 5)
    ref_store.upsert_trading_calendar("SSE", [(day, True)])
    writer = LakePartitionWriter(
        lake_root=tmp_path / "data" / "lake", catalog_store=cat_store
    )
    eod_signals: list[date] = []

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        task_handlers={
            "eq_chip_distribution_daily": lambda d: WaveTaskPayload(
                frame=pl.DataFrame(),
                partition_key=str(d.year),
                degraded_reason="tushare_permission_denied: 403 积分不足",
                optional_skip=True,
            ),
            "eq_moneyflow_daily": lambda d: WaveTaskPayload(
                frame=pl.DataFrame(
                    {
                        "instrument_id": [1],
                        "trade_date": [d],
                        "source_caliber": ["tushare_standard"],
                        "net_amount": [1e6],
                        "buy_elg_amount": [5e5],
                        "sell_elg_amount": [2e5],
                        "buy_lg_amount": [4e5],
                        "sell_lg_amount": [2e5],
                        "buy_md_amount": [3e5],
                        "sell_md_amount": [2e5],
                        "buy_sm_amount": [2e5],
                        "sell_sm_amount": [1e5],
                        "net_amount_rate": [None],
                    }
                ),
                partition_key=str(d.year),
            ),
        },
        on_eod_signal_ready=eod_signals.append,
    ).with_empty_suspect_policy(backoff_seconds=0.0)

    report = scheduler.run_wave(
        "wave2",
        target_date=day,
        only_datasets=("eq_chip_distribution_daily", "eq_moneyflow_daily"),
    )
    assert report.failed_datasets == ()
    assert report.skipped_datasets == ("eq_chip_distribution_daily",)
    assert report.triggered_downstream_signal is True
    assert eod_signals == [day]

    wm = cat_store.get_watermark("eq_chip_distribution_daily")
    assert wm is not None
    assert wm.status == "optional_skip"
    assert wm.optional_skip is True
    assert wm.degraded_reason is not None
    assert "403" in wm.degraded_reason

    anomalies = cat_store.list_dq_anomalies(dataset_key="eq_chip_distribution_daily")
    assert any(
        a.severity == "L3_DEGRADE_WITH_BADGE"
        and a.rule_code == "OPTIONAL_SKIP_DEGRADED"
        for a in anomalies
    )


@pytest.mark.integration
def test_wave_scheduler_splits_cross_year_frame_into_separate_yearly_partitions(
    tmp_path: Path,
) -> None:
    """Year-partitioned Dec->Jan lookback writes 2025.parquet and 2026.parquet."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    day = date(2026, 1, 5)
    ref_store.upsert_trading_calendar("SSE", [(day, True)])
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)

    cross_year = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "period_end_date": [date(2025, 9, 30), date(2025, 12, 31)],
            "first_ann_date": [date(2025, 12, 28), date(2026, 1, 4)],
            "ann_date": [date(2025, 12, 28), date(2026, 1, 4)],
            "available_date": [date(2025, 12, 29), date(2026, 1, 5)],
            "statement_type": ["income", "income"],
            "report_type": [1, 1],
            "update_flag": [0, 0],
            "total_revenue": [1000.0, 1500.0],
            "operating_profit": [300.0, 450.0],
            "net_profit_parent": [200.0, 300.0],
            "basic_eps": [0.5, 0.8],
            "total_assets": [None, None],
            "total_liabilities": [None, None],
            "parent_equity": [None, None],
            "operating_cash_flow": [None, None],
        }
    )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "fin_statement_vintages": lambda d: WaveTaskPayload(
                frame=cross_year, partition_key=str(d.year)
            )
        },
    )
    out = scheduler.run_single_dataset("fin_statement_vintages", target_date=day)
    assert out.status == "success"
    assert reader.list_partitions("fin_statement_vintages") == ("2025", "2026")
    p2025 = reader.read_partition("fin_statement_vintages", "2025")
    p2026 = reader.read_partition("fin_statement_vintages", "2026")
    assert p2025["first_ann_date"].to_list() == [date(2025, 12, 28)]
    assert p2026["first_ann_date"].to_list() == [date(2026, 1, 4)]
    # Correctness #10: distinct per-year run_ids preserve both partition audit rows
    runs = cat_store.list_ingestion_runs(dataset_key="fin_statement_vintages", limit=10)
    assert len(runs) == 2
    assert sum(r.rows_written for r in runs) == 2


@pytest.mark.integration
def test_fuyao_fallback_equity_daily_commits_as_degraded_not_quarantined(
    tmp_path: Path,
) -> None:
    """Correctness #1: fuyao_fallback eq_bar_daily keeps MISSING and stays queryable."""
    from ditto_data.lake.cache import LakeHotCache
    from ditto_data.lake.query_service import LakeQueryService
    from ditto_data.quality.adj_quarantine import ADJ_STATUS_MISSING
    from ditto_kernel.query_clock import QueryClock

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    day = date(2026, 6, 5)
    ref_store.upsert_trading_calendar("SSE", [(day, True)])
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    fuyao_frame = pl.DataFrame(
        {
            "instrument_id": [1_000_001],
            "trade_date": [day],
            "open": [10.0],
            "high": [10.3],
            "low": [9.9],
            "close": [10.2],
            "pre_close": [10.0],
            "volume": [100_000.0],
            "amount": [1_020_000.0],
            "adj_factor": [None],
            "up_limit": [None],
            "down_limit": [None],
            "limit_rule": ["main_10pct"],
            "is_suspended": [False],
            "adj_status": [ADJ_STATUS_MISSING],
        }
    )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={
            "eq_bar_daily": lambda d: WaveTaskPayload(
                frame=fuyao_frame,
                partition_key=str(d.year),
                source="fuyao_fallback",
                degraded_reason="fuyao_emergency_fallback: outage",
            )
        },
    )
    outcome = scheduler.run_single_dataset("eq_bar_daily", target_date=day)
    assert outcome.status == "degraded"

    wm = cat_store.get_watermark("eq_bar_daily")
    assert wm is not None
    assert wm.status == "degraded"
    assert wm.source == "fuyao_fallback"

    anomalies = cat_store.list_dq_anomalies(dataset_key="eq_bar_daily")
    assert not any(a.rule_code == "ADJ_SUSPECT_JUMP" for a in anomalies)

    visible = query_svc.query("eq_bar_daily", clock=QueryClock.post_close(day))
    assert visible.height == 1
    assert visible["adj_status"][0] == ADJ_STATUS_MISSING


@pytest.mark.integration
def test_pre_open_wave4_etf_daily_empty_does_not_poison_watermark(
    tmp_path: Path,
) -> None:
    """Correctness #2: 08:45 pre-open wave4 never marks etf_nav_daily empty_suspect."""
    from ditto_data.lake.schemas import empty_lake_frame

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    prev_day = date(2026, 6, 4)
    day = date(2026, 6, 5)
    ref_store.upsert_trading_calendar("SSE", [(prev_day, True), (day, True)])
    cat_store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="etf_nav_daily",
            partition_key="2026",
            wave="wave3",
            latest_business_date=prev_day,
            row_count=500,
            checksum_sha256="seed",
            source="tushare",
            status="ready",
        )
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    called_dates: list[date] = []

    def _empty_pre_open(d: date) -> WaveTaskPayload:
        called_dates.append(d)
        return WaveTaskPayload(
            frame=empty_lake_frame("etf_nav_daily"),
            partition_key=str(d.year),
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={"etf_nav_daily": _empty_pre_open},
    ).with_empty_suspect_policy(max_attempts=3, backoff_seconds=0.0)

    report = scheduler.run_wave(
        "wave4", target_date=day, only_datasets=("etf_nav_daily",)
    )
    assert called_dates == [prev_day]
    assert report.failed_datasets == ()
    assert report.skipped_datasets == ("etf_nav_daily",)

    wm = cat_store.get_watermark("etf_nav_daily")
    assert wm is not None
    assert wm.status == "ready"
    assert wm.latest_business_date == prev_day
    assert cat_store.list_dq_anomalies(dataset_key="etf_nav_daily") == []

    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    health = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=fallback_guard,
    ).get_data_health()
    assert health.overall_status != "critical"


@pytest.mark.integration
@pytest.mark.pit
def test_suspended_null_ohlc_row_preserves_valuation_panel_return_and_prior_scan(
    tmp_path: Path,
) -> None:
    """Correctness #3: suspended row preserves valuation, returns, and prior bar."""
    from decimal import Decimal

    from ditto_data.lake.cache import LakeHotCache
    from ditto_data.lake.query_service import LakeQueryService
    from ditto_data.quality.adj_quarantine import ADJ_STATUS_MISSING, ADJ_STATUS_OK
    from ditto_data.services.lake_market_lookup import load_close_prices_on
    from ditto_features.panel.panel_builder import (
        FactorPanelBuilder,
        PanelBuildRequest,
    )
    from ditto_kernel.identity import InstrumentId
    from ditto_kernel.query_clock import QueryClock

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    d_prev, d_susp, d_resume = date(2026, 6, 4), date(2026, 6, 5), date(2026, 6, 8)
    ref_store.upsert_trading_calendar(
        "SSE", [(d_prev, True), (d_susp, True), (d_resume, True)]
    )
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
            )
        ]
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    query_svc = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    bars = pl.DataFrame(
        {
            "instrument_id": [1_000_001, 1_000_001, 1_000_001],
            "trade_date": [d_prev, d_susp, d_resume],
            "open": [14.8, None, 16.0],
            "high": [15.2, None, 16.8],
            "low": [14.7, None, 15.9],
            "close": [15.0, None, 16.5],
            "pre_close": [14.9, None, 15.0],
            "volume": [100_000.0, 0.0, 120_000.0],
            "amount": [1_500_000.0, 0.0, 1_980_000.0],
            "adj_factor": [1.0, None, 1.0],
            "up_limit": [16.39, None, 16.50],
            "down_limit": [13.41, None, 13.50],
            "limit_rule": ["main_10pct", "main_10pct", "main_10pct"],
            "is_suspended": [False, True, False],
            "adj_status": [ADJ_STATUS_OK, ADJ_STATUS_MISSING, ADJ_STATUS_OK],
        }
    )
    writer.write_partition("eq_bar_daily", bars, partition_key="2026")

    # 1. Valuation carries forward d_prev close=15.0 on suspended day d_susp
    prices = load_close_prices_on(query_svc, QueryClock.post_close(d_susp))
    assert prices[InstrumentId(1_000_001)] == Decimal("15.0000")

    # 2. FactorPanelBuilder computes exact resumption return (16.5/15.0 - 1 = 0.10)
    panel = FactorPanelBuilder(
        lake_query=query_svc, reference_store=ref_store, catalog_store=cat_store
    ).build_panel(
        PanelBuildRequest(
            clock=QueryClock.post_close(d_resume),
            start_date=d_prev,
            end_date=d_resume,
            instrument_ids=(1_000_001,),
        )
    )
    resumed = panel.filter(pl.col("trade_date") == d_resume)
    assert resumed["pct_change"][0] == pytest.approx(0.10)

    # 3. Prior-bar scan for d_resume picks d_prev's traded bar, skipping null d_susp
    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers={},
    )
    incoming_resume = bars.filter(pl.col("trade_date") == d_resume)
    prior = scheduler._load_prior_bar_frame("eq_bar_daily", incoming_resume)
    assert prior is not None
    assert prior["trade_date"].to_list() == [d_prev]
    assert prior["close"][0] == pytest.approx(15.0)


@pytest.mark.integration
def test_empty_lake_with_failed_equity_daily_remains_uninitialized(
    tmp_path: Path,
) -> None:
    """Correctness #7: empty lake after failed eq_bar_daily stays uninitialized."""
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    day = date(2026, 6, 5)
    ref_store.upsert_trading_calendar("SSE", [(day, True)])
    cat_store.record_ingestion_run(
        IngestionRunInput(
            wave="wave1",
            dataset_key="eq_bar_daily",
            target_date=day,
            status="empty_suspect",
            source="tushare",
            rows_fetched=0,
            rows_written=0,
            error_message="EMPTY_SUSPECT: 0 rows",
            update_watermark_status="empty_suspect",
        )
    )

    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    health = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=fallback_guard,
    ).get_data_health()
    assert health.service_alive is True
    assert health.lake_initialized is False
    assert health.overall_status == "critical"
    assert health.latest_available_date is None
    assert health.recommended_action == "bootstrap_lake"
    assert all(u.status == "not_initialized" for u in health.use_readiness)
    assert all(u.latest_available_date is None for u in health.use_readiness)


@pytest.mark.integration
def test_wave2_auth_and_rate_limit_errors_block_eod_signal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correctness #6: expired token (40101) and rate limit (40203) block wave2."""
    from typing import Any, Self, cast

    from ditto_data.config import DataSourceSettings
    from ditto_data.errors.network import (
        SourceAuthenticationError,
        SourceRateLimitError,
    )
    from ditto_data.services.lake_runtime import build_lake_wave_handlers
    from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider

    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    day = date(2026, 6, 5)
    ref_store.upsert_trading_calendar("SSE", [(day, True)])
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1_000_001,
                ticker="000001",
                vendor_code="000001.SZ",
                name="平安银行",
                asset_class="stock",
                board="main",
                exchange="SZSE",
                list_date=date(1991, 4, 3),
                delist_date=None,
            )
        ]
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    signals: list[date] = []

    class _ErrorTushareClient:
        def __init__(self, **_kw: Any) -> None:
            pass

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_a: object) -> None:
            return None

        def query(
            self, *, api_name: str, fields: str = "", **_params: Any
        ) -> pl.DataFrame:
            _ = fields
            if api_name in {"income_vip", "balancesheet_vip", "cashflow_vip"}:
                err = SourceAuthenticationError("token invalid", source="tushare")
                err.details["code"] = 40101
                raise err
            if api_name == "top_inst":
                rate_err = SourceRateLimitError("每分钟最多访问200次", source="tushare")
                rate_err.details["code"] = 40203
                raise rate_err
            return pl.DataFrame()

    class _NoopBond:
        def fetch_curve(self, **_kw: Any) -> pl.DataFrame:
            return pl.DataFrame()

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime.TushareClient", _ErrorTushareClient
    )
    raw_handlers = build_lake_wave_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        cn_bond_provider=cast(CnBondYieldProvider, _NoopBond()),
        source_settings=DataSourceSettings(tushare_token="expired-tok"),
        lake_reader=reader,
    )
    wrapped_handlers = {
        k: (
            lambda d, _fn=fn: WaveTaskPayload(
                frame=(b := _fn(d)).frame,
                partition_key=b.partition_key,
                source=b.source,
                degraded_reason=b.degraded_reason,
                optional_skip=b.optional_skip,
            )
        )
        for k, fn in raw_handlers.items()
    }

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        lake_reader=reader,
        task_handlers=wrapped_handlers,
        on_eod_signal_ready=signals.append,
    )
    report = scheduler.run_wave(
        "wave2",
        target_date=day,
        only_datasets=("fin_statement_vintages", "eq_dragon_tiger_seat_daily"),
    )
    assert set(report.failed_datasets) == {
        "fin_statement_vintages",
        "eq_dragon_tiger_seat_daily",
    }
    assert report.skipped_datasets == ()
    assert report.triggered_downstream_signal is False
    assert signals == []


@pytest.mark.integration
@pytest.mark.parametrize("use_wave", [True, False])
@pytest.mark.parametrize("mixed", [True, False])
@pytest.mark.parametrize("key", ["eq_bar_daily", "etf_bar_daily"])
def test_cross_year_quarantine_requires_at_least_one_visible_bar(
    tmp_path: Path,
    key: str,
    *,
    use_wave: bool,
    mixed: bool,
) -> None:
    etf = key == "etf_bar_daily"
    first, second = date(2024, 12, 31), date(2025, 1, 2)
    ref, cat = ReferenceStore(tmp_path), LakeCatalogStore(tmp_path)
    calendar = [(first, True), (second, True)]
    ref.upsert_trading_calendar("SSE", calendar)
    ref.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=idx,
                vendor_code=code,
                ticker=code.split(".")[0],
                name=name,
                asset_class="etf" if etf else "stock",
                exchange=venue,
                board="MAIN",
            )
            for idx, code, name, venue in (
                [
                    (1, "159919.SZ", "沪深300ETF", "SZSE"),
                    (2, "510050.SH", "上证50ETF", "SSE"),
                ]
                if etf
                else [
                    (1, "000001.SZ", "平安银行", "SZSE"),
                    (2, "600519.SH", "贵州茅台", "SSE"),
                ]
            )
        ]
    )
    root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=root, catalog_store=cat)
    reader = LakePartitionReader(lake_root=root)
    prior = _sample_equity_daily(first).with_columns(
        pl.Series("adj_factor", [2.5, 1.0]), pl.Series("close", [10.0, 1500.0])
    )
    incoming = _sample_equity_daily(second).head(2 if mixed else 1)
    if etf:
        prior = prior.drop("is_suspended").with_columns(
            pl.lit("etf_10pct").alias("limit_rule")
        )
        incoming = incoming.drop("is_suspended").with_columns(
            pl.lit("etf_10pct").alias("limit_rule")
        )
    writer.write_partition(key, prior, partition_key="2024")
    requests: list[int] = []

    def fetch(_key: str, _year: int, quarter: int) -> pl.DataFrame:
        if quarter != 1:
            return pl.DataFrame()
        requests.append(quarter)
        return incoming

    if use_wave:
        wave = DataLakeWaveScheduler(
            reference_store=ref,
            catalog_store=cat,
            lake_writer=writer,
            lake_reader=reader,
            task_handlers={
                key: lambda _day: WaveTaskPayload(frame=incoming, partition_key="2025")
            },
        )
        result = wave.run_single_dataset(key, target_date=second)
        if not mixed:
            assert result.status == "empty_suspect"
            assert result.rows_written == 0
        else:
            assert result.status in {"success", "degraded"}
    else:
        engine = DataLakeBootstrap(
            reference_store=ref,
            catalog_store=cat,
            lake_writer=writer,
            doctor=DataLakeDoctor(
                lake_reader=reader, reference_store=ref, catalog_store=cat
            ),
            dq_gate=LakeDQGateService(catalog_store=cat),
            sources=BootstrapSources(
                calendar_fetcher=lambda: calendar,
                instrument_fetcher=lambda: [],
                yearly_dataset_fetcher=lambda _key, _year: incoming,
                quarterly_dataset_fetcher=fetch,
                dataset_keys=(key,),
            ),
            staging_dir=tmp_path / "staging",
        )
        report = engine.run(start_year=2025, end_year=2025)
        assert bool(report.failed_partitions) is not mixed
        if not mixed:
            assert not report.ok
        assert (f"{key}:2025" in cat.load_bootstrap_checkpoint()) is mixed
    assert any(
        row["rule_code"] == "ADJ_SUSPECT_JUMP"
        for row in cat.list_instrument_dq_anomalies(1, disposition="quarantined")
    )
    watermark = cat.get_watermark(key)
    assert watermark is not None
    assert watermark.latest_business_date == (second if mixed else first)
    if mixed:
        assert reader.read_partition(key, "2025").sort("instrument_id")[
            "adj_status"
        ].to_list() == ["SUSPECT_JUMP", "OK"]
    else:
        assert "2025" not in reader.list_partitions(key)
        if not use_wave:
            incoming = incoming.with_columns(pl.lit(2.5).alias("adj_factor"))
            recovered = engine.run(start_year=2025, end_year=2025)
            assert not recovered.failed_partitions
            assert requests == [1, 1]
            assert f"{key}:2025" in cat.load_bootstrap_checkpoint()
