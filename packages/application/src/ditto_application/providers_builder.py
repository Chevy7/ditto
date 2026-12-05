"""Builder 层 DI Provider — 策略运行时装配服务注册。"""

from __future__ import annotations

from dishka import Provider, Scope, provide
from ditto_data.catalog.provider_payload import ProviderPayloadReader
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.config import DataSourceSettings, DataStoreSettings
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.lineage import DataLineageRecorder
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService
from ditto_execution.audit import ExecutionAuditService
from ditto_features.services import DerivedQueryService
from ditto_strategy.alpha.node_registry import (
    NodeRegistry,
    default_node_registry,
)
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.services.strategy_catalog_service import (
    StrategyCatalogService,
)
from ditto_strategy.storage.sqlite.services.strategy_run_service import (
    StrategyRunCheckpointWriterProtocol,
    StrategyRunLifecycleStore,
)

from ditto_application.artifact_evidence import ArtifactFileLayout
from ditto_application.builders import (
    BacktestRuntimeBuilder,
    PublishedBaselineRuntimeBuilder,
    ResearchEvidenceReplayRuntimeBuilder,
    ResearchRuntimeBuilder,
    StrategyRuntimeBuilder,
    StrategyServiceFactory,
)
from ditto_application.builders.node_pipeline_builder import NodePipelineBuilder
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.execution.prepare_strategy_inputs import (
    PrepareStrategyInputs,
)
from ditto_application.processes.execution.strategy_run_process import StrategyFacade
from ditto_application.processes.ingestion.advance_history import (
    AdvanceAShareHistory,
    PublishCloseHistory,
)
from ditto_application.processes.ingestion.data_provider import (
    ServiceBackedDataProvider,
)
from ditto_application.processes.ingestion.frozen_history import FreezeScratchLayout
from ditto_application.processes.ingestion.prepare_context_observations import (
    PrepareContextObservations,
)
from ditto_application.processes.ingestion.prepare_etf_chart_history import (
    PrepareEtfChartHistory,
)
from ditto_application.processes.ingestion.prepare_etf_listings import (
    PrepareETFListings,
)
from ditto_application.processes.ingestion.prepare_etf_nav import PrepareEtfNav
from ditto_application.processes.ingestion.prepare_financial_indicators import (
    PrepareFinancialIndicators,
)
from ditto_application.processes.ingestion.prepare_financial_statements import (
    PrepareFinancialStatements,
)
from ditto_application.processes.ingestion.prepare_historical_universe import (
    PrepareHistoricalUniverse,
)
from ditto_application.processes.ingestion.prepare_history import (
    PaidRightsSnapshotReader,
    PrepareCanonicalHistory,
)
from ditto_application.processes.ingestion.prepare_index_weights import (
    PrepareIndexWeights,
)
from ditto_application.processes.ingestion.prepare_pledge_history import (
    PreparePledgeHistory,
)
from ditto_application.settings import ResearchExecutionSettings, TradingSettings


def get_trading_calendar_range(
    trading_settings: TradingSettings,
) -> tuple[str, str]:
    """获取交易日历查询的日期范围。"""
    return (
        trading_settings.trading_calendar_start,
        trading_settings.trading_calendar_end,
    )


class AppBuilderFactory(Provider):
    """App Builder 层 DI Provider — 策略运行时装配服务注册。"""

    scope = Scope.APP

    @provide
    def node_registry(self) -> NodeRegistry:
        """提供固定 builtin descriptor manifest。"""
        return default_node_registry()

    @provide
    def node_pipeline_builder(
        self,
        node_registry: NodeRegistry,
    ) -> NodePipelineBuilder:
        """提供受约束 compiler 到现有 StrategyPipeline 的装配器。"""
        return NodePipelineBuilder(registry=node_registry)

    @provide
    def strategy_runtime_builder(
        self,
        catalog_service: StrategyCatalogService,
        node_registry: NodeRegistry,
        node_pipeline_builder: NodePipelineBuilder,
    ) -> StrategyRuntimeBuilder:
        """策略运行时构建器."""
        return StrategyRuntimeBuilder(
            catalog_service=catalog_service,
            node_registry=node_registry,
            node_pipeline_builder=node_pipeline_builder,
        )

    @provide
    def research_runtime_builder(
        self,
        node_registry: NodeRegistry,
        node_pipeline_builder: NodePipelineBuilder,
    ) -> ResearchRuntimeBuilder:
        """Explicit-version research runtime with no catalog writer dependency."""
        return ResearchRuntimeBuilder(
            node_registry=node_registry,
            node_pipeline_builder=node_pipeline_builder,
        )

    @provide
    def research_evidence_replay_runtime_builder(
        self,
        node_registry: NodeRegistry,
        node_pipeline_builder: NodePipelineBuilder,
    ) -> ResearchEvidenceReplayRuntimeBuilder:
        """Compile exact terminal candidate versions for immutable evidence replay."""
        return ResearchEvidenceReplayRuntimeBuilder(
            node_registry=node_registry,
            node_pipeline_builder=node_pipeline_builder,
        )

    @provide
    def published_baseline_runtime_builder(
        self,
        node_registry: NodeRegistry,
        node_pipeline_builder: NodePipelineBuilder,
    ) -> PublishedBaselineRuntimeBuilder:
        """Build exact published ETF baselines through the constrained compiler."""
        return PublishedBaselineRuntimeBuilder(
            node_registry=node_registry,
            node_pipeline_builder=node_pipeline_builder,
        )

    @provide
    def data_provider(
        self,
        market_service: MarketService,
        metadata_service: MetadataService,
        derived_query_service: DerivedQueryService,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
    ) -> ServiceBackedDataProvider:
        """服务层数据提供器(行级 lineage 来自 provider snapshots)."""
        return ServiceBackedDataProvider(
            market_service=market_service,
            metadata_service=metadata_service,
            derived_service=derived_query_service,
            snapshot_reader=snapshots,
            lifecycle_reader=lifecycle,
        )

    @provide
    def snapshot_read_service(
        self,
        snapshots: ProviderSnapshotReader,
        payloads: ProviderPayloadReader,
        lifecycle: PartitionLifecycleReader,
        settings: DataStoreSettings,
    ) -> SnapshotReadService:
        """Verify retained content through the existing source/completion ports."""
        return SnapshotReadService(
            snapshots,
            payloads,
            lifecycle,
            source_archive=SourceObservationArchive(
                settings.data_root / "source_observations"
            ),
        )

    @provide
    def backtest_runtime_builder(
        self,
        runtime_builder: StrategyRuntimeBuilder,
        metadata_service: MetadataService,
        artifacts: StrategyArtifactService,
        canonical_data: CanonicalDataService,
        evidence_layout: ArtifactFileLayout,
    ) -> BacktestRuntimeBuilder:
        """回测运行时构建器."""
        return BacktestRuntimeBuilder(
            strategy_runtime_builder=runtime_builder,
            metadata_service=metadata_service,
            artifact_service=artifacts,
            canonical_data=canonical_data,
            evidence_layout=evidence_layout,
        )

    @provide
    def default_paid_rights_snapshot_reader(self) -> PaidRightsSnapshotReader:
        """Keep native preparation available in containers without a Fuyao reader."""
        return lambda _cutoff: None

    @provide
    def prepare_canonical_history(
        self,
        metadata: MetadataService,
        snapshots: SnapshotReadService,
        canonical: CanonicalDataService,
        settings: DataSourceSettings,
        scratch: FreezeScratchLayout,
        implementation: ResearchExecutionSettings,
        paid_rights_reader: PaidRightsSnapshotReader,
    ) -> PrepareCanonicalHistory:
        """Explicit local publication; ordinary runs receive only the read catalog."""
        return PrepareCanonicalHistory(
            metadata,
            snapshots,
            canonical,
            settings,
            scratch,
            implementation,
            paid_rights_reader=paid_rights_reader,
        )

    advance_a_share_history = provide(AdvanceAShareHistory)
    publish_close_history = provide(PublishCloseHistory)
    prepare_index_weights = provide(PrepareIndexWeights)
    prepare_pledge_history = provide(PreparePledgeHistory)
    prepare_etf_listings = provide(PrepareETFListings)
    prepare_etf_nav = provide(PrepareEtfNav)
    prepare_financial_indicators = provide(PrepareFinancialIndicators)
    prepare_financial_statements = provide(PrepareFinancialStatements)
    prepare_historical_universe = provide(PrepareHistoricalUniverse)
    prepare_etf_chart_history = provide(PrepareEtfChartHistory)
    prepare_context_observations = provide(PrepareContextObservations)

    @provide
    def prepare_strategy_inputs(
        self,
        runtime_builder: StrategyRuntimeBuilder,
        canonical_data: CanonicalDataService,
        artifacts: StrategyArtifactService,
        snapshots: ProviderSnapshotReader,
    ) -> PrepareStrategyInputs:
        """策略切片构建器."""
        return PrepareStrategyInputs(
            resolve_runtime=runtime_builder.build_published_runtime,
            canonical_data=canonical_data,
            artifact_service=artifacts,
            snapshots=snapshots,
        )

    @provide
    def backtest_services(
        self,
        audit_service: ExecutionAuditService,
        artifact_service: StrategyArtifactService,
        run_service: StrategyRunLifecycleStore,
        evidence_layout: ArtifactFileLayout,
        checkpoint_writer: StrategyRunCheckpointWriterProtocol,
        lineage_recorder: DataLineageRecorder,
    ) -> BacktestServiceOptions:
        """The existing options type binds the shared persistence dependencies."""
        return BacktestServiceOptions(
            audit_service=audit_service,
            artifact_service=artifact_service,
            run_service=run_service,
            evidence_layout=evidence_layout,
            checkpoint_writer=checkpoint_writer,
            lineage_recorder=lineage_recorder,
        )

    @provide
    def strategy_service_factory(
        self,
        services: BacktestServiceOptions,
        runtime_builder: StrategyRuntimeBuilder,
        backtest_runtime_builder: BacktestRuntimeBuilder,
        canonical_data: CanonicalDataService,
    ) -> StrategyServiceFactory:
        """策略服务工厂."""
        return StrategyServiceFactory(
            services=services,
            runtime_builder=runtime_builder,
            backtest_runtime_builder=backtest_runtime_builder,
            canonical_data=canonical_data,
        )

    @provide
    def strategy_facade(
        self,
        factory: StrategyServiceFactory,
        slice_builder: PrepareStrategyInputs,
    ) -> StrategyFacade:
        """策略运行门面."""
        return StrategyFacade(factory=factory, slice_builder=slice_builder)
