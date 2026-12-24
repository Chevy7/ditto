"""Fixtures for derived service tests."""

from collections.abc import Generator

import pytest
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient


@pytest.fixture
def sqlite_memory_pool() -> Generator[SQLitePool]:
    """提供内存 SQLite 数据库池。

    每个测试函数使用独立的内存数据库，测试结束后自动清理。
    """
    from ditto_apps.registry.infra.workstation_storage import _LEGACY_PRE219_COMPAT_DDL

    pool = SQLitePool(":memory:")
    pool.get_connection().executescript(_LEGACY_PRE219_COMPAT_DDL)
    yield pool
    pool.close()


@pytest.fixture
def sqlite_client(sqlite_memory_pool: SQLitePool) -> SQLiteClient:
    """提供 SQLite 客户端，基于内存数据库。"""
    return SQLiteClient(sqlite_memory_pool)
