"""ASGI route tests for GET /api/v1/markets/live-overview (local-224 G8C)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.live_market_overview import (
    LiveMarketOverviewQueryService,
)
from ditto_apps.api.routes import markets as markets_route
from ditto_apps.middleware import configure_exception_handlers
from ditto_data.live import (
    EldtxExQuote,
    LiveMarketOverviewConfig,
    LiveMarketOverviewService,
)
from ditto_data.sources.base import SourceFetchError
from ditto_data.sources.binance import BinanceTicker24hr
from ditto_data.sources.cnbc import CnbcQuoteItem
from ditto_data.sources.yahoo import YahooQuoteSnapshot
from fastapi import FastAPI


def _build_test_app(*, fail_cnbc: bool = False) -> tuple[FastAPI, dict[str, int]]:
    fixed_now = datetime(2026, 6, 10, 14, 30, 0, tzinfo=UTC)
    counts = {"binance": 0, "cnbc": 0}

    class _Binance:
        async def afetch_24hr_tickers(
            self, symbols: Any = None
        ) -> list[BinanceTicker24hr]:
            del symbols
            counts["binance"] += 1
            await asyncio.sleep(0.02)
            ts = fixed_now - timedelta(seconds=3)
            return [
                BinanceTicker24hr(
                    "BTCUSDT",
                    94250.0,
                    1850.0,
                    0.02,
                    95000.0,
                    92000.0,
                    92400.0,
                    100.0,
                    9e6,
                    ts,
                ),
                BinanceTicker24hr(
                    "ETHUSDT",
                    3420.0,
                    40.0,
                    0.0118,
                    3460.0,
                    3360.0,
                    3380.0,
                    400.0,
                    1.3e6,
                    ts,
                ),
                BinanceTicker24hr(
                    "SOLUSDT", 198.0, -2.0, -0.01, 204.0, 195.0, 200.0, 1500.0, 3e5, ts
                ),
            ]

    class _Cnbc:
        async def afetch_batch_quotes(self, symbols: Any) -> list[CnbcQuoteItem]:
            del symbols
            counts["cnbc"] += 1
            await asyncio.sleep(0.02)
            if fail_cnbc:
                raise SourceFetchError("cnbc unreachable", source="cnbc_batch")
            ts = fixed_now - timedelta(seconds=10)
            iso = ts.isoformat()
            return [
                CnbcQuoteItem(
                    "US2Y",
                    "US 2Y",
                    0.0412,
                    True,
                    0.0002,
                    0.0049,
                    0.0415,
                    0.0409,
                    0.0410,
                    ts,
                    iso,
                    True,
                    "REG_MKT",
                    "USD",
                ),
                CnbcQuoteItem(
                    "US10Y",
                    "US 10Y",
                    0.0438,
                    True,
                    0.0005,
                    0.0115,
                    0.0441,
                    0.0432,
                    0.0433,
                    ts,
                    iso,
                    True,
                    "REG_MKT",
                    "USD",
                ),
                CnbcQuoteItem(
                    "XAU=",
                    "Spot Gold",
                    2685.4,
                    False,
                    18.2,
                    0.0068,
                    2692.0,
                    2664.0,
                    2667.2,
                    ts,
                    iso,
                    True,
                    "REG_MKT",
                    "USD",
                ),
                CnbcQuoteItem(
                    "@GC.1",
                    "COMEX Gold",
                    2698.6,
                    False,
                    19.1,
                    0.0071,
                    2705.0,
                    2678.0,
                    2679.5,
                    fixed_now - timedelta(minutes=10),
                    iso,
                    False,
                    "REG_MKT",
                    "USD",
                ),
                CnbcQuoteItem(
                    ".DXY",
                    "DXY",
                    104.25,
                    False,
                    -0.35,
                    -0.0033,
                    104.70,
                    104.10,
                    104.60,
                    ts,
                    iso,
                    True,
                    "REG_MKT",
                    "USD",
                ),
            ]

    class _Eldtx:
        async def afetch_quotes(
            self, alias_codes: Any, *, timeout_seconds: float = 1.5
        ) -> dict[str, EldtxExQuote]:
            del alias_codes, timeout_seconds
            return {
                "16:GC00W": EldtxExQuote(
                    "16:GC00W",
                    2699.2,
                    2679.5,
                    19.7,
                    0.0074,
                    2706.0,
                    2678.0,
                    fixed_now,
                    volume=10240,
                ),
            }

    class _Yahoo:
        async def afetch_quote(self, symbol: str) -> YahooQuoteSnapshot | None:
            if symbol == "DX-Y.NYB":
                return YahooQuoteSnapshot(
                    "DX-Y.NYB",
                    104.55,
                    104.60,
                    -0.05,
                    -0.05 / 104.60,
                    104.70,
                    104.10,
                    fixed_now - timedelta(seconds=15),
                    "REGULAR",
                    "USD",
                    "ICE",
                    exchange_data_delayed_by=0,
                )
            return None

    service = LiveMarketOverviewService(
        binance_client=_Binance(),
        cnbc_client=_Cnbc(),
        yahoo_client=_Yahoo(),
        eltdx_client=_Eldtx(),
        config=LiveMarketOverviewConfig(cache_ttl_seconds=8.0),
        clock=lambda: fixed_now,
    )
    query_service = LiveMarketOverviewQueryService(live_service=service)

    class _TestProvider(Provider):
        scope = Scope.APP

        @provide
        def live_overview_query(self) -> LiveMarketOverviewQueryService:
            return query_service

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(markets_route.router, prefix="/api/v1")
    setup_dishka(container=make_async_container(_TestProvider()), app=app)
    return app, counts


@pytest.mark.asyncio
async def test_live_overview_route_contract_and_single_flight() -> None:
    """Verify 6 groups, UTC Z timestamps, AIP-140 ratios & single-flight."""
    app, counts = _build_test_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        responses = await asyncio.gather(
            *(client.get("/api/v1/markets/live-overview") for _ in range(10))
        )

    assert all(r.status_code == 200 for r in responses)
    assert counts == {"binance": 1, "cnbc": 1}

    payload = responses[0].json()
    assert payload["read_semantics"] == "latest_available"
    data = payload["data"]
    assert data["fetched_at"].endswith("Z")
    assert "cache_hit" not in data
    assert len(data["groups"]) == 6
    assert [g["group_key"] for g in data["groups"]] == [
        "crypto",
        "us_treasury_yield",
        "precious_metal",
        "fx_and_dxy",
        "global_index",
        "us_index_futures",
    ]
    by_ticker = {
        item["ticker"]: item for grp in data["groups"] for item in grp["items"]
    }
    assert by_ticker["US10Y"]["last_price"] == pytest.approx(0.0438)
    assert by_ticker["US10Y"]["paired_spread_bps_or_points"] == pytest.approx(26.0)
    assert by_ticker["GC"]["source_badge"] == "eltdx"
    assert by_ticker["GC"]["freshness_state"] == "live"
    assert by_ticker["GC"]["paired_spread_bps_or_points"] == pytest.approx(13.8)


@pytest.mark.asyncio
async def test_live_overview_route_degrades_gracefully_on_cnbc_outage() -> None:
    """CNBC outage returns 200 OK with degraded_sources, eltdx/Yahoo rescue & stale."""
    app, _ = _build_test_app(fail_cnbc=True)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/api/v1/markets/live-overview")

    assert resp.status_code == 200
    data = resp.json()["data"]
    assert "cnbc_batch" in data["degraded_sources"]
    by_ticker = {
        item["ticker"]: item for grp in data["groups"] for item in grp["items"]
    }
    assert by_ticker["DXY"]["source_badge"] == "Yahoo"
    assert by_ticker["DXY"]["freshness_state"] == "live"
    assert by_ticker["GC"]["source_badge"] == "eltdx"
    assert by_ticker["GC"]["paired_spread_bps_or_points"] is None
    assert by_ticker["US2Y"]["freshness_state"] == "stale"


def test_intraday_provider_wires_live_market_overview_lifecycle() -> None:
    """IntradayCompositionProvider constructs and closes LiveMarketOverviewService."""
    from typing import cast

    from ditto_apps.registry.infra.intraday import IntradayCompositionProvider
    from ditto_data.config.data_source import DataSourceSettings
    from ditto_kernel.reference import ReferenceReaderPort

    provider = IntradayCompositionProvider()

    class _DummyRef:
        def resolve_instrument_id(
            self, code: str, *, as_of_date: object = None, source: str = "tushare"
        ) -> int | None:
            del code, as_of_date, source
            return None

    gen = provider.live_market_overview_service(
        reference_store=cast(ReferenceReaderPort, _DummyRef()),
        data_source_settings=DataSourceSettings(eltdx_enabled=False),
    )
    svc = next(gen)
    query_svc = provider.live_market_overview_query_service(svc)
    assert isinstance(query_svc, LiveMarketOverviewQueryService)
    with pytest.raises(StopIteration):
        next(gen)
