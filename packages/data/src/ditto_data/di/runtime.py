"""Data 层 - Runtime Layer Provider (ADR 0024, zero shadowed sqlite_pool)."""

from __future__ import annotations

from dishka import Provider, Scope, provide
from ditto_platform.foundation import (
    FileLockManager,
    LegacyCompatDatabase,
    SQLiteClient,
    SQLitePool,
)

from ditto_data.catalog.contracts import DataCatalogReader, DataCatalogWriter
from ditto_data.catalog.sqlite_store import SQLiteDataCatalog
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.lineage import DataLineageReader, DataLineageRecorder
from ditto_data.lineage.sqlite_store import SQLiteDataLineage
from ditto_data.services.source_accessor import SourceAccessor
from ditto_data.sources.source import DataSources

__all__ = ["RuntimeProvider"]


class RuntimeProvider(Provider):
    """Runtime Layer Provider — 血缘、文件锁与数据源访问基础设施."""

    scope = Scope.APP

    @provide
    def sqlite_client(self, sqlite_pool: SQLitePool) -> SQLiteClient:
        """SQLite 客户端（绑定组合根提供的 ``workstation.sqlite`` 池）."""
        return SQLiteClient(sqlite_pool)

    @provide
    def data_catalog_store(self, legacy_db: LegacyCompatDatabase) -> SQLiteDataCatalog:
        """Legacy SQLite data catalog store isolated from ``workstation.sqlite``."""
        return SQLiteDataCatalog(SQLiteClient(legacy_db.pool))

    @provide
    def data_catalog_writer(
        self, data_catalog_store: SQLiteDataCatalog
    ) -> DataCatalogWriter:
        """DataCatalog 写入端口."""
        return data_catalog_store

    @provide
    def data_catalog_reader(
        self, data_catalog_store: SQLiteDataCatalog
    ) -> DataCatalogReader:
        """DataCatalog 读取端口."""
        return data_catalog_store

    @provide
    def data_lineage_store(self, legacy_db: LegacyCompatDatabase) -> SQLiteDataLineage:
        """Legacy SQLite lineage store isolated from ``workstation.sqlite``."""
        return SQLiteDataLineage(SQLiteClient(legacy_db.pool))

    @provide
    def data_lineage_recorder(
        self, data_lineage_store: SQLiteDataLineage
    ) -> DataLineageRecorder:
        """DataLineage 记录端口."""
        return data_lineage_store

    @provide
    def data_lineage_reader(
        self, data_lineage_store: SQLiteDataLineage
    ) -> DataLineageReader:
        """DataLineage 查询端口."""
        return data_lineage_store

    @provide
    def file_lock_manager(self, settings: DataStoreSettings) -> FileLockManager:
        """文件锁管理器（统一落 ``<state_root>/runtime/locks``）."""
        return FileLockManager(lock_dir=settings.resolved_locks_dir)

    @provide
    def source_accessor(self, sources: DataSources) -> SourceAccessor:
        """外部数据源统一访问门面."""
        return SourceAccessor(sources=sources)
