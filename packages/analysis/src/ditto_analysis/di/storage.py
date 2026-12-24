"""Analysis storage DI Provider — 研究 SQLite 存储装配."""

from dishka import Provider, Scope, alias, provide
from ditto_platform.foundation import SQLiteClient, WorkstationDatabase

from ditto_analysis.research.judgments import ResearchJudgmentStorePort
from ditto_analysis.research.plans import NextDayPlanStorePort
from ditto_analysis.research.reviews import AccountPeriodReviewStorePort
from ditto_analysis.storage.sqlite.research import (
    SQLiteAccountPeriodReviewStore,
    SQLiteNextDayPlanStore,
    SQLiteResearchCatalogReader,
    SQLiteResearchCatalogWriter,
    SQLiteResearchJudgmentStore,
    SqliteResearchWorkspaceStore,
)
from ditto_analysis.workspace.contracts import ResearchWorkspaceStorePort

__all__ = ["AnalysisStorageProvider"]


class AnalysisStorageProvider(Provider):
    """研究存储 Provider — SQLite catalog 读写与域服务."""

    scope = Scope.APP

    @provide
    def research_catalog_reader(
        self,
        sqlite_client: SQLiteClient,
    ) -> SQLiteResearchCatalogReader:
        """Research 控制面读取器."""
        return SQLiteResearchCatalogReader(sqlite_client)

    @provide
    def research_catalog_writer(
        self,
        sqlite_client: SQLiteClient,
    ) -> SQLiteResearchCatalogWriter:
        """Research 控制面写入器."""
        return SQLiteResearchCatalogWriter(sqlite_client)

    @provide
    def next_day_plan_store(
        self,
        workstation_db: WorkstationDatabase,
        sqlite_client: SQLiteClient,
    ) -> SQLiteNextDayPlanStore:
        """Provide append-only Next Day Plan persistence."""
        store = SQLiteNextDayPlanStore(sqlite_client)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def research_judgment_store(
        self,
        workstation_db: WorkstationDatabase,
        sqlite_client: SQLiteClient,
    ) -> SQLiteResearchJudgmentStore:
        """Provide append-only Research Judgment persistence."""
        store = SQLiteResearchJudgmentStore(sqlite_client)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def account_period_review_store(
        self,
        workstation_db: WorkstationDatabase,
        sqlite_client: SQLiteClient,
    ) -> SQLiteAccountPeriodReviewStore:
        """Provide append-only Account Period Review persistence."""
        store = SQLiteAccountPeriodReviewStore(sqlite_client)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def research_workspace_store(
        self,
        workstation_db: WorkstationDatabase,
        sqlite_client: SQLiteClient,
    ) -> ResearchWorkspaceStorePort:
        """Bind research drafts, hypotheses, evidence, notes & blind replay."""
        return SqliteResearchWorkspaceStore(
            sqlite_client,
            ensure_schema=not workstation_db.schema_initialized,
        )

    next_day_plan_store_port = alias(
        source=SQLiteNextDayPlanStore,
        provides=NextDayPlanStorePort,
    )
    research_judgment_store_port = alias(
        source=SQLiteResearchJudgmentStore,
        provides=ResearchJudgmentStorePort,
    )
    account_period_review_store_port = alias(
        source=SQLiteAccountPeriodReviewStore,
        provides=AccountPeriodReviewStorePort,
    )
