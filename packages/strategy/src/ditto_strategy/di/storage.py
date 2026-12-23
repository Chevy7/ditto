"""Strategy storage DI Provider — 策略存储读写与服务装配."""

from __future__ import annotations

from pathlib import Path

from dishka import Provider, Scope, alias, provide
from ditto_platform.foundation import (
    LegacyCompatDatabase,
    SQLitePool,
    WorkstationDatabase,
)

from ditto_strategy.contracts import StrategyCatalogReader
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from ditto_strategy.services.strategy_run_service import (
    StrategyRunCheckpointStore,
    StrategyRunCheckpointWriterProtocol,
    StrategyRunLifecycleStore,
    StrategyRunWriterProtocol,
)
from ditto_strategy.specs.portfolio_store import (
    SQLiteStrategyPortfolioStore,
    StrategyPortfolioStorePort,
)
from ditto_strategy.specs.store import (
    EodSignalStorePort,
    ScreenerStorePort,
    SQLiteEodSignalStore,
    SQLiteScreenerStore,
    SQLiteStrategySpecStore,
    StrategySpecStorePort,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactReader,
    SQLiteStrategyArtifactWriter,
)
from ditto_strategy.storage.sqlite.strategy_run_store import (
    SQLiteStrategyRunCheckpointReader,
    SQLiteStrategyRunCheckpointWriter,
    SQLiteStrategyRunReader,
    SQLiteStrategyRunWriter,
)
from ditto_strategy.storage.sqlite.strategy_spec_store import (
    SQLiteStrategySpecReader,
    SQLiteStrategySpecWriter,
)
from ditto_strategy.storage.sqlite.trial_counter import (
    SQLiteStrategyTrialCounterStore,
)
from ditto_strategy.trial_counter import StrategyTrialCounterStorePort

__all__ = [
    "StrategyStorageProvider",
    "open_strategy_trial_counter_store",
]


class StrategyStorageProvider(Provider):
    """策略存储 Provider — SQLite 读写器与域服务装配."""

    scope = Scope.APP

    @provide
    def strategy_spec_reader(
        self,
        legacy_db: LegacyCompatDatabase,
    ) -> SQLiteStrategySpecReader:
        """Legacy v1 strategy spec reader isolated from ``workstation.sqlite``."""
        return SQLiteStrategySpecReader(legacy_db.pool)

    @provide
    def strategy_spec_writer(
        self,
        legacy_db: LegacyCompatDatabase,
    ) -> SQLiteStrategySpecWriter:
        """Legacy v1 strategy spec writer isolated from ``workstation.sqlite``."""
        writer = SQLiteStrategySpecWriter(legacy_db.pool)
        writer.init_schema()
        return writer

    @provide
    def strategy_artifact_reader(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteStrategyArtifactReader:
        """提供策略工件读取器."""
        return SQLiteStrategyArtifactReader(workstation_db.pool)

    @provide
    def strategy_artifact_writer(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteStrategyArtifactWriter:
        """提供策略工件写入器."""
        return SQLiteStrategyArtifactWriter(workstation_db.pool)

    @provide
    def strategy_run_reader(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteStrategyRunReader:
        """提供策略运行读取器."""
        if not workstation_db.schema_initialized:
            SQLiteStrategyRunWriter(workstation_db.pool).init_schema()
        return SQLiteStrategyRunReader(workstation_db.pool)

    @provide
    def strategy_run_checkpoint_reader(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteStrategyRunCheckpointReader:
        """提供策略运行 checkpoint 读取器."""
        if not workstation_db.schema_initialized:
            SQLiteStrategyRunCheckpointWriter(workstation_db.pool).init_schema()
        return SQLiteStrategyRunCheckpointReader(workstation_db.pool)

    @provide
    def strategy_run_writer(
        self,
        workstation_db: WorkstationDatabase,
    ) -> StrategyRunWriterProtocol:
        """提供策略运行写入器."""
        writer = SQLiteStrategyRunWriter(workstation_db.pool)
        if not workstation_db.schema_initialized:
            writer.init_schema()
        return writer

    @provide
    def strategy_run_checkpoint_writer(
        self,
        workstation_db: WorkstationDatabase,
    ) -> StrategyRunCheckpointWriterProtocol:
        """提供策略运行 checkpoint 写入器."""
        writer = SQLiteStrategyRunCheckpointWriter(workstation_db.pool)
        if not workstation_db.schema_initialized:
            writer.init_schema()
        return writer

    @provide
    def strategy_catalog_service(
        self,
        strategy_spec_reader: SQLiteStrategySpecReader,
        strategy_spec_writer: SQLiteStrategySpecWriter,
    ) -> StrategyCatalogService:
        """提供策略目录服务（含轻量状态与 active pointer）."""
        return StrategyCatalogService(
            reader=strategy_spec_reader,
            writer=strategy_spec_writer,
        )

    @provide
    def strategy_catalog_reader(
        self,
        catalog_service: StrategyCatalogService,
    ) -> StrategyCatalogReader:
        """将 StrategyCatalogService 注册为 StrategyCatalogReader Protocol."""
        return catalog_service

    @provide
    def strategy_artifact_service(
        self,
        strategy_artifact_reader: SQLiteStrategyArtifactReader,
        strategy_artifact_writer: SQLiteStrategyArtifactWriter,
    ) -> StrategyArtifactService:
        """提供策略工件服务."""
        return StrategyArtifactService(
            reader=strategy_artifact_reader,
            writer=strategy_artifact_writer,
        )

    @provide
    def strategy_run_service(
        self,
        strategy_run_reader: SQLiteStrategyRunReader,
        strategy_run_writer: StrategyRunWriterProtocol,
    ) -> StrategyRunLifecycleStore:
        """提供策略运行服务."""
        return StrategyRunLifecycleStore(
            reader=strategy_run_reader,
            writer=strategy_run_writer,
        )

    @provide
    def strategy_run_checkpoint_store(
        self,
        strategy_run_checkpoint_reader: SQLiteStrategyRunCheckpointReader,
        strategy_run_checkpoint_writer: StrategyRunCheckpointWriterProtocol,
    ) -> StrategyRunCheckpointStore:
        """提供策略运行 checkpoint 服务."""
        return StrategyRunCheckpointStore(
            reader=strategy_run_checkpoint_reader,
            writer=strategy_run_checkpoint_writer,
        )

    @provide
    def strategy_spec_v3_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteStrategySpecStore:
        """Provide 5-block StrategySpec SQLite store."""
        store = SQLiteStrategySpecStore(workstation_db.pool)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def screener_v2_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteScreenerStore:
        """Provide Screener v2 watched filters & daily runs SQLite store."""
        store = SQLiteScreenerStore(
            workstation_db.pool, filters_pool=workstation_db.pool
        )
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def eod_signal_v3_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteEodSignalStore:
        """Provide Wave 2 Active-strategy EOD signal package store."""
        store = SQLiteEodSignalStore(workstation_db.pool)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def strategy_portfolio_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteStrategyPortfolioStore:
        """Provide N4B multi-strategy StrategyPortfolio SQLite store."""
        store = SQLiteStrategyPortfolioStore(workstation_db.pool)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def strategy_trial_counter_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> SQLiteStrategyTrialCounterStore:
        """Bind DSR ``strategy_trial_counter`` store to ``workstation.sqlite``."""
        store = SQLiteStrategyTrialCounterStore(workstation_db.pool)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    strategy_spec_v3_store_port = alias(
        source=SQLiteStrategySpecStore,
        provides=StrategySpecStorePort,
    )
    screener_v2_store_port = alias(
        source=SQLiteScreenerStore,
        provides=ScreenerStorePort,
    )
    eod_signal_v3_store_port = alias(
        source=SQLiteEodSignalStore,
        provides=EodSignalStorePort,
    )
    strategy_portfolio_store_port = alias(
        source=SQLiteStrategyPortfolioStore,
        provides=StrategyPortfolioStorePort,
    )
    strategy_trial_counter_store_port = alias(
        source=SQLiteStrategyTrialCounterStore,
        provides=StrategyTrialCounterStorePort,
    )


def open_strategy_trial_counter_store(
    pool: SQLitePool | Path,
    *,
    read_only: bool = False,
) -> StrategyTrialCounterStorePort:
    """Construct a workstation-backed trial counter store for SDK usage."""
    return SQLiteStrategyTrialCounterStore(pool, read_only=read_only)
