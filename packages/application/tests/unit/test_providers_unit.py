"""Tests for App 层 DI Provider 结构和容器集成."""

import inspect
from pathlib import Path
from typing import Any, get_type_hints
from unittest.mock import MagicMock

import pytest
from dishka import Provider, Scope, make_container, provide
from ditto_application.artifact_evidence import ArtifactFileLayout
from ditto_application.builders import (
    BacktestRuntimeBuilder,
    StrategyRuntimeBuilder,
    StrategyServiceFactory,
)
from ditto_application.builders.node_pipeline_builder import NodePipelineBuilder
from ditto_application.commands.account import ImportAccountBaselineHandler
from ditto_application.commands.quality_check import CheckDataQualityHandler
from ditto_application.commands.trade import ProjectedFillCorrectionAdapter
from ditto_application.processes.execution.manual_sizing import (
    AShareTradeDateResolver,
    ManualSizingContextBuilder,
)
from ditto_application.processes.execution.prepare_strategy_inputs import (
    PrepareStrategyInputs,
)
from ditto_application.processes.execution.replay_process import (
    ReplayProcess,
)
from ditto_application.processes.execution.signal_package import SignalPackagePublisher
from ditto_application.processes.execution.strategy_run_process import StrategyFacade
from ditto_application.processes.materialization.orchestrator import (
    DerivedMaterializationOrchestrator,
    MaterializationRuntimePorts,
)
from ditto_application.processes.quality import (
    QualityBatchCoordinator,
    QualityCompletenessService,
    QualityPatrolService,
)
from ditto_application.processes.selection.facade import SelectionWorkspaceFacade
from ditto_application.processes.selection.run_industry_and_security_selection import (
    RunIndustryAndSecuritySelection,
)
from ditto_application.providers import (
    AppAccountLedgerProvider,
    AppBuilderFactory,
    AppCommandProvider,
    AppPaperProvider,
    AppProcessProvider,
    AppSelectionProvider,
    get_app_providers,
)
from ditto_application.providers_market import AppMarketQueryProvider
from ditto_application.providers_portfolio import AppPortfolioQueryProvider
from ditto_application.providers_strategy import AppStrategyQueryProvider
from ditto_application.queries.catalog import CatalogQueryFacade
from ditto_application.queries.derived import DerivedQueryFacade
from ditto_application.queries.industry_rotations import IndustryRotationQueryService
from ditto_application.queries.ingestion_status import IngestionStatusQueryFacade
from ditto_application.queries.lineage import LineageQueryFacade
from ditto_application.queries.selection_runs import SelectionRunQueryService
from ditto_application.queries.source import SourceDataPort
from ditto_application.settings import ResearchExecutionSettings, TradingSettings
from ditto_application.validation_contracts import ValidationToolsPort
from ditto_data.catalog import InMemoryDataCatalog
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.di import (
    LakeV2DataProvider,
    QualityProvider,
    RuntimeProvider,
)
from ditto_data.lineage import InMemoryDataLineage
from ditto_data.quality.config import DQSettings
from ditto_data.quality.golden import GoldenDatasetSpec
from ditto_data.quality.protocols import (
    AdjFactorReconcileContextProtocol,
    ComparisonStoreProtocol,
    InstrumentStoreProtocol,
    SecondaryAdjustmentEventsSourceProtocol,
    SecondaryBarsSourceProtocol,
    SecondaryFinancialsSourceProtocol,
    SecondaryFundNavSourceProtocol,
    SecondaryIndexBarsSourceProtocol,
)
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService
from ditto_data.sources.exchange_transformers import ExchangeTransformers
from ditto_data.sources.source import DataSources
from ditto_platform.foundation import DataCache, Environment
from ditto_platform.services.notification import AlertManager
from ditto_strategy.alpha.node_registry import NodeRegistry

_secondary_mock = MagicMock(spec=SecondaryBarsSourceProtocol)

# ---------------------------------------------------------------------------
# Test fixtures: 辅助 Provider（替代 Interfaces 层 ConfigProvider）
# ---------------------------------------------------------------------------


class _TestConfigProvider(Provider):
    """测试用最小配置 Provider — 替代 ditto_apps.registry.infra.ConfigProvider."""

    scope = Scope.APP

    def __init__(self, data_root: Path) -> None:
        super().__init__()
        self._data_root = data_root

    @provide
    def environment(self) -> Environment:
        """提供测试环境枚举。"""
        return Environment.TESTING

    @provide
    def data_store_settings(self) -> DataStoreSettings:
        """提供测试用数据存储配置."""
        return DataStoreSettings(data_root=self._data_root)

    @provide
    def data_source_settings(self) -> DataSourceSettings:
        """提供无外部凭据的测试数据源配置。"""
        return DataSourceSettings()

    @provide
    def dq_settings(self) -> DQSettings:
        """Provide the explicit quality configuration required by QualityProvider."""
        return DQSettings(environment="testing", config_root=self._data_root)

    @provide
    def data_root(self) -> Path:
        """提供数据根目录路径."""
        return self._data_root

    @provide
    def trading_settings(self) -> TradingSettings:
        """提供测试用交易配置."""
        return TradingSettings()

    @provide
    def artifact_file_layout(self) -> ArtifactFileLayout:
        """提供测试用证据文件布局（票 local-034，隔离在 data root 下）。"""
        return ArtifactFileLayout(self._data_root / "strategy-artifacts")

    @provide
    def research_execution_settings(self) -> ResearchExecutionSettings:
        """提供测试用物化实现身份配置。"""
        return ResearchExecutionSettings()

    @provide
    def data_cache(self) -> DataCache[Any]:  # type: ignore[misc]
        """提供测试用内存缓存."""
        return DataCache(ttl_seconds=300, max_size=100)


def _sources_provider() -> Provider:
    class SourcesProvider(Provider):
        scope = Scope.APP

        @provide
        def data_sources(self) -> DataSources:
            return DataSources(tushare=MagicMock(), fred=None)

        @provide
        def exchange_transformers(self) -> ExchangeTransformers:
            return ExchangeTransformers(tushare=MagicMock())

    return SourcesProvider()


def _runtime_deps_provider() -> Provider:
    class RuntimeDepsProvider(Provider):
        scope = Scope.APP

        @provide
        def metadata_service(self) -> MetadataService:
            svc = MagicMock(spec=MetadataService)
            svc.list_trading_days.return_value = [
                "2026-04-06",
                "2026-04-07",
                "2026-04-08",
                "2026-04-09",
                "2026-04-10",
                "2026-04-13",
                "2026-04-14",
                "2026-04-15",
                "2026-04-16",
                "2026-04-17",
            ]
            return svc

        @provide
        def market_service(self) -> MarketService:
            return MagicMock(spec=MarketService)

    return RuntimeDepsProvider()


def _notification_provider() -> Provider:
    """测试用通知 Provider — 提供 mock AlertManager."""

    class NotificationProvider(Provider):
        scope = Scope.APP

        @provide
        def alert_manager(self) -> AlertManager:
            return MagicMock(spec=AlertManager)

    return NotificationProvider()


class _GoldenNoneProvider(Provider):
    """测试用 GoldenDatasetSpec mock Provider — 返回 None."""

    scope = Scope.APP

    @provide
    def golden_dataset_spec(self) -> GoldenDatasetSpec | None:
        return None


class _ProtocolAdapterProvider(Provider):
    """测试用 Protocol 适配器 — 桥接 concrete mock → Protocol 接口."""

    scope = Scope.APP

    @provide
    def secondary_bars_source_protocol(self) -> SecondaryBarsSourceProtocol:
        return _secondary_mock

    @provide
    def secondary_adjustment_events_source_protocol(
        self,
    ) -> SecondaryAdjustmentEventsSourceProtocol:
        return MagicMock(spec=SecondaryAdjustmentEventsSourceProtocol)

    @provide
    def adj_factor_reconcile_context(self) -> AdjFactorReconcileContextProtocol:
        return MagicMock(spec=AdjFactorReconcileContextProtocol)

    @provide
    def secondary_index_bars_source_protocol(
        self,
    ) -> SecondaryIndexBarsSourceProtocol:
        return MagicMock(spec=SecondaryIndexBarsSourceProtocol)

    @provide
    def secondary_financials_source_protocol(
        self,
    ) -> SecondaryFinancialsSourceProtocol:
        return MagicMock(spec=SecondaryFinancialsSourceProtocol)

    @provide
    def secondary_fund_nav_source_protocol(
        self,
    ) -> SecondaryFundNavSourceProtocol:
        return MagicMock(spec=SecondaryFundNavSourceProtocol)

    @provide
    def comparison_store_protocol(self) -> ComparisonStoreProtocol:
        return MagicMock(spec=ComparisonStoreProtocol)

    @provide
    def instrument_store_protocol(self) -> InstrumentStoreProtocol:
        return MagicMock(spec=InstrumentStoreProtocol)

    @provide
    def validation_tools_port(self) -> ValidationToolsPort:
        return MagicMock(spec=ValidationToolsPort)

    @provide
    def source_data_port(self) -> SourceDataPort:
        return MagicMock(spec=SourceDataPort)


# ---------------------------------------------------------------------------
# 结构测试:验证 Provider 类拥有正确的 provide 方法
# ---------------------------------------------------------------------------


class _SnapshotReaderStub:
    """Minimal ProviderSnapshotReader stand-in for structure assertions."""

    def get_snapshot(self, snapshot_id: str):  # pragma: no cover - stub
        return None

    def get_observed_at(self, snapshot_id: str):  # pragma: no cover - stub
        return None

    def get_predecessor(self, snapshot_id: str):  # pragma: no cover - stub
        return None

    def list_snapshots(self, **_filters):  # pragma: no cover - stub
        return ()


class TestAppProviderStructure:
    """验证 App 层 Provider 结构."""

    def test_get_app_providers_returns_ten_providers(self) -> None:
        """get_app_providers() 应返回 10 个职责内聚的 Provider 实例."""
        providers = get_app_providers()
        assert len(providers) == 10
        assert any(
            isinstance(provider, AppAccountLedgerProvider) for provider in providers
        )
        assert any(isinstance(provider, AppPaperProvider) for provider in providers)
        assert any(isinstance(provider, AppSelectionProvider) for provider in providers)
        names = [type(p).__name__ for p in providers]
        assert "AppAccountLedgerProvider" in names
        assert "AppPaperProvider" in names
        assert "AppCommandProvider" in names
        assert "AppLakeV2Provider" in names
        assert "AppMarketQueryProvider" in names
        assert "AppStrategyQueryProvider" in names
        assert "AppPortfolioQueryProvider" in names
        assert "AppProcessProvider" in names
        assert "AppSelectionProvider" in names
        assert "AppBuilderFactory" in names

    def test_app_market_query_provider_methods(self) -> None:
        """AppMarketQueryProvider 应包含市场数据查询的 provide 方法."""
        provider = AppMarketQueryProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "derived_artifact_reader",
            "factor_evaluation_facade",
            "derived_query_facade",
            "market_query_facade",
            "source_query_facade",
            "research_dataset_query",
            "catalog_query_facade",
            "metadata_query_facade",
            "capital_query_facade",
            "fundamental_query_facade",
            "macro_query_facade",
            "fx_query_facade",
            "commodity_query_facade",
            "universe_query_facade",
            "ingestion_status_query_facade",
        }
        assert expected.issubset(method_names)

    def test_app_strategy_query_provider_methods(self) -> None:
        """AppStrategyQueryProvider 应包含策略/回测查询的 provide 方法."""
        provider = AppStrategyQueryProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "backtest_trade_query_facade",
            "backtest_artifact_reader",
            "backtest_query_facade",
            "run_read_model",
            "strategy_query_facade",
            "lineage_query_facade",
            "comparison_query_facade",
        }
        assert expected.issubset(method_names)

    def test_app_portfolio_query_provider_methods(self) -> None:
        """AppPortfolioQueryProvider 应包含组合/交易查询的 provide 方法."""
        provider = AppPortfolioQueryProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "daily_decision_query_facade",
            "portfolio_comparison_evidence_query",
            "portfolio_comparison_query",
            "portfolio_comparison_source",
            "portfolio_scenario_preview_query",
            "trade_query_facade",
            "portfolio_actual_query_facade",
            "signal_query_facade",
            "signal_deviation_query_facade",
        }
        assert expected.issubset(method_names)

    def test_app_command_provider_methods(self) -> None:
        """AppCommandProvider 应包含核心命令的 provide 方法."""
        provider = AppCommandProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "check_data_quality_handler",
        }
        assert expected.issubset(method_names)

    def test_account_baseline_handler_receives_both_aggregate_ports(self) -> None:
        """Provider wiring must preserve complete replacement audit evidence."""
        provider = AppCommandProvider()
        account_port = MagicMock()
        position_port = MagicMock()

        handler = provider.import_account_baseline_handler(
            account_port=account_port,
            position_port=position_port,
        )

        assert isinstance(handler, ImportAccountBaselineHandler)
        assert handler._account_port is account_port
        assert handler._position_port is position_port

    def test_projected_fill_correction_adapter_wires_all_atomic_ports(self) -> None:
        """Reconciliation provider must not expose a raw fill-only correction."""
        provider = AppCommandProvider()
        intent_port = MagicMock()
        fill_port = MagicMock()
        position_port = MagicMock()
        tracker = MagicMock()
        opening_baseline_resolver = MagicMock()

        adapter = provider.projected_fill_correction_adapter(
            intent_port=intent_port,
            fill_port=fill_port,
            position_port=position_port,
            manual_tracker=tracker,
            opening_baseline_resolver=opening_baseline_resolver,
        )

        assert isinstance(adapter, ProjectedFillCorrectionAdapter)
        assert adapter._intent is intent_port
        assert adapter._fill is fill_port
        assert adapter._position is position_port
        assert adapter._tracker is tracker
        assert adapter._opening_baseline is opening_baseline_resolver

    def test_app_process_provider_methods(self) -> None:
        """AppProcessProvider 应包含 provide 方法."""
        provider = AppProcessProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "compile_cache_service",
            "derived_input_provider",
            "derived_materialization_orchestrator",
            "quality_batch_coordinator",
            "quality_completeness_service",
            "quality_patrol_service",
            "manual_sizing_context_builder",
            "a_share_trade_date_resolver",
        }
        assert expected.issubset(method_names)

    def test_replay_provider_wires_replay_process(self) -> None:
        provider = AppProcessProvider()
        strategy_artifacts = MagicMock()
        process = provider.replay_process(
            strategy_facade=MagicMock(),
            artifact_service=strategy_artifacts,
            run_model=MagicMock(),
            evidence_layout=MagicMock(),
        )

        assert isinstance(process, ReplayProcess)

    def test_quality_batch_coordinator_provider_wires_application_dependencies(
        self,
    ) -> None:
        provider = AppProcessProvider()
        patrol = MagicMock()
        metadata = MagicMock()
        lake_market = MagicMock()
        alert_manager = MagicMock()

        coordinator = provider.quality_batch_coordinator(
            quality_patrol_service=patrol,
            metadata_facade=metadata,
            lake_market=lake_market,
            alert_manager=alert_manager,
        )

        assert isinstance(coordinator, QualityBatchCoordinator)
        assert coordinator._patrol is patrol
        assert coordinator._metadata is metadata
        assert coordinator._lake_market is lake_market
        assert coordinator._alert_manager is alert_manager

    def test_quality_completeness_provider_wires_market_facade(self) -> None:
        provider = AppProcessProvider()
        market = MagicMock()

        service = provider.quality_completeness_service(market_facade=market)

        assert isinstance(service, QualityCompletenessService)
        assert service._market is market

    def test_signal_package_provider_reuses_sizing_snapshot_and_runtime_ports(
        self,
    ) -> None:
        """Publisher 必须复用带 sizing 的 snapshot，并注入 fill/date/lake 事实源。"""
        provider_source = AppProcessProvider.__dict__["signal_package_publisher"]
        signature = inspect.signature(provider_source.origin)

        assert list(signature.parameters) == [
            "self",
            "snapshot_process",
            "intent_port",
            "fill_port",
            "date_resolver",
            "artifact_service",
            "lake_market",
        ]

    def test_materialization_orchestrator_provider_accepts_runtime_ports(self) -> None:
        """Materialization orchestrator provider should consume assembled ports."""
        provider_source = AppProcessProvider.__dict__[
            "derived_materialization_orchestrator"
        ]
        provider_origin = provider_source.origin
        signature = inspect.signature(provider_origin)
        public_params = [
            param for param in signature.parameters.values() if param.name != "self"
        ]
        hints = get_type_hints(provider_origin)

        assert [param.name for param in public_params] == ["ports"]
        assert hints["ports"] is MaterializationRuntimePorts
        assert hints["return"] is DerivedMaterializationOrchestrator

    def test_app_builder_factory_methods(self) -> None:
        """AppBuilderFactory 应包含 runtime 与 node compiler provide 方法."""
        provider = AppBuilderFactory()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "node_registry",
            "node_pipeline_builder",
            "strategy_runtime_builder",
            "backtest_runtime_builder",
            "prepare_strategy_inputs",
            "strategy_service_factory",
            "strategy_facade",
        }
        assert expected.issubset(method_names)

    def test_lineage_query_facade_receives_data_readers(self) -> None:
        """LineageQueryFacade 应接收 lineage/catalog/Lake v2 读取端口。"""
        provider = AppStrategyQueryProvider()
        lineage_reader = InMemoryDataLineage()
        catalog_reader = InMemoryDataCatalog()
        lake_market = MagicMock()
        facade = provider.lineage_query_facade(
            run_service=MagicMock(),
            data_lineage_reader=lineage_reader,
            data_catalog_reader=catalog_reader,
            lake_market=lake_market,
        )

        assert isinstance(facade, LineageQueryFacade)
        assert facade._data_lineage_reader is lineage_reader
        assert facade._data_catalog_reader is catalog_reader
        assert facade._lake_market is lake_market

    def test_catalog_query_facade_receives_data_catalog_reader(self) -> None:
        """CatalogQueryFacade 应接收 catalog reader 与 Lake v2 读取端口。"""
        provider = AppMarketQueryProvider()
        reader = InMemoryDataCatalog()
        lake_market = MagicMock()
        facade = provider.catalog_query_facade(
            data_catalog_reader=reader,
            lake_market=lake_market,
        )

        assert isinstance(facade, CatalogQueryFacade)
        assert facade._data_catalog_reader is reader
        assert facade._lake_market is lake_market

    def test_ingestion_status_query_facade_receives_data_catalog_reader(self) -> None:
        """IngestionStatusQueryFacade 应接收 Lake v2 与 catalog reader."""
        provider = AppMarketQueryProvider()
        reader = InMemoryDataCatalog()
        lake_market = MagicMock()
        facade = provider.ingestion_status_query_facade(
            lake_market=lake_market,
            data_catalog_reader=reader,
        )

        assert isinstance(facade, IngestionStatusQueryFacade)
        assert facade._data_catalog_reader is reader
        assert facade._lake_market is lake_market


# ---------------------------------------------------------------------------
# 集成测试:验证 App Provider 可以在完整容器中正确解析服务
# ---------------------------------------------------------------------------


class TestAppProviderIntegration:
    """验证 App 层 Provider 与完整容器的集成."""

    @pytest.fixture
    def app_container(self, monkeypatch, tmp_path):
        """构建包含所有层级的完整测试容器."""
        from ditto_analysis.di import AnalysisStorageProvider
        from ditto_execution.di import ExecutionStorageProvider
        from ditto_features.di import FeaturesStorageProvider
        from ditto_strategy.di import get_strategy_providers

        monkeypatch.setenv("ENVIRONMENT", "testing")
        monkeypatch.setenv("DITTO_DATA_ROOT", tmp_path.as_posix())
        monkeypatch.setenv("SQLITE_PATH", (tmp_path / "metadata.sqlite").as_posix())

        container = make_container(
            _TestConfigProvider(tmp_path),
            QualityProvider(),
            _sources_provider(),
            _GoldenNoneProvider(),
            RuntimeProvider(),
            LakeV2DataProvider(),
            FeaturesStorageProvider(),
            AnalysisStorageProvider(),
            ExecutionStorageProvider(),
            *get_strategy_providers(),
            _notification_provider(),
            _ProtocolAdapterProvider(),
            *get_app_providers(),
            _runtime_deps_provider(),
        )
        yield container
        container.close()

    def test_query_services_resolved(self, app_container) -> None:
        """AppMarketQueryProvider 的服务应可从容器解析."""
        assert isinstance(app_container.get(DerivedQueryFacade), DerivedQueryFacade)
        assert isinstance(app_container.get(CatalogQueryFacade), CatalogQueryFacade)

    def test_process_services_resolved(self, app_container) -> None:
        """AppProcessProvider 的服务应可从容器解析."""
        assert isinstance(
            app_container.get(DerivedMaterializationOrchestrator),
            DerivedMaterializationOrchestrator,
        )
        assert isinstance(app_container.get(QualityPatrolService), QualityPatrolService)
        assert isinstance(
            app_container.get(QualityBatchCoordinator), QualityBatchCoordinator
        )
        assert isinstance(
            app_container.get(QualityCompletenessService),
            QualityCompletenessService,
        )
        assert isinstance(
            app_container.get(ManualSizingContextBuilder),
            ManualSizingContextBuilder,
        )
        assert isinstance(
            app_container.get(AShareTradeDateResolver),
            AShareTradeDateResolver,
        )
        assert isinstance(
            app_container.get(SignalPackagePublisher),
            SignalPackagePublisher,
        )
        assert isinstance(
            app_container.get(RunIndustryAndSecuritySelection),
            RunIndustryAndSecuritySelection,
        )
        assert isinstance(
            app_container.get(SelectionWorkspaceFacade),
            SelectionWorkspaceFacade,
        )
        assert isinstance(
            app_container.get(SelectionRunQueryService),
            SelectionRunQueryService,
        )
        assert isinstance(
            app_container.get(IndustryRotationQueryService),
            IndustryRotationQueryService,
        )

    def test_builder_services_resolved(self, app_container) -> None:
        """AppBuilderFactory 的服务应可从容器解析."""
        assert isinstance(app_container.get(NodeRegistry), NodeRegistry)
        assert isinstance(
            app_container.get(NodePipelineBuilder),
            NodePipelineBuilder,
        )
        assert isinstance(
            app_container.get(StrategyRuntimeBuilder),
            StrategyRuntimeBuilder,
        )
        assert isinstance(
            app_container.get(BacktestRuntimeBuilder),
            BacktestRuntimeBuilder,
        )
        assert isinstance(
            app_container.get(PrepareStrategyInputs),
            PrepareStrategyInputs,
        )
        assert isinstance(
            app_container.get(StrategyServiceFactory),
            StrategyServiceFactory,
        )
        assert isinstance(app_container.get(StrategyFacade), StrategyFacade)

    def test_command_services_resolved(self, app_container) -> None:
        """AppCommandProvider 的服务应可从容器解析."""
        assert isinstance(
            app_container.get(CheckDataQualityHandler),
            CheckDataQualityHandler,
        )

    def test_manual_tracker_receives_trading_calendar(self, app_container) -> None:
        """ManualTracker 应从 MetadataService 加载交易日历（非空 tuple）."""
        from ditto_application.processes.execution.manual_tracker import ManualTracker

        tracker = app_container.get(ManualTracker)
        assert isinstance(tracker, ManualTracker)
        assert isinstance(tracker._calendar, tuple)
        assert len(tracker._calendar) > 0


# ---------------------------------------------------------------------------
# 日期范围配置测试
# ---------------------------------------------------------------------------


class TestTradingCalendarRange:
    """测试 get_trading_calendar_range 类型化配置."""

    def test_default_values(self) -> None:
        """默认 TradingSettings 应返回默认日期范围."""
        from ditto_application.providers import get_trading_calendar_range

        settings = TradingSettings()
        start, end = get_trading_calendar_range(settings)
        assert start == "2020-01-01"
        assert end == "2030-12-31"

    def test_custom_values(self) -> None:
        """自定义 TradingSettings 应返回自定义日期范围."""
        from ditto_application.providers import get_trading_calendar_range

        settings = TradingSettings(
            trading_calendar_start="2019-06-01",
            trading_calendar_end="2040-06-30",
        )
        start, end = get_trading_calendar_range(settings)
        assert start == "2019-06-01"
        assert end == "2040-06-30"

    def test_only_start_customized(self) -> None:
        """仅自定义 START 时 END 应保持默认值."""
        from ditto_application.providers import get_trading_calendar_range

        settings = TradingSettings(trading_calendar_start="2018-01-01")
        start, end = get_trading_calendar_range(settings)
        assert start == "2018-01-01"
        assert end == "2030-12-31"

    def test_env_alias_populates_settings(self) -> None:
        """TradingSettings 应通过构造参数覆盖默认值."""
        settings = TradingSettings(
            trading_calendar_start="2021-03-01",
            trading_calendar_end="2035-06-30",
        )
        assert settings.trading_calendar_start == "2021-03-01"
        assert settings.trading_calendar_end == "2035-06-30"
