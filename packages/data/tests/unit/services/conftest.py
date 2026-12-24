"""SQLite fixtures scoped to data service unit tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from ditto_features.storage.sqlite.derived import DERIVED_COMPAT_DDL
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient


@pytest.fixture
def sqlite_memory_pool(sqlite_schema_path: Path) -> Generator[SQLitePool]:
    """提供内存 SQLite 数据库池（v8 baseline + temporary derived compat DDL）。"""
    pool = SQLitePool(":memory:", schema_path=sqlite_schema_path)
    try:
        pool.init_schema()
        with pool.get_connection() as conn:
            conn.executescript(DERIVED_COMPAT_DDL)
        yield pool
    finally:
        pool.close()


@pytest.fixture
def sqlite_client(sqlite_memory_pool: SQLitePool) -> SQLiteClient:
    """提供 SQLite 客户端，基于内存数据库。"""
    return SQLiteClient(sqlite_memory_pool)
