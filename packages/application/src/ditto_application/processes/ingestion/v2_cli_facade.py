"""Application-layer CLI assembly facade for Data Layer v2 operations."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ditto_data.config import DataSourceSettings
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.services.lake_v2_runtime import (
    WaveFetchBatch,
    build_lake_v2_bootstrap_fetchers,
    build_lake_v2_runtime,
    build_lake_v2_wave_handlers,
)
from ditto_data.services.lake_v2_runtime import (
    run_readonly_proxy_probe as _run_data_proxy_probe,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupReceipt,
    WorkstationBackupService,
)

from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.bootstrap_v2 import (
    BootstrapReport,
    BootstrapSources,
    DataLakeBootstrapV2,
)
from ditto_application.processes.ingestion.doctor_v2 import DataLakeDoctorV2
from ditto_application.processes.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)

__all__ = [
    "V2CliCredentials",
    "build_v2_cli_services",
    "run_readonly_proxy_probe",
    "run_v2_cli_bootstrap",
    "run_v2_cli_core_backup",
]


@dataclass(frozen=True, slots=True)
class V2CliCredentials:
    """Optional upstream credentials resolved by the CLI composition root."""

    tushare_token: str | None = None
    fred_api_key: str | None = None
    http_base_url: str | None = None


def _adapt_wave_handler(
    fn: Callable[[date], WaveFetchBatch],
) -> Callable[[date], WaveTaskPayload]:
    def _wrapped(target_date: date) -> WaveTaskPayload:
        batch = fn(target_date)
        return WaveTaskPayload(
            frame=batch.frame,
            partition_key=batch.partition_key,
            source=batch.source,
            degraded_reason=batch.degraded_reason,
            optional_skip=batch.optional_skip,
        )

    return _wrapped


def _build_source_settings(
    credentials: V2CliCredentials | None,
) -> DataSourceSettings | None:
    if credentials is None or (
        not credentials.tushare_token and not credentials.fred_api_key
    ):
        return None
    token = credentials.tushare_token or ""
    fred_key = credentials.fred_api_key or ""
    if credentials.http_base_url:
        return DataSourceSettings(
            http_base_url=credentials.http_base_url,
            tushare_token=token,
            fred_api_key=fred_key,
        )
    return DataSourceSettings(
        tushare_token=token,
        fred_api_key=fred_key,
    )


def _build_cli_workstation_backup(
    *,
    state_root: Path,
    ditto_db_path: Path,
) -> WorkstationBackupService:
    ws_root = state_root.parent if state_root.name == "state" else state_root
    trading_override = os.getenv("DITTO_TRADING_SQLITE_PATH", "").strip()
    metadata_override = os.getenv("SQLITE_PATH", "").strip()
    trading_path = (
        Path(trading_override).expanduser()
        if trading_override
        else ws_root / "trading" / "trading.sqlite"
    )
    metadata_path = (
        Path(metadata_override).expanduser()
        if metadata_override
        else ws_root / "metadata" / "metadata.sqlite"
    )
    return WorkstationBackupService(
        state_root=ws_root,
        db_paths={
            "trading": trading_path,
            "ditto": ditto_db_path,
            "metadata": metadata_path,
        },
    )


def run_v2_cli_core_backup(
    backup_service: WorkstationBackupService,
) -> WorkstationBackupReceipt:
    """
    Run core workstation backup via ``WorkstationBackupService`` for CLI commands.

    Honors ``DITTO_BACKUP_ENABLED_DBS`` and ``trading.sqlite`` whenever configured
    or present; falls back to ``dbs=("ditto",)`` only for lake-only CLI directories
    where ``trading.sqlite`` has not been initialized yet.
    """
    if (
        os.getenv("DITTO_BACKUP_ENABLED_DBS", "").strip()
        or backup_service.db_path("trading").is_file()
    ):
        return backup_service.backup(profile="core")
    return backup_service.backup(profile="core", dbs=("ditto",))


def build_v2_cli_services(
    *,
    data_root: Path,
    state_root: Path,
    credentials: V2CliCredentials | None = None,
) -> tuple[
    Path,
    WorkstationBackupService,
    DataLakeDoctorV2,
    DataLakeWaveScheduler,
]:
    """Assemble Data Layer v2 CLI services via Application layer."""
    source_settings = _build_source_settings(credentials)
    bundle = build_lake_v2_runtime(data_root=data_root, state_root=state_root)
    backup_service = _build_cli_workstation_backup(
        state_root=bundle.state_root,
        ditto_db_path=bundle.control_store.db_path,
    )
    doctor = DataLakeDoctorV2(
        lake_reader=bundle.partition_reader,
        control_store=bundle.control_store,
        backup_service=backup_service,
    )
    raw_handlers = build_lake_v2_wave_handlers(
        control_store=bundle.control_store,
        cn_bond_provider=bundle.cn_bond_provider,
        source_settings=source_settings,
    )
    scheduler = DataLakeWaveScheduler(
        control_store=bundle.control_store,
        lake_writer=bundle.partition_writer,
        lake_reader=bundle.partition_reader,
        backup_service=lambda: run_v2_cli_core_backup(backup_service),
        task_handlers={
            key: _adapt_wave_handler(fn) for key, fn in raw_handlers.items()
        },
    )
    return (
        bundle.control_store.db_path,
        backup_service,
        doctor,
        scheduler,
    )


def run_v2_cli_bootstrap(
    *,
    data_root: Path,
    state_root: Path,
    start_year: int,
    end_year: int,
    credentials: V2CliCredentials | None = None,
) -> tuple[Path, BootstrapReport]:
    """Execute real resumable Data Layer v2 bootstrap via Application layer."""
    if end_year < start_year:
        msg = f"end_year ({end_year}) must be >= start_year ({start_year})"
        raise AppProcessError(msg)
    source_settings = _build_source_settings(credentials)
    if source_settings is None or not source_settings.tushare_token:
        msg = (
            "Live bootstrap requires TUSHARE_TOKEN (set env/keyring or pass --dry-run)"
        )
        raise AppProcessError(msg)
    bundle = build_lake_v2_runtime(data_root=data_root, state_root=state_root)
    backup_service = _build_cli_workstation_backup(
        state_root=bundle.state_root,
        ditto_db_path=bundle.control_store.db_path,
    )
    doctor = DataLakeDoctorV2(
        lake_reader=bundle.partition_reader,
        control_store=bundle.control_store,
        backup_service=backup_service,
    )
    fetchers = build_lake_v2_bootstrap_fetchers(
        control_store=bundle.control_store,
        cn_bond_provider=bundle.cn_bond_provider,
        source_settings=source_settings,
        start_year=start_year,
        end_year=end_year,
    )
    bootstrap = DataLakeBootstrapV2(
        control_store=bundle.control_store,
        lake_writer=bundle.partition_writer,
        doctor=doctor,
        dq_gate=LakeDQGateService(control_store=bundle.control_store),
        sources=BootstrapSources(
            calendar_fetcher=fetchers.calendar_fetcher,
            instrument_fetcher=fetchers.instrument_fetcher,
            yearly_dataset_fetcher=fetchers.yearly_dataset_fetcher,
            dataset_keys=fetchers.dataset_keys,
        ),
    )
    report = bootstrap.run(start_year=start_year, end_year=end_year)
    return bundle.control_store.db_path, report


def run_readonly_proxy_probe(
    *,
    base_url: str,
    token: str,
    probe_date: date | None = None,
) -> Mapping[str, object]:
    """Run read-only M1 Tushare proxy probe with caller-provided token."""
    return _run_data_proxy_probe(
        base_url=base_url,
        token=token,
        probe_date=probe_date,
    )
