"""Data 层 - Runtime Layer Provider (Data Layer v2)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from importlib.resources import files
from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_platform.foundation import (
    FileLockManager,
    SQLiteClient,
    SQLiteMigration,
    SQLitePool,
    split_sql_statements,
)

from ditto_data.catalog.contracts import DataCatalogReader, DataCatalogWriter
from ditto_data.catalog.sqlite_store import SQLiteDataCatalog
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.lineage import DataLineageReader, DataLineageRecorder
from ditto_data.lineage.sqlite_store import SQLiteDataLineage
from ditto_data.services.source_accessor import SourceAccessor
from ditto_data.sources.source import DataSources

__all__ = ["RuntimeProvider", "metadata_sqlite_migrations"]

_LEGACY_STRATEGY_RUN_COLUMNS: tuple[tuple[str, str], ...] = (
    ("parent_run_id", "TEXT NOT NULL DEFAULT ''"),
    ("progress_pct", "REAL NOT NULL DEFAULT 0.0"),
    ("current_step", "TEXT NOT NULL DEFAULT ''"),
    ("completed_days", "INTEGER NOT NULL DEFAULT 0"),
    ("total_days", "INTEGER NOT NULL DEFAULT 0"),
    ("config_json", "TEXT NOT NULL DEFAULT ''"),
)

_LEGACY_STRATEGY_RUN_CHECKPOINT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("account_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("account_state_hash", "TEXT NOT NULL DEFAULT ''"),
    ("settlement_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("settlement_state_hash", "TEXT NOT NULL DEFAULT ''"),
    ("runtime_state_json", "TEXT NOT NULL DEFAULT ''"),
    ("runtime_state_hash", "TEXT NOT NULL DEFAULT ''"),
)


def _backfill_table_columns(
    conn: sqlite3.Connection,
    table: str,
    columns: tuple[tuple[str, str], ...],
) -> None:
    existing = {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}
    for col_name, col_def in columns:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def metadata_sqlite_migrations(schema_path: Path) -> tuple[SQLiteMigration, ...]:
    """Build ordered migrations for ``metadata.sqlite`` including v0 column backfill."""
    schema_sql = schema_path.read_text(encoding="utf-8")

    def _apply_metadata_v1(conn: sqlite3.Connection) -> None:
        for statement in split_sql_statements(schema_sql):
            conn.execute(statement)
        _backfill_table_columns(conn, "strategy_run", _LEGACY_STRATEGY_RUN_COLUMNS)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_strategy_run_parent_run_id "
            "ON strategy_run(parent_run_id)"
        )
        _backfill_table_columns(
            conn,
            "strategy_run_checkpoint",
            _LEGACY_STRATEGY_RUN_CHECKPOINT_COLUMNS,
        )

    return (
        SQLiteMigration(
            version=1,
            name="metadata_baseline_v1",
            apply=_apply_metadata_v1,
        ),
    )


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
        metadata_migrations = metadata_sqlite_migrations(schema_path)
        pool = SQLitePool(
            str(db_path),
            schema_path=schema_path,
            migrations=metadata_migrations,
            validate_schema_shape=True,
            schema_drift_allowlist=frozenset(
                {"strategy_run", "strategy_run_checkpoint"}
            ),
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
