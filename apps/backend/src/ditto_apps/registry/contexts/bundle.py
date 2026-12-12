"""上下文组合包定义."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ditto_application.commands.candidate_selection import CandidateSelectionHandler
from ditto_application.commands.experiments import (
    CancelExperimentHandler,
    ClaimHoldoutCandidateHandler,
    LaunchExperimentHandler,
    PauseExperimentHandler,
    ResumeExperimentHandler,
    RetryExperimentFoldHandler,
)
from ditto_application.commands.research_dataset_export import ResearchDatasetExport
from ditto_application.processes.execution.backtest_audit import BacktestReportRecovery
from ditto_application.processes.execution.manual_sizing import (
    AShareTradeDateResolver,
    ManualSizingContextBuilder,
)
from ditto_application.processes.execution.signal_package import SignalPackagePublisher
from ditto_application.processes.execution.strategy_run_process import StrategyFacade
from ditto_application.processes.execution.strategy_types import RunLifecycleService
from ditto_application.processes.experiments.candidate_evidence_reader import (
    CandidateEvidenceReader,
)
from ditto_application.processes.experiments.coordinator import (
    ExperimentExecutionCoordinator,
)
from ditto_application.processes.experiments.factor_diagnostics_reader import (
    FactorDiagnosticsReader,
)
from ditto_application.processes.experiments.planning_process import (
    ExperimentPlanningProcess,
)
from ditto_application.processes.experiments.worker import ResearchExperimentWorker
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
)
from ditto_application.processes.research_dataset import ResearchDatasetBuildProcess
from ditto_application.processes.strategy.seed_bootstrap import SeedStrategyBootstrap
from ditto_application.queries.experiments import ExperimentQueryFacade
from ditto_application.queries.research import ResearchDatasetQuery
from ditto_strategy.contracts import (
    BacktestAttemptStore,
    StrategyCatalogReader,
    StrategyRunStatusWriter,
)

__all__ = [
    "ExperimentExecutionBundle",
    "LiveResearchAcceptanceBundle",
    "MaterializationBundle",
    "ResearchBundle",
    "StrategyBundle",
]


@dataclass(frozen=True)
class MaterializationBundle:
    """物化上下文组合包。"""

    materialization_service: DerivedMaterializationOrchestrator
    research_dataset_build: ResearchDatasetBuildProcess
    research_dataset_query: ResearchDatasetQuery
    research_dataset_export: ResearchDatasetExport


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


@dataclass(frozen=True)
class ResearchBundle:
    """研究实验上下文组合包（planning + control + query）。"""

    experiment_query: ExperimentQueryFacade
    planning_process: ExperimentPlanningProcess
    launch_handler: LaunchExperimentHandler
    pause_handler: PauseExperimentHandler
    cancel_handler: CancelExperimentHandler
    resume_handler: ResumeExperimentHandler
    retry_fold_handler: RetryExperimentFoldHandler
    candidate_selection_handler: CandidateSelectionHandler
    holdout_claim_handler: ClaimHoldoutCandidateHandler
    candidate_evidence_reader: CandidateEvidenceReader
    factor_diagnostics_reader: FactorDiagnosticsReader


@dataclass(frozen=True)
class LiveResearchAcceptanceBundle:
    """One lease authority shared by Task 18 scheduler and operator commands."""

    coordinator: ExperimentExecutionCoordinator
    worker: ResearchExperimentWorker
    research: ResearchBundle


@dataclass(frozen=True)
class ExperimentExecutionBundle:
    """
    Experiment scheduler tick composition root bundle.

    Holds the concrete coordinator + worker wired by the DI container; the
    flow entrypoint adapts this into the Protocol-typed
    :class:`ExperimentTickRuntime` required by ``experiment_scheduler_tick_flow``.
    """

    coordinator: ExperimentExecutionCoordinator
    worker: ResearchExperimentWorker
