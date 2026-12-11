"""Application-layer Dishka DI provider and CLI facade for Data Layer v2."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from dishka import Provider, Scope, provide
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.services.lake_v2_runtime import (
    build_lake_v2_runtime,
)
from ditto_data.services.lake_v2_runtime import (
    run_readonly_proxy_probe as _run_data_proxy_probe,
)
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.state.backup import SQLiteBackupService
from ditto_data.state.control_store import StateControlStore

from ditto_application.processes.ingestion.doctor_v2 import DataLakeDoctorV2
from ditto_application.processes.ingestion.system_v2_actions import (
    SystemV2OperatorActions,
)
from ditto_application.processes.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService

__all__ = [
    "AppLakeV2Provider",
    "build_v2_cli_services",
    "run_readonly_proxy_probe",
]


def _default_wave_handlers(
    *,
    cn_bond_provider: CnBondYieldProvider,
) -> dict[str, Any]:
    def _fetch_cn_bond_day(target_date: date) -> WaveTaskPayload:
        result = cn_bond_provider.fetch(start_date=target_date, end_date=target_date)
        return WaveTaskPayload(
            frame=result.frame,
            partition_key="all",
            source=result.provider_used,
            degraded_reason=result.degraded_reason,
        )

    return {"macro_cn_macro": _fetch_cn_bond_day}


class AppLakeV2Provider(Provider):
    """Register Data Layer v2 application processes, actions, and queries."""

    scope = Scope.APP

    @provide
    def data_lake_doctor(
        self,
        data_root: Path,
        store: StateControlStore,
        backup: SQLiteBackupService,
    ) -> DataLakeDoctorV2:
        """Provide fast (<30s) Parquet + SQLite + Backup health inspector."""
        return DataLakeDoctorV2(
            lake_root=data_root / "lake",
            control_store=store,
            backup_service=backup,
        )

    @provide
    def data_lake_wave_scheduler(
        self,
        store: StateControlStore,
        writer: LakePartitionWriter,
        backup: SQLiteBackupService,
        cn_bond_provider: CnBondYieldProvider,
    ) -> DataLakeWaveScheduler:
        """Provide decoupled 4-wave Data Layer v2 scheduler."""
        return DataLakeWaveScheduler(
            control_store=store,
            lake_writer=writer,
            backup_service=backup,
            task_handlers=_default_wave_handlers(cn_bond_provider=cn_bond_provider),
        )

    @provide
    def system_v2_operator_actions(
        self,
        scheduler: DataLakeWaveScheduler,
        doctor: DataLakeDoctorV2,
        backup: SQLiteBackupService,
        fallback_guard: FuyaoEmergencyFallbackGuard,
    ) -> SystemV2OperatorActions:
        """Provide operator action facade for System v2 HTTP endpoints."""
        return SystemV2OperatorActions(
            wave_scheduler=scheduler,
            doctor=doctor,
            backup_service=backup,
            fallback_guard=fallback_guard,
        )

    @provide
    def system_data_health_query(
        self,
        data_root: Path,
        store: StateControlStore,
        fallback_guard: FuyaoEmergencyFallbackGuard,
        source_settings: DataSourceSettings,
    ) -> SystemDataHealthQueryService:
        """Provide read-only System v2 data health query service."""
        return SystemDataHealthQueryService(
            lake_root=data_root / "lake",
            control_store=store,
            fallback_guard=fallback_guard,
            tushare_configured=bool(source_settings.tushare_token),
            fred_configured=bool(source_settings.fred_api_key),
        )

    @provide
    def watchlist_quotes_query(
        self,
        market_facade: MarketQueryFacade,
        metadata_facade: MetadataQueryFacade,
    ) -> WatchlistQuotesQueryService:
        """Provide mixed-date / common-date Watchlist quotes service."""
        return WatchlistQuotesQueryService(
            market_facade=market_facade,
            metadata_facade=metadata_facade,
        )


def build_v2_cli_services(
    *,
    data_root: Path,
    state_root: Path,
) -> tuple[
    Path,
    SQLiteBackupService,
    DataLakeDoctorV2,
    DataLakeWaveScheduler,
]:
    """Assemble Data Layer v2 CLI services via Application layer."""
    bundle = build_lake_v2_runtime(data_root=data_root, state_root=state_root)
    doctor = DataLakeDoctorV2(
        lake_root=bundle.lake_root,
        control_store=bundle.control_store,
        backup_service=bundle.backup_service,
    )
    scheduler = DataLakeWaveScheduler(
        control_store=bundle.control_store,
        lake_writer=bundle.partition_writer,
        backup_service=bundle.backup_service,
        task_handlers=_default_wave_handlers(cn_bond_provider=bundle.cn_bond_provider),
    )
    return (
        bundle.control_store.db_path,
        bundle.backup_service,
        doctor,
        scheduler,
    )


def run_readonly_proxy_probe(
    *,
    base_url: str,
    token: str | None = None,
    probe_date: date | None = None,
) -> Mapping[str, object]:
    """Run read-only M1 Tushare proxy probe via data-layer service facade."""
    return _run_data_proxy_probe(
        base_url=base_url,
        token=token,
        probe_date=probe_date,
    )
