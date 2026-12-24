"""Data-layer DI provider wiring all external sources into ``SourceRegistry``."""

from __future__ import annotations

from collections.abc import Iterator

from dishka import Provider, Scope, alias, provide
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.config import DataSourceSettings
from ditto_data.intraday_cache.protocols import (
    IntradayBarSourcePort,
    IntradayFallbackBarSourcePort,
    LiveQuoteFallbackSourcePort,
)
from ditto_data.sources.binance import BinanceVisionClient
from ditto_data.sources.bond.cn_bond_yield import CnBondYieldProvider
from ditto_data.sources.cnbc import CnbcBatchQuoteClient
from ditto_data.sources.eltdx import EldtxClientPool, EldtxIntradayAdapter
from ditto_data.sources.exchange_transformers import ExchangeTransformers
from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
from ditto_data.sources.fred.fred_source import FredSource
from ditto_data.sources.fuyao.client import FuyaoClient
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_data.sources.protocols import (
    BinanceKlinesClientPort,
    CapitalFetcher,
    CnbcBatchQuoteClientPort,
    CnBondYieldProviderPort,
    EltdxEmergencyBarPort,
    FredMacroSyncPort,
    FundamentalFetcher,
    FuyaoEmergencySourcePort,
    MacroFetcher,
    MarketFetcher,
    MetadataFetcher,
    SourceId,
    SourceRegistryPort,
    TwelveDataClientPort,
    YahooChartClientPort,
)
from ditto_data.sources.registry import SourceRegistry
from ditto_data.sources.source import DataSources
from ditto_data.sources.tencent import TencentIfzqFallbackSource
from ditto_data.sources.tushare.transformer import TushareExchangeTransformer
from ditto_data.sources.tushare.tushare_source import TushareSource
from ditto_data.sources.twelvedata import TwelveDataClient
from ditto_data.sources.yahoo import YahooChartClient

__all__ = [
    "SourcesProvider",
    "build_lake_source_registry",
]

_TUSHARE_PROTOCOLS: tuple[type, ...] = (
    MetadataFetcher,
    MarketFetcher,
    FundamentalFetcher,
    CapitalFetcher,
    MacroFetcher,
)
_FRED_PROTOCOLS: tuple[type, ...] = (MacroFetcher,)
_FUYAO_PROTOCOLS: tuple[type, ...] = (MarketFetcher, FuyaoEmergencySourcePort)


def _register_primary_sources(
    registry: SourceRegistry,
    source_settings: DataSourceSettings | None,
    *,
    tushare_source: TushareSource | None,
    fred_source: FredSource | None,
    fuyao_source: FuyaoSource | None,
    cn_bond_provider: CnBondYieldProviderPort | None,
) -> None:
    if tushare_source is not None:
        for proto in _TUSHARE_PROTOCOLS:
            registry.register(SourceId.TUSHARE, proto, tushare_source)

    if fred_source is not None:
        for proto in _FRED_PROTOCOLS:
            registry.register(SourceId.FRED, proto, fred_source)
    if source_settings is not None and source_settings.fred_api_key:
        fred_key = source_settings.fred_api_key
        registry.register_factory(
            SourceId.FRED,
            FredMacroSyncPort,
            lambda: MacroFredAdapter(api_key=fred_key),
        )

    if cn_bond_provider is not None:
        registry.register(SourceId.CN_BOND, CnBondYieldProviderPort, cn_bond_provider)
    else:
        registry.register_factory(
            SourceId.CN_BOND,
            CnBondYieldProviderPort,
            lambda: CnBondYieldProvider(provider_mode="auto"),
            owned=False,
        )

    if fuyao_source is not None:
        for proto in _FUYAO_PROTOCOLS:
            registry.register(SourceId.FUYAO, proto, fuyao_source)
    elif source_settings is not None and source_settings.fuyao_api_key:
        fuyao_settings = source_settings
        registry.register_factory(
            SourceId.FUYAO,
            FuyaoEmergencySourcePort,
            lambda: FuyaoSource(
                client=FuyaoClient(
                    base_url=fuyao_settings.fuyao_base_url,
                    api_key=fuyao_settings.fuyao_api_key,
                    timeout=fuyao_settings.http_timeout,
                )
            ),
        )


def build_lake_source_registry(
    source_settings: DataSourceSettings | None = None,
    *,
    tushare_source: TushareSource | None = None,
    fred_source: FredSource | None = None,
    fuyao_source: FuyaoSource | None = None,
    cn_bond_provider: CnBondYieldProviderPort | None = None,
) -> SourceRegistry:
    """
    Assemble the unified consumer-owned ``SourceRegistry`` across all 10 sources.

    Covers Tushare, FRED/ALFRED, ChinaBond/Eastmoney, eltdx, Tencent, Binance,
    CNBC, TwelveData, Yahoo Chart, and Fuyao using lazy factories so connection
    pools and circuit breakers are materialized on demand and deterministically
    closed via ``registry.close()``.
    """
    registry = SourceRegistry()
    _register_primary_sources(
        registry,
        source_settings,
        tushare_source=tushare_source,
        fred_source=fred_source,
        fuyao_source=fuyao_source,
        cn_bond_provider=cn_bond_provider,
    )

    registry.register_factory(
        SourceId.BINANCE, BinanceKlinesClientPort, BinanceVisionClient
    )
    registry.register_factory(SourceId.YAHOO, YahooChartClientPort, YahooChartClient)
    registry.register_factory(
        SourceId.CNBC, CnbcBatchQuoteClientPort, CnbcBatchQuoteClient
    )

    td_api_key = (
        source_settings.twelvedata_api_key if source_settings is not None else ""
    )
    registry.register_factory(
        SourceId.TWELVEDATA,
        TwelveDataClientPort,
        lambda: TwelveDataClient(api_key=td_api_key),
    )

    effective_settings = (
        source_settings if source_settings is not None else DataSourceSettings()
    )

    registry.register_shared_factory(
        SourceId.ELTDX,
        (IntradayBarSourcePort, EltdxEmergencyBarPort),
        lambda: EldtxIntradayAdapter(pool=EldtxClientPool(settings=effective_settings)),
        owned=True,
    )
    registry.register_shared_factory(
        SourceId.TENCENT,
        (IntradayFallbackBarSourcePort, LiveQuoteFallbackSourcePort),
        lambda: TencentIfzqFallbackSource(settings=effective_settings),
        owned=True,
    )

    return registry


class SourcesProvider(Provider):
    """DI provider wiring all configured external market and macro data sources."""

    scope = Scope.APP

    @provide
    def tushare_source(
        self,
        data_source_settings: DataSourceSettings,
        reference_store: ReferenceReaderPort,
    ) -> Iterator[TushareSource]:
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
        api_key = data_source_settings.fred_api_key
        if not api_key:
            return None
        return FredSource(api_key=api_key, reference_store=reference_store)

    @provide
    def fuyao_source(
        self,
        data_source_settings: DataSourceSettings,
    ) -> Iterator[FuyaoSource | None]:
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
        return DataSources(tushare=tushare_source, fred=fred_source)

    @provide
    def source_registry(
        self,
        data_source_settings: DataSourceSettings,
        reference_store: ReferenceReaderPort,
        fred_source: FredSource | None,
        fuyao_source: FuyaoSource | None,
    ) -> Iterator[SourceRegistry]:
        registry = build_lake_source_registry(
            source_settings=data_source_settings,
            fred_source=fred_source,
            fuyao_source=fuyao_source,
        )
        if data_source_settings.tushare_token:
            registry.register_shared_factory(
                SourceId.TUSHARE,
                _TUSHARE_PROTOCOLS,
                lambda: TushareSource(
                    settings=data_source_settings,
                    token=data_source_settings.tushare_token,
                    reference_store=reference_store,
                ),
                owned=True,
            )
        yield registry
        registry.close()

    source_registry_port = alias(
        source=SourceRegistry,
        provides=SourceRegistryPort,
    )

    @provide
    def tushare_transformer(self) -> TushareExchangeTransformer:
        return TushareExchangeTransformer()

    @provide
    def exchange_transformers(
        self,
        tushare_transformer: TushareExchangeTransformer,
    ) -> ExchangeTransformers:
        return ExchangeTransformers(tushare=tushare_transformer)
