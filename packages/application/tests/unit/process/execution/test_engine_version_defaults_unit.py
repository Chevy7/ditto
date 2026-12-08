"""新运行的引擎版本在普通请求、引擎配置与研究绑定三处一致（local-144）。"""

from __future__ import annotations

from ditto_application.builders._research_execution_bindings import (
    _R3_ENGINE_VERSION,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestCatalogRequestConfig,
)
from ditto_backtest.config import EngineConfig


def test_new_runs_share_one_engine_version_across_launch_paths() -> None:
    """三处默认值手工同步，这里钉住相等。"""
    assert (
        EngineConfig.engine_version
        == BacktestCatalogRequestConfig.engine_version
        == _R3_ENGINE_VERSION
    )
