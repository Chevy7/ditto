"""Pytest configuration for integration tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def sqlite_pool(sqlite_schema_path: Path) -> Generator[Any]:
    """创建已初始化的内存 SQLite 连接池并在测试结束时关闭。"""
    from ditto_platform.foundation.db.sqlite_pool import SQLitePool

    pool = SQLitePool(":memory:", schema_path=sqlite_schema_path)
    try:
        pool.init_schema()
        yield pool
    finally:
        pool.close()


@pytest.fixture
def sqlite_pool_with_schema(sqlite_schema_path: Path, tmp_path: Path) -> Generator[Any]:
    """创建已初始化 schema 的 SQLite 连接池。

    使用临时文件数据库（而非内存数据库），更适合集成测试场景。
    每个测试函数获得独立的数据库文件，确保测试隔离。

    Args:
        sqlite_schema_path: Schema 文件路径（继承自 packages/data/tests/conftest.py）
        tmp_path: pytest 的临时目录 fixture

    Yields:
        SQLitePool: 已初始化表结构的连接池
    """
    from ditto_platform.foundation.db.sqlite_pool import SQLitePool

    db_path = tmp_path / "meta" / "hub.sqlite"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    pool = SQLitePool(str(db_path), schema_path=sqlite_schema_path)
    try:
        pool.init_schema()
        yield pool
    finally:
        pool.close()
