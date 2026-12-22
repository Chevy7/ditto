"""可观测性初始化 API 单元测试（单栈结构化日志 init / shutdown）。"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.observability import init, shutdown
from ditto_platform.foundation.observability._registry import (
    is_initialized as _is_initialized,
)
from ditto_platform.foundation.observability._registry import (
    reset as _reset,
)
from ditto_platform.foundation.observability._registry import (
    set_initialized as _set_initialized,
)
from ditto_platform.foundation.observability.config import ObservabilityConfig


@pytest.mark.unit
class TestInitFunction:
    """测试 init() 函数."""

    def setup_method(self) -> None:
        _reset()

    @patch("ditto_platform.foundation.observability._lifecycle.configure_logging")
    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_init_calls_configure_logging(
        self, mock_logger, mock_config_logging
    ) -> None:
        init(ObservabilityConfig(service_name="test_service"), force=True)
        mock_config_logging.assert_called_once()

    @patch("ditto_platform.foundation.observability._lifecycle.configure_logging")
    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_init_sets_initialized_flag(self, mock_logger, mock_config_logging) -> None:
        init(ObservabilityConfig(), force=True)
        assert _is_initialized()

    @patch("ditto_platform.foundation.observability._lifecycle.configure_logging")
    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_init_skips_if_already_initialized(
        self, mock_logger, mock_config_logging
    ) -> None:
        config = ObservabilityConfig()
        init(config, force=True)
        mock_config_logging.reset_mock()

        init(config)
        mock_config_logging.assert_not_called()

    @patch("ditto_platform.foundation.observability._lifecycle.configure_logging")
    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_init_with_force_reinitializes(
        self, mock_logger, mock_config_logging
    ) -> None:
        config = ObservabilityConfig()
        init(config, force=True)
        mock_config_logging.reset_mock()

        init(config, force=True)
        mock_config_logging.assert_called_once()

    @patch("ditto_platform.foundation.observability._lifecycle.configure_logging")
    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_init_rejects_different_config_without_force(
        self, mock_logger, mock_config_logging
    ) -> None:
        init(ObservabilityConfig(environment=Environment.DEVELOPMENT), force=True)

        with pytest.raises(RuntimeError):
            init(ObservabilityConfig(environment=Environment.PRODUCTION))

        init(ObservabilityConfig(environment=Environment.PRODUCTION), force=True)
        assert mock_config_logging.call_count == 2

    @patch("ditto_platform.foundation.observability._lifecycle.configure_logging")
    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_init_logs_initialization(self, mock_logger, mock_config_logging) -> None:
        init(
            ObservabilityConfig(
                service_name="my_service",
                environment=Environment.DEVELOPMENT,
            ),
            force=True,
        )

        mock_logger.info.assert_called_once()
        assert "Observability initialized" in str(mock_logger.info.call_args)

    @patch("ditto_platform.foundation.observability._lifecycle.configure_logging")
    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_init_with_verbose_logging_false_skips_info_log(
        self, mock_logger, mock_config_logging
    ) -> None:
        init(
            ObservabilityConfig(
                environment=Environment.DEVELOPMENT,
                verbose_logging=False,
            ),
            force=True,
        )

        mock_logger.info.assert_not_called()


@pytest.mark.unit
class TestShutdownFunction:
    """测试 shutdown() 函数."""

    def setup_method(self) -> None:
        _set_initialized(True)

    def teardown_method(self) -> None:
        _reset()

    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_shutdown_flushes_logger_and_clears_initialized(self, mock_logger) -> None:
        shutdown()

        mock_logger.complete.assert_called_once()
        assert not _is_initialized()

    @patch("ditto_platform.foundation.observability._lifecycle.logger")
    def test_shutdown_logs_warning_and_resets_on_complete_error(
        self, mock_logger
    ) -> None:
        mock_logger.complete.side_effect = RuntimeError("flush failed")

        shutdown()

        mock_logger.debug.assert_called_once()
        assert "flush failed" in str(mock_logger.debug.call_args)
        assert not _is_initialized()
