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

    assert isinstance(container.get(IntradayBarSourcePort), IntradayBarSourcePort)
    assert isinstance(
        container.get(IntradayFallbackBarSourcePort), IntradayFallbackBarSourcePort
    )
    assert isinstance(container.get(IntradayTickSourcePort), IntradayTickSourcePort)
    assert isinstance(container.get(EphemeralLiveSourcePort), EphemeralLiveSourcePort)
    assert isinstance(fallback, TencentIfzqFallbackSource)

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
        assert not hasattr(IntradayOpsQueryService, "prune_cache")
        from ditto_application.processes.intraday_cache_maintenance import (
            PruneIntradayCacheHandler,
        )
        from ditto_application.processes.research.workspace import (
            BlindReplayIntradayBarLoader,
        )

        assert isinstance(
            container.get(PruneIntradayCacheHandler), PruneIntradayCacheHandler
        )
        assert callable(container.get(BlindReplayIntradayBarLoader | None))
        evaluators = container.get(SchedulerAlertEvaluators)
        assert evaluators.preopen_auction is not None
        assert evaluators.intraday_stop_breaches is not None
        assert evaluators.watchlist_breakouts is not None
        assert pool.health_snapshot()["connected_clients"] == 0
    finally:
        container.close()
    assert pool.health_snapshot()["closed"] is True


def test_load_watchlist_targets_prefers_sqlite_watchlist_items_before_plans() -> None:
    """Regression (Spec A2): _load_watchlist_targets reads watchlist_items first."""
    from datetime import date
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from ditto_apps.registry.infra.intraday import _load_watchlist_targets
    from ditto_kernel.reference import InstrumentMasterRow

    instruments = {
        603501: InstrumentMasterRow(
            instrument_id=603501,
            vendor_code="603501.SH",
            ticker="603501",
            name="韦尔股份",
            exchange="SSE",
            asset_class="stock",
            list_date=date(2017, 5, 4),
            is_active=True,
        ),
        688981: InstrumentMasterRow(
            instrument_id=688981,
            vendor_code="688981.SH",
            ticker="688981",
            name="中芯国际",
            exchange="SSE",
            asset_class="stock",
            list_date=date(2020, 7, 16),
            is_active=True,
        ),
    }
    control = MagicMock()
    control.get_instrument.side_effect = instruments.get

    market_ws = MagicMock()
    market_ws.list_watchlist_items.return_value = (
        SimpleNamespace(
            instrument_id=603501,
            ts_code="603501.SH",
            name="韦尔股份",
            planned_entry=112.5,
        ),
        SimpleNamespace(
            instrument_id=688981,
            ts_code="688981.SH",
            name="中芯国际",
            planned_entry=None,
        ),
    )
    plan_reader = MagicMock()
    plan_reader.list_recent.return_value = (
        SimpleNamespace(
            planned_entry=99.0,
            candidate_notes=(
                SimpleNamespace(instrument_id=603501),
                SimpleNamespace(instrument_id=688981),
            ),
        ),
    )

    targets = _load_watchlist_targets(
        plan_reader,
        control,
        market_workspace=market_ws,
    )
    by_id = {t.instrument_id: t for t in targets}
    assert set(by_id) == {603501, 688981}
    # SQLite watchlist_items planned_entry=112.5 wins over plan fallback=99.0!
    assert by_id[603501].entry_price == pytest.approx(112.5)
    # Fallback NextDayPlan supplies target for 688981 whose watchlist entry was None.
    assert by_id[688981].entry_price == pytest.approx(99.0)
