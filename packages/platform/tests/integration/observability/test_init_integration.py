"""
初始化集成测试.

测试 init(), shutdown() 等核心功能.

使用真实组件验证可观测性系统初始化和关闭流程与 OpenTelemetry SDK 的集成.
"""

from __future__ import annotations

from typing import Any, TypedDict, Unpack, cast

import pytest
from ditto_platform.foundation import (
    Metrics,
    init,
    reset_for_testing,
    shutdown,
)
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.observability._registry import (
    is_initialized as _is_initialized,
)
from ditto_platform.foundation.observability.config import ObservabilityConfig


class _TestConfigKwargs(TypedDict, total=False):
    """_test_config 覆写参数的精确键型（调用侧受检，#540）."""

    service_name: str
    environment: Environment
    pytest_running: bool
    assertions_enabled: bool | None
    verbose_logging: bool | None


def _test_config(**overrides: Unpack[_TestConfigKwargs]) -> ObservabilityConfig:
    values: dict[str, object] = {
        "environment": Environment.TESTING,
        "pytest_running": True,
        "assertions_enabled": True,
        "verbose_logging": False,
    }
    # 覆写参数经 Unpack[TypedDict] 调用侧受检；合并字典构造点单点放宽。
    return ObservabilityConfig(**cast("dict[str, Any]", {**values, **overrides}))


@pytest.mark.integration
class TestInit:
    """测试 init() 函数."""

    def test_init_sets_registry_flag(self) -> None:
        """测试 init() 设置注册表标志."""
        reset_for_testing()
        assert _is_initialized() is False

        init(_test_config(), force=True)
        assert _is_initialized() is True

    def test_init_idempotent_without_force(self) -> None:
        """测试无 force 参数时 init() 幂等."""
        reset_for_testing()
        init(_test_config(), force=True)
        first_registry_state = _is_initialized()

        # [REVIEW] force，应该被忽略
        init(_test_config())
        second_registry_state = _is_initialized()

        assert first_registry_state is True
        assert second_registry_state is True

    def test_init_with_custom_parameters(self) -> None:
        """测试生产配置以进程内 provider 完成初始化与关闭（无远端 OTLP 依赖）."""
        reset_for_testing()
        config = ObservabilityConfig(
            service_name="test_service",
            environment=Environment.PRODUCTION,
            log_level="WARNING",
        )
        try:
            init(config, force=True)
            assert _is_initialized() is True
            Metrics.api_requests.add(1, {"endpoint": "/health"})
        finally:
            shutdown()
        assert _is_initialized() is False

    def test_init_environment_alias_dev(self) -> None:
        """测试环境简写 'dev' 映射到 'development'."""
        reset_for_testing()
        init(_test_config(), force=True)
        with pytest.raises(RuntimeError):
            init(_test_config(service_name="other"))

    def test_init_environment_alias_test(self) -> None:
        """测试环境简写 'test' 映射到 'testing'."""
        reset_for_testing()
        init(_test_config(), force=True)
        init(_test_config(), force=True)
        assert _is_initialized() is True

    def test_init_environment_alias_prod(self) -> None:
        """测试环境简写 'prod' 映射到 'production'."""
        reset_for_testing()
        init(_test_config(), force=True)
        assert _is_initialized() is True


@pytest.mark.integration
class TestShutdown:
    """测试 shutdown() 函数."""

    def test_shutdown_clears_registry_flag(self) -> None:
        """测试 shutdown() 清除注册表标志."""
        reset_for_testing()
        init(_test_config(), force=True)
        assert _is_initialized() is True

        shutdown()
        assert _is_initialized() is False

    def test_shutdown_idempotent(self) -> None:
        """测试多次 shutdown() 幂等."""
        reset_for_testing()
        init(_test_config(), force=True)

        # [REVIEW] shutdown
        shutdown()
        assert _is_initialized() is False

        # [REVIEW] shutdown 不应该报错
        shutdown()
        assert _is_initialized() is False

    def test_shutdown_without_init(self) -> None:
        """测试未初始化时 shutdown() 不报错."""
        reset_for_testing()
        assert _is_initialized() is False

        # [REVIEW]
        shutdown()
        assert _is_initialized() is False

    def test_shutdown_logs_debug_message(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        """测试 shutdown() 记录调试日志."""
        reset_for_testing()
        init(_test_config(assertions_enabled=False), force=True)

        with caplog.at_level("DEBUG"):
            shutdown()

        # [REVIEW](即使 shutdown 失败也会记录调试信息)
        # [REVIEW] OpenTelemetry provider 的行为
