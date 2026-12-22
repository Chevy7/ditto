"""Ditto 观测模块（单栈结构化日志与关联上下文）。"""

from __future__ import annotations

from ._lifecycle import init, reset_for_testing, shutdown
from .config import EffectiveConfig, ObservabilityConfig
from .logging import (
    bind_request_id,
    configure_worker_logging,
    current_request_id,
    failure_detail,
    install_httpx_redaction_filter,
    logger,
)

__all__ = [
    "EffectiveConfig",
    "ObservabilityConfig",
    "bind_request_id",
    "configure_worker_logging",
    "current_request_id",
    "failure_detail",
    "init",
    "install_httpx_redaction_filter",
    "logger",
    "reset_for_testing",
    "shutdown",
]
