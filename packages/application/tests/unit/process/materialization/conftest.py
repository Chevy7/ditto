"""Fixtures for derived service tests."""

from collections.abc import Generator

import pytest
from ditto_features.storage.sqlite.derived import DERIVED_COMPAT_DDL
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient


@pytest.fixture
def sqlite_memory_pool() -> Generator[SQLitePool]:
    """提供内存 SQLite 数据库池。

    每个测试函数使用独立的内存数据库，测试结束后自动清理。
    """
    pool = SQLitePool(":memory:")
    pool.get_connection().executescript(DERIVED_COMPAT_DDL)
    yield pool
    pool.close()


@pytest.fixture
def sqlite_client(sqlite_memory_pool: SQLitePool) -> SQLiteClient:
    """提供 SQLite 客户端，基于内存数据库。"""
    return SQLiteClient(sqlite_memory_pool)
