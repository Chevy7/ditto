"""Data 层 - Runtime Layer Provider (ADR 0024, zero shadowed sqlite_pool)."""

from __future__ import annotations

from dishka import Provider, Scope, provide
from ditto_platform.foundation import (
    FileLockManager,
    SQLiteClient,
    SQLitePool,
)

from ditto_data.config.data_store import DataStoreSettings
from ditto_data.services.source_accessor import SourceAccessor
from ditto_data.sources.source import DataSources

__all__ = ["RuntimeProvider"]


class RuntimeProvider(Provider):
    """Runtime Layer Provider — 文件锁与数据源访问基础设施."""

    scope = Scope.APP

    @provide
    def sqlite_client(self, sqlite_pool: SQLitePool) -> SQLiteClient:
        """SQLite 客户端（绑定组合根提供的 ``workstation.sqlite`` 池）."""
        return SQLiteClient(sqlite_pool)

    @provide
    def file_lock_manager(self, settings: DataStoreSettings) -> FileLockManager:
        """文件锁管理器（统一落 ``<state_root>/runtime/locks``）."""
        return FileLockManager(lock_dir=settings.resolved_locks_dir)

    @provide
    def source_accessor(self, sources: DataSources) -> SourceAccessor:
        """外部数据源统一访问门面."""
        return SourceAccessor(sources=sources)
