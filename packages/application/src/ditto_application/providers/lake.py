"""Application-layer Dishka DI provider for Data Layer v2."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta

from dishka import Provider, Scope, provide
from ditto_analysis.workspace import ResearchWorkspaceStorePort
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings, DataStoreSettings
from ditto_data.ingestion.bootstrap import BootstrapSources, DataLakeBootstrap
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.ingestion.signal_gate import (
    PerStrategyGateDecision,
    StrategyDatasetRequirement,
)
from ditto_data.ingestion.wave_catchup import WaveCatchupProbe
from ditto_data.ingestion.wave_scheduler import (
    CapitalChangeFetcherPort,
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_data.lake.contracts import get_lake_field_contract
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.lake_runtime import (
    WaveFetchBatch,
    build_equity_adj_refetcher_for_settings,
    build_etf_adj_refetcher_for_settings,
    build_lake_bootstrap_fetchers,
    build_lake_monthly_handlers,
    build_lake_wave3_handlers,
    build_lake_wave4_handlers,
    build_lake_wave_handlers,
    build_lake_weekly_handlers,
    build_weekly_dividend_reconciler,
    build_weekly_dual_source_auditor,
    refresh_instrument_master_and_aliases,
    refresh_trading_calendar,
    register_upstream_circuit_open_listener,
    shared_tushare_wave_client,
)
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_execution.contracts import (
    MarketWorkspaceStorePort,
    SignalExecutionPlanStorePort,
)
from ditto_execution.paper.session import PaperSessionStorePort
from ditto_execution.signal_vetoes import SignalVetoStorePort
from ditto_features.custom_factors import (
    CustomFactorStorePort,
    ExternalAlphaSignalStorePort,
)
from ditto_features.panel.combiner import FactorCombinerService
from ditto_features.panel.panel_builder import FactorPanelBuilder
from ditto_features.panel.pipeline import FactorLabService
from ditto_features.panel.strategy_dependencies import (
    extract_strategies_ast_datasets,
    extract_strategy_ast_datasets,
)
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import WorkstationDatabase
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)
from ditto_portfolio.account_ledger import AccountEventJournalPort, AccountEventType
from ditto_strategy.contracts import StrategyCatalogReader
from ditto_strategy.services.strategy_artifact_service import (
    StrategyArtifactService,
)
from ditto_strategy.services.strategy_run_service import (
    StrategyRunLifecycleStore,
)
from ditto_strategy.specs.portfolio_store import SQLiteStrategyPortfolioStore
from ditto_strategy.specs.store import (
    SQLiteEodSignalStore,
    SQLiteScreenerStore,
    SQLiteStrategySpecStore,
)
from ditto_strategy.trial_counter import StrategyTrialCounterStorePort

from ditto_application.commands.account_ledger import ManualAccountCommandHandler
from ditto_application.commands.signal_plans import ManualAccountCommandLedgerAdapter
from ditto_application.commands.signals import SignalVetoCommandHandler
from ditto_application.config.backup_spec import ditto_backup_layout
from ditto_application.contracts.pre_open_watermarks import (
    Wave4WatermarkReaderPort,
)
from ditto_application.contracts.research_workspace import ResearchMathPort
from ditto_application.contracts.review_cockpit import IsolatedTrack2Snapshot
from ditto_application.contracts.validation import ValidationToolsPort
from ditto_application.processes.alerts import (
    AlertChannelTransport,
    SchedulerAlertEvaluators,
    TieredAlertService,
    evaluate_lake_preopen_signal_anomalies,
    evaluate_upcoming_corporate_events_3d,
    summarize_wave2_signals,
)
from ditto_application.processes.alerts.preferences_store import (
    AlertPreferencesStorePort,
    SQLiteAlertPreferencesStore,
)
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.execution.backtest_robustness import (
    BacktestRobustnessService,
)
from ditto_application.processes.execution.dual_speed_backtest import (
    DualSpeedBacktestService,
)
from ditto_application.processes.execution.operate_paper_session import (
    OperatePaperSession,
)
from ditto_application.processes.execution.strategy_generation_diff import (
    ActiveStrategyGenerationDiffService,
)
from ditto_application.processes.execution.wave2_signal_automation import (
    Wave2AutomationStores,
    Wave2EodSignalAutomation,
    default_wave2_kill_switch_policy,
)
from ditto_application.processes.ingestion.system_actions import (
    BootstrapExecutionConfig,
    SystemOperatorActions,
)
from ditto_application.processes.ingestion.wave_facade import WaveSchedulerFacade
from ditto_application.processes.markets.calendar_workspace import (
    MarketsCalendarService,
)
from ditto_application.processes.markets.market_workspace import (
    MarketWorkspaceService,
)
from ditto_application.processes.portfolio.signal_plans import (
    ManualLedgerMutationPort,
    SignalBatchSimulationService,
    SignalExecutionPlanService,
)
from ditto_application.processes.research.factor_lab import (
    FactorLabApplicationService,
)
from ditto_application.processes.research.workspace import (
    BlindReplayIntradayBarLoader,
    ResearchWorkspaceService,
)
from ditto_application.processes.strategy.portfolio_service import (
    StrategyPortfolioDeps,
    StrategyPortfolioService,
)
from ditto_application.processes.strategy.service import (
    ScreenerService,
    StrategyRuntimeDeps,
    StrategyService,
)
from ditto_application.processes.strategy.track2_runner import (
    Track2IsolatedSnapshotRequest,
    run_strategy_v3_track2_isolated_snapshot,
)
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.queries.backtest_divergence import (
    BacktestDivergenceQueryService,
)
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
)
from ditto_application.queries.live_backtest_drift import IsolatedTrack2RunnerFn
from ditto_application.queries.lot_diagnostics import (
    LotSizeDiagnosticsQueryService,
)
from ditto_application.queries.markets import MarketsQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.signals import SignalsQueryFacade
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_application.queries.today_summary import (
    TodayStrategyDeps,
    TodaySummaryQueryService,
)
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService

__all__ = [
    "AppLakeProvider",
    "LiveBacktestDriftRuntimeDeps",
    "ReviewCockpitRuntimeDeps",
    "WaveSchedulerSources",
]


@dataclass(frozen=True, slots=True)
class WaveSchedulerSources:
    """Upstream source and emergency-fallback bundle for Data Lake v2 waves."""

    cn_bond_provider: CnBondYieldProvider
    source_settings: DataSourceSettings
    fallback_guard: FuyaoEmergencyFallbackGuard
    capital_change_fetcher: CapitalChangeFetcherPort | None = None


@dataclass(frozen=True, slots=True)
class WaveSchedulerSignalContext:
    """Signal automation, strategy/signal stores, holdings/watchlist, and alerts."""

    eod_signal_automation: Wave2EodSignalAutomation
    strategy_store: SQLiteStrategySpecStore
    signal_store: SQLiteEodSignalStore
    alert_service: TieredAlertService | None = None
    account_journal: AccountEventJournalPort | None = None
    market_store: MarketWorkspaceStorePort | None = None


@dataclass(frozen=True, slots=True)
class ReviewCockpitRuntimeDeps:
    """Application-plane Lake/Strategy/Ledger bundle for Review Cockpit wiring."""

    journal: AccountEventJournalPort
    lake_query: LakeQueryService
    reference_store: ReferenceReaderPort
    catalog_store: LakeCatalogStore
    veto_store: SignalVetoStorePort
    strategy_store: SQLiteStrategySpecStore
    signal_store: SQLiteEodSignalStore
    factor_lab: FactorLabService


@dataclass(frozen=True, slots=True)
class LiveBacktestDriftRuntimeDeps:
    """Application-plane Paper/Track2/Backtest bundle for drift reconciliation."""

    paper_store: PaperSessionStorePort
    isolated_track2_runner: IsolatedTrack2RunnerFn
    backtest_query: BacktestQueryFacade


def _resolve_priority_audit_ts_codes(
    signal_context: WaveSchedulerSignalContext,
    reference_store: ReferenceReaderPort,
) -> tuple[str, ...]:
    """Collect current held + watchlist ``ts_code``s for weekly eltdx sampling."""
    iids: set[int] = set()
    if signal_context.account_journal is not None:
        for acct in signal_context.account_journal.list_accounts():
            qty_by_iid: dict[int, float] = {}
            for ev in signal_context.account_journal.list_events(acct.account_id):
                if ev.instrument_id is None:
                    continue
                iid = int(ev.instrument_id)
                qty = float(ev.quantity)
                if ev.event_type in (
                    AccountEventType.SELL,
                    AccountEventType.TRANSFER_OUT,
                ):
                    qty_by_iid[iid] = qty_by_iid.get(iid, 0.0) - abs(qty)
                elif ev.event_type in (
                    AccountEventType.OPENING_POSITION,
                    AccountEventType.BUY,
                    AccountEventType.TRANSFER_IN,
                ):
                    qty_by_iid[iid] = qty_by_iid.get(iid, 0.0) + abs(qty)
            iids.update(iid for iid, net in qty_by_iid.items() if net > 0.0)
    if signal_context.market_store is not None:
        iids.update(
            int(item.instrument_id)
            for item in signal_context.market_store.list_watchlist_items()
        )
    if not iids:
        return ()
    return tuple(
        sorted(
            {
                row.ts_code
                for row in reference_store.list_instruments()
                if int(row.instrument_id) in iids and row.ts_code
            }
        )
    )


def _adapt_wave_handler(
    fn: Callable[[date], WaveFetchBatch],
) -> Callable[[date], WaveTaskPayload]:
    def _wrapped(target_date: date) -> WaveTaskPayload:
        batch = fn(target_date)
        return WaveTaskPayload(
            frame=batch.frame,
            partition_key=batch.partition_key,
            source=batch.source,
            degraded_reason=batch.degraded_reason,
            optional_skip=batch.optional_skip,
            replace_window=batch.replace_window,
            merge_existing=batch.merge_existing,
            coalesce_columns=batch.coalesce_columns,
        )

    return _wrapped


def _build_scheduler_alert_callbacks(
    signal_context: WaveSchedulerSignalContext,
) -> tuple[
    Callable[[date, tuple[str, ...]], None],
    Callable[[date, tuple[str, ...], tuple[PerStrategyGateDecision, ...]], None],
    Callable[[str, date, str], None],
    Callable[[date, int, str], None],
]:
    def _on_tier2_degraded_alert(
        target_date: date, degraded_datasets: tuple[str, ...]
    ) -> None:
        alert_svc = signal_context.alert_service
        if alert_svc is None or not degraded_datasets:
            return
        alert_svc.notify_dq_severe(
            target_date=target_date.isoformat(),
            count=len(degraded_datasets),
            detail=(
                "EOD signal emitted with degraded Tier 2 datasets: "
                + ", ".join(degraded_datasets)
            ),
            wave="eod_signal_tier2_degraded",
        )

    def _on_partial_hold_alert(
        target_date: date,
        emitted_ids: tuple[str, ...],
        held_decisions: tuple[PerStrategyGateDecision, ...],
    ) -> None:
        alert_svc = signal_context.alert_service
        if alert_svc is None:
            return
        held_details = tuple(
            f"{d.strategy_name or d.strategy_id}({','.join(d.blocked_by_datasets)})"
            for d in held_decisions
        )
        alert_svc.notify_strategy_partial_hold(
            target_date=target_date.isoformat(),
            emitted_strategies=emitted_ids,
            held_details=held_details,
        )

    def _on_historical_tamper_blocked(
        dataset_key: str, target_date: date, detail: str
    ) -> None:
        alert_svc = signal_context.alert_service
        if alert_svc is None:
            return
        alert_svc.notify_historical_tamper_blocked(
            dataset_key=dataset_key,
            target_date=target_date.isoformat(),
            detail=detail,
        )

    def _on_calendar_hole_detected(
        target_date: date, hole_count: int, summary: str
    ) -> None:
        alert_svc = signal_context.alert_service
        if alert_svc is None:
            return
        alert_svc.notify_calendar_hole_detected(
            target_date=target_date.isoformat(),
            hole_summary=summary,
            hole_count=hole_count,
        )

    return (
        _on_tier2_degraded_alert,
        _on_partial_hold_alert,
        _on_historical_tamper_blocked,
        _on_calendar_hole_detected,
    )


def _build_scheduler_signal_callbacks(
    *,
    catalog_store: LakeCatalogStore,
    signal_context: WaveSchedulerSignalContext,
) -> tuple[
    Callable[..., None],
    Callable[[], frozenset[str]],
    Callable[[], tuple[StrategyDatasetRequirement, ...]],
    Callable[[date], frozenset[str]],
    Callable[[date], bool],
    Callable[[date, tuple[str, ...]], None],
    Callable[[date, tuple[str, ...], tuple[PerStrategyGateDecision, ...]], None],
    Callable[[str, date, str], None],
    Callable[[date, int, str], None],
]:
    def _non_primary_provenance() -> dict[str, str]:
        return {
            wm.dataset_key: wm.source
            for wm in catalog_store.list_watermarks()
            if wm.source in {"eltdx_emergency", "fuyao_fallback"}
        }

    def _on_eod_signal_ready(
        target_date: date,
        *,
        degraded_datasets: tuple[str, ...] = (),
        only_strategy_ids: tuple[str, ...] | None = None,
    ) -> None:
        signal_context.eod_signal_automation.on_eod_signal_ready(
            target_date,
            degraded_datasets=degraded_datasets,
            only_strategy_ids=only_strategy_ids,
            data_provenance=_non_primary_provenance(),
        )

    def _active_strategy_datasets() -> frozenset[str]:
        return extract_strategies_ast_datasets(
            signal_context.strategy_store.list_active()
        )

    def _active_strategy_requirements() -> tuple[StrategyDatasetRequirement, ...]:
        return tuple(
            StrategyDatasetRequirement(
                strategy_id=spec.strategy_id,
                strategy_name=spec.name,
                asset_class=spec.universe.asset_class,
                required_datasets=extract_strategy_ast_datasets(spec),
            )
            for spec in signal_context.strategy_store.list_active()
        )

    def _emitted_strategy_ids(target_date: date) -> frozenset[str]:
        return frozenset(
            pkg.strategy_id
            for pkg in signal_context.signal_store.list_by_date(target_date)
        )

    def _is_signal_emitted(target_date: date) -> bool:
        emitted_ids = _emitted_strategy_ids(target_date)
        active_specs = signal_context.strategy_store.list_active()
        if active_specs:
            return all(spec.strategy_id in emitted_ids for spec in active_specs)
        return len(emitted_ids) > 0

    (
        _on_tier2_degraded_alert,
        _on_partial_hold_alert,
        _on_historical_tamper_blocked,
        _on_calendar_hole_detected,
    ) = _build_scheduler_alert_callbacks(signal_context)

    return (
        _on_eod_signal_ready,
        _active_strategy_datasets,
        _active_strategy_requirements,
        _emitted_strategy_ids,
        _is_signal_emitted,
        _on_tier2_degraded_alert,
        _on_partial_hold_alert,
        _on_historical_tamper_blocked,
        _on_calendar_hole_detected,
    )


class AppLakeProvider(Provider):
    """Register Data Layer v2 application processes, actions, and queries."""

    scope = Scope.APP

    @provide
    def lake_market_reader(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
    ) -> LakeMarketReader:
        """Provide the unified QueryClock-enforced Lake v2 market reader."""
        return LakeMarketReader(
            lake_query=lake_query,
            reference_store=reference_store,
            catalog_store=catalog_store,
        )

    @provide
    def operate_paper_session(
        self,
        paper_store: PaperSessionStorePort,
        account_journal: AccountEventJournalPort,
        reference_store: ReferenceReaderPort,
    ) -> OperatePaperSession:
        """Override OperatePaperSession to embed immutable ``ts_code`` on new fills."""

        def _lookup_ts_code(instrument_id: int) -> str | None:
            record = reference_store.get_instrument(instrument_id)
            return record.ts_code if record is not None else None

        return OperatePaperSession(
            store=paper_store,
            account_journal=account_journal,
            ts_code_lookup=_lookup_ts_code,
        )

    @provide
    def alert_preferences_store(
        self,
        workstation_db: WorkstationDatabase,
    ) -> AlertPreferencesStorePort:
        """Bind alert preferences store to ``workstation.sqlite``."""
        store = SQLiteAlertPreferencesStore(workstation_db.pool)
        if not workstation_db.schema_initialized:
            store.init_schema()
        return store

    @provide
    def tiered_alert_service(
        self,
        catalog_store: LakeCatalogStore,
        alert_preferences_store: AlertPreferencesStorePort,
        alert_transport: AlertChannelTransport,
    ) -> TieredAlertService:
        """Provide the Q11 macOS + email dual-channel tiered alert engine."""
        service = TieredAlertService(
            catalog_store=catalog_store,
            preferences_store=alert_preferences_store,
            transport=alert_transport,
        )

        def _on_circuit_open(reason: str) -> None:
            service.notify_upstream_circuit_open(provider="tushare", reason=reason)

        register_upstream_circuit_open_listener(_on_circuit_open)
        return service

    @provide
    def optional_tiered_alert_service(
        self,
        alert_service: TieredAlertService,
    ) -> TieredAlertService | None:
        """Expose optional DI binding for ``TieredAlertService``."""
        return alert_service

    @provide
    def scheduler_alert_evaluators(
        self,
        signal_store: SQLiteEodSignalStore,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        account_journal: AccountEventJournalPort,
    ) -> SchedulerAlertEvaluators:
        """Provide PIT-safe Wave 2, pre-open, and 3-day corporate event evaluators."""
        return SchedulerAlertEvaluators(
            wave2_summary=lambda d: summarize_wave2_signals(
                signal_store=signal_store,
                signal_date=d,
            ),
            preopen_auction=lambda d: evaluate_lake_preopen_signal_anomalies(
                signal_store=signal_store,
                reference_store=reference_store,
                trade_date=d,
            ),
            corporate_events_3d=lambda d: evaluate_upcoming_corporate_events_3d(
                reference_store=reference_store,
                lake_query=lake_query,
                account_journal=account_journal,
                trade_date=d,
            ),
        )

    @provide
    def workstation_backup_service(
        self,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        data_store_settings: DataStoreSettings,
        alert_service: TieredAlertService | None = None,
    ) -> WorkstationBackupService:
        """Provide the single unified tiered workstation hot-backup service."""
        return WorkstationBackupService(
            ditto_backup_layout(
                data_store_settings.resolved_state_root,
                lake_root=data_store_settings.resolved_lake_root,
            ),
            db_paths={
                "workstation": data_store_settings.resolved_workstation_sqlite_path,
                "reference": reference_store.db_path,
                "lake_catalog": catalog_store.db_path,
            },
            on_failure_alert=(
                alert_service.on_backup_failure if alert_service is not None else None
            ),
        )

    @provide
    def data_lake_doctor(
        self,
        lake_reader: LakePartitionReader,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        backup: WorkstationBackupService,
    ) -> DataLakeDoctor:
        """Provide fast (<30s) Parquet + SQLite + Backup health inspector."""
        return DataLakeDoctor(
            lake_reader=lake_reader,
            catalog_store=catalog_store,
            reference_store=reference_store,
            backup_service=backup,
        )

    @provide
    def wave_catchup_probe(
        self,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        partition_reader: LakePartitionReader,
        data_store_settings: DataStoreSettings,
    ) -> WaveCatchupProbe:
        """Provide read-only trading-calendar & watermark wave catch-up probe."""
        return WaveCatchupProbe(
            reference_store=reference_store,
            catalog_store=catalog_store,
            state_root=data_store_settings.resolved_state_root,
            lake_reader=partition_reader,
        )

    @provide
    def optional_capital_change_fetcher(
        self,
    ) -> CapitalChangeFetcherPort | None:
        """Default optional capital-change fetcher (overridden in composition)."""
        return None

    @provide
    def wave_scheduler_sources(
        self,
        cn_bond_provider: CnBondYieldProvider,
        source_settings: DataSourceSettings,
        fallback_guard: FuyaoEmergencyFallbackGuard,
        capital_change_fetcher: CapitalChangeFetcherPort | None = None,
    ) -> WaveSchedulerSources:
        """Bundle upstream providers and emergency fallback guard for wave handlers."""
        return WaveSchedulerSources(
            cn_bond_provider=cn_bond_provider,
            source_settings=source_settings,
            fallback_guard=fallback_guard,
            capital_change_fetcher=capital_change_fetcher,
        )

    @provide
    def wave_scheduler_signal_context(
        self,
        eod_signal_automation: Wave2EodSignalAutomation,
        strategy_store: SQLiteStrategySpecStore,
        signal_store: SQLiteEodSignalStore,
        account_journal: AccountEventJournalPort,
        market_store: MarketWorkspaceStorePort,
        alert_service: TieredAlertService | None = None,
    ) -> WaveSchedulerSignalContext:
        """Bundle signal automation, strategy/signal stores, holdings, and alerts."""
        return WaveSchedulerSignalContext(
            eod_signal_automation=eod_signal_automation,
            strategy_store=strategy_store,
            signal_store=signal_store,
            alert_service=alert_service,
            account_journal=account_journal,
            market_store=market_store,
        )

    @provide
    def data_lake_wave_scheduler(
        self,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        writer: LakePartitionWriter,
        lake_reader: LakePartitionReader,
        backup: WorkstationBackupService,
        wave_sources: WaveSchedulerSources,
        signal_context: WaveSchedulerSignalContext,
    ) -> DataLakeWaveScheduler:
        """Provide decoupled 4-wave Data Layer v2 scheduler with Tier 1/2 gate."""
        raw_handlers = build_lake_wave_handlers(
            reference_store=reference_store,
            catalog_store=catalog_store,
            cn_bond_provider=wave_sources.cn_bond_provider,
            source_settings=wave_sources.source_settings,
            lake_reader=lake_reader,
            fallback_guard=wave_sources.fallback_guard,
            eltdx_emergency_adapter=wave_sources.capital_change_fetcher,
        )

        (
            _on_eod_signal_ready,
            _active_strategy_datasets,
            _active_strategy_requirements,
            _emitted_strategy_ids,
            _is_signal_emitted,
            _on_tier2_degraded_alert,
            _on_partial_hold_alert,
            _on_historical_tamper_blocked,
            _on_calendar_hole_detected,
        ) = _build_scheduler_signal_callbacks(
            catalog_store=catalog_store,
            signal_context=signal_context,
        )

        on_refresh_master = (
            (
                lambda _d: refresh_instrument_master_and_aliases(
                    reference_store=reference_store,
                    catalog_store=catalog_store,
                    source_settings=wave_sources.source_settings,
                )
            )
            if wave_sources.source_settings.tushare_token
            else None
        )
        weekly_reconciler = build_weekly_dividend_reconciler(
            lake_reader=lake_reader,
            reference_store=reference_store,
            catalog_store=catalog_store,
            capital_change_fetcher=wave_sources.capital_change_fetcher,
        )
        weekly_dual_source_auditor = build_weekly_dual_source_auditor(
            lake_reader=lake_reader,
            catalog_store=catalog_store,
            eltdx_adapter=wave_sources.capital_change_fetcher,
            source_settings=wave_sources.source_settings,
            priority_ts_codes_provider=lambda: _resolve_priority_audit_ts_codes(
                signal_context, reference_store
            ),
        )
        on_monthly_calendar_refresh = (
            (
                lambda d: refresh_trading_calendar(
                    reference_store=reference_store,
                    source_settings=wave_sources.source_settings,
                    target_date=d,
                )
            )
            if wave_sources.source_settings.tushare_token
            else None
        )
        raw_wave3_handlers = build_lake_wave3_handlers(
            cn_bond_provider=wave_sources.cn_bond_provider,
            source_settings=wave_sources.source_settings,
            lake_reader=lake_reader,
            reference_store=reference_store,
            catalog_store=catalog_store,
        )
        raw_wave4_handlers = build_lake_wave4_handlers(
            reference_store=reference_store,
            catalog_store=catalog_store,
            source_settings=wave_sources.source_settings,
            lake_reader=lake_reader,
        )
        raw_weekly_handlers = build_lake_weekly_handlers(
            reference_store=reference_store,
            catalog_store=catalog_store,
            source_settings=wave_sources.source_settings,
        )
        raw_monthly_handlers = build_lake_monthly_handlers(
            reference_store=reference_store,
            catalog_store=catalog_store,
            source_settings=wave_sources.source_settings,
            lake_reader=lake_reader,
        )

        return DataLakeWaveScheduler(
            reference_store=reference_store,
            catalog_store=catalog_store,
            lake_writer=writer,
            lake_reader=lake_reader,
            backup_service=backup,
            task_handlers={
                key: _adapt_wave_handler(fn) for key, fn in raw_handlers.items()
            },
            on_eod_signal_ready=_on_eod_signal_ready,
        ).with_hooks(
            WaveSchedulerHooks(
                wave_dataset_handlers={
                    **{
                        ("wave3", key): _adapt_wave_handler(fn)
                        for key, fn in raw_wave3_handlers.items()
                    },
                    **{
                        ("wave4", key): _adapt_wave_handler(fn)
                        for key, fn in raw_wave4_handlers.items()
                    },
                    **{
                        ("weekly", key): _adapt_wave_handler(fn)
                        for key, fn in raw_weekly_handlers.items()
                    },
                    **{
                        ("monthly", key): _adapt_wave_handler(fn)
                        for key, fn in raw_monthly_handlers.items()
                    },
                },
                on_refresh_master=on_refresh_master,
                on_weekly_dividend_reconcile=weekly_reconciler,
                on_weekly_dual_source_audit=weekly_dual_source_auditor,
                on_monthly_calendar_refresh=on_monthly_calendar_refresh,
                active_strategy_datasets_resolver=_active_strategy_datasets,
                active_strategy_requirements_resolver=_active_strategy_requirements,
                is_eod_signal_emitted=_is_signal_emitted,
                emitted_strategy_ids_resolver=_emitted_strategy_ids,
                on_tier2_degraded_alert=_on_tier2_degraded_alert,
                on_partial_hold_alert=_on_partial_hold_alert,
                on_historical_tamper_blocked=_on_historical_tamper_blocked,
                on_calendar_hole_detected=_on_calendar_hole_detected,
                refetch_instrument=build_equity_adj_refetcher_for_settings(
                    wave_sources.source_settings
                ),
                etf_refetch_instrument=build_etf_adj_refetcher_for_settings(
                    wave_sources.source_settings
                ),
                wave_context_factory=lambda: shared_tushare_wave_client(
                    wave_sources.source_settings
                ),
            )
        )

    @provide
    def wave_scheduler_facade(
        self,
        scheduler: DataLakeWaveScheduler,
    ) -> WaveSchedulerFacade:
        """Provide application-boundary facade over DataLakeWaveScheduler."""
        return WaveSchedulerFacade(scheduler)

    @provide
    def bootstrap_execution_config(
        self,
        doctor: DataLakeDoctor,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        writer: LakePartitionWriter,
        lake_reader: LakePartitionReader,
        wave_sources: WaveSchedulerSources,
        data_store_settings: DataStoreSettings,
    ) -> BootstrapExecutionConfig:
        """Provide unified ``DataLakeBootstrap`` execution config for Web `/system`."""

        def _make_bootstrap(
            start_date: date,
            end_date: date,
            target_datasets: tuple[str, ...],
        ) -> DataLakeBootstrap:
            fetchers = build_lake_bootstrap_fetchers(
                reference_store=reference_store,
                catalog_store=catalog_store,
                cn_bond_provider=wave_sources.cn_bond_provider,
                source_settings=wave_sources.source_settings,
                year_range=(start_date.year, end_date.year),
                dataset_keys=target_datasets,
                lake_reader=lake_reader,
            )
            return DataLakeBootstrap(
                reference_store=reference_store,
                catalog_store=catalog_store,
                lake_writer=writer,
                doctor=doctor,
                dq_gate=LakeDQGateService(
                    catalog_store=catalog_store,
                    refetch_instrument=build_equity_adj_refetcher_for_settings(
                        wave_sources.source_settings
                    ),
                ),
                sources=BootstrapSources(
                    calendar_fetcher=fetchers.calendar_fetcher,
                    instrument_fetcher=fetchers.instrument_fetcher,
                    yearly_dataset_fetcher=fetchers.yearly_dataset_fetcher,
                    dataset_keys=fetchers.dataset_keys,
                    alias_syncer=fetchers.alias_syncer,
                    quarterly_dataset_fetcher=fetchers.quarterly_dataset_fetcher,
                ),
            )

        return BootstrapExecutionConfig(
            bootstrap_factory=_make_bootstrap,
            state_root=data_store_settings.resolved_state_root,
            bootstrap_context_factory=lambda: shared_tushare_wave_client(
                wave_sources.source_settings
            ),
            fetch_lanes=wave_sources.source_settings.fetch_lanes,
        )

    @provide
    def system_v2_operator_actions(
        self,
        scheduler: DataLakeWaveScheduler,
        doctor: DataLakeDoctor,
        backup: WorkstationBackupService,
        fallback_guard: FuyaoEmergencyFallbackGuard,
        bootstrap_config: BootstrapExecutionConfig,
    ) -> SystemOperatorActions:
        """Provide operator action facade wired to unified ``DataLakeBootstrap``."""
        return SystemOperatorActions(
            wave_scheduler=scheduler,
            doctor=doctor,
            backup_service=backup,
            fallback_guard=fallback_guard,
            bootstrap_config=bootstrap_config,
        )

    @provide
    def system_data_health_query(
        self,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore,
        fallback_guard: FuyaoEmergencyFallbackGuard,
        source_settings: DataSourceSettings,
        lake_reader: LakePartitionReader,
        strategy_store: SQLiteStrategySpecStore,
    ) -> SystemDataHealthQueryService:
        """Provide read-only System v2 data health query service."""
        return SystemDataHealthQueryService(
            reference_store=reference_store,
            catalog_store=catalog_store,
            fallback_guard=fallback_guard,
            tushare_configured=bool(source_settings.tushare_token),
            fred_configured=bool(source_settings.fred_api_key),
            lake_reader=lake_reader,
            strategy_store=strategy_store,
        )

    @provide
    def watchlist_quotes_query(
        self,
        lake_market: LakeMarketReader,
        metadata_facade: MetadataQueryFacade,
    ) -> WatchlistQuotesQueryService:
        """Provide mixed-date / common-date Watchlist quotes service."""
        return WatchlistQuotesQueryService(
            lake_market=lake_market,
            metadata_facade=metadata_facade,
        )

    @provide
    def today_strategy_deps(
        self,
        strategy_run_store: StrategyRunLifecycleStore,
        strategy_artifacts: StrategyArtifactService,
        strategy_catalog: StrategyCatalogReader,
        strategy_store: SQLiteStrategySpecStore,
        signal_store: SQLiteEodSignalStore,
    ) -> TodayStrategyDeps:
        """Provide optional strategy and signal store bundle for Today v2."""
        return TodayStrategyDeps(
            strategy_run_store=strategy_run_store,
            strategy_artifacts=strategy_artifacts,
            strategy_catalog=strategy_catalog,
            strategy_store=strategy_store,
            signal_store=signal_store,
        )

    @provide
    def today_summary_query(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        account_journal: AccountEventJournalPort,
        strategy_deps: TodayStrategyDeps,
    ) -> TodaySummaryQueryService:
        """Provide Today Workspace v2 summary query service."""
        return TodaySummaryQueryService(
            lake_query=lake_query,
            reference_store=reference_store,
            catalog_store=catalog_store,
            account_journal=account_journal,
            strategy_deps=strategy_deps,
        )

    @provide
    def markets_v2_query(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        lake_reader: LakePartitionReader,
    ) -> MarketsQueryFacade:
        """Provide Markets v2 macro quadrants, industry heatmap, and ETF rotation."""
        return MarketsQueryFacade(
            lake_query=lake_query,
            reference_store=reference_store,
            catalog_store=catalog_store,
            lake_reader=lake_reader,
        )

    @provide
    def instrument_risk_profile_query(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
    ) -> InstrumentRiskProfileQueryService:
        """Provide per-instrument risk profile and event calendar query service."""
        return InstrumentRiskProfileQueryService(
            lake_query=lake_query,
            reference_store=reference_store,
            catalog_store=catalog_store,
        )

    @provide
    def factor_panel_builder(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        catalog_store: LakeCatalogStore,
        external_signal_store: ExternalAlphaSignalStorePort,
        data_store_settings: DataStoreSettings,
    ) -> FactorPanelBuilder:
        """Provide PIT-safe in-memory Lake v2 factor panel builder."""
        return FactorPanelBuilder(
            lake_query=lake_query,
            reference_store=reference_store,
            catalog_store=catalog_store,
            external_signal_store=external_signal_store,
            external_signal_allowed_dirs=(
                data_store_settings.resolved_external_signal_allowed_dirs
            ),
        )

    @provide
    def factor_lab_service(
        self,
        panel_builder: FactorPanelBuilder,
        custom_factor_store: CustomFactorStorePort,
        external_signal_store: ExternalAlphaSignalStorePort,
        data_store_settings: DataStoreSettings,
    ) -> FactorLabService:
        """Provide in-memory Factor Lab evaluation & correlation service."""
        return FactorLabService(
            panel_builder=panel_builder,
            custom_factor_store=custom_factor_store,
            external_signal_store=external_signal_store,
            field_dimension_lookup=lambda ds, col: (
                get_lake_field_contract(ds, col).dimension
            ),
            external_signal_allowed_dirs=(
                data_store_settings.resolved_external_signal_allowed_dirs
            ),
        )

    @provide
    def factor_combiner_service(
        self,
        panel_builder: FactorPanelBuilder,
    ) -> FactorCombinerService:
        """Provide lightweight multi-factor combiner with Drop-One attribution."""
        return FactorCombinerService(panel_builder=panel_builder)

    @provide
    def factor_lab_application_service(
        self,
        factor_lab: FactorLabService,
        factor_combiner: FactorCombinerService,
    ) -> FactorLabApplicationService:
        """Provide application-boundary facade for Factor Lab HTTP routes."""
        return FactorLabApplicationService(
            factor_lab=factor_lab,
            factor_combiner=factor_combiner,
        )

    @provide
    def dual_speed_backtest_service(
        self,
        panel_builder: FactorPanelBuilder,
        trial_counter_store: StrategyTrialCounterStorePort,
        data_store_settings: DataStoreSettings,
        validation: ValidationToolsPort,
    ) -> DualSpeedBacktestService:
        """Provide Track 1 screening, 2D sweep, walk-forward, capacity & DSR service."""
        return DualSpeedBacktestService(
            panel_builder=panel_builder,
            trial_counter_store=trial_counter_store,
            state_root=data_store_settings.resolved_state_root,
            validation=validation,
        )

    @provide
    def backtest_robustness_service(
        self,
        dual_speed: DualSpeedBacktestService,
        strategy_store: SQLiteStrategySpecStore,
        backtest_query: BacktestQueryFacade,
    ) -> BacktestRobustnessService:
        """Provide Stage N4C backtest robustness 3-pack service."""
        return BacktestRobustnessService(
            dual_speed=dual_speed,
            strategy_store=strategy_store,
            nav_series_loader=backtest_query.get_nav_series,
        )

    @provide
    def wave2_automation_stores(
        self,
        strategy_store: SQLiteStrategySpecStore,
        signal_store: SQLiteEodSignalStore,
        reference_store: ReferenceReaderPort,
        paper_store: PaperSessionStorePort,
        account_journal: AccountEventJournalPort,
        portfolio_store: SQLiteStrategyPortfolioStore,
        catalog_store: LakeCatalogStore,
    ) -> Wave2AutomationStores:
        """Provide store bundle for Wave 2 EOD signal automation."""
        return Wave2AutomationStores(
            strategy_store=strategy_store,
            signal_store=signal_store,
            reference_store=reference_store,
            paper_store=paper_store,
            account_journal=account_journal,
            portfolio_store=portfolio_store,
            catalog_store=catalog_store,
        )

    @provide
    def wave2_eod_signal_automation(
        self,
        stores: Wave2AutomationStores,
        panel_builder: FactorPanelBuilder,
        lake_query: LakeQueryService,
        operate_paper: OperatePaperSession,
        strategy_v3_service: StrategyService,
    ) -> Wave2EodSignalAutomation:
        """Provide Wave 2 EOD signal generation and mechanical Paper auto-follow."""

        def _load_track1_member_returns(
            strategy_ids: tuple[str, ...],
            as_of_date: date,
            lookback_days: int,
        ) -> dict[str, list[float]]:
            start_d = as_of_date - timedelta(
                days=max(30, int(lookback_days * 1.8) + 20)
            )
            per_strat: dict[str, dict[str, float]] = {}
            for sid in strategy_ids:
                try:
                    active_spec = stores.strategy_store.get_active(sid)
                    out = strategy_v3_service.run_fast_screen(
                        sid,
                        start_date=start_d,
                        end_date=as_of_date,
                        as_of_date=as_of_date,
                        record_trial=False,
                        version=active_spec.version
                        if active_spec is not None
                        else None,
                    )
                    per_strat[sid] = {
                        d: float(r)
                        for d, r in zip(
                            out.result.dates, out.result.daily_returns, strict=True
                        )
                    }
                except Exception:
                    return {}
            if not per_strat or not all(per_strat.values()):
                return {}
            common = sorted(
                set.intersection(*(set(m.keys()) for m in per_strat.values()))
            )[-lookback_days:]
            if not common:
                return {}
            return {sid: [per_strat[sid][d] for d in common] for sid in strategy_ids}

        return Wave2EodSignalAutomation(
            stores=replace(stores, member_returns_loader=_load_track1_member_returns),
            panel_builder=panel_builder,
            lake_query=lake_query,
            operate_paper=operate_paper,
            kill_switch_policy=default_wave2_kill_switch_policy(),
        )

    @provide
    def strategy_v3_service(
        self,
        strategy_store: SQLiteStrategySpecStore,
        dual_speed: DualSpeedBacktestService,
        lake_market: LakeMarketReader,
        backtest_services: BacktestServiceOptions,
        reference_store: ReferenceReaderPort,
        paper_store: PaperSessionStorePort,
        account_journal: AccountEventJournalPort,
    ) -> StrategyService:
        """Provide 5-block StrategySpec CRUD, diff, lifecycle & backtest service."""
        return StrategyService(
            store=strategy_store,
            dual_speed=dual_speed,
            runtime=StrategyRuntimeDeps(
                lake_market=lake_market,
                backtest_services=backtest_services,
                reference_store=reference_store,
                paper_store=paper_store,
                account_journal=account_journal,
            ),
        )

    @provide
    def strategy_portfolio_service(
        self,
        portfolio_store: SQLiteStrategyPortfolioStore,
        strategy_store: SQLiteStrategySpecStore,
        signal_store: SQLiteEodSignalStore,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        strategy_v3_service: StrategyService,
        wave2_automation: Wave2EodSignalAutomation,
    ) -> StrategyPortfolioService:
        """Provide multi-strategy StrategyPortfolio & cross-strategy netting service."""
        return StrategyPortfolioService(
            StrategyPortfolioDeps(
                portfolio_store=portfolio_store,
                strategy_store=strategy_store,
                signal_store=signal_store,
                reference_store=reference_store,
                lake_query=lake_query,
                strategy_v3_service=strategy_v3_service,
                wave2_automation=wave2_automation,
            )
        )

    @provide
    def screener_v2_service(
        self,
        screener_store: SQLiteScreenerStore,
        strategy_store: SQLiteStrategySpecStore,
        panel_builder: FactorPanelBuilder,
        reference_store: ReferenceReaderPort,
    ) -> ScreenerService:
        """Provide Block 1+2 Screener v2 runner, daily change list & draft converter."""
        return ScreenerService(
            screener_store=screener_store,
            strategy_store=strategy_store,
            panel_builder=panel_builder,
            reference_store=reference_store,
        )

    @provide
    def signals_v2_query_service(
        self,
        strategy_store: SQLiteStrategySpecStore,
        signal_store: SQLiteEodSignalStore,
        reference_store: ReferenceReaderPort,
        veto_store: SignalVetoStorePort,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
    ) -> SignalsQueryFacade:
        """Provide today's signals, pre-trade 1R sizing, and veto query service."""
        return SignalsQueryFacade(
            strategy_store=strategy_store,
            signal_store=signal_store,
            reference_store=reference_store,
            veto_store=veto_store,
            account_journal=account_journal,
            lake_query=lake_query,
            catalog_store=catalog_store,
        )

    @provide
    def active_strategy_generation_diff_service(
        self,
        strategy_store: SQLiteStrategySpecStore,
        signal_store: SQLiteEodSignalStore,
        catalog_store: LakeCatalogStore,
        wave2_automation: Wave2EodSignalAutomation,
    ) -> ActiveStrategyGenerationDiffService:
        """Provide read-only Active strategy generation recompute diff service."""
        return ActiveStrategyGenerationDiffService(
            strategy_store=strategy_store,
            signal_store=signal_store,
            catalog_store=catalog_store,
            wave2_automation=wave2_automation,
        )

    @provide
    def wave4_watermark_reader_port(
        self,
        catalog_store: LakeCatalogStore,
    ) -> Wave4WatermarkReaderPort:
        """Provide read-only Wave 4 watermark view for intraday pre-open checks."""
        return catalog_store

    @provide
    def lot_size_diagnostics_query_service(
        self,
        reference_store: ReferenceReaderPort,
        lake_query: LakeQueryService,
        account_journal: AccountEventJournalPort,
        strategy_store: SQLiteStrategySpecStore,
        signal_store: SQLiteEodSignalStore,
    ) -> LotSizeDiagnosticsQueryService:
        """Provide real-account NAV lot-size discretization diagnostics service."""
        return LotSizeDiagnosticsQueryService(
            reference_store=reference_store,
            lake_query=lake_query,
            account_journal=account_journal,
            strategy_store=strategy_store,
            signal_store=signal_store,
        )

    @provide
    def signal_veto_command_handler(
        self,
        veto_store: SignalVetoStorePort,
    ) -> SignalVetoCommandHandler:
        """Provide PA/ICT/Wyckoff signal veto persistence handler."""
        return SignalVetoCommandHandler(veto_store=veto_store)

    @provide
    def manual_ledger_mutation_port(
        self,
        manual_handler: ManualAccountCommandHandler,
        account_journal: AccountEventJournalPort,
    ) -> ManualLedgerMutationPort:
        """Bind immutable Manual trade booking & reversal adapter for signal plans."""
        return ManualAccountCommandLedgerAdapter(
            manual_handler,
            journal=account_journal,
        )

    @provide
    def review_cockpit_runtime_deps(
        self,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
        veto_store: SignalVetoStorePort,
        strategy_store: SQLiteStrategySpecStore,
        signal_store: SQLiteEodSignalStore,
        factor_lab: FactorLabService,
    ) -> ReviewCockpitRuntimeDeps:
        """Provide non-analysis dependencies for Review Cockpit composition wiring."""
        return ReviewCockpitRuntimeDeps(
            journal=account_journal,
            lake_query=lake_query,
            reference_store=lake_query.reference_store,
            catalog_store=catalog_store,
            veto_store=veto_store,
            strategy_store=strategy_store,
            signal_store=signal_store,
            factor_lab=factor_lab,
        )

    @provide
    def live_backtest_drift_runtime_deps(
        self,
        paper_store: PaperSessionStorePort,
        strategy_store: SQLiteStrategySpecStore,
        lake_market: LakeMarketReader,
        dual_speed: DualSpeedBacktestService,
        backtest_query: BacktestQueryFacade,
    ) -> LiveBacktestDriftRuntimeDeps:
        """Provide isolated Track 2 + Paper deps for live-vs-backtest drift."""

        def _run_isolated_track2(
            strategy_id: str,
            start_date: date,
            end_date: date,
            initial_cash: float,
            *,
            version: int | None = None,
            spec_hash: str | None = None,
        ) -> IsolatedTrack2Snapshot:
            return run_strategy_v3_track2_isolated_snapshot(
                Track2IsolatedSnapshotRequest(
                    strategy_id=strategy_id,
                    start_date=start_date,
                    end_date=end_date,
                    initial_cash=initial_cash,
                    version=version,
                    spec_hash=spec_hash,
                ),
                strategy_store=strategy_store,
                lake_market=lake_market,
                dual_speed=dual_speed,
            )

        return LiveBacktestDriftRuntimeDeps(
            paper_store=paper_store,
            isolated_track2_runner=_run_isolated_track2,
            backtest_query=backtest_query,
        )

    @provide
    def signal_execution_plan_service(
        self,
        store: SignalExecutionPlanStorePort,
        manual_ledger: ManualLedgerMutationPort,
        veto_store: SignalVetoStorePort,
    ) -> SignalExecutionPlanService:
        """Provide multi-fill signal execution plan orchestrator."""
        return SignalExecutionPlanService(
            store=store,
            manual_ledger=manual_ledger,
            clock=lambda: datetime.now(UTC),
            veto_store=veto_store,
        )

    @provide
    def backtest_divergence_query_service(
        self,
        backtest_query: BacktestQueryFacade,
        math_port: ResearchMathPort,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
    ) -> BacktestDivergenceQueryService:
        """Provide two-run backtest first-divergence-day comparison query service."""
        return BacktestDivergenceQueryService(
            backtest_query=backtest_query,
            math_port=math_port,
            lake_query=lake_query,
            reference_store=reference_store,
        )

    @provide
    def signal_batch_simulation_service(
        self,
        store: SignalExecutionPlanStorePort,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
    ) -> SignalBatchSimulationService:
        """Provide deterministic batch what-if & veto preview service."""
        return SignalBatchSimulationService(
            plan_store=store,
            account_journal=account_journal,
            lake_query=lake_query,
            reference_store=reference_store,
        )

    @provide
    def markets_calendar_service(
        self,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
        account_journal: AccountEventJournalPort,
        plan_store: SignalExecutionPlanStorePort,
        market_store: MarketWorkspaceStorePort,
    ) -> MarketsCalendarService:
        """Provide 3-source PIT Markets Event Calendar & personal events service."""
        return MarketsCalendarService(
            lake_query=lake_query,
            reference_store=reference_store,
            account_journal=account_journal,
            plan_store=plan_store,
            market_store=market_store,
            clock_fn=lambda: datetime.now(UTC),
        )

    @provide
    def market_workspace_service(
        self,
        market_store: MarketWorkspaceStorePort,
        plan_store: SignalExecutionPlanStorePort,
        screener_store: SQLiteScreenerStore,
        signal_store: SQLiteEodSignalStore,
        catalog_store: LakeCatalogStore,
        lake_query: LakeQueryService,
    ) -> MarketWorkspaceService:
        """Provide Watchlist CRUD, legacy import, observations & Chart dual-context."""
        return MarketWorkspaceService(
            market_store=market_store,
            plan_store=plan_store,
            screener_store=screener_store,
            signal_store=signal_store,
            catalog_store=catalog_store,
            lake_query=lake_query,
            clock_fn=lambda: datetime.now(UTC),
        )

    @provide
    def default_blind_replay_intraday_bar_loader(
        self,
    ) -> BlindReplayIntradayBarLoader | None:
        """Default optional 5m bar loader (overridden by composition root)."""
        return None

    @provide
    def research_workspace_service(
        self,
        research_store: ResearchWorkspaceStorePort,
        math_port: ResearchMathPort,
        factor_lab: FactorLabService,
        lake_query: LakeQueryService,
        catalog_store: LakeCatalogStore,
        intraday_bar_loader: BlindReplayIntradayBarLoader | None,
    ) -> ResearchWorkspaceService:
        """Provide study drafts, hypotheses, notes, ablation & blind replay."""
        return ResearchWorkspaceService(
            research_store=research_store,
            math_port=math_port,
            factor_lab=factor_lab,
            lake_query=lake_query,
            catalog_store=catalog_store,
            clock_fn=lambda: datetime.now(UTC),
            intraday_bar_loader=intraday_bar_loader,
        )
