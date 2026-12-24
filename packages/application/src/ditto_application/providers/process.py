"""Process 层 DI Provider — 编排/物化/质量服务注册。"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from dishka import Provider, Scope, alias, provide
from ditto_analysis.research.judgments import ResearchJudgmentStorePort
from ditto_analysis.research.plans import NextDayPlanStorePort
from ditto_analysis.research.reviews import AccountPeriodReviewStorePort
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.lineage import DataLineageRecorder
from ditto_data.quality import QualityEngine
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_features.services import (
    ArtifactPersistenceService,
    DerivedArtifactReader,
    DerivedCatalogService,
)
from ditto_platform.services import AlertManager
from ditto_strategy.runs.artifact_evidence import ArtifactFileLayout
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)

from ditto_application.config.settings import ResearchExecutionSettings
from ditto_application.contracts.account_review import (
    AccountPeriodReviewReader,
    AccountPeriodReviewRecorder,
)
from ditto_application.contracts.next_day_plan import NextDayPlanRecorder
from ditto_application.contracts.research_judgment import (
    ResearchJudgmentReader,
    ResearchJudgmentRecorder,
)
from ditto_application.processes.alerts import (
    AlertChannelTransport,
    AlertManagerTransport,
)
from ditto_application.processes.execution.backtest_audit import (
    BacktestReportRecovery,
    recover_backtest_report,
)
from ditto_application.processes.execution.factor_bridge import FactorBridge
from ditto_application.processes.markets.record_next_day_plan import RecordNextDayPlan
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
    MaterializationRuntimePorts,
    RuntimeDerivedInputProvider,
)
from ditto_application.processes.portfolio.record_account_review import (
    RecordAccountPeriodReview,
)
from ditto_application.processes.quality import (
    PriceCoverageAuditService,
    QualityBatchCoordinator,
    QualityCompletenessService,
    QualityPatrolService,
)
from ditto_application.processes.research.record_research_judgment import (
    JudgmentStrategyVersionReader,
    RecordResearchJudgment,
)
from ditto_application.queries.capital import CapitalQueryFacade
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.strategy import StrategyQueryFacade

__all__ = ["AppProcessProvider"]


class AppProcessProvider(Provider):
    """App Process 层 DI Provider — 编排/物化/质量服务注册。"""

    scope = Scope.APP

    account_period_review_recorder = alias(
        source=AccountPeriodReviewStorePort,
        provides=AccountPeriodReviewRecorder,
    )
    next_day_plan_recorder = alias(
        source=NextDayPlanStorePort,
        provides=NextDayPlanRecorder,
    )
    research_judgment_recorder = alias(
        source=ResearchJudgmentStorePort,
        provides=ResearchJudgmentRecorder,
    )
    judgment_strategy_version_reader = alias(
        source=StrategyQueryFacade,
        provides=JudgmentStrategyVersionReader,
    )

    @provide
    def record_account_period_review(
        self,
        recorder: AccountPeriodReviewRecorder,
        judgment_reader: ResearchJudgmentReader,
    ) -> RecordAccountPeriodReview:
        """Provide the review recording process with the server wall clock."""
        return RecordAccountPeriodReview(
            recorder=recorder,
            clock=lambda: datetime.now(UTC),
            judgment_reader=judgment_reader,
        )

    @provide
    def record_next_day_plan(
        self,
        recorder: NextDayPlanRecorder,
        judgment_reader: ResearchJudgmentReader,
        review_reader: AccountPeriodReviewReader,
    ) -> RecordNextDayPlan:
        """Provide the plan recording process with the server wall clock."""
        return RecordNextDayPlan(
            recorder=recorder,
            clock=lambda: datetime.now(UTC),
            judgment_reader=judgment_reader,
            review_reader=review_reader,
        )

    @provide
    def record_research_judgment(
        self,
        recorder: ResearchJudgmentRecorder,
        strategy_version_reader: JudgmentStrategyVersionReader,
    ) -> RecordResearchJudgment:
        """Provide the judgment recording process with the server wall clock."""
        return RecordResearchJudgment(
            recorder=recorder,
            clock=lambda: datetime.now(UTC),
            strategy_version_reader=strategy_version_reader,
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
