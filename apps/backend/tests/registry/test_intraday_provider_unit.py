"""Dishka DI wiring and lifecycle tests for intraday cache and eltdx/Tencent."""

from __future__ import annotations

from pathlib import Path

import pytest
from dishka import make_container
from ditto_application.processes.alerts import SchedulerAlertEvaluators
from ditto_application.queries.intraday import (
    IntradayMarketQueryService,
    IntradayOpsQueryService,
    IntradayTcaQueryService,
    LivePulseQueryService,
    PreOpenCheckQueryService,
)
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.registry.container import make_app_container
from ditto_apps.registry.infra.config import ConfigProvider
from ditto_apps.registry.infra.intraday import IntradayProvider
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    IntradayBarCacheStore,
    IntradayTickCacheStore,
)
from ditto_data.intraday_cache.protocols import (
    AdjFactorReaderPort,
    EphemeralLiveSourcePort,
    IntradayBarSourcePort,
    IntradayFallbackBarSourcePort,
    IntradayTickSourcePort,
)
from ditto_data.sources.eltdx import EldtxClientPool
from ditto_data.sources.tencent import TencentIfzqFallbackSource


def test_runtime_paths_and_config_provider_bind_intraday_cache_root(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))

    container = make_container(ConfigProvider())
    try:
        runtime_paths = container.get(RuntimePaths)
        assert runtime_paths.intraday_cache_root == cache_root / "intraday"

        intraday_settings = container.get(IntradayCacheSettings)
        assert intraday_settings.cache_dir == cache_root / "intraday"
        assert intraday_settings.max_total_bytes == 512 * 1024 * 1024
    finally:
        container.close()


def test_intraday_provider_wires_lazy_pool_stores_and_closes_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    cache_root = tmp_path / "cache"
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))

    container = make_container(ConfigProvider(), IntradayProvider())
    pool = container.get(EldtxClientPool)
    fallback = container.get(TencentIfzqFallbackSource)
    bar_store = container.get(IntradayBarCacheStore)
    tick_store = container.get(IntradayTickCacheStore)
    live_store = container.get(EphemeralLiveStore)

    assert isinstance(container.get(IntradayBarSourcePort), IntradayBarSourcePort)
    assert isinstance(
        container.get(IntradayFallbackBarSourcePort), IntradayFallbackBarSourcePort
    )
    assert isinstance(container.get(IntradayTickSourcePort), IntradayTickSourcePort)
    assert isinstance(container.get(EphemeralLiveSourcePort), EphemeralLiveSourcePort)
    assert isinstance(fallback, TencentIfzqFallbackSource)
    assert isinstance(bar_store, IntradayBarCacheStore)
    assert isinstance(tick_store, IntradayTickCacheStore)
    assert isinstance(live_store, EphemeralLiveStore)

    # Strictly lazy: zero sockets opened on startup
    assert pool.health_snapshot()["connected_clients"] == 0
    assert pool.health_snapshot()["closed"] is False

    container.close()
    assert pool.health_snapshot()["closed"] is True


def test_app_container_exposes_intraday_stores_without_network_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ENVIRONMENT", "testing")
    monkeypatch.setenv("DITTO_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("DITTO_STATE_ROOT", str(tmp_path / "state"))
    monkeypatch.setenv("DITTO_CONFIG_ROOT", str(tmp_path / "config"))
    monkeypatch.setenv("TUSHARE_TOKEN", "unit-test-token")

    container = make_app_container()
    try:
        pool = container.get(EldtxClientPool)
        assert pool.health_snapshot()["connected_clients"] == 0
        assert isinstance(container.get(AdjFactorReaderPort), AdjFactorReaderPort)
        assert isinstance(container.get(IntradayBarCacheStore), IntradayBarCacheStore)
        assert isinstance(container.get(EphemeralLiveStore), EphemeralLiveStore)
        assert isinstance(
            container.get(IntradayMarketQueryService), IntradayMarketQueryService
        )
        assert isinstance(
            container.get(IntradayTcaQueryService), IntradayTcaQueryService
        )
        assert isinstance(
            container.get(PreOpenCheckQueryService), PreOpenCheckQueryService
        )
        assert isinstance(container.get(LivePulseQueryService), LivePulseQueryService)
        assert isinstance(
            container.get(IntradayOpsQueryService), IntradayOpsQueryService
        )
        evaluators = container.get(SchedulerAlertEvaluators)
        assert evaluators.preopen_auction is not None
        assert evaluators.intraday_stop_breaches is not None
        assert evaluators.watchlist_breakouts is not None
        assert pool.health_snapshot()["connected_clients"] == 0
    finally:
        container.close()
    assert pool.health_snapshot()["closed"] is True
