"""Composition root Dishka provider for eltdx pool, Tencent, and intraday stores."""

from __future__ import annotations

from collections.abc import Iterator

from dishka import Provider, Scope, provide
from ditto_data.config.data_source import DataSourceSettings
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    IntradayBarCacheStore,
    IntradayTickCacheStore,
)
from ditto_data.intraday_cache.protocols import (
    EphemeralLiveSourcePort,
    IntradayBarSourcePort,
    IntradayFallbackBarSourcePort,
    IntradayTickSourcePort,
)
from ditto_data.sources.eltdx import EldtxClientPool, EldtxIntradayAdapter
from ditto_data.sources.tencent import TencentIfzqFallbackSource

__all__ = ["IntradayProvider"]


class IntradayProvider(Provider):
    """Manage lazy eltdx/Tencent lifecycles and Tier-2.5/Tier-3 intraday stores."""

    scope = Scope.APP

    @provide
    def eltdx_client_pool(
        self,
        data_source_settings: DataSourceSettings,
    ) -> Iterator[EldtxClientPool]:
        """Provide lazy eltdx pool with guaranteed graceful shutdown."""
        pool = EldtxClientPool(settings=data_source_settings)
        try:
            yield pool
        finally:
            pool.close()

    @provide
    def eltdx_intraday_adapter(
        self,
        pool: EldtxClientPool,
    ) -> EldtxIntradayAdapter:
        """Provide unified eltdx adapter over the managed pool."""
        return EldtxIntradayAdapter(pool=pool)

    @provide
    def tencent_ifzq_fallback_source(
        self,
        data_source_settings: DataSourceSettings,
    ) -> Iterator[TencentIfzqFallbackSource]:
        """Provide emergency Tencent ifzq 15m/60m fallback HTTP client."""
        source = TencentIfzqFallbackSource(settings=data_source_settings)
        try:
            yield source
        finally:
            source.close()

    @provide
    def intraday_bar_source_port(
        self,
        adapter: EldtxIntradayAdapter,
    ) -> IntradayBarSourcePort:
        """Bind primary 5m bar source protocol to eltdx adapter."""
        return adapter

    @provide
    def intraday_fallback_bar_source_port(
        self,
        fallback: TencentIfzqFallbackSource,
    ) -> IntradayFallbackBarSourcePort:
        """Bind fallback 15m/60m bar source protocol to Tencent ifzq."""
        return fallback

    @provide
    def intraday_tick_source_port(
        self,
        adapter: EldtxIntradayAdapter,
    ) -> IntradayTickSourcePort:
        """Bind single-day tick source protocol to eltdx adapter."""
        return adapter

    @provide
    def ephemeral_live_source_port(
        self,
        adapter: EldtxIntradayAdapter,
    ) -> EphemeralLiveSourcePort:
        """Bind Tier-3 live quote source protocol to eltdx adapter."""
        return adapter

    @provide
    def intraday_bar_cache_store(
        self,
        settings: IntradayCacheSettings,
        primary_source: IntradayBarSourcePort,
        fallback_source: IntradayFallbackBarSourcePort,
    ) -> IntradayBarCacheStore:
        """Provide Tier-2.5 atomic closed 5m Parquet cache store."""
        return IntradayBarCacheStore(
            settings=settings,
            primary_source=primary_source,
            fallback_source=fallback_source,
        )

    @provide
    def intraday_tick_cache_store(
        self,
        settings: IntradayCacheSettings,
        source: IntradayTickSourcePort,
    ) -> IntradayTickCacheStore:
        """Provide Tier-2.5 immutable closed historical tick Parquet cache store."""
        return IntradayTickCacheStore(settings=settings, source=source)

    @provide
    def ephemeral_live_store(
        self,
        settings: IntradayCacheSettings,
        source: EphemeralLiveSourcePort,
    ) -> EphemeralLiveStore:
        """Provide Tier-3 pure-memory live quote and market pulse store."""
        return EphemeralLiveStore(settings=settings, source=source)
