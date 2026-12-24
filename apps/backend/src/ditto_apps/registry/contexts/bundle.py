"""上下文组合包定义."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ditto_application.processes.execution.backtest_audit import BacktestReportRecovery
from ditto_application.processes.execution.strategy_run_process import StrategyFacade
from ditto_application.processes.execution.strategy_types import RunLifecycleService
from ditto_application.processes.strategy.seed_bootstrap import SeedStrategyBootstrap
from ditto_strategy.contracts import (
    BacktestAttemptStore,
    StrategyCatalogReader,
    StrategyRunStatusWriter,
)

__all__ = [
    "StrategyBundle",
]


@dataclass(frozen=True)
class StrategyBundle:
    """策略上下文组合包。"""

    strategy_facade: StrategyFacade
    catalog_service: StrategyCatalogReader | None = None
    run_service: RunLifecycleService | None = None
    run_writer: StrategyRunStatusWriter | None = None
    recover_report: BacktestReportRecovery | None = None
    seed_bootstrap: SeedStrategyBootstrap | None = None
    backtest_attempts: BacktestAttemptStore | None = None
    workbench_lock_root: Path | None = None
