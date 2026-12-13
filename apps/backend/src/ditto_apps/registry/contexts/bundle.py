"""上下文组合包定义."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ditto_application.processes.execution.backtest_audit import BacktestReportRecovery
from ditto_application.processes.execution.manual_sizing import (
    AShareTradeDateResolver,
    ManualSizingContextBuilder,
)
from ditto_application.processes.execution.signal_package import SignalPackagePublisher
from ditto_application.processes.execution.strategy_run_process import StrategyFacade
from ditto_application.processes.execution.strategy_types import RunLifecycleService
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
)
from ditto_application.processes.research_dataset import ResearchDatasetBuildProcess
from ditto_application.processes.strategy.seed_bootstrap import SeedStrategyBootstrap
from ditto_application.queries.research import ResearchDatasetQuery
from ditto_strategy.contracts import (
    BacktestAttemptStore,
    StrategyCatalogReader,
    StrategyRunStatusWriter,
)

__all__ = [
    "MaterializationBundle",
    "StrategyBundle",
]


@dataclass(frozen=True)
class MaterializationBundle:
    """物化上下文组合包。"""

    materialization_service: DerivedMaterializationOrchestrator
    research_dataset_build: ResearchDatasetBuildProcess
    research_dataset_query: ResearchDatasetQuery


@dataclass(frozen=True)
class StrategyBundle:
    """策略上下文组合包。"""

    strategy_facade: StrategyFacade
    catalog_service: StrategyCatalogReader | None = None
    run_service: RunLifecycleService | None = None
    run_writer: StrategyRunStatusWriter | None = None
    recover_report: BacktestReportRecovery | None = None
    signal_package_publisher: SignalPackagePublisher | None = None
    sizing_context_builder: ManualSizingContextBuilder | None = None
    trade_date_resolver: AShareTradeDateResolver | None = None
    seed_bootstrap: SeedStrategyBootstrap | None = None
    backtest_attempts: BacktestAttemptStore | None = None
    workbench_lock_root: Path | None = None
