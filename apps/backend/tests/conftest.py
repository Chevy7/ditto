"""pytest配置文件."""

from __future__ import annotations

import logging
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def test_settings(tmp_path: Path) -> Any:
    """测试配置fixture.

    使用 pytest 内置 tmp_path，每个测试获得独立的 Settings 实例和临时目录。
    使用依赖注入而非环境变量，支持并行测试。

    Args:
        tmp_path: pytest 内置 fixture，每个测试自动创建独立临时目录

    Returns:
        Settings: 测试配置对象
    """
    _ = tmp_path
    from ditto_platform.foundation import (
        Environment,
        ObservabilitySettings,
        Settings,
        SystemSettings,
    )

    return Settings(
        system=SystemSettings(environment=Environment.TESTING),
        observability=ObservabilitySettings(),
    )


# =============================================================================
# 可观测性 Fixtures
# =============================================================================


@pytest.fixture  # 移除 autouse=True，避免与 CliRunner I/O 冲突
def reset_observability() -> Generator[None]:
    """仅在显式请求时重置可观测性状态.

    注意：此 fixture 不再自动应用，需要显式请求。
    """
    from ditto_platform.foundation import reset_for_testing

    reset_for_testing()
    try:
        yield
    finally:
        reset_for_testing()


# =============================================================================
# Prefect 日志清理
# =============================================================================


@pytest.fixture(scope="session", autouse=True)
def flush_prefect_logs() -> Generator[None]:
    """确保所有 Prefect 日志在 teardown 前刷新。

    解决 pytest 关闭 stderr 后 Prefect 后台线程写入导致的 I/O 错误。

    参考: https://linen.prefect.io/t/23466101
    """
    try:
        yield
    finally:
        # 清理所有 loggers 和 handlers
        loggers_to_cleanup = [
            logging.getLogger(),  # Root logger
            logging.getLogger("prefect"),
            logging.getLogger("prefect.client"),
        ]

        for lgr in loggers_to_cleanup:
            for handler in lgr.handlers[:]:
                try:
                    handler.flush()
                    handler.close()
                except (ValueError, OSError):
                    pass  # 忽略已关闭的 handler
                lgr.removeHandler(handler)
