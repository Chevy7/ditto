"""Single-track 5-block strategy context factory."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import closing, contextmanager

from ditto_application.processes.execution.backtest_audit import (
    REPORT_WRITE_FAILURE,
    BacktestReportRecovery,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.strategy.rerun import Track2RerunEvidence
from ditto_application.processes.strategy.service import StrategyService
from ditto_data.services.lake_market import LakeMarketReader
from ditto_strategy.services.strategy_run_service import (
    StrategyRunLifecycleStore,
    StrategyRunWriterProtocol,
)
from ditto_strategy.specs.store import StrategySpecStorePort

from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.contexts.bundle import StrategyBundle
from ditto_apps.registry.infra.config import data_store_settings_type


def unfinished_workbench_backtests() -> tuple[str, ...]:
    """Read recoverable workbench submissions through the lifecycle store."""
    with closing(make_app_container()) as container:
        return container.get(StrategyRunWriterProtocol).unfinished_workbench_backtests(
            REPORT_WRITE_FAILURE
        )


@contextmanager
def create_strategy_bundle() -> Generator[StrategyBundle]:
    """Create a single-container 5-block strategy & Track 2 execution bundle."""
    container = make_app_container()
    try:
        runs = container.get(StrategyRunLifecycleStore)
        writer = container.get(StrategyRunWriterProtocol)
        database = container.get(
            data_store_settings_type()
        ).resolved_workstation_sqlite_path.resolve()
        yield StrategyBundle(
            strategy_store=container.get(StrategySpecStorePort),
            lake_market=container.get(LakeMarketReader),
            dual_speed=container.get(DualSpeedBacktestService),
            backtest_services=container.get(BacktestServiceOptions),
            run_service=runs,
            reruns=container.get(Track2RerunEvidence),
            strategy_service=container.get(StrategyService),
            recover_report=container.get(BacktestReportRecovery),
            run_writer=writer,
            backtest_attempts=writer,
            workbench_lock_root=database.with_name(f"{database.name}.backtest-locks"),
        )
    finally:
        container.close()
