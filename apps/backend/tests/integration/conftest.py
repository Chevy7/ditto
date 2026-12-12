"""Pytest configuration for integration tests.

这个文件为 tests/integration/ 目录下的测试提供隔离的环境与 session 级基础设施。
"""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def set_test_database_path(tmp_path: Path) -> Generator[None]:
    """为每个测试设置独立的数据库路径，支持并行测试.

    使用 SQLITE_PATH 和 DATA_ROOT 环境变量覆盖默认路径，
    使每个测试使用独立的临时数据库文件。
    """
    original_environment = os.environ.get("ENVIRONMENT")
    original_sqlite_path = os.environ.get("SQLITE_PATH")
    original_data_root = os.environ.get("DATA_ROOT")
    set_pytest_current_test = "PYTEST_CURRENT_TEST" not in os.environ

    # 确保 pytest 环境变量已设置（用于观察性系统）
    if set_pytest_current_test:
        os.environ["PYTEST_CURRENT_TEST"] = "test"

    # 强制使用 testing 配置，避免读取开发目录中的历史数据
    os.environ["ENVIRONMENT"] = "testing"

    # 设置测试专用的数据根目录和 SQLite 路径
    os.environ["DATA_ROOT"] = str(tmp_path)
    test_db_path = tmp_path / "metadata" / "metadata.sqlite"
    os.environ["SQLITE_PATH"] = str(test_db_path)

    # 确保目录存在
    test_db_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        yield
    finally:
        # 清理环境变量
        if set_pytest_current_test:
            os.environ.pop("PYTEST_CURRENT_TEST", None)

        if original_sqlite_path is None:
            os.environ.pop("SQLITE_PATH", None)
        else:
            os.environ["SQLITE_PATH"] = original_sqlite_path

        if original_data_root is None:
            os.environ.pop("DATA_ROOT", None)
        else:
            os.environ["DATA_ROOT"] = original_data_root

        if original_environment is None:
            os.environ.pop("ENVIRONMENT", None)
        else:
            os.environ["ENVIRONMENT"] = original_environment


@pytest.fixture(scope="session")
def prefect_test_session() -> Generator[None]:
    """Session 级别的 Prefect test harness。

    禁用 Prefect 控制台日志，避免测试结束时 Rich Console I/O 错误：
    - pytest 测试结束时关闭 stderr
    - 但 Prefect server.stop() 在 atexit 时记录日志
    - 导致 Rich Console 尝试写入已关闭的文件句柄
    """
    from prefect.testing.utilities import prefect_test_harness

    original_colors = os.environ.get("PREFECT_LOGGING_COLORS")
    original_level = os.environ.get("PREFECT_SERVER_LOGGING_LEVEL")

    # 禁用 Prefect 控制台日志，避免 Rich Console I/O 错误
    os.environ["PREFECT_LOGGING_COLORS"] = "False"
    os.environ["PREFECT_SERVER_LOGGING_LEVEL"] = "CRITICAL"

    try:
        with prefect_test_harness(server_startup_timeout=30):
            yield
    finally:
        if original_colors is None:
            os.environ.pop("PREFECT_LOGGING_COLORS", None)
        else:
            os.environ["PREFECT_LOGGING_COLORS"] = original_colors

        if original_level is None:
            os.environ.pop("PREFECT_SERVER_LOGGING_LEVEL", None)
        else:
            os.environ["PREFECT_SERVER_LOGGING_LEVEL"] = original_level


@pytest.fixture(scope="session", autouse=True)
def configure_observability_for_testing() -> Generator[None]:
    """配置观察性系统用于测试环境（禁用日志输出到 stdout）.

    解决 CliRunner I/O 错误：
    - 设置 pytest_running=True 跳过日志 handler 配置
    - 避免后台线程写入已关闭的 stdout

    参考: https://github.com/pallets/click/issues/2156
    """
    from ditto_apps.registry.infra.observability import register_app_metric_definitions
    from ditto_platform.foundation import (
        Environment,
        ObservabilityConfig,
        init,
        reset_for_testing,
    )

    reset_for_testing()
    try:
        register_app_metric_definitions()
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
