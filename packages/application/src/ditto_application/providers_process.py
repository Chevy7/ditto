"""Process 层 DI Provider — 编排/物化/质量服务注册。"""

from __future__ import annotations

from functools import partial
from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.lineage import DataLineageRecorder
from ditto_data.quality import QualityEngine
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.services import (
    ArtifactPersistenceService,
    DerivedArtifactReader,
    DerivedCatalogService,
)
from ditto_platform.services import AlertManager
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.storage.sqlite.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)

from ditto_application.artifact_evidence import ArtifactFileLayout
from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.alerts import (
    AlertChannelTransport,
    AlertManagerTransport,
)
from ditto_application.processes.execution.backtest_audit import (
    BacktestReportRecovery,
    recover_backtest_report,
)
from ditto_application.processes.execution.factor_bridge import FactorBridge
from ditto_application.processes.execution.replay_process import ReplayProcess
from ditto_application.processes.execution.strategy_run_process import StrategyFacade
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
    MaterializationRuntimePorts,
    RuntimeDerivedInputProvider,
)
from ditto_application.processes.quality import (
    PriceCoverageAuditService,
    QualityBatchCoordinator,
    QualityCompletenessService,
    QualityPatrolService,
)
from ditto_application.processes.research_dataset import ResearchDatasetBuildProcess
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.queries.backtest_divergence import (
    BacktestDivergenceQueryService,
)
from ditto_application.queries.capital import CapitalQueryFacade
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.run import RunReadModel
from ditto_application.research_workspace_contracts import ResearchMathPort
from ditto_application.settings import ResearchExecutionSettings

__all__ = ["AppProcessProvider"]


class AppProcessProvider(Provider):
    """App Process 层 DI Provider — 编排/物化/质量服务注册。"""

    scope = Scope.APP

    @provide
    def research_dataset_build(
        self,
        lake_market: LakeMarketReader,
        research_catalog_service: ResearchCatalogService,
        artifact_reader: DerivedArtifactReader,
        research_artifact_service: ResearchArtifactService,
    ) -> ResearchDatasetBuildProcess:
        """研究数据集快照构建 facade."""
        return ResearchDatasetBuildProcess(
            lake_market=lake_market,
            research_catalog_service=research_catalog_service,
            artifact_reader=artifact_reader,
            research_artifact_service=research_artifact_service,
        )

    @provide
    def compile_cache_service(self) -> ExpressionCompiler:
        """进程内 LRU 表达式编译器与缓存服务."""
        return ExpressionCompiler()

    @provide
    def derived_input_provider(
        self,
        derived_catalog_service: DerivedCatalogService,
        lake_market: LakeMarketReader,
        settings: DataStoreSettings,
    ) -> RuntimeDerivedInputProvider:
        """Bind derived inputs to Lake v2 QueryClock reads."""
        return RuntimeDerivedInputProvider(
            lake_market=lake_market,
            catalog_service=derived_catalog_service,
            artifact_root=Path(settings.data_root),
        )

    @provide
    def derived_artifact_writer(
        self,
        settings: DataStoreSettings,
    ) -> ArtifactPersistenceService:
        """衍生数据 artifact 持久化服务."""
        return ArtifactPersistenceService(artifact_root=Path(settings.data_root))

    @provide
    def materialization_runtime_ports(
        self,
        derived_catalog_service: DerivedCatalogService,
        compile_cache_service: ExpressionCompiler,
        artifact_writer: ArtifactPersistenceService,
        derived_input_provider: RuntimeDerivedInputProvider,
        lineage_recorder: DataLineageRecorder,
        artifact_reader: DerivedArtifactReader,
        implementation: ResearchExecutionSettings,
    ) -> MaterializationRuntimePorts:
        """组装衍生物化编排器运行时 ports."""
        return MaterializationRuntimePorts(
            catalog_service=derived_catalog_service,
            compile_cache_service=compile_cache_service,
            artifact_writer=artifact_writer,
            input_provider=derived_input_provider,
            artifact_reader=artifact_reader,
            lineage_recorder=lineage_recorder,
            implementation=implementation,
        )

    @provide
    def derived_materialization_orchestrator(
        self,
        ports: MaterializationRuntimePorts,
    ) -> DerivedMaterializationOrchestrator:
        """衍生因子物化编排器."""
        return DerivedMaterializationOrchestrator(ports)

    @provide
    def quality_patrol_service(
        self,
        dq_engine: QualityEngine,
        market_facade: MarketQueryFacade,
        metadata_facade: MetadataQueryFacade,
        alert_manager: AlertManager,
        capital_facade: CapitalQueryFacade,
    ) -> QualityPatrolService:
        """质量巡检服务."""
        return QualityPatrolService(
            engine=dq_engine,
            market_facade=market_facade,
            metadata_facade=metadata_facade,
            alert_manager=alert_manager,
            capital_facade=capital_facade,
        )

    @provide
    def price_coverage_audit_service(
        self,
        market_service: MarketService,
        metadata_service: MetadataService,
        capital_store: CapitalStore,
    ) -> PriceCoverageAuditService:
        """价格与身份覆盖审计服务（#624；#625 扩展 moneyflow/fund_share 档位）."""
        return PriceCoverageAuditService(
            market=market_service,
            metadata=metadata_service,
            capital=capital_store,
        )

    @provide
    def quality_batch_coordinator(
        self,
        quality_patrol_service: QualityPatrolService,
        metadata_facade: MetadataQueryFacade,
        lake_market: LakeMarketReader,
        alert_manager: AlertManager,
    ) -> QualityBatchCoordinator:
        """Quality batch application coordinator."""
        return QualityBatchCoordinator(
            patrol=quality_patrol_service,
            metadata=metadata_facade,
            lake_market=lake_market,
            alert_manager=alert_manager,
        )

    @provide
    def quality_completeness_service(
        self,
        market_facade: MarketQueryFacade,
    ) -> QualityCompletenessService:
        """Market instrument completeness process."""
        return QualityCompletenessService(market=market_facade)

    @provide
    def backtest_report_recovery(
        self,
        evidence_layout: ArtifactFileLayout,
        artifact_service: StrategyArtifactService,
        runs: StrategyRunLifecycleStore,
    ) -> BacktestReportRecovery:
        """Bind recoverable completion to the shared strategy stores."""
        return partial(recover_backtest_report, evidence_layout, artifact_service, runs)

    @provide
    def replay_process(
        self,
        strategy_facade: StrategyFacade,
        artifact_service: StrategyArtifactService,
        run_model: RunReadModel,
        evidence_layout: ArtifactFileLayout,
    ) -> ReplayProcess:
        """回测重放流程."""
        return ReplayProcess(
            strategy_facade=strategy_facade,
            artifact_service=artifact_service,
            run_model=run_model,
            evidence_layout=evidence_layout,
        )

    @provide
    def factor_bridge(self) -> FactorBridge:
        """因子桥接服务."""
        return FactorBridge()

    @provide
    def alert_channel_transport(
        self,
        alert_manager: AlertManager,
    ) -> AlertChannelTransport:
        """Adapt platform AlertManager to the Q11 TieredAlertService transport port."""
        return AlertManagerTransport(alert_manager)

    @provide
    def backtest_divergence_query_service(
        self,
        backtest_query: BacktestQueryFacade,
        math_port: ResearchMathPort,
    ) -> BacktestDivergenceQueryService:
        """Provide two-run backtest first-divergence-day comparison query service."""
        return BacktestDivergenceQueryService(
            backtest_query=backtest_query,
            math_port=math_port,
        )
