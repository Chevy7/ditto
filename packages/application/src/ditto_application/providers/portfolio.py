"""App Query 层 DI Provider — 组合/账本对比与复盘驾驶舱服务注册。"""

from __future__ import annotations

from datetime import UTC, date, datetime

from dishka import Provider, Scope, provide
from ditto_analysis.research.judgments import ResearchJudgmentStorePort
from ditto_analysis.research.plans import NextDayPlanStorePort
from ditto_analysis.research.reviews import AccountPeriodReviewStorePort
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market import LakeMarketReader
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_execution.signal_vetoes import SignalVetoStorePort
from ditto_features.panel.pipeline import FactorLabService
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_strategy.contracts import StrategyCatalogReader
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.specs.store import (
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)

from ditto_application.contracts.account_review import (
    AccountPeriodReviewReader,
    AccountPeriodReviewRecorder,
)
from ditto_application.contracts.intraday_tca import (
    IntradayTcaLoaderPort,
    IsolatedTrack2Snapshot,
)
from ditto_application.contracts.next_day_plan import (
    NextDayPlanReader,
    NextDayPlanRecorder,
)
from ditto_application.contracts.research_judgment import (
    ResearchJudgmentReader,
    ResearchJudgmentRecorder,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.markets.record_next_day_plan import (
    RecordNextDayPlan,
)
from ditto_application.processes.portfolio.record_account_review import (
    RecordAccountPeriodReview,
)
from ditto_application.processes.research.record_research_judgment import (
    JudgmentStrategyVersionReader,
    RecordResearchJudgment,
)
from ditto_application.processes.risk.projection_types import (
    DailyDecisionProjectionReader,
    NullDailyDecisionProjectionReader,
)
from ditto_application.processes.strategy.track2_runner import (
    Track2IsolatedSnapshotRequest,
    run_strategy_v3_track2_isolated_snapshot,
)
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.account_reviews import (
    AccountPeriodReviewQueryService,
)
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.queries.dividend_actions import (
    AccountTrustQueryService,
)
from ditto_application.queries.history_comparison import GetHistoryComparisonQuery
from ditto_application.queries.live_backtest_drift import (
    DriftBacktestBackends,
    LiveBacktestDriftQueryService,
)
from ditto_application.queries.model_history import GetModelHistoryQuery
from ditto_application.queries.next_day_plans import NextDayPlanQueryService
from ditto_application.queries.portfolio_comparison import (
    GetPortfolioComparisonQuery,
    PortfolioComparisonSourcePort,
)
from ditto_application.queries.portfolio_comparison_source import (
    LivePortfolioComparisonSource,
)
from ditto_application.queries.portfolio_history import (
    GetManualHistoryQuery,
    GetPaperHistoryQuery,
)
from ditto_application.queries.portfolio_risk import (
    PortfolioRiskOverviewQueryService,
)
from ditto_application.queries.portfolio_scenario import PreviewPortfolioScenarioQuery
from ditto_application.queries.research_judgments import (
    ResearchJudgmentQueryService,
)
from ditto_application.queries.review_cockpit import (
    ReviewCockpitQueryService,
    ReviewCockpitReaders,
)
from ditto_application.queries.review_markdown_export import (
    ReviewMarkdownExportQueryService,
)
from ditto_application.queries.strategy import StrategyQueryFacade
from ditto_application.queries.strategy_signal_suggestions import (
    StrategySignalSuggestionQuery,
)

__all__ = ["AppPortfolioQueryProvider"]


class AppPortfolioQueryProvider(Provider):
    """App Query 层 DI Provider — 组合/账本对比与复盘驾驶舱服务注册。"""

    scope = Scope.APP

    @provide
    def strategy_signal_suggestion_query(
        self,
        sessions: PaperSessionStorePort,
        catalog: StrategyCatalogReader,
        artifacts: StrategyArtifactService,
    ) -> StrategySignalSuggestionQuery:
        """Replay one bound strategy version's signals as order suggestions."""
        return StrategySignalSuggestionQuery(
            sessions=sessions,
            catalog=catalog,
            artifacts=artifacts,
        )

    @provide
    def portfolio_comparison_source(
        self,
        artifact_reader: StrategyArtifactService,
        account_query: AccountLedgerQuery,
        paper_store: PaperSessionStorePort,
        lake_market: LakeMarketReader,
    ) -> PortfolioComparisonSourcePort:
        """Bind comparison facts to exact packages, ledgers, sessions, and PIT bars."""
        return LivePortfolioComparisonSource(
            artifact_reader=artifact_reader,
            account_query=account_query,
            paper_store=paper_store,
            lake_market=lake_market,
        )

    @provide
    def portfolio_comparison_query(
        self,
        source: PortfolioComparisonSourcePort,
    ) -> GetPortfolioComparisonQuery:
        """Expose the application-owned unified comparison read model."""
        return GetPortfolioComparisonQuery(source=source)

    @provide
    def portfolio_scenario_preview_query(
        self,
        comparison: GetPortfolioComparisonQuery,
    ) -> PreviewPortfolioScenarioQuery:
        """Expose deterministic read-only scenario previews."""
        return PreviewPortfolioScenarioQuery(comparison=comparison)

    @provide
    def manual_history_query(
        self,
        journal: AccountEventJournalPort,
        lake_market: LakeMarketReader,
    ) -> GetManualHistoryQuery:
        """Replay one MANUAL ledger revision into flow-adjusted returns."""
        return GetManualHistoryQuery(
            journal=journal,
            lake_market=lake_market,
        )

    @provide
    def paper_history_query(
        self,
        journal: AccountEventJournalPort,
        paper_store: PaperSessionStorePort,
        lake_market: LakeMarketReader,
    ) -> GetPaperHistoryQuery:
        """Replay one session-bound PAPER ledger revision into returns."""
        return GetPaperHistoryQuery(
            journal=journal,
            session_store=paper_store,
            lake_market=lake_market,
        )

    @provide
    def model_history_query(
        self,
        artifact_reader: StrategyArtifactService,
        lake_market: LakeMarketReader,
    ) -> GetModelHistoryQuery:
        """Replay saved strategy targets into a cost-free return series."""
        return GetModelHistoryQuery(
            artifact_reader=artifact_reader,
            lake_market=lake_market,
        )

    @provide
    def history_comparison_query(
        self,
        manual_history: GetManualHistoryQuery,
        paper_history: GetPaperHistoryQuery,
        model_history: GetModelHistoryQuery,
        journal: AccountEventJournalPort,
        lake_market: LakeMarketReader,
    ) -> GetHistoryComparisonQuery:
        """Compose the three leg replays into one common-window comparison."""
        return GetHistoryComparisonQuery(
            manual_query=manual_history,
            paper_query=paper_history,
            model_query=model_history,
            journal=journal,
            lake_market=lake_market,
        )

    @provide
    def daily_decision_v3_projection_reader(
        self,
    ) -> DailyDecisionProjectionReader:
        """Fail closed until the apps composition root binds durable evidence."""
        return NullDailyDecisionProjectionReader()

    @provide
    def account_period_review_recorder(
        self, store: AccountPeriodReviewStorePort
    ) -> AccountPeriodReviewRecorder:
        """Bind append-only review persistence to the application write port."""
        return store

    @provide
    def account_period_review_reader(
        self, store: AccountPeriodReviewStorePort
    ) -> AccountPeriodReviewReader:
        """Bind exact review reads to the application read port."""
        return store

    @provide
    def account_period_review_query(
        self, reader: AccountPeriodReviewReader
    ) -> AccountPeriodReviewQueryService:
        """Provide exact persisted-review reads for the portfolio routes."""
        return AccountPeriodReviewQueryService(reader)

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
    def next_day_plan_recorder(
        self, store: NextDayPlanStorePort
    ) -> NextDayPlanRecorder:
        """Bind append-only plan persistence to the application write port."""
        return store

    @provide
    def next_day_plan_reader(self, store: NextDayPlanStorePort) -> NextDayPlanReader:
        """Bind exact plan reads to the application read port."""
        return store

    @provide
    def next_day_plan_query(self, reader: NextDayPlanReader) -> NextDayPlanQueryService:
        """Provide exact persisted-plan reads for the market routes."""
        return NextDayPlanQueryService(reader)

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
    def research_judgment_recorder(
        self, store: ResearchJudgmentStorePort
    ) -> ResearchJudgmentRecorder:
        """Bind append-only judgment persistence to the application write port."""
        return store

    @provide
    def research_judgment_reader(
        self, store: ResearchJudgmentStorePort
    ) -> ResearchJudgmentReader:
        """Bind exact judgment reads to the application read port."""
        return store

    @provide
    def research_judgment_query(
        self, reader: ResearchJudgmentReader
    ) -> ResearchJudgmentQueryService:
        """Provide exact persisted-judgment reads for the research routes."""
        return ResearchJudgmentQueryService(reader)

    @provide
    def judgment_strategy_version_reader(
        self, strategy_query: StrategyQueryFacade
    ) -> JudgmentStrategyVersionReader:
        """Satisfy the process read port from the strategy query facade."""
        return strategy_query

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
    def review_cockpit_readers(
        self,
        plan_reader: NextDayPlanReader,
        review_reader: AccountPeriodReviewReader,
        veto_store: SignalVetoStorePort,
    ) -> ReviewCockpitReaders:
        """Provide bundled plan, review, and veto readers for Review Cockpit."""
        return ReviewCockpitReaders(
            plan_reader=plan_reader,
            review_reader=review_reader,
            veto_store=veto_store,
        )

    @provide
    def review_cockpit_query_service(
        self,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        signal_store: SQLiteEodSignalStore,
        strategy_store: SQLiteStrategySpecStore,
        readers: ReviewCockpitReaders,
    ) -> ReviewCockpitQueryService:
        """Provide quantitative x PA/ICT/Wyckoff Review Cockpit query service."""
        return ReviewCockpitQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=lake_query.reference_store,
            signal_store=signal_store,
            strategy_store=strategy_store,
            readers=readers,
        )

    @provide
    def drift_backtest_backends(
        self,
        strategy_store: SQLiteStrategySpecStore,
        lake_market: LakeMarketReader,
        dual_speed: DualSpeedBacktestService,
        backtest_query: BacktestQueryFacade,
        signal_store: SQLiteEodSignalStore,
    ) -> DriftBacktestBackends:
        """Provide isolated Track 2 and persisted run backends for drift checks."""

        def _run_isolated_track2(
            strategy_id: str,
            start_date: date,
            end_date: date,
            initial_cash: float,
            *,
            version: int | None = None,
            spec_hash: str | None = None,
        ) -> IsolatedTrack2Snapshot:
            return run_strategy_v3_track2_isolated_snapshot(
                Track2IsolatedSnapshotRequest(
                    strategy_id=strategy_id,
                    start_date=start_date,
                    end_date=end_date,
                    initial_cash=initial_cash,
                    version=version,
                    spec_hash=spec_hash,
                ),
                strategy_store=strategy_store,
                lake_market=lake_market,
                dual_speed=dual_speed,
            )

        return DriftBacktestBackends(
            isolated_track2_runner=_run_isolated_track2,
            backtest_query=backtest_query,
            signal_store=signal_store,
        )

    @provide
    def live_backtest_drift_query_service(
        self,
        journal: AccountEventJournalPort,
        paper_store: PaperSessionStorePort,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
        strategy_store: SQLiteStrategySpecStore,
        backends: DriftBacktestBackends,
    ) -> LiveBacktestDriftQueryService:
        """Provide Live/Paper vs Backtest daily drift reconciliation service."""
        return LiveBacktestDriftQueryService(
            journal=journal,
            paper_store=paper_store,
            lake_query=lake_query,
            catalog_store=catalog_store,
            strategy_store=strategy_store,
            backends=backends,
        )

    @provide
    def default_intraday_tca_loader(self) -> IntradayTcaLoaderPort | None:
        """Default optional intraday TCA loader (overridden by intraday provider)."""
        return None

    @provide
    def review_markdown_export_query_service(
        self,
        cockpit_query: ReviewCockpitQueryService,
        drift_query: LiveBacktestDriftQueryService,
        intraday_tca_loader: IntradayTcaLoaderPort | None,
    ) -> ReviewMarkdownExportQueryService:
        """Provide periodic Markdown review export orchestration facade."""
        return ReviewMarkdownExportQueryService(
            cockpit_query=cockpit_query,
            drift_query=drift_query,
            intraday_tca_loader=intraday_tca_loader,
        )

    @provide
    def account_trust_query_service(
        self,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
    ) -> AccountTrustQueryService:
        """Provide Stage S5B Manual pending CA/tax & dual-return trust query service."""
        return AccountTrustQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=lake_query.reference_store,
        )

    @provide
    def portfolio_risk_overview_query_service(
        self,
        journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        strategy_store: SQLiteStrategySpecStore,
        factor_lab: FactorLabService,
    ) -> PortfolioRiskOverviewQueryService:
        """Provide live portfolio concentration & active factor IC health service."""
        return PortfolioRiskOverviewQueryService(
            journal=journal,
            lake_query=lake_query,
            reference_store=lake_query.reference_store,
            strategy_store=strategy_store,
            factor_lab=factor_lab,
        )
