"""API integration tests for System v2, QueryClock, Watchlist, and Summary."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.processes.ingestion.doctor_v2 import DataLakeDoctorV2
from ditto_application.processes.ingestion.system_v2_actions import (
    SystemV2OperatorActions,
)
from ditto_application.processes.ingestion.wave_scheduler import DataLakeWaveScheduler
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService
from ditto_apps.openapi_contract import create_openapi_app
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake import LakePartitionWriter
from ditto_data.state import SQLiteBackupService, StateControlStore
from fastapi.testclient import TestClient


class _FakeMarketFacade:
    def __init__(self, bars: pl.DataFrame) -> None:
        self._bars = bars

    def find_bars(
        self,
        *,
        instrument_ids: list[int] | None = None,
        start: str | None = None,
        end: str | None = None,
        adj: str = "none",
        market_wide: bool = False,
        asset_class: str | None = None,
        allow_experimental_data: bool = False,
        limit: int | None = None,
        released: bool = False,
    ) -> pl.DataFrame:
        df = self._bars
        if instrument_ids:
            df = df.filter(pl.col("instrument_id").is_in(instrument_ids))
        if start:
            df = df.filter(pl.col("trade_date") >= date.fromisoformat(start))
        if end:
            df = df.filter(pl.col("trade_date") <= date.fromisoformat(end))
        if limit is not None:
            df = df.head(limit)
        return df


class _FakeMetadataFacade:
    def __init__(self, frame: pl.DataFrame) -> None:
        self._frame = frame
        self._by_id = {int(r["instrument_id"]): r for r in frame.to_dicts()}

    def get_instrument(self, instrument_id: int) -> dict[str, Any] | None:
        return self._by_id.get(instrument_id)

    def find_securities(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = True,
        source_tickers: list[str] | None = None,
        search: str | None = None,
    ) -> pl.DataFrame:
        df = self._frame
        if asset_class is not None:
            df = df.filter(pl.col("asset_class") == asset_class)
        if exchange is not None:
            df = df.filter(pl.col("exchange") == exchange)
        if is_active is not None:
            df = df.filter(pl.col("is_active") == is_active)
        if search:
            df = df.filter(
                pl.col("ticker").str.contains(search)
                | pl.col("name").str.contains(search)
            )
        return df


@pytest.mark.integration
def test_system_v2_routes_watchlist_query_clock_and_exchange_counts(
    tmp_path: Path,
) -> None:
    store = StateControlStore(tmp_path / "state")
    store.upsert_trading_calendar(
        "SSE",
        [(date(2026, 6, 8), True), (date(2026, 6, 9), True), (date(2026, 6, 10), True)],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, control_store=store)
    backup = SQLiteBackupService(
        db_path=store.db_path, backup_dir=tmp_path / "state" / "backups"
    )
    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path / "state")
    doctor = DataLakeDoctorV2(
        lake_root=lake_root, control_store=store, backup_service=backup
    )
    scheduler = DataLakeWaveScheduler(
        control_store=store, lake_writer=writer, backup_service=backup, task_handlers={}
    )
    operator_actions = SystemV2OperatorActions(
        wave_scheduler=scheduler,
        doctor=doctor,
        backup_service=backup,
        fallback_guard=fallback_guard,
    )
    health_service = SystemDataHealthQueryService(
        lake_root=lake_root, control_store=store, fallback_guard=fallback_guard
    )

    # 150 stocks (100 SSE, 50 SZSE) + 2 ETFs to verify counts exceed page size 100
    inst_rows = [
        {
            "instrument_id": i + 1,
            "ticker": f"{600000 + i:06d}" if i < 100 else f"{i:06d}",
            "name": f"Stock{i}",
            "asset_class": "stock",
            "exchange": "SSE" if i < 100 else "SZSE",
            "list_date": "2020-01-01",
            "is_active": True,
        }
        for i in range(150)
    ] + [
        {
            "instrument_id": 2_000_001,
            "ticker": "510300",
            "name": "沪深300ETF",
            "asset_class": "etf",
            "exchange": "SSE",
            "list_date": "2012-05-28",
            "is_active": True,
        },
        {
            "instrument_id": 2_000_002,
            "ticker": "513100",
            "name": "纳指ETF",
            "asset_class": "etf",
            "exchange": "SSE",
            "list_date": "2013-05-15",
            "is_active": True,
        },
    ]
    meta_facade = _FakeMetadataFacade(pl.DataFrame(inst_rows))
    bars_df = pl.DataFrame(
        {
            "instrument_id": [1, 1, 2_000_001, 2_000_002],
            "trade_date": [
                date(2026, 6, 9),
                date(2026, 6, 10),
                date(2026, 6, 9),
                date(2026, 6, 8),
            ],
            "open": [10.0, 10.5, 4.1, 1.0],
            "high": [10.6, 11.1, 4.3, 1.06],
            "low": [9.9, 10.4, 4.0, 0.99],
            "close": [10.5, 11.0, 4.2, 1.05],
            "volume": [1000.0, 1200.0, 5000.0, 3000.0],
            "amount": [10500.0, 13200.0, 21000.0, 3150.0],
            "turnover_rate": [0.01, 0.012, None, None],
        }
    )
    market_facade = _FakeMarketFacade(bars_df)
    watchlist_service = WatchlistQuotesQueryService(
        market_facade=market_facade,  # type: ignore[arg-type]
        metadata_facade=meta_facade,  # type: ignore[arg-type]
    )

    class _TestProvider(Provider):
        scope = Scope.APP

        @provide
        def market(self) -> MarketQueryFacade:
            return market_facade  # type: ignore[return-value]

        @provide
        def metadata(self) -> MetadataQueryFacade:
            return meta_facade  # type: ignore[return-value]

        @provide
        def health(self) -> SystemDataHealthQueryService:
            return health_service

        @provide
        def actions(self) -> SystemV2OperatorActions:
            return operator_actions

        @provide
        def wl(self) -> WatchlistQuotesQueryService:
            return watchlist_service

    app = create_openapi_app(include_debug=False)
    container = make_async_container(_TestProvider())
    setup_dishka(container, app)

    with TestClient(app) as client:
        _assert_system_v2_routes(client)
        _assert_market_and_metadata_v2_routes(client)


def _assert_system_v2_routes(client: TestClient) -> None:
    r_health = client.get("/api/v1/system/data-health")
    assert r_health.status_code == 200
    health_body = r_health.json()["data"]
    assert len(health_body["datasets"]) == 26
    assert health_body["sqlite_within_budget"] is True

    r_bak = client.post("/api/v1/system/actions/backup-sqlite")
    assert r_bak.status_code == 200
    assert r_bak.json()["data"]["ok"] is True
    assert r_bak.json()["data"]["integrity_ok"] is True

    r_doc = client.post("/api/v1/system/actions/doctor")
    assert r_doc.status_code == 200
    assert r_doc.json()["data"]["sqlite_integrity"] == "ok"

    r_fb = client.post(
        "/api/v1/system/actions/fallback-source",
        json={"enabled": True, "reason": "tushare maintenance"},
    )
    assert r_fb.status_code == 200
    assert r_fb.json()["data"]["active_source"] == "fuyao_fallback"

    r_ref = client.post(
        "/api/v1/system/actions/refetch",
        json={"dataset_key": "equity_daily", "target_date": "2026-06-10"},
    )
    assert r_ref.status_code == 200
    assert "duration_ms" in r_ref.json()["data"]


def _assert_market_and_metadata_v2_routes(client: TestClient) -> None:
    # QueryClock PRE_OPEN(2026-06-10) masks 2026-06-10 bar
    r_bars = client.post(
        "/api/v1/market/bars",
        json={
            "instrument_ids": [1],
            "as_of_date": "2026-06-10",
            "phase": "PRE_OPEN",
        },
    )
    assert r_bars.status_code == 200
    assert [b["trade_date"] for b in r_bars.json()["data"]] == ["2026-06-09"]
    assert r_bars.json()["read_semantics"] == "pit_asof"

    # Fail-closed when only one half of QueryClock is provided
    r_bad_clock = client.post(
        "/api/v1/market/bars",
        json={"instrument_ids": [1], "as_of_date": "2026-06-10"},
    )
    assert r_bad_clock.status_code == 422

    # Watchlist quotes common_date mode
    r_wl = client.post(
        "/api/v1/market/watchlist-quotes",
        json={
            "instrument_ids": [1, 2_000_001, 2_000_002],
            "mode": "common_date",
        },
    )
    assert r_wl.status_code == 200
    wl_data = r_wl.json()["data"]
    assert wl_data["common_trade_date"] == "2026-06-09"
    assert wl_data["asset_class_latest_dates"]["stock"] == "2026-06-10"
    assert wl_data["asset_class_latest_dates"]["etf"] == "2026-06-09"
    by_id = {item["instrument_id"]: item for item in wl_data["items"]}
    assert by_id[2_000_002]["close"] is None
    assert by_id[2_000_002]["missing_reason"] == "NO_QUOTE_ON_DATE"

    # Server-side summary returns full 150 stocks (SSE=100, SZSE=50)
    r_sum = client.get(
        "/api/v1/metadata/instruments/summary", params={"asset_class": "stock"}
    )
    assert r_sum.status_code == 200
    assert r_sum.json()["data"] == {
        "total": 150,
        "exchange_counts": {"SSE": 100, "SZSE": 50},
    }
