"""Data 层 - 数据源 Provider (Data Layer v2)."""

from __future__ import annotations

from collections.abc import Iterator

from dishka import Provider, Scope, provide
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.config import DataSourceSettings
from ditto_data.sources.exchange_transformers import ExchangeTransformers
from ditto_data.sources.fred.fred_source import FredSource
from ditto_data.sources.fuyao.client import FuyaoClient
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_data.sources.protocols import (
    CapitalFetcher,
    FundamentalFetcher,
    MacroFetcher,
    MarketFetcher,
    MetadataFetcher,
)
from ditto_data.sources.registry import SourceRegistry
from ditto_data.sources.source import DataSources
from ditto_data.sources.tushare.transformer import TushareExchangeTransformer
from ditto_data.sources.tushare.tushare_source import TushareSource

__all__ = ["SourcesProvider"]

_TUSHARE_PROTOCOLS: list[type] = [
    MetadataFetcher,
    MarketFetcher,
    FundamentalFetcher,
    CapitalFetcher,
    MacroFetcher,
]
_FRED_PROTOCOLS: list[type] = [MacroFetcher]
_FUYAO_PROTOCOLS: list[type] = [MarketFetcher]


class SourcesProvider(Provider):
    """外部数据源组件 Provider（Tushare / FRED / Fuyao 应急切源）."""

    scope = Scope.APP

    @provide
    def tushare_source(
        self,
        data_source_settings: DataSourceSettings,
        reference_store: ReferenceReaderPort,
    ) -> Iterator[TushareSource]:
        """Tushare 主数据源."""
        source = TushareSource(
            settings=data_source_settings,
            token=data_source_settings.tushare_token,
            reference_store=reference_store,
        )
        yield source
        source.close()

    @provide
    def fred_source(
        self,
        data_source_settings: DataSourceSettings,
        reference_store: ReferenceReaderPort,
    ) -> FredSource | None:
        """FRED / ALFRED 美国宏观数据源."""
        api_key = data_source_settings.fred_api_key
        if not api_key:
            return None
        return FredSource(api_key=api_key, reference_store=reference_store)

    @provide
    def fuyao_source(
        self,
        data_source_settings: DataSourceSettings,
    ) -> Iterator[FuyaoSource | None]:
        """Fuyao 按需应急切源."""
        api_key = data_source_settings.fuyao_api_key
        if not api_key:
            yield None
            return
        source = FuyaoSource(
            client=FuyaoClient(
                base_url=data_source_settings.fuyao_base_url,
                api_key=api_key,
                timeout=data_source_settings.http_timeout,
            )
        )
        yield source
        source.close()

    @provide
    def data_sources(
        self,
        tushare_source: TushareSource,
        fred_source: FredSource | None,
    ) -> DataSources:
        """DataSources 组合器."""
        return DataSources(tushare=tushare_source, fred=fred_source)

    @provide
    def source_registry(
        self,
        tushare_source: TushareSource,
        fred_source: FredSource | None,
        fuyao_source: FuyaoSource | None,
    ) -> SourceRegistry:
        """按 Protocol 能力注册数据源."""
        registry = SourceRegistry()
        for proto in _TUSHARE_PROTOCOLS:
            registry.register("tushare", proto, tushare_source)
        if fred_source is not None:
            for proto in _FRED_PROTOCOLS:
                registry.register("fred", proto, fred_source)
        if fuyao_source is not None:
            for proto in _FUYAO_PROTOCOLS:
                registry.register("fuyao", proto, fuyao_source)
        return registry

    @provide
    def tushare_transformer(self) -> TushareExchangeTransformer:
        """Tushare 交易所代码转换器."""
        return TushareExchangeTransformer()

    @provide
    def exchange_transformers(
        self,
        tushare_transformer: TushareExchangeTransformer,
    ) -> ExchangeTransformers:
        """Exchange transformer 工厂."""
        return ExchangeTransformers(tushare=tushare_transformer)
