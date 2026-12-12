"""CLI 单元测试配置."""

from __future__ import annotations

from collections.abc import Generator

import pytest


@pytest.fixture(scope="session", autouse=True)
def configure_observability_for_cli_tests() -> Generator[None]:
    """Session 级别：确保 CLI 测试禁用 stdout 日志 handler，并在结束时重置状态.

    解决 CliRunner + pytest-xdist 的 I/O 竞态条件：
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
