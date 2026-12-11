"""Application-layer Dishka DI provider for Data Layer v2."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from dishka import Provider, Scope, provide
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.lake_v2_runtime import (
    WaveFetchBatch,
    build_lake_v2_wave_handlers,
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

__all__ = ["AppLakeV2Provider"]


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


class AppLakeV2Provider(Provider):
    """Register Data Layer v2 application processes, actions, and queries."""

    scope = Scope.APP

    @provide
    def data_lake_doctor(
        self,
        lake_reader: LakePartitionReader,
        store: StateControlStore,
        backup: SQLiteBackupService,
    ) -> DataLakeDoctorV2:
        """Provide fast (<30s) Parquet + SQLite + Backup health inspector."""
        return DataLakeDoctorV2(
            lake_reader=lake_reader,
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
        source_settings: DataSourceSettings,
    ) -> DataLakeWaveScheduler:
        """Provide decoupled 4-wave Data Layer v2 scheduler."""
        raw_handlers = build_lake_v2_wave_handlers(
            control_store=store,
            cn_bond_provider=cn_bond_provider,
            source_settings=source_settings,
        )
        return DataLakeWaveScheduler(
            control_store=store,
            lake_writer=writer,
            backup_service=backup,
            task_handlers={
                key: _adapt_wave_handler(fn) for key, fn in raw_handlers.items()
            },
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
        store: StateControlStore,
        fallback_guard: FuyaoEmergencyFallbackGuard,
        source_settings: DataSourceSettings,
    ) -> SystemDataHealthQueryService:
        """Provide read-only System v2 data health query service."""
        return SystemDataHealthQueryService(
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
        canonical: CanonicalDataService,
    ) -> WatchlistQuotesQueryService:
        """Provide mixed-date / common-date Watchlist quotes service."""
        return WatchlistQuotesQueryService(
            market_facade=market_facade,
            metadata_facade=metadata_facade,
            canonical=canonical,
        )
