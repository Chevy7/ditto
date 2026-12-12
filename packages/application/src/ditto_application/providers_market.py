"""App Query 层 DI Provider — 市场数据查询服务注册。"""

from __future__ import annotations

from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from dishka import Provider, Scope, provide
from ditto_analysis.research.artifact_service import ResearchArtifactService
from ditto_analysis.research.catalog_service import ResearchCatalogService
from ditto_data.catalog import DataCatalogReader
from ditto_data.config.data_store import DataStoreSettings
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

from ditto_application.lake_market import LakeMarketReader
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
from ditto_application.queries.research import ResearchDatasetQuery
from ditto_application.queries.selection_runs import SelectionRunQueryService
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
from ditto_application.research_dataset_inputs import verify_lake_input_version

__all__ = ["AppMarketQueryProvider"]


class AppMarketQueryProvider(Provider):
    """App Query 层 DI Provider — 市场数据查询服务注册。"""

    scope = Scope.APP

    @provide
    def market_chart_query(
        self,
        lake_market: LakeMarketReader,
        metadata: MetadataQueryFacade,
        market: MarketQueryFacade,
    ) -> MarketChartQueryFacade:
        """Wire market charts to Lake v2 QueryClock market reads."""
        return MarketChartQueryFacade(
            lake_market=lake_market,
            metadata=metadata,
            market=market,
        )

    @provide
    def technical_analysis_source(
        self,
        lake_market: LakeMarketReader,
    ) -> TechnicalAnalysisSourcePort:
        """Load technical bars from Lake v2 QueryClock publications."""
        return PublishedTechnicalAnalysisSource(lake_market)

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
        lake_market: LakeMarketReader,
        query: TechnicalAnalysisQueryPort,
        selection_runs: SelectionRunQueryService,
    ) -> TechnicalAnalysisFacade:
        """Resolve Lake v2 QueryClock provenance before technical evaluation."""
        return TechnicalAnalysisFacade(
            lake_market=lake_market,
            query=query,
            selection_runs=selection_runs,
        )

    @provide
    def instrument_technical_evidence_query_facade(
        self,
        lake_market: LakeMarketReader,
        technical_analysis: TechnicalAnalysisFacade,
    ) -> InstrumentTechnicalEvidenceQueryFacade:
        """Bind technical briefs to Lake v2 QueryClock evidence."""
        return InstrumentTechnicalEvidenceQueryFacade(
            lake_market=lake_market,
            technical_analysis=technical_analysis,
        )

    @provide
    def market_context_source(
        self,
        lake_market: LakeMarketReader,
    ) -> MarketContextSourcePort:
        """Load exact PIT facts from Lake v2."""
        return PublishedMarketContextSource(lake_market)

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
        lake_market: LakeMarketReader,
        query: MarketContextQueryPort,
    ) -> MarketContextFacade:
        """Resolve Lake v2 QueryClock provenance before market-context evaluation."""
        return MarketContextFacade(lake_market=lake_market, query=query)

    @provide
    def market_context_evidence_query_facade(
        self,
        lake_market: LakeMarketReader,
        market_context: MarketContextFacade,
    ) -> MarketContextEvidenceQueryFacade:
        """Bind Agent briefs to Lake v2 QueryClock market context."""
        return MarketContextEvidenceQueryFacade(
            lake_market=lake_market,
            market_context=market_context,
        )

    @provide
    def derived_artifact_reader(
        self,
        catalog: DerivedCatalogService,
        lake_market: LakeMarketReader,
        settings: DataStoreSettings,
    ) -> DerivedArtifactReader:
        """Bind every production factor consumer to live Lake v2 qualification."""
        return DerivedArtifactReader(
            catalog_service=catalog,
            artifact_root=Path(settings.data_root),
            check_input_version=partial(verify_lake_input_version, lake_market),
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
        lake_market: LakeMarketReader,
    ) -> FactorEvaluationFacade:
        """因子 IC 评估 facade — 物化 artifact 读取 + 前向收益 + 评估编排."""
        return FactorEvaluationFacade(
            artifact_reader=artifact_reader,
            lake_market=lake_market,
        )

    @provide
    def factor_evaluation_run_query(
        self,
        store: SQLiteFactorEvaluationRunStore,
        lake_market: LakeMarketReader,
    ) -> FactorEvaluationRunQueryService:
        """已保存评价运行的精确读取（不触发计算）."""
        return FactorEvaluationRunQueryService(store, lake_market)

    @provide
    def create_factor_evaluation_run(
        self,
        facade: FactorEvaluationFacade,
        store: SQLiteFactorEvaluationRunStore,
        lake_market: LakeMarketReader,
    ) -> CreateFactorEvaluationRun:
        """显式评价运行创建进程 — 真实评估 + 失败不留假工件."""
        return CreateFactorEvaluationRun(
            facade=facade,
            store=store,
            lake_market=lake_market,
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
        lake_market: LakeMarketReader,
    ) -> MarketQueryFacade:
        """行情数据查询 facade — 隐藏内部查询类型."""
        return MarketQueryFacade(
            market_service=market_service,
            lake_market=lake_market,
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
        lake_market: LakeMarketReader,
        research_catalog_service: ResearchCatalogService,
        research_artifact_service: ResearchArtifactService,
    ) -> ResearchDatasetQuery:
        """Read completed research snapshots."""
        return ResearchDatasetQuery(
            lake_market=lake_market,
            research_catalog_service=research_catalog_service,
            research_artifact_service=research_artifact_service,
        )

    @provide
    def catalog_query_facade(
        self,
        data_catalog_reader: DataCatalogReader,
        lake_market: LakeMarketReader,
    ) -> CatalogQueryFacade:
        """DataCatalog 查询 facade — 数据集级列表 + Lake v2 水位状态."""
        return CatalogQueryFacade(
            data_catalog_reader=data_catalog_reader,
            lake_market=lake_market,
        )

    @provide
    def metadata_query_facade(
        self,
        metadata_service: MetadataService,
        lake_market: LakeMarketReader,
    ) -> MetadataQueryFacade:
        """元数据查询 facade — 隐藏内部 metadata 与 Lake v2 查询细节."""
        return MetadataQueryFacade(
            metadata_service=metadata_service,
            lake_market=lake_market,
        )

    @provide
    def capital_query_facade(
        self,
        capital_store: CapitalStore,
        lake_market: LakeMarketReader,
    ) -> CapitalQueryFacade:
        """资金查询 facade — 隐藏 CQRS 端口类型."""
        return CapitalQueryFacade(
            capital_store=capital_store,
            lake_market=lake_market,
        )

    @provide
    def capital_profile_query_facade(
        self,
        capital_query_facade: CapitalQueryFacade,
        metadata_service: MetadataService,
    ) -> CapitalProfileQueryFacade:
        """个股资金窗口与质押时点画像."""
        return CapitalProfileQueryFacade(
            capital=capital_query_facade,
            calendar=metadata_service.calendar,
        )

    @provide
    def fundamental_query_facade(
        self,
        fundamental_store: FundamentalStore,
        lake_market: LakeMarketReader,
    ) -> FundamentalQueryFacade:
        """基本面查询 facade — 隐藏 CQRS 端口类型."""
        return FundamentalQueryFacade(
            fundamental_store=fundamental_store,
            lake_market=lake_market,
        )

    @provide
    def dataset_coverage_query_facade(self) -> DatasetCoverageQueryFacade:
        """数据集覆盖限制查询 facade — #628 限制传播的无状态注册表读."""
        return DatasetCoverageQueryFacade()

    @provide
    def macro_query_facade(
        self,
        macro_service: MacroService,
        lake_market: LakeMarketReader,
    ) -> MacroQueryFacade:
        """宏观查询 facade — 隐藏 MacroQuery 和枚举类型."""
        return MacroQueryFacade(macro_service=macro_service, lake_market=lake_market)

    @provide
    def fx_query_facade(
        self,
        market_service: MarketService,
    ) -> FXQueryFacade:
        """外汇查询 facade — 隐藏 FX 代码映射和资产类别."""
        return FXQueryFacade(market_service=market_service)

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
        lake_market: LakeMarketReader,
        data_catalog_reader: DataCatalogReader,
    ) -> IngestionStatusQueryFacade:
        """摄取状态查询 facade — 封装 Lake v2 水位与 catalog freshness 读模型."""
        return IngestionStatusQueryFacade(
            lake_market=lake_market,
            data_catalog_reader=data_catalog_reader,
        )
