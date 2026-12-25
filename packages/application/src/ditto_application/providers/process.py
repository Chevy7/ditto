"""Process 层 DI Provider — 编排/持久化选项/质量服务注册。"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial

from dishka import Provider, Scope, alias, provide
from ditto_analysis.research.judgments import ResearchJudgmentStorePort
from ditto_analysis.research.plans import NextDayPlanStorePort
from ditto_analysis.research.reviews import AccountPeriodReviewStorePort
from ditto_data.quality import QualityEngine
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService
from ditto_execution.audit import ExecutionAuditService
from ditto_features.expression.compiler import ExpressionCompiler
from ditto_platform.foundation import logger
from ditto_platform.services import AlertManager
from ditto_strategy.runs.artifact_evidence import ArtifactFileLayout
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.services.strategy_run_service import (
    StrategyRunCheckpointWriterProtocol,
    StrategyRunLifecycleStore,
)
from ditto_strategy.specs.store import StrategySpecStorePort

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
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.markets.record_next_day_plan import RecordNextDayPlan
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

__all__ = ["AppProcessProvider"]


class AppProcessProvider(Provider):
    """App Process 层 DI Provider — 编排/回测持久化选项/质量服务注册。"""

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
        source=StrategySpecStorePort,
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
    def backtest_services(
        self,
        audit_service: ExecutionAuditService,
        artifact_service: StrategyArtifactService,
        run_service: StrategyRunLifecycleStore,
        evidence_layout: ArtifactFileLayout,
        checkpoint_writer: StrategyRunCheckpointWriterProtocol,
    ) -> BacktestServiceOptions:
        """Bind shared workstation persistence services for Track 2 backtests."""
        return BacktestServiceOptions(
            audit_service=audit_service,
            artifact_service=artifact_service,
            run_service=run_service,
            evidence_layout=evidence_layout,
            checkpoint_writer=checkpoint_writer,
            logger=logger,
        )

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
    def alert_channel_transport(
        self,
        alert_manager: AlertManager,
    ) -> AlertChannelTransport:
        """Adapt platform AlertManager to the Q11 TieredAlertService transport port."""
        return AlertManagerTransport(alert_manager)
