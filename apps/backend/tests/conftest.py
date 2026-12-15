"""pytest配置文件."""

from __future__ import annotations

import logging
from collections.abc import Generator

import pytest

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
