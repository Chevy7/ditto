"""Application-layer Dishka DI provider for Data Layer v2."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date

from dishka import Provider, Scope, provide
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.services.lake_v2_runtime import (
    WaveFetchBatch,
    build_lake_v2_wave_handlers,
)
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.state.backup import SQLiteBackupService
from ditto_data.state.control_store import StateControlStore
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_strategy.contracts import StrategyCatalogReader
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)

from ditto_application.factor_engine.combiner import FactorCombinerService
from ditto_application.factor_engine.panel_builder import FactorPanelBuilder
from ditto_application.factor_engine.pipeline import FactorLabService
from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.ingestion.doctor_v2 import DataLakeDoctorV2
from ditto_application.processes.ingestion.system_v2_actions import (
    SystemV2OperatorActions,
)
from ditto_application.processes.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
)
from ditto_application.queries.markets_v2 import MarketsV2QueryService
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_application.queries.today_summary import TodaySummaryQueryService
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService
from ditto_application.validation_contracts import ValidationToolsPort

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
    def lake_market_reader(
        self,
        lake_query: LakeQueryService,
        store: StateControlStore,
    ) -> LakeMarketReader:
        """Provide the unified QueryClock-enforced Lake v2 market reader."""
        return LakeMarketReader(lake_query=lake_query, control_store=store)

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
        lake_reader: LakePartitionReader,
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
            lake_reader=lake_reader,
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
        lake_market: LakeMarketReader,
        metadata_facade: MetadataQueryFacade,
    ) -> WatchlistQuotesQueryService:
        """Provide mixed-date / common-date Watchlist quotes service."""
        return WatchlistQuotesQueryService(
            lake_market=lake_market,
            metadata_facade=metadata_facade,
        )

    @provide
    def today_summary_query(
        self,
        lake_query: LakeQueryService,
        store: StateControlStore,
        account_journal: AccountEventJournalPort,
        strategy_run_store: StrategyRunLifecycleStore,
        strategy_artifacts: StrategyArtifactService,
        strategy_catalog: StrategyCatalogReader,
    ) -> TodaySummaryQueryService:
        """Provide Today Workspace v2 summary query service."""
        return TodaySummaryQueryService(
            lake_query=lake_query,
            control_store=store,
            account_journal=account_journal,
            strategy_run_store=strategy_run_store,
            strategy_artifacts=strategy_artifacts,
            strategy_catalog=strategy_catalog,
        )

    @provide
    def markets_v2_query(
        self,
        lake_query: LakeQueryService,
        store: StateControlStore,
        lake_reader: LakePartitionReader,
    ) -> MarketsV2QueryService:
        """Provide Markets v2 macro quadrants, industry heatmap, and ETF rotation."""
        return MarketsV2QueryService(
            lake_query=lake_query,
            control_store=store,
            lake_reader=lake_reader,
        )

    @provide
    def instrument_risk_profile_query(
        self,
        lake_query: LakeQueryService,
        store: StateControlStore,
    ) -> InstrumentRiskProfileQueryService:
        """Provide per-instrument risk profile and event calendar query service."""
        return InstrumentRiskProfileQueryService(
            lake_query=lake_query,
            control_store=store,
        )

    @provide
    def factor_panel_builder(
        self,
        lake_query: LakeQueryService,
        store: StateControlStore,
    ) -> FactorPanelBuilder:
        """Provide PIT-safe in-memory Lake v2 factor panel builder."""
        return FactorPanelBuilder(lake_query=lake_query, control_store=store)

    @provide
    def factor_lab_service(
        self,
        panel_builder: FactorPanelBuilder,
    ) -> FactorLabService:
        """Provide in-memory Factor Lab evaluation & correlation service."""
        return FactorLabService(panel_builder=panel_builder)

    @provide
    def factor_combiner_service(
        self,
        panel_builder: FactorPanelBuilder,
    ) -> FactorCombinerService:
        """Provide lightweight multi-factor combiner with Drop-One attribution."""
        return FactorCombinerService(panel_builder=panel_builder)

    @provide
    def dual_speed_backtest_service(
        self,
        panel_builder: FactorPanelBuilder,
        store: StateControlStore,
        validation: ValidationToolsPort,
    ) -> DualSpeedBacktestService:
        """Provide Track 1 screening, 2D sweep, walk-forward, capacity & DSR service."""
        return DualSpeedBacktestService(
            panel_builder=panel_builder,
            control_store=store,
            validation=validation,
        )
