"""Pytest configuration for integration tests.

这个文件为 tests/integration/ 目录下的测试提供隔离的环境与 session 级基础设施。
"""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def set_test_database_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """为每个测试设置独立的数据库路径，支持并行测试.

    使用 monkeypatch 设置 SQLITE_PATH 和 DITTO_STATE_ROOT 环境变量，
    确保与测试体内的 monkeypatch 严格按 LIFO 顺序回滚，不向后续测试泄漏环境变量；
    同时清除外层 DATA_ROOT/DITTO_DATA_ROOT，避免把 data_root 与单测覆盖的
    DITTO_STATE_ROOT 意外拆离。
    """
    # 确保 pytest 环境变量已设置（用于观察性系统）
    if "PYTEST_CURRENT_TEST" not in os.environ:
        monkeypatch.setenv("PYTEST_CURRENT_TEST", "test")

    # 强制使用 testing 配置，避免读取开发目录中的历史数据
    monkeypatch.setenv("ENVIRONMENT", "testing")

    # 设置测试专用的状态根目录和 SQLite 路径；清除外层 DATA_ROOT 覆盖
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path))
    monkeypatch.delenv("DATA_ROOT", raising=False)
    monkeypatch.delenv("DITTO_DATA_ROOT", raising=False)
    test_db_path = tmp_path / "metadata" / "metadata.sqlite"
    monkeypatch.setenv("SQLITE_PATH", str(test_db_path))

    # 确保目录存在
    test_db_path.parent.mkdir(parents=True, exist_ok=True)


@pytest.fixture(scope="session", autouse=True)
def configure_observability_for_testing() -> Generator[None]:
    """配置观察性系统用于测试环境（禁用日志输出到 stdout）.

    解决 CliRunner I/O 错误：
    - 设置 pytest_running=True 跳过日志 handler 配置
    - 避免后台线程写入已关闭的 stdout

    参考: https://github.com/pallets/click/issues/2156
    """
    from ditto_platform.foundation.config.environment import Environment
    from ditto_platform.foundation.observability import (
        ObservabilityConfig,
        init,
        reset_for_testing,
    )

    reset_for_testing()
    try:
        config = ObservabilityConfig(
            environment=Environment.TESTING,
            pytest_running=True,  # 关键：跳过 stdout handler 配置
        )
        init(config, force=True)
        yield
    finally:
        reset_for_testing()


# 集成目录的 serial 由根 layering 规则赋予（tests/integration ⇒ integration+serial）；
# conftest 里的 pytestmark 从不生效，曾经的声明是 no-op（#330 B1）。
