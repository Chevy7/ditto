"""Pytest configuration for Data tests."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def init_observability() -> Generator[None]:
    """Initialize observability in testing mode, restored after each test.

    The teardown reset keeps shared-process entries (full tree, CI shards)
    from leaking an initialized global registry into other owners' tests,
    matching what each owner sees in its own entry (#330 B1).
    """
    from ditto_data.observability.metrics import register_metrics
    from ditto_platform.foundation.config.environment import Environment
    from ditto_platform.foundation.observability import (
        ObservabilityConfig,
        init,
        reset_for_testing,
    )

    reset_for_testing()
    try:
        register_metrics()
        config = ObservabilityConfig(
            environment=Environment.TESTING,
            pytest_running=True,
            assertions_enabled=False,
            verbose_logging=False,
            tracing_enabled=False,
            metrics_enabled=False,
        )
        init(config, force=True)
        yield
    finally:
        reset_for_testing()


@pytest.fixture(scope="session")
def sqlite_schema_path() -> Path:
    """
    获取数据库 schema 文件路径。

    Session 级别 fixture，在整个测试会话中只计算一次。

    Returns:
        Path: 指向 workstation_v5_schema.sql 文件的路径
    """
    schema_file = (
        Path(__file__).resolve().parents[3]
        / "apps"
        / "backend"
        / "src"
        / "ditto_apps"
        / "registry"
        / "infra"
        / "workstation_v5_schema.sql"
    )
    if not schema_file.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_file}")
    return schema_file


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """可控的时间 fixture，通过 monkeypatch 替换时间函数.

    使 time.sleep 立即完成，time.time 按预期前进，提高测试速度和确定性。
    """
    current_time = [0.0]

    def fake_sleep(seconds: float) -> None:
        current_time[0] += seconds

    def fake_time_func() -> float:
        return current_time[0]

    monkeypatch.setattr("time.sleep", fake_sleep)
    monkeypatch.setattr("time.time", fake_time_func)


@pytest.fixture
def data_root(tmp_path: Path) -> Path:
    """
    Create temporary data root directory for testing.

    Args:
        tmp_path: pytest's temporary path fixture

    Returns:
        Path: temporary data directory
    """
    return tmp_path / "data"
