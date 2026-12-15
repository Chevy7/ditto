"""Data 层 - Runtime Layer Provider (Data Layer v2)."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_platform.foundation import (
    FileLockManager,
    SQLiteClient,
    SQLiteMigration,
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
    """Runtime Layer Provider — 业务元数据库、血缘与文件锁基础设施."""

    scope = Scope.APP

    def __init__(self, *, read_only_metadata: bool = False) -> None:
        super().__init__()
        self._read_only_metadata = read_only_metadata

    @provide
    def sqlite_pool(self, settings: DataStoreSettings) -> Iterator[SQLitePool]:
        """业务控制面 SQLite 连接池（universe/strategy/features/research）."""
        db_path = settings.resolved_sqlite_path
        if self._read_only_metadata:
            pool = SQLitePool(str(db_path), read_only=True)
            try:
                pool.get_connection()
                yield pool
            finally:
                pool.close_all()
            return
        db_path.parent.mkdir(parents=True, exist_ok=True)
        schema_traversable = files("ditto_data.scripts") / "schema.sql"
        schema_path = Path(str(schema_traversable))
        metadata_migrations = (
            SQLiteMigration(
                version=1,
                name="metadata_baseline_v1",
                sql=schema_path.read_text(encoding="utf-8"),
            ),
        )
        pool = SQLitePool(
            str(db_path),
            schema_path=schema_path,
            migrations=metadata_migrations,
            validate_schema_shape=True,
            schema_drift_allowlist=frozenset({"strategy_run"}),
        )
        try:
            pool.init_schema()
            yield pool
        finally:
            pool.close_all()

    @provide
    def sqlite_client(self, sqlite_pool: SQLitePool) -> SQLiteClient:
        """SQLite 客户端."""
        return SQLiteClient(sqlite_pool)

    @provide
    def data_catalog_store(self, sqlite_client: SQLiteClient) -> SQLiteDataCatalog:
        """SQLite 数据目录存储."""
        return SQLiteDataCatalog(sqlite_client)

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
    def data_lineage_store(self, sqlite_client: SQLiteClient) -> SQLiteDataLineage:
        """SQLite 血缘存储."""
        return SQLiteDataLineage(sqlite_client)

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
        """文件锁管理器."""
        return FileLockManager(lock_dir=settings.data_root / "locks")

    @provide
    def source_accessor(self, sources: DataSources) -> SourceAccessor:
        """外部数据源统一访问门面."""
        return SourceAccessor(sources=sources)
