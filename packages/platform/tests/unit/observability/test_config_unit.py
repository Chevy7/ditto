"""可观测性配置单元测试（日志预设、覆盖与旧 OTel 键 extra="ignore" 兼容）。"""

from __future__ import annotations

import pytest
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.config.settings import ObservabilitySettings
from ditto_platform.foundation.observability.config import (
    EffectiveConfig,
    ObservabilityConfig,
)


@pytest.mark.unit
class TestObservabilityConfig:
    """测试 ObservabilityConfig 类."""

    def test_get_effective_config_development_preset(self) -> None:
        """测试开发环境预设配置."""
        config = ObservabilityConfig(environment=Environment.DEVELOPMENT)
        effective = config.get_effective_config()

        assert effective.log_level == "DEBUG"
        assert effective.log_format == "console"
        assert effective.log_to_console is True
        assert effective.log_to_file is True
        assert effective.assertions_enabled is True
        assert effective.verbose_logging is True
        assert effective.pytest_running is False

    def test_get_effective_config_testing_preset(self) -> None:
        """测试测试环境预设配置."""
        config = ObservabilityConfig(environment=Environment.TESTING)
        effective = config.get_effective_config()

        assert effective.log_level == "WARNING"
        assert effective.log_format == "console"
        assert effective.log_to_console is True
        assert effective.log_to_file is False
        assert effective.assertions_enabled is True
        assert effective.verbose_logging is False
        assert effective.pytest_running is False

    def test_get_effective_config_production_preset(self) -> None:
        """测试生产环境预设配置."""
        config = ObservabilityConfig(environment=Environment.PRODUCTION)
        effective = config.get_effective_config()

        assert effective.log_level == "INFO"
        assert effective.log_format == "json"
        assert effective.log_to_console is True
        assert effective.log_to_file is True
        assert effective.assertions_enabled is False
        assert effective.verbose_logging is False

    def test_get_effective_config_override_log_level(self) -> None:
        """测试覆盖日志级别."""
        config = ObservabilityConfig(
            environment=Environment.DEVELOPMENT,
            log_level="ERROR",
        )
        effective = config.get_effective_config()

        assert effective.log_level == "ERROR"
        assert effective.log_format == "console"

    def test_get_effective_config_override_multiple_fields(self) -> None:
        """测试覆盖多个字段."""
        config = ObservabilityConfig(
            environment=Environment.PRODUCTION,
            log_level="DEBUG",
            log_format="console",
            assertions_enabled=True,
        )
        effective = config.get_effective_config()

        assert effective.log_level == "DEBUG"
        assert effective.log_format == "console"
        assert effective.assertions_enabled is True
        assert effective.verbose_logging is False
        assert effective.pytest_running is False

    def test_get_effective_config_pytest_running_flag(self) -> None:
        """测试 pytest_running 覆盖标志."""
        config = ObservabilityConfig(
            environment=Environment.DEVELOPMENT,
            pytest_running=True,
        )
        effective = config.get_effective_config()

        assert effective.pytest_running is True
        assert effective.log_level == "DEBUG"
        assert effective.assertions_enabled is True

    def test_get_effective_config_none_values_use_preset(self) -> None:
        """测试 None 值使用预设."""
        config = ObservabilityConfig(
            environment=Environment.TESTING,
            log_level=None,
            log_format=None,
        )
        effective = config.get_effective_config()

        assert effective.log_level == "WARNING"
        assert effective.log_format == "console"

    def test_get_effective_config_returns_effective_config_type(self) -> None:
        """测试返回类型为 EffectiveConfig 且仅保留日志与运行时字段."""
        config = ObservabilityConfig(environment=Environment.DEVELOPMENT)
        effective = config.get_effective_config()

        assert isinstance(effective, EffectiveConfig)
        assert hasattr(effective, "log_level")
        assert hasattr(effective, "log_format")
        assert hasattr(effective, "log_to_console")
        assert hasattr(effective, "log_to_file")
        assert hasattr(effective, "assertions_enabled")
        assert hasattr(effective, "verbose_logging")
        assert hasattr(effective, "pytest_running")
        assert not hasattr(effective, "tracing_enabled")
        assert not hasattr(effective, "metrics_enabled")

    def test_legacy_otel_keys_are_ignored_for_backward_compatibility(self) -> None:
        """存量本地 .env 携带已退役 TRACING_*/METRICS_* 键时必须平滑忽略不报错."""
        cfg = ObservabilityConfig.model_validate(
            {
                "environment": Environment.PRODUCTION,
                "log_level": "INFO",
                "tracing_enabled": True,
                "tracing_exporter": "none",
                "tracing_sample_rate": 0.1,
                "metrics_enabled": True,
                "metrics_exporter": "none",
            }
        )
        settings = ObservabilitySettings.model_validate(
            {
                "log_level": "INFO",
                "tracing_enabled": True,
                "tracing_exporter": "none",
                "metrics_enabled": False,
                "metrics_exporter": "none",
            }
        )
        assert cfg.log_level == "INFO"
        assert settings.log_level == "INFO"


@pytest.mark.unit
class TestDetectRuntimeFlags:
    """测试运行时标志检测."""

    def test_detect_runtime_flags_testing_no_pytest(self) -> None:
        config = ObservabilityConfig(environment=Environment.TESTING)
        assert config.get_effective_config().pytest_running is False

    def test_detect_runtime_flags_testing_with_pytest(self) -> None:
        config = ObservabilityConfig(
            environment=Environment.TESTING,
            pytest_running=True,
        )
        assert config.get_effective_config().pytest_running is True

    def test_detect_runtime_flags_production(self) -> None:
        config = ObservabilityConfig(environment=Environment.PRODUCTION)
        assert config.get_effective_config().pytest_running is False

    def test_detect_runtime_flags_development(self) -> None:
        config = ObservabilityConfig(environment=Environment.DEVELOPMENT)
        assert config.get_effective_config().pytest_running is False
