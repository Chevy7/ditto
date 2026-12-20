"""Real Lake v2 ETF NAV storage reaches the existing HTTP display contract."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.market import MarketQueryFacade
from ditto_apps.api.routes.market import router
from ditto_data.services.market_service import MarketService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from packages.application.tests.lake_v2_test_support import (
    build_lake_fixture,
    seed_instruments,
    seed_weekday_calendar,
    write_etf_bars,
)
from time_machine import TimeMachineFixture


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode",
    [
        "stored",
        "revisions",
        "empty",
        "missing_publication",
        "missing_value",
        "missing_cumulative",
    ],
)
async def test_nav_api_reads_lake_unit_nav(
    tmp_path: Path, mode: str, time_machine: TimeMachineFixture
) -> None:
    time_machine.move_to(datetime(2026, 10, 4, 10, tzinfo=UTC), tick=False)
    fx = build_lake_fixture(tmp_path)
    seed_weekday_calendar(fx.reference_store, date(2026, 9, 1), date(2026, 10, 10))
    seed_instruments(
        fx.reference_store, [1], asset_class="etf", ts_codes={1: "510300.SH"}
    )

    days = [date(2026, 9, 29), date(2026, 9, 30)]
    values: list[float | None] = [None, None] if mode == "missing_value" else [4.4, 4.5]
    if mode == "revisions":
        values = [4.4, 4.6]
    if mode == "empty":
        days = [date(2026, 9, 15), date(2026, 9, 16)]

    version: str | None = None
    if mode != "missing_publication":
        rows = pl.DataFrame(
            {
                "instrument_id": [1] * len(days),
                "trade_date": days,
                "close": [4.4, 4.5],
                "unit_nav": values,
                "accum_nav": [None if mode == "missing_cumulative" else 99.0]
                * len(days),
                "nav_as_of_date": days,
                "nav_available_date": days,
            },
            schema_overrides={"unit_nav": pl.Float64, "accum_nav": pl.Float64},
        )
        write_etf_bars(fx.writer, rows)
        version = fx.lake_market.version_id("etf_bars_nav_daily")

    market_service = MarketService(
        lake_query=fx.lake_query, catalog_store=fx.catalog_store
    )
    facade = MarketQueryFacade(market_service, lake_market=fx.lake_market)
    if mode == "missing_cumulative":
        nav_df = facade.get_etf_nav(instrument_id=1)
        # 累计净值不再取：the display carries unit NAV only.
        assert "accum_nav" not in nav_df.columns

    class TestProvider(Provider):
        scope = Scope.REQUEST

        @provide
        def market_facade(self) -> MarketQueryFacade:
            return facade

    container = make_async_container(TestProvider())
    app = FastAPI()
    setup_dishka(container, app)
    app.include_router(router, prefix="/api/v1")
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            # T1.8: 2026-09-30 domestic ETF NAV becomes visible at PRE_OPEN(2026-10-01).
            response = await client.post(
                "/api/v1/market/etf-nav",
                json={
                    "instrument_id": 1,
                    "start_date": "2026-09-29",
                    "end_date": "2026-10-01",
                },
            )
        assert response.status_code == 200, response.text
        assert response.json()["read_semantics"] == "latest_available"
        expected_points = (
            [
                {"nav_date": "2026-09-29", "nav": 4.4},
                {"nav_date": "2026-09-30", "nav": 4.6 if mode == "revisions" else 4.5},
            ]
            if mode in {"stored", "revisions", "missing_cumulative"}
            else []
        )
        data = response.json()["data"]
        assert data["points"] == expected_points
        if version is not None:
            assert data["data_version_id"] == version
            assert data["data_coverage"]["status"] == (
                "ready" if expected_points else "empty"
            )
            assert data["data_coverage"]["measured_end"] == str(max(days))
        else:
            assert data["data_coverage"]["status"] == "empty"
            assert data["data_coverage"]["measured_end"] is None
    finally:
        await container.close()
