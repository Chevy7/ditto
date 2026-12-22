"""初始化集成测试（结构化日志单栈 init / shutdown 生命周期）。"""

from __future__ import annotations

from typing import Any, TypedDict, Unpack, cast

import pytest
from ditto_platform.foundation import (
    init,
    logger,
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

        init(_test_config())
        second_registry_state = _is_initialized()

        assert first_registry_state is True
        assert second_registry_state is True

    def test_init_with_custom_parameters(self, tmp_path) -> None:
        """测试生产配置以单栈日志完成初始化与关闭（无 OTel 依赖）."""
        reset_for_testing()
        config = ObservabilityConfig(
            service_name="test_service",
            environment=Environment.PRODUCTION,
            log_dir=str(tmp_path / "logs"),
            log_level="WARNING",
            log_to_console=False,
        )
        try:
            init(config, force=True)
            assert _is_initialized() is True
            logger.warning("init smoke", event="init_smoke")
        finally:
            shutdown()
        assert _is_initialized() is False

    def test_init_rejects_different_config_without_force(self) -> None:
        """测试不同配置重复初始化会被拒绝."""
        reset_for_testing()
        init(_test_config(), force=True)
        with pytest.raises(RuntimeError):
            init(_test_config(service_name="other"))

    def test_init_force_reinitializes(self) -> None:
        """测试 force=True 可覆盖重新初始化."""
        reset_for_testing()
        init(_test_config(), force=True)
        init(_test_config(service_name="other"), force=True)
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

        shutdown()
        assert _is_initialized() is False

        shutdown()
        assert _is_initialized() is False

    def test_shutdown_without_init(self) -> None:
        """测试未初始化时 shutdown() 不报错."""
        reset_for_testing()
        assert _is_initialized() is False

        shutdown()
        assert _is_initialized() is False
