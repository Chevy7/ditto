"""可观测性集成测试 Fixtures（结构化日志单栈状态重置）。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from ditto_platform.foundation.observability import reset_for_testing


@pytest.fixture(autouse=True)
def reset_observability_state() -> Iterator[None]:
    """每例前后重置可观测性注册表状态，防止跨测试泄漏。"""
    reset_for_testing()
    try:
        yield
    finally:
        reset_for_testing()
