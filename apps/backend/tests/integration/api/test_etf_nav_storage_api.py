"""Real canonical NAV storage reaches the existing HTTP display contract."""

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.market import MarketQueryFacade
from ditto_apps.api.routes.market import router
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)
from ditto_data.services.market_service import MarketService
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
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
async def test_nav_api_reads_canonical_unit_nav(
    tmp_path: Path, mode: str, time_machine: TimeMachineFixture
) -> None:
    available = datetime(2026, 10, 3, 10, tzinfo=UTC)
    time_machine.move_to(datetime(2026, 10, 4, 10, tzinfo=UTC), tick=False)
    canonical = CanonicalDataService(tmp_path)
    physical = MagicMock(spec=MarketService)
    physical.get_etf_nav.return_value = pl.DataFrame(
        {"instrument_id": [1], "trade_date": [date(2026, 9, 30)], "unit_nav": [999.0]}
    )
    days = [date(2026, 9, 29), date(2026, 9, 30)]
    disclosed = [None, date(2026, 10, 2)]
    values: list[float | None] = [None, None] if mode == "missing_value" else [4.4, 4.5]
    if mode == "revisions":
        days.append(days[-1])
        disclosed.append(date(2026, 10, 3))
        values.append(4.6)
    if mode == "empty":
        days = [date(2026, 9, 15)] * len(days)
    version = None
    if mode != "missing_publication":
        rows = pl.DataFrame(
            {
                "instrument_id": [1] * len(days),
                "trade_date": days,
                "disclosed_on": disclosed,
                "unit_nav": values,
                "acc_nav": [None if mode == "missing_cumulative" else 99.0] * len(days),
            },
            schema_overrides={"unit_nav": pl.Float64, "acc_nav": pl.Float64},
        ).with_columns(
            pl.lit(available.date()).alias("knowledge_date"),
            pl.lit(available).alias("available_at"),
            pl.lit("completed-nav-receipt").alias("source_snapshot_id"),
            pl.col("disclosed_on")
            .cast(pl.String)
            .fill_null("")
            .alias("disclosure_key"),
        )
        version = canonical.publish(
            {
                "etf_nav": CanonicalDataset(
                    rows,
                    "trade_date",
                    ("instrument_id", "trade_date", "disclosure_key"),
                )
            },
            PublicationInputs(
                scope_key="etf_nav",
                source_observations=("completed-nav-receipt",),
                source_cutoff=available,
                mapping_hash="1" * 64,
                rules_hash="2" * 64,
                code_hash="3" * 64,
                environment_hash="4" * 64,
                limitations=(),
                context={
                    "measured_end": str(max(days)),
                    "missing_acc_nav": rows["acc_nav"].null_count(),
                    "unknown_disclosures": 1,
                },
            ),
        )
    facade = MarketQueryFacade(physical, canonical=canonical)
    if mode == "missing_cumulative":
        assert facade.get_etf_nav(instrument_id=1)["acc_nav"].null_count() == 2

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
            response = await client.post(
                "/api/v1/market/etf-nav",
                json={
                    "instrument_id": 1,
                    "start_date": "2026-09-29",
                    "end_date": "2026-09-30",
                },
            )
        assert response.status_code == 200, response.text
        assert response.json()["read_semantics"] == "latest_available"
        assert response.json()["data"]["points"] == (
            [
                {"nav_date": "2026-09-29", "nav": 4.4},
                {"nav_date": "2026-09-30", "nav": 4.6 if mode == "revisions" else 4.5},
            ]
            if mode in {"stored", "revisions", "missing_cumulative"}
            else []
        )
        data = response.json()["data"]
        assert data["data_version_id"] == version
        assert data["data_coverage"]["status"] == ("partial" if version else "empty")
        assert data["data_coverage"]["measured_end"] == (
            str(max(days)) if version else None
        )
        physical.get_etf_nav.assert_not_called()
    finally:
        await container.close()
