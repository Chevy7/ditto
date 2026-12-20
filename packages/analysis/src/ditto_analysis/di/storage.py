"""Analysis storage DI Provider — 研究 SQLite 存储装配."""

from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_platform.foundation import SQLiteClient, WorkstationDatabase

from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_analysis.storage.sqlite.research import (
    SQLiteAccountPeriodReviewStore,
    SQLiteNextDayPlanStore,
    SQLiteResearchCatalogReader,
    SQLiteResearchCatalogWriter,
    SQLiteResearchJudgmentStore,
)
from ditto_analysis.storage.sqlite.research.export import sqlite_dataset_bytes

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
    def research_catalog_service(
        self,
        research_catalog_reader: SQLiteResearchCatalogReader,
        research_catalog_writer: SQLiteResearchCatalogWriter,
    ) -> ResearchCatalogService:
        """Research 控制面元数据服务."""
        return ResearchCatalogService(
            catalog_reader=research_catalog_reader,
            catalog_writer=research_catalog_writer,
        )

    @provide
    def research_artifact_service(
        self,
        data_root: Path,
    ) -> ResearchArtifactService:
        """Provide content-addressed research snapshot and dataset artifact file I/O."""
        return ResearchArtifactService(
            artifact_root=data_root,
            sqlite_export=sqlite_dataset_bytes,
        )
