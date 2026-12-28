"""Single-track 5-block strategy execution context bundle."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ditto_application.processes.execution.backtest_audit import BacktestReportRecovery
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.execution.strategy_types import RunLifecycleService
from ditto_application.processes.strategy.rerun import Track2RerunEvidence
from ditto_application.processes.strategy.service import StrategyService
from ditto_data.services.lake_market import LakeMarketReader
from ditto_strategy.contracts import (
    BacktestAttemptStore,
    StrategyRunStatusWriter,
)
from ditto_strategy.specs.store import StrategySpecStorePort

__all__ = [
    "StrategyBundle",
]


@dataclass(frozen=True)
class StrategyBundle:
    """Single-track 5-block strategy execution context bundle."""

    strategy_store: StrategySpecStorePort
    lake_market: LakeMarketReader
    dual_speed: DualSpeedBacktestService
    backtest_services: BacktestServiceOptions
    run_service: RunLifecycleService | None = None
    run_writer: StrategyRunStatusWriter | None = None
    recover_report: BacktestReportRecovery | None = None
    backtest_attempts: BacktestAttemptStore | None = None
    workbench_lock_root: Path | None = None
    reruns: Track2RerunEvidence | None = None
    strategy_service: StrategyService | None = None
