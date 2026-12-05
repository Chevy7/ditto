"""App Query 层 DI Provider — 市场数据查询服务注册。"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_data.catalog import DataCatalogReader
from ditto_data.catalog.provider_payload import ProviderPayloadReader
from ditto_data.catalog.snapshot_reader import SnapshotReadService
from ditto_data.catalog.source_health_evidence import SourceHealthEvidenceReader
from ditto_data.catalog.source_observation import SourceObservationArchive
from ditto_data.catalog.source_snapshot import ProviderSnapshotReader
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.config.data_store import DataStoreSettings
from ditto_data.ingestion.ingestion_log_store import (
    IngestionLogStore,
)
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.services.canonical_data import CanonicalDataService
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.services.macro_service import MacroService
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService
from ditto_features.market_context.service import MarketRegimeService
from ditto_features.services import (
    DerivedArtifactReader,
    DerivedCatalogService,
    DerivedQueryService,
)
from ditto_features.storage.sqlite.evaluation_run_store import (
    SQLiteFactorEvaluationRunStore,
)
from ditto_features.technical_analysis.service import TechnicalAnalysisService

from ditto_application.fund_share_coverage import FundShareCoverage
from ditto_application.processes.ingestion.workstation_baseline import (
    WorkstationBaselineService,
)
from ditto_application.processes.research.create_factor_evaluation_run import (
    CreateFactorEvaluationRun,
)
from ditto_application.queries.capital import CapitalQueryFacade
from ditto_application.queries.capital_profile import CapitalProfileQueryFacade
from ditto_application.queries.catalog import CatalogQueryFacade
from ditto_application.queries.commodity import CommodityQueryFacade
from ditto_application.queries.dataset_coverage import DatasetCoverageQueryFacade
from ditto_application.queries.derived import DerivedQueryFacade
from ditto_application.queries.evaluation import FactorEvaluationFacade
from ditto_application.queries.factor_evaluation_runs import (
    FactorEvaluationRunQueryService,
)
from ditto_application.queries.fundamental import FundamentalQueryFacade
from ditto_application.queries.futures import FuturesQueryFacade
from ditto_application.queries.fx import FXQueryFacade
from ditto_application.queries.ingestion_status import IngestionStatusQueryFacade
from ditto_application.queries.macro import MacroQueryFacade
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.market_chart import MarketChartQueryFacade
from ditto_application.queries.market_context import (
    MarketContextFacade,
    MarketContextQueryPort,
    MarketContextQueryService,
    MarketContextSourcePort,
)
from ditto_application.queries.market_context_evidence import (
    MarketContextEvidenceQueryFacade,
)
from ditto_application.queries.market_context_source import (
    PublishedMarketContextSource,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.pledge_history import read_pledge_history
from ditto_application.queries.research import ResearchDatasetQuery
from ditto_application.queries.selection_runs import SelectionRunQueryService
from ditto_application.queries.snapshot_readiness import SnapshotReadinessQuery
from ditto_application.queries.source import SourceDataPort, SourceQueryFacade
from ditto_application.queries.technical_analysis import (
    TechnicalAnalysisFacade,
    TechnicalAnalysisQueryPort,
    TechnicalAnalysisQueryService,
    TechnicalAnalysisSourcePort,
)
from ditto_application.queries.technical_analysis_evidence import (
    InstrumentTechnicalEvidenceQueryFacade,
)
from ditto_application.queries.technical_analysis_source import (
    PublishedTechnicalAnalysisSource,
)
from ditto_application.queries.universe import UniverseQueryFacade
from ditto_application.settings import ResearchExecutionSettings

__all__ = ["AppMarketQueryProvider"]


class AppMarketQueryProvider(Provider):
    """App Query 层 DI Provider — 市场数据查询服务注册。"""

    scope = Scope.APP

    @provide
    def market_chart_query(
        self,
        snapshot_reader: ProviderSnapshotReader,
        payload_reader: ProviderPayloadReader,
        metadata: MetadataQueryFacade,
        market: MarketQueryFacade,
        canonical: CanonicalDataService,
    ) -> MarketChartQueryFacade:
        """Wire both market charts to verified publication inputs."""
        return MarketChartQueryFacade(
            snapshot_reader, payload_reader, metadata, market, canonical=canonical
        )

    @provide
    def technical_analysis_source(
        self,
        canonical: CanonicalDataService,
    ) -> TechnicalAnalysisSourcePort:
        """Load technical bars from verified quote publications."""
        return PublishedTechnicalAnalysisSource(canonical)

    @provide
    def technical_analysis_query(
        self,
        source: TechnicalAnalysisSourcePort,
    ) -> TechnicalAnalysisQueryPort:
        """Build the deterministic technical-analysis query service."""
        return TechnicalAnalysisQueryService(source, TechnicalAnalysisService())

    @provide
    def technical_analysis_facade(
        self,
        snapshot_reader: ProviderSnapshotReader,
        query: TechnicalAnalysisQueryPort,
        selection_runs: SelectionRunQueryService,
    ) -> TechnicalAnalysisFacade:
        """Resolve exact source identities before technical evaluation."""
        return TechnicalAnalysisFacade(
            snapshot_reader=snapshot_reader, query=query, selection_runs=selection_runs
        )

    @provide
    def instrument_technical_evidence_query_facade(
        self,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        technical_analysis: TechnicalAnalysisFacade,
    ) -> InstrumentTechnicalEvidenceQueryFacade:
        """Bind technical briefs to completed observed stock snapshots."""
        return InstrumentTechnicalEvidenceQueryFacade(
            snapshots=snapshots,
            lifecycle=lifecycle,
            technical_analysis=technical_analysis,
        )

    @provide
    def market_context_source(
        self,
        canonical: CanonicalDataService,
    ) -> MarketContextSourcePort:
        """Load exact PIT facts from canonical publications."""
        return PublishedMarketContextSource(canonical)

    @provide
    def market_context_query(
        self,
        source: MarketContextSourcePort,
    ) -> MarketContextQueryPort:
        """Build the shared deterministic market-context aggregate query."""
        return MarketContextQueryService(source, MarketRegimeService())

    @provide
    def market_context_facade(
        self,
        snapshot_reader: ProviderSnapshotReader,
        query: MarketContextQueryPort,
    ) -> MarketContextFacade:
        """Resolve exact provider snapshots before market-context evaluation."""
        return MarketContextFacade(snapshot_reader=snapshot_reader, query=query)

    @provide
    def market_context_evidence_query_facade(
        self,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        market_context: MarketContextFacade,
    ) -> MarketContextEvidenceQueryFacade:
        """Bind Agent briefs to completed observed research-daily snapshots."""
        return MarketContextEvidenceQueryFacade(
            snapshots=snapshots,
            lifecycle=lifecycle,
            market_context=market_context,
        )

    @provide
    def derived_artifact_reader(
        self,
        catalog: DerivedCatalogService,
        canonical: CanonicalDataService,
        settings: DataStoreSettings,
    ) -> DerivedArtifactReader:
        """Bind every production factor consumer to live canonical qualification."""
        return DerivedArtifactReader(
            catalog_service=catalog,
            artifact_root=Path(settings.data_root),
            check_input_version=canonical.bind,
        )

    @provide
    def derived_query_service(
        self,
        derived_catalog_service: DerivedCatalogService,
        artifact_reader: DerivedArtifactReader,
    ) -> DerivedQueryService:
        """衍生查询服务（组合 catalog 服务与 artifact reader）."""
        return DerivedQueryService(
            catalog_service=derived_catalog_service,
            artifact_reader=artifact_reader,
        )

    @provide
    def factor_evaluation_facade(
        self,
        artifact_reader: DerivedArtifactReader,
        canonical: CanonicalDataService,
    ) -> FactorEvaluationFacade:
        """因子 IC 评估 facade — 物化 artifact 读取 + 前向收益 + 评估编排."""
        return FactorEvaluationFacade(
            artifact_reader=artifact_reader,
            canonical=canonical,
        )

    @provide
    def factor_evaluation_run_query(
        self,
        store: SQLiteFactorEvaluationRunStore,
        canonical: CanonicalDataService,
    ) -> FactorEvaluationRunQueryService:
        """已保存评价运行的精确读取（不触发计算）."""
        return FactorEvaluationRunQueryService(store, canonical)

    @provide
    def create_factor_evaluation_run(
        self,
        facade: FactorEvaluationFacade,
        store: SQLiteFactorEvaluationRunStore,
        canonical: CanonicalDataService,
    ) -> CreateFactorEvaluationRun:
        """显式评价运行创建进程 — 真实评估 + 失败不留假工件."""
        return CreateFactorEvaluationRun(
            facade=facade,
            store=store,
            canonical=canonical,
            clock=lambda: datetime.now(UTC),
        )

    @provide
    def derived_query_facade(
        self,
        derived_query_service: DerivedQueryService,
    ) -> DerivedQueryFacade:
        """衍生数据查询用例 facade."""
        return DerivedQueryFacade(
            service=derived_query_service,
        )

    @provide
    def market_query_facade(
        self,
        market_service: MarketService,
        canonical: CanonicalDataService,
        settings: DataSourceSettings,
    ) -> MarketQueryFacade:
        """行情数据查询 facade — 隐藏内部查询类型."""
        return MarketQueryFacade(
            market_service=market_service,
            canonical=canonical,
            status_coverage={
                ruling.source_ticker: ruling.coverage_from.isoformat()
                for ruling in settings.stock_status_coverage_rulings
            }
            or None,
        )

    @provide
    def source_query_facade(
        self,
        source_data: SourceDataPort,
        metadata_service: MetadataService,
    ) -> SourceQueryFacade:
        """数据源查询 facade — 通过 Protocol 获取 source 数据."""
        return SourceQueryFacade(
            source_data=source_data,
            metadata_service=metadata_service,
        )

    @provide
    def research_dataset_query(
        self,
        canonical: CanonicalDataService,
        research_catalog_service: ResearchCatalogService,
        research_artifact_service: ResearchArtifactService,
    ) -> ResearchDatasetQuery:
        """Read completed research snapshots."""
        return ResearchDatasetQuery(
            canonical=canonical,
            research_catalog_service=research_catalog_service,
            research_artifact_service=research_artifact_service,
        )

    @provide
    def fund_share_coverage(
        self,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        payloads: ProviderPayloadReader,
        market: MarketService,
        metadata: MetadataService,
        settings: DataStoreSettings,
    ) -> FundShareCoverage:
        """Supply the same raw evidence to share coverage and repair reads."""
        return FundShareCoverage(
            market,
            metadata,
            snapshots,
            lifecycle,
            payloads,
            source_archive=SourceObservationArchive(
                settings.data_root / "source_observations"
            ),
        )

    @provide
    def workstation_baseline(
        self,
        canonical: CanonicalDataService,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        reads: SnapshotReadService,
        shares: FundShareCoverage,
        implementation: ResearchExecutionSettings,
    ) -> WorkstationBaselineService:
        """Bind the baseline to the same source and market readers as close checks."""
        return WorkstationBaselineService(
            canonical,
            snapshots,
            lifecycle,
            reads,
            shares,
            implementation,
        )

    @provide
    def catalog_query_facade(
        self,
        data_catalog_reader: DataCatalogReader,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        source_health_reader: SourceHealthEvidenceReader,
        market: MarketService,
        metadata: MetadataService,
        coverage: FundShareCoverage,
    ) -> CatalogQueryFacade:
        """DataCatalog 查询 facade — 数据集级列表 + snapshot 完成性 health."""
        return CatalogQueryFacade(
            data_catalog_reader=data_catalog_reader,
            snapshot_reader=snapshots,
            lifecycle_reader=lifecycle,
            source_health_reader=source_health_reader,
            fund_share_assess=coverage.catalog_coverage,
            stored_rows=market.etf_storage_row_count,
            calendar=metadata.calendar,
        )

    @provide
    def metadata_query_facade(
        self,
        metadata_service: MetadataService,
        readiness: SnapshotReadinessQuery,
        snapshots: ProviderSnapshotReader,
        payload_reader: ProviderPayloadReader,
        canonical: CanonicalDataService,
    ) -> MetadataQueryFacade:
        """元数据查询 facade — 隐藏 SecurityQuery 和内部类型."""
        return MetadataQueryFacade(
            metadata_service=metadata_service,
            readiness=readiness,
            snapshots=snapshots,
            payloads=payload_reader,
            canonical=canonical,
        )

    @provide
    def capital_query_facade(
        self,
        capital_store: CapitalStore,
        canonical: CanonicalDataService,
        metadata_service: MetadataService,
    ) -> CapitalQueryFacade:
        """资金查询 facade — 隐藏 CQRS 端口类型."""
        return CapitalQueryFacade(
            capital_store=capital_store,
            pledge_history=partial(
                read_pledge_history, canonical, metadata_service.instrument
            ),
        )

    @provide
    def capital_profile_query_facade(
        self,
        capital_query_facade: CapitalQueryFacade,
        metadata_service: MetadataService,
    ) -> CapitalProfileQueryFacade:
        """个股资金画像 facade — 四数据集窗口联看（#658 批次3）."""
        return CapitalProfileQueryFacade(
            capital=capital_query_facade,
            calendar=metadata_service.calendar,
        )

    @provide
    def fundamental_query_facade(
        self,
        fundamental_store: FundamentalStore,
        snapshots: ProviderSnapshotReader,
        lifecycle: PartitionLifecycleReader,
        snapshot_reads: SnapshotReadService,
        metadata_service: MetadataService,
        canonical: CanonicalDataService,
    ) -> FundamentalQueryFacade:
        """基本面查询 facade — 隐藏 CQRS 端口类型."""
        return FundamentalQueryFacade(
            fundamental_store,
            snapshots,
            lifecycle,
            snapshot_reads,
            metadata_service.instrument,
            canonical=canonical,
        )

    @provide
    def dataset_coverage_query_facade(self) -> DatasetCoverageQueryFacade:
        """数据集覆盖限制查询 facade — #628 限制传播的无状态注册表读."""
        return DatasetCoverageQueryFacade()

    @provide
    def macro_query_facade(
        self,
        macro_service: MacroService,
        canonical: CanonicalDataService,
    ) -> MacroQueryFacade:
        """宏观查询 facade — 隐藏 MacroQuery 和枚举类型."""
        return MacroQueryFacade(macro_service=macro_service, canonical=canonical)

    @provide
    def fx_query_facade(
        self,
        market_service: MarketService,
    ) -> FXQueryFacade:
        """外汇查询 facade — 隐藏 FX 代码映射和资产类别."""
        return FXQueryFacade(market_service=market_service)

    @provide
    def futures_query_facade(
        self,
        market_service: MarketService,
    ) -> FuturesQueryFacade:
        """期货查询 facade — 期货双库消费接线（#658 批次4c）."""
        return FuturesQueryFacade(futures_data=market_service)

    @provide
    def commodity_query_facade(
        self,
        market_service: MarketService,
    ) -> CommodityQueryFacade:
        """商品查询 facade — 隐藏 Commodity/VIX 映射和资产类别."""
        return CommodityQueryFacade(market_service=market_service)

    @provide
    def universe_query_facade(
        self,
        metadata_service: MetadataService,
    ) -> UniverseQueryFacade:
        """Universe 只读查询 facade — 封装 MetadataService universe 方法."""
        return UniverseQueryFacade(metadata_service=metadata_service)

    @provide
    def ingestion_status_query_facade(
        self,
        ingestion_log_store: IngestionLogStore,
        data_catalog_reader: DataCatalogReader,
    ) -> IngestionStatusQueryFacade:
        """摄取状态查询 facade — 封装 log 与 catalog freshness 读模型."""
        return IngestionStatusQueryFacade(
            ingestion_log_store=ingestion_log_store,
            data_catalog_reader=data_catalog_reader,
        )
