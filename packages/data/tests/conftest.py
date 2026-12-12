"""Pytest configuration for Data tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def init_observability() -> Generator[None]:
    """Initialize observability in testing mode, restored after each test.

    The teardown reset keeps shared-process entries (full tree, CI shards)
    from leaking an initialized global registry into other owners' tests,
    matching what each owner sees in its own entry (#330 B1).
    """
    from ditto_data.observability.metrics import register_metrics
    from ditto_platform.foundation import (
        Environment,
        ObservabilityConfig,
        init,
        reset_for_testing,
    )

    reset_for_testing()
    try:
        register_metrics()
        config = ObservabilityConfig(
            environment=Environment.TESTING,
            pytest_running=True,
            assertions_enabled=False,
            verbose_logging=False,
            tracing_enabled=False,
            metrics_enabled=False,
        )
        init(config, force=True)
        yield
    finally:
        reset_for_testing()


@pytest.fixture(scope="session")
def sqlite_schema_path() -> Path:
    """
    获取数据库 schema 文件路径。

    Session 级别 fixture，在整个测试会话中只计算一次。

    Returns:
        Path: 指向 schema.sql 文件的路径
    """
    schema_file = (
        Path(__file__).parent.parent / "src" / "ditto_data" / "scripts" / "schema.sql"
    )
    if not schema_file.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_file}")
    return schema_file


@pytest.fixture
def sqlite_pool(sqlite_schema_path: Path) -> Generator[Any]:
    """
    创建已初始化的 SQLite 连接池并在测试结束时关闭。

    每个测试函数使用独立的内存数据库，确保测试隔离。

    Args:
        sqlite_schema_path: Schema 文件路径（从 session fixture 注入）

    Yields:
        SQLitePool: 已初始化表结构的连接池
    """
    from ditto_platform.foundation import SQLitePool

    pool = SQLitePool(":memory:", schema_path=sqlite_schema_path)
    try:
        pool.init_schema()
        yield pool
    finally:
        pool.close()


@pytest.fixture
def sqlite_client(sqlite_pool: Any) -> Any:
    """
    创建 SQLite 客户端。

    Args:
        sqlite_pool: 已初始化的连接池

    Returns:
        SQLiteClient: SQL 执行客户端
    """
    from ditto_platform.foundation import SQLiteClient

    return SQLiteClient(sqlite_pool)


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """可控的时间 fixture，通过 monkeypatch 替换时间函数.

    使 time.sleep 立即完成，time.time 按预期前进，提高测试速度和确定性。
    """
    current_time = [0.0]

    def fake_sleep(seconds: float) -> None:
        current_time[0] += seconds

    def fake_time_func() -> float:
        return current_time[0]

    monkeypatch.setattr("time.sleep", fake_sleep)
    monkeypatch.setattr("time.time", fake_time_func)


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    """
    Create temporary data root directory for testing.

    Args:
        tmp_path: pytest's temporary path fixture

    Returns:
        Path: temporary data directory
    """
    return tmp_path / "data"
