"""Builder 层 DI Provider — 策略运行时装配服务注册。"""

from __future__ import annotations

from dishka import Provider, Scope, provide
from ditto_data.lineage import DataLineageRecorder
from ditto_data.services.metadata_service import MetadataService
from ditto_execution.audit import ExecutionAuditService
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
from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.execution.prepare_strategy_inputs import (
    PrepareStrategyInputs,
)
from ditto_application.processes.execution.strategy_run_process import StrategyFacade
from ditto_application.settings import TradingSettings

__all__ = [
    "AppBuilderFactory",
    "get_trading_calendar_range",
]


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
    def backtest_runtime_builder(
        self,
        runtime_builder: StrategyRuntimeBuilder,
        metadata_service: MetadataService,
        artifacts: StrategyArtifactService,
        lake_market: LakeMarketReader,
        evidence_layout: ArtifactFileLayout,
    ) -> BacktestRuntimeBuilder:
        """回测运行时构建器."""
        return BacktestRuntimeBuilder(
            strategy_runtime_builder=runtime_builder,
            metadata_service=metadata_service,
            lake_market=lake_market,
            artifact_service=artifacts,
            evidence_layout=evidence_layout,
        )

    @provide
    def prepare_strategy_inputs(
        self,
        runtime_builder: StrategyRuntimeBuilder,
        lake_market: LakeMarketReader,
        artifacts: StrategyArtifactService,
        metadata_service: MetadataService,
    ) -> PrepareStrategyInputs:
        """策略切片构建器."""
        return PrepareStrategyInputs(
            resolve_runtime=runtime_builder.build_published_runtime,
            lake_market=lake_market,
            artifact_service=artifacts,
            metadata_service=metadata_service,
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
        lake_market: LakeMarketReader,
    ) -> StrategyServiceFactory:
        """策略服务工厂."""
        return StrategyServiceFactory(
            services=services,
            runtime_builder=runtime_builder,
            backtest_runtime_builder=backtest_runtime_builder,
            lake_market=lake_market,
        )

    @provide
    def strategy_facade(
        self,
        factory: StrategyServiceFactory,
        slice_builder: PrepareStrategyInputs,
    ) -> StrategyFacade:
        """策略运行门面."""
        return StrategyFacade(factory=factory, slice_builder=slice_builder)
