"""Tests for App 层 DI Provider 结构和容器集成."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from dishka import Provider, Scope, make_container, provide
from ditto_application.commands.backtest import BacktestRunHandler
from ditto_application.commands.quality_check import CheckDataQualityHandler
from ditto_application.config.settings import ResearchExecutionSettings, TradingSettings
from ditto_application.processes.execution.backtest_process import (
    BacktestServiceOptions,
)
from ditto_application.processes.quality import (
    QualityBatchCoordinator,
    QualityCompletenessService,
    QualityPatrolService,
)
from ditto_application.providers.bundle import (
    AppAccountLedgerProvider,
    AppCommandProvider,
    AppPaperProvider,
    AppProcessProvider,
    get_app_providers,
    get_trading_calendar_range,
)
from ditto_application.providers.market import AppMarketQueryProvider
from ditto_application.providers.portfolio import AppPortfolioQueryProvider
from ditto_application.providers.strategy import AppStrategyQueryProvider
from ditto_application.queries.backtest import BacktestQueryFacade
from ditto_application.queries.ingestion_status import IngestionStatusQueryFacade
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.di import (
    LakeDataProvider,
    QualityProvider,
    RuntimeProvider,
)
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
from ditto_data.sources.protocols import SourceRegistryPort
from ditto_data.sources.source import DataSources
from ditto_platform.foundation import (
    DataCache,
    Environment,
    SQLitePool,
    WorkstationDatabase,
)
from ditto_platform.services.notification import AlertManager
from ditto_strategy.runs.artifact_evidence import ArtifactFileLayout

_secondary_mock = MagicMock(spec=SecondaryBarsSourceProtocol)


class _TestConfigProvider(Provider):
    scope = Scope.APP

    def __init__(self, data_root: Path) -> None:
        super().__init__()
        self._data_root = data_root

    @provide
    def environment(self) -> Environment:
        return Environment.TESTING

    @provide
    def data_store_settings(self) -> DataStoreSettings:
        return DataStoreSettings(data_root=self._data_root)

    @provide
    def data_source_settings(self) -> DataSourceSettings:
        return DataSourceSettings()

    @provide
    def dq_settings(self) -> DQSettings:
        return DQSettings(environment="testing", config_root=self._data_root)

    @provide
    def data_root(self) -> Path:
        return self._data_root

    @provide
    def trading_settings(self) -> TradingSettings:
        return TradingSettings()

    @provide
    def artifact_file_layout(self) -> ArtifactFileLayout:
        return ArtifactFileLayout(self._data_root / "strategy-artifacts")

    @provide
    def research_execution_settings(self) -> ResearchExecutionSettings:
        return ResearchExecutionSettings()

    @provide
    def data_cache(self) -> DataCache[Any]:
        return DataCache(ttl_seconds=300, max_size=100)


class _TestWorkstationStorageProvider(Provider):
    scope = Scope.APP

    @provide
    def sqlite_pool(self, settings: DataStoreSettings) -> Iterator[SQLitePool]:
        database = settings.resolved_workstation_sqlite_path
        database.parent.mkdir(parents=True, exist_ok=True)
        pool = SQLitePool(str(database))
        try:
            yield pool
        finally:
            pool.close_all()

    @provide
    def workstation_database(self, sqlite_pool: SQLitePool) -> WorkstationDatabase:
        return WorkstationDatabase(sqlite_pool)


def _sources_provider() -> Provider:
    class SourcesProvider(Provider):
        scope = Scope.APP

        @provide
        def data_sources(self) -> DataSources:
            return DataSources(tushare=MagicMock(), fred=None)

        @provide
        def exchange_transformers(self) -> ExchangeTransformers:
            return ExchangeTransformers(tushare=MagicMock())

        @provide
        def source_registry_port(self) -> SourceRegistryPort:
            from ditto_data.di.sources import build_lake_source_registry

            return build_lake_source_registry()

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
            ]
            return svc

        @provide
        def market_service(self) -> MarketService:
            return MagicMock(spec=MarketService)

    return RuntimeDepsProvider()


def _notification_provider() -> Provider:
    class NotificationProvider(Provider):
        scope = Scope.APP

        @provide
        def alert_manager(self) -> AlertManager:
            return MagicMock(spec=AlertManager)

    return NotificationProvider()


class _GoldenNoneProvider(Provider):
    scope = Scope.APP

    @provide
    def golden_dataset_spec(self) -> GoldenDatasetSpec | None:
        return None


class _ProtocolAdapterProvider(Provider):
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


class TestAppProviderStructure:
    def test_get_app_providers_returns_eight_providers(self) -> None:
        providers = get_app_providers()
        assert len(providers) == 8
        assert any(
            isinstance(provider, AppAccountLedgerProvider) for provider in providers
        )
        assert any(isinstance(provider, AppPaperProvider) for provider in providers)
        names = [type(p).__name__ for p in providers]
        assert names == [
            "AppAccountLedgerProvider",
            "AppPaperProvider",
            "AppCommandProvider",
            "AppLakeProvider",
            "AppMarketQueryProvider",
            "AppStrategyQueryProvider",
            "AppPortfolioQueryProvider",
            "AppProcessProvider",
        ]

    def test_app_market_query_provider_methods(self) -> None:
        provider = AppMarketQueryProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "market_query_facade",
            "metadata_query_facade",
            "capital_query_facade",
            "fundamental_query_facade",
            "macro_query_facade",
            "universe_query_facade",
            "ingestion_status_query_facade",
        }
        assert expected.issubset(method_names)

    def test_app_strategy_query_provider_methods(self) -> None:
        provider = AppStrategyQueryProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "backtest_trade_query_facade",
            "backtest_artifact_reader",
            "backtest_query_facade",
            "run_read_model",
            "research_catalog_query_facade",
        }
        assert expected.issubset(method_names)

    def test_app_portfolio_query_provider_methods(self) -> None:
        provider = AppPortfolioQueryProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "portfolio_comparison_query",
            "portfolio_comparison_source",
            "portfolio_scenario_preview_query",
            "history_comparison_query",
            "strategy_signal_suggestion_query",
        }
        assert expected.issubset(method_names)

    def test_app_command_provider_methods(self) -> None:
        provider = AppCommandProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "check_data_quality_handler",
            "backtest_run_handler",
            "cancel_run_handler",
            "retry_run_handler",
        }
        assert expected.issubset(method_names)

    def test_app_process_provider_methods(self) -> None:
        provider = AppProcessProvider()
        method_names = {name for name in dir(provider) if not name.startswith("_")}
        expected = {
            "compile_cache_service",
            "backtest_services",
            "quality_batch_coordinator",
            "quality_completeness_service",
            "quality_patrol_service",
        }
        assert expected.issubset(method_names)

    def test_ingestion_status_query_facade_receives_lake_market(self) -> None:
        provider = AppMarketQueryProvider()
        lake_market = MagicMock()
        facade = provider.ingestion_status_query_facade(lake_market=lake_market)
        assert isinstance(facade, IngestionStatusQueryFacade)
        assert facade._lake_market is lake_market


class TestAppProviderIntegration:
    @pytest.fixture
    def app_container(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
        from ditto_analysis.di import AnalysisStorageProvider
        from ditto_execution.di import ExecutionStorageProvider
        from ditto_features.di import FeaturesStorageProvider
        from ditto_strategy.di import get_strategy_providers

        monkeypatch.setenv("ENVIRONMENT", "testing")
        monkeypatch.setenv("DITTO_DATA_ROOT", tmp_path.as_posix())
        from apps.backend.tests.fixtures.fresh_runtime import create_fresh_runtime

        create_fresh_runtime(tmp_path)

        container = make_container(
            _TestConfigProvider(tmp_path),
            _TestWorkstationStorageProvider(),
            QualityProvider(),
            _sources_provider(),
            _GoldenNoneProvider(),
            RuntimeProvider(),
            LakeDataProvider(),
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

    def test_query_process_and_command_services_resolved(self, app_container) -> None:
        assert isinstance(
            app_container.get(IngestionStatusQueryFacade),
            IngestionStatusQueryFacade,
        )
        assert isinstance(
            app_container.get(BacktestQueryFacade),
            BacktestQueryFacade,
        )
        assert isinstance(
            app_container.get(BacktestServiceOptions),
            BacktestServiceOptions,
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
            app_container.get(CheckDataQualityHandler),
            CheckDataQualityHandler,
        )
        assert isinstance(
            app_container.get(BacktestRunHandler),
            BacktestRunHandler,
        )


class TestTradingCalendarRange:
    def test_default_and_custom_values(self) -> None:
        assert get_trading_calendar_range(TradingSettings()) == (
            "2020-01-01",
            "2030-12-31",
        )
        custom = TradingSettings(
            trading_calendar_start="2019-06-01",
            trading_calendar_end="2040-06-30",
        )
        assert get_trading_calendar_range(custom) == ("2019-06-01", "2040-06-30")
