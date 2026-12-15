"""测试 function-scoped 数据库 fixtures."""

from pathlib import Path

import pytest
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.config.settings import (
    ObservabilitySettings,
    Settings,
    SystemSettings,
)


@pytest.fixture
def test_settings(tmp_path: Path) -> Settings:
    """测试配置fixture."""
    _ = tmp_path
    return Settings(
        system=SystemSettings(environment=Environment.TESTING),
        observability=ObservabilitySettings(),
    )


@pytest.mark.unit
class TestSettingsFixture:
    """测试 test_settings fixture."""

    def test_settings_returns_settings(self, test_settings: Settings):
        """测试 test_settings 返回 Settings 实例."""
        assert isinstance(test_settings, Settings)
        assert test_settings.is_testing

    def test_settings_has_system_config(self, test_settings: Settings):
        """测试 test_settings 配置了系统配置."""
        assert test_settings.system.environment.value == "testing"
        assert test_settings.system.timezone == "Asia/Shanghai"
