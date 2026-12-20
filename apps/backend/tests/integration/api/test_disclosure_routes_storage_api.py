"""Lake v2 披露/基本面/资金路由真实存储→facade→HTTP 契约."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
from dishka import AsyncContainer, Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.capital import CapitalQueryFacade
from ditto_application.queries.dataset_coverage import DatasetCoverageQueryFacade
from ditto_application.queries.fundamental import FundamentalQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_apps.api.routes import capital as capital_routes
from ditto_apps.api.routes import fundamental as fundamental_routes
from ditto_apps.middleware import configure_exception_handlers
from ditto_data.observability.metrics import register_metrics
from ditto_data.services.capital_store import CapitalStore
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.observability import (
    ObservabilityConfig,
    init,
    reset_for_testing,
)
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
)


@pytest.fixture(autouse=True)
def _ensure_data_metrics() -> None:
    """Register data histogram metrics before configure_metrics() in isolated shards."""
    reset_for_testing()
    register_metrics()
    init(
        ObservabilityConfig(environment=Environment.TESTING, pytest_running=True),
        force=True,
    )


def _seed_disclosure_lake(tmp_path: Path) -> LakeV2Fixture:
    fx = build_lake_fixture(tmp_path, name="disclosure_lake")
    seed_weekday_calendar(fx.reference_store, date(2025, 1, 1), date(2026, 12, 31))
    seed_instruments(
        fx.reference_store,
        [1],
        asset_class="stock",
        ts_codes={1: "000001.SZ"},
    )
    seed_instruments(
        fx.reference_store,
        [3_000_149],
        asset_class="index",
        ts_codes={3_000_149: "000300.SH"},
    )
    fx.writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "index_code": ["000300.SH"],
                "trade_date": [date(2026, 10, 26)],
                "total_market_cap": [5.0e13],
                "float_market_cap": [3.5e13],
                "pe": [12.5],
                "pe_ttm": [12.8],
                "pb": [1.4],
                "turnover_rate": [0.6],
            }
        ),
        partition_key="2026",
    )
    fx.writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "ticker": ["000001.SZ"],
                "event_type": ["express"],
                "period_end_date": [date(2025, 12, 31)],
                "ann_date": [date(2026, 3, 15)],
                "net_profit_yoy_min": [None],
                "net_profit_yoy_max": [None],
                "net_profit_min": [None],
                "net_profit_max": [None],
                "total_revenue": [1.0e10],
                "net_profit_parent": [1.5e9],
                "summary": [None],
            },
            schema_overrides={
                "net_profit_yoy_min": pl.Float64,
                "net_profit_yoy_max": pl.Float64,
                "net_profit_min": pl.Float64,
                "net_profit_max": pl.Float64,
                "summary": pl.String,
            },
        ),
        partition_key="all",
    )
    fx.writer.write_partition(
        "fin_metrics_ttm",
        pl.DataFrame(
            {
                "instrument_id": [1, 1],
                "ticker": ["000001.SZ", "000001.SZ"],
                "period_end_date": [date(2025, 12, 31), date(2026, 9, 30)],
                "first_ann_date": [date(2026, 3, 15), date(2026, 10, 30)],
                "ann_date": [date(2026, 3, 15), date(2026, 10, 30)],
                "available_date": [date(2026, 3, 16), date(2026, 10, 31)],
                "revenue_q": [2.5e9, 2.8e9],
                "net_profit_q": [4.0e8, 4.5e8],
                "revenue_ttm": [1.0e10, 1.1e10],
                "net_profit_ttm": [1.5e9, 1.6e9],
                "deducted_net_profit_ttm": [1.4e9, 1.5e9],
                "roe_q": [0.03, 0.032],
                "fcff_ttm": [8.0e8, 8.5e8],
                "eps_q": [0.3, 0.12],
                "eps_ttm": [1.2, 0.47],
            }
        ),
        partition_key="all",
    )
    return fx


def _build_app(fx: LakeV2Fixture) -> tuple[FastAPI, AsyncContainer]:
    capital_store = CapitalStore(
        lake_query=fx.lake_query, catalog_store=fx.catalog_store
    )
    fundamental_store = FundamentalStore(
        lake_query=fx.lake_query, catalog_store=fx.catalog_store
    )
    capital_facade = CapitalQueryFacade(
        capital_store=capital_store, lake_market=fx.lake_market
    )
    fundamental_facade = FundamentalQueryFacade(
        fundamental_store=fundamental_store, lake_market=fx.lake_market
    )
    metadata_facade = MagicMock(spec=MetadataQueryFacade)
    metadata_facade.resolve_instrument_identifier.side_effect = lambda **kwargs: (
        int(kwargs["instrument_id"]) if kwargs.get("instrument_id") is not None else 1
    )

    class TestProvider(Provider):
        scope = Scope.REQUEST

        @provide
        def capital(self) -> CapitalQueryFacade:
            return capital_facade

        @provide
        def fundamental(self) -> FundamentalQueryFacade:
            return fundamental_facade

        @provide
        def metadata(self) -> MetadataQueryFacade:
            return metadata_facade

        @provide
        def coverage(self) -> DatasetCoverageQueryFacade:
            return DatasetCoverageQueryFacade()

    container = make_async_container(TestProvider())
    app = FastAPI()
    configure_exception_handlers(app)
    setup_dishka(container, app)
    app.include_router(capital_routes.router, prefix="/api/v1")
    app.include_router(fundamental_routes.router, prefix="/api/v1")
    return app, container


@pytest.mark.asyncio
async def test_disclosure_routes_read_real_lake_storage(tmp_path: Path) -> None:
    fx = _seed_disclosure_lake(tmp_path)
    app, container = _build_app(fx)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            idx_val = await client.get(
                "/api/v1/capital/index-valuation",
                params={
                    "instrument_id": 3_000_149,
                    "start_date": "2026-10-01",
                    "end_date": "2026-10-31",
                    "allow_experimental_data": True,
                },
            )
            assert idx_val.status_code == 200, idx_val.text
            assert idx_val.json()["data"]["rows"][0]["pe"] == 12.5

            express = await client.get(
                "/api/v1/fundamental/earnings-express",
                params={
                    "ticker": "000001.SZ",
                    "start_date": "2026-01-01",
                    "end_date": "2026-12-31",
                    "allow_experimental_data": True,
                },
            )
            assert express.status_code == 200, express.text
            assert express.json()["data"]["rows"][0]["net_profit_parent"] == 1.5e9

            indicators = await client.get(
                "/api/v1/fundamental/indicators",
                params={
                    "instrument_id": 1,
                    "start_date": "2025-01-01",
                    "end_date": "2026-04-01",
                    "allow_experimental_data": True,
                },
            )
            assert indicators.status_code == 200, indicators.text
            assert indicators.json()["data"]["rows"][0]["eps_ttm"] == 1.2
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_pledge_coverage_uses_the_returned_periods(tmp_path: Path) -> None:
    fx = _seed_disclosure_lake(tmp_path)
    app, container = _build_app(fx)
    period = date(2024, 11, 22)
    revealed = pl.DataFrame({"report_date": [period], "pledge_ratio": [9.63]})
    try:
        with patch.object(
            CapitalQueryFacade,
            "get_pledge_ratio",
            side_effect=[pl.DataFrame(), revealed],
        ):
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                for cutoff, measured_end in (
                    ("2024-11-22", None),
                    ("2024-11-25", period.isoformat()),
                ):
                    response = await client.get(
                        "/api/v1/capital/pledge-ratio",
                        params={
                            "instrument_id": 1,
                            "as_of_date": cutoff,
                            "allow_experimental_data": True,
                        },
                    )
                    assert response.status_code == 200, response.text
                    data = response.json()["data"]
                    coverage = data["data_coverage"]
                    assert coverage["knowledge_axis"] == "observation"
                    assert coverage["measured_at"] == cutoff
                    assert (
                        coverage["measured_start"]
                        == coverage["measured_end"]
                        == measured_end
                    )
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_disclosure_routes_require_experimental(tmp_path: Path) -> None:
    fx = _seed_disclosure_lake(tmp_path)
    app, container = _build_app(fx)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get(
                "/api/v1/fundamental/indicators",
                params={
                    "instrument_id": 1,
                    "start_date": "2025-01-01",
                    "end_date": "2026-12-31",
                },
            )
            assert resp.status_code in (400, 403, 422), resp.text
            assert "experimental" in resp.text
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_disclosure_window_and_future_asof_rejected(tmp_path: Path) -> None:
    """F3: 倒置窗口与未来 as_of 显式拒绝(400 DateRange/FutureDate)."""
    fx = _seed_disclosure_lake(tmp_path)
    app, container = _build_app(fx)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            inverted = await client.get(
                "/api/v1/capital/index-valuation",
                params={
                    "instrument_id": 3_000_149,
                    "start_date": "2026-12-31",
                    "end_date": "2026-01-01",
                    "allow_experimental_data": True,
                },
            )
            assert inverted.status_code == 400, inverted.text

            future = await client.get(
                "/api/v1/fundamental/indicators",
                params={
                    "instrument_id": 1,
                    "start_date": "2025-01-01",
                    "end_date": "2025-12-31",
                    "as_of_date": "2099-01-01",
                    "allow_experimental_data": True,
                },
            )
            assert future.status_code == 400, future.text
    finally:
        await container.close()


@pytest.mark.asyncio
async def test_indicator_route_reads_a_disclosure_from_its_announcement(
    tmp_path: Path,
) -> None:
    """PIT financial indicators become visible strictly from their available_date."""
    fx = _seed_disclosure_lake(tmp_path)
    version = fx.lake_market.version_id("fin_metrics_ttm")
    app, container = _build_app(fx)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            params = {
                "instrument_id": "1",
                "start_date": "2026-07-01",
                "end_date": "2026-12-31",
                "allow_experimental_data": "true",
            }
            # T1.8: f_ann_date=2026-10-30 (Fri) becomes visible at PRE_OPEN(2026-11-02).
            for as_of in ("2026-11-02", "2026-11-26", "2026-12-02"):
                response = await client.get(
                    "/api/v1/fundamental/indicators",
                    params=params | {"as_of_date": as_of},
                )
                assert response.status_code == 200, response.text
                data = response.json()["data"]
                assert data["read_semantics"] == "pit_asof"
                (row,) = data["rows"]
                assert row["eps_ttm"] == 0.47
                assert row["data_version_id"] == version

            for unknown in ("2026-10-28", "2026-10-29", "2026-10-30", "2026-10-31"):
                missing = await client.get(
                    "/api/v1/fundamental/indicators",
                    params=params | {"as_of_date": unknown},
                )
                assert missing.status_code == 400, missing.text
                assert "no disclosure known" in missing.json()["detail"]
    finally:
        await container.close()
