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
# 标准库 logging Handler 清理
# =============================================================================


@pytest.fixture(scope="session", autouse=True)
def flush_root_logs() -> Generator[None]:
    """确保测试会话 teardown 前刷新并关闭 root logging handlers。"""
    try:
        yield
    finally:
        root_logger = logging.getLogger()
        for handler in root_logger.handlers[:]:
            try:
                handler.flush()
                handler.close()
            except (ValueError, OSError):
                pass
            root_logger.removeHandler(handler)
