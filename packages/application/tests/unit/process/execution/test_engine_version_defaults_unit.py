"""新运行的引擎版本在普通请求与引擎配置两处一致（local-144）。"""

from __future__ import annotations

from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)
from ditto_backtest.config import EngineConfig


def test_new_runs_share_one_engine_version_across_launch_paths() -> None:
    """两处默认值手工同步，这里钉住相等。"""
    assert EngineConfig.engine_version == BacktestCatalogRequestConfig.engine_version
