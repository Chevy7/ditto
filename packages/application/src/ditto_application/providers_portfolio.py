"""App Query 层 DI Provider — 组合/账本对比查询服务注册。"""

from __future__ import annotations

from dishka import Provider, Scope, provide
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_strategy.contracts import StrategyCatalogReader
from ditto_strategy.storage.sqlite.services.strategy_artifact_service import (
    StrategyArtifactService,
)

from ditto_application.lake_market import LakeMarketReader
from ditto_application.processes.risk.projection_types import (
    DailyDecisionV3ProjectionReader,
    NullDailyDecisionV3ProjectionReader,
)
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.history_comparison import GetHistoryComparisonQuery
from ditto_application.queries.model_history import GetModelHistoryQuery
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
from ditto_application.queries.portfolio_scenario import PreviewPortfolioScenarioQuery
from ditto_application.queries.strategy_signal_suggestions import (
    StrategySignalSuggestionQuery,
)

__all__ = ["AppPortfolioQueryProvider"]


class AppPortfolioQueryProvider(Provider):
    """App Query 层 DI Provider — 组合/账本对比查询服务注册。"""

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
    ) -> DailyDecisionV3ProjectionReader:
        """Fail closed until the apps composition root binds durable evidence."""
        return NullDailyDecisionV3ProjectionReader()
