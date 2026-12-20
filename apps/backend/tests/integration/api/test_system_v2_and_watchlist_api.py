"""API & CLI integration tests for System v2, QueryClock, Watchlist, and Summary."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.config.backup_spec import (
    ditto_backup_layout,
)
from ditto_application.processes.ingestion.system_actions import (
    SystemOperatorActions,
)
from ditto_application.queries.dataset_coverage import DatasetCoverageView
from ditto_application.queries.etf_nav import EtfNavDisplay
from ditto_application.queries.intraday import IntradayOpsQueryService
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.market_chart import (
    MarketChartBar,
    MarketChartQueryFacade,
    MarketChartRequest,
    MarketChartView,
)
from ditto_application.queries.market_context import (
    MarketContextFacade,
    MarketContextRequest,
    MarketContextView,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService
from ditto_apps.cli.commands.data import app as data_cli_app
from ditto_apps.openapi_contract import create_openapi_app
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveTaskPayload,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupPolicy,
    WorkstationBackupService,
)
from fastapi.testclient import TestClient
from packages.application.tests.lake_v2_test_support import (
    seed_instruments,
    write_equity_bars,
    write_etf_bars,
)
from typer.testing import CliRunner

_SHANGHAI = ZoneInfo("Asia/Shanghai")


class _FakeMarketFacade:
    def __init__(
        self,
        bars: pl.DataFrame,
        etf_nav: pl.DataFrame | None = None,
    ) -> None:
        self._bars = bars
        self._etf_nav = etf_nav if etf_nav is not None else pl.DataFrame()
        self.last_etf_nav_cutoff: datetime | None = None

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
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        df = self._bars
        if instrument_ids:
            df = df.filter(pl.col("instrument_id").is_in(instrument_ids))
        if start:
            df = df.filter(pl.col("trade_date") >= date.fromisoformat(start))
        if end:
            df = df.filter(pl.col("trade_date") <= date.fromisoformat(end))
        if clock is not None:
            if clock.phase == "PRE_OPEN":
                df = df.filter(pl.col("trade_date") < clock.as_of_date)
            else:
                df = df.filter(pl.col("trade_date") <= clock.as_of_date)
        if limit is not None:
            df = df.head(limit)
        return df

    def get_etf_nav_display(
        self,
        *,
        instrument_id: int | None = None,
        start: str | None = None,
        end: str | None = None,
        cutoff: datetime | None = None,
    ) -> EtfNavDisplay:
        self.last_etf_nav_cutoff = cutoff
        df = self._etf_nav
        if not df.is_empty():
            if instrument_id is not None:
                df = df.filter(pl.col("instrument_id") == instrument_id)
            if start:
                df = df.filter(pl.col("trade_date") >= date.fromisoformat(start))
            if end:
                df = df.filter(pl.col("trade_date") <= date.fromisoformat(end))
            if cutoff is not None:
                df = df.filter(pl.col("available_at") <= cutoff.astimezone(UTC))
        coverage = DatasetCoverageView(
            dataset="etf_nav",
            domain="market",
            status="partial",
            measured_start="2026-06-01",
            measured_end="2026-06-10",
            gaps=(),
            notes="",
            measured_at=date(2026, 6, 10),
            knowledge_axis="observation",
        )
        return EtfNavDisplay(rows=df, coverage=coverage, data_version_id="v-test")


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

    def summarize_instruments(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
    ) -> tuple[int, dict[str, int]]:
        df = self.find_securities(
            asset_class=asset_class,
            exchange=exchange,
            is_active=is_active,
            search=search,
        )
        counts: dict[str, int] = {}
        if not df.is_empty() and "exchange" in df.columns:
            for row in (
                df.group_by("exchange").len().sort("exchange").iter_rows(named=True)
            ):
                ex = row.get("exchange")
                if ex is not None:
                    counts[str(ex)] = int(row["len"])
        return df.height, counts


class _RecordingChartFacade:
    """Simulates Lake v2 QueryClock daily visibility."""

    def __init__(self, bars: pl.DataFrame) -> None:
        self._bars = bars
        self.requests: list[MarketChartRequest] = []

    def get_chart(self, request: MarketChartRequest) -> MarketChartView:
        from ditto_data.services.lake_market import clock_from_cutoff

        self.requests.append(request)
        cutoff = request.now.astimezone(UTC)
        clock = (
            request.clock if request.clock is not None else clock_from_cutoff(cutoff)
        )
        rows: list[MarketChartBar] = []
        for row in self._bars.iter_rows(named=True):
            if int(row["instrument_id"]) != request.instrument_id:
                continue
            day: date = row["trade_date"]
            if day < request.start_date or day > request.end_date:
                continue
            if clock.phase == "POST_CLOSE":
                if day > clock.as_of_date:
                    continue
            elif day >= clock.as_of_date:
                continue
            knowledge_at = datetime(
                day.year, day.month, day.day, 15, 0, tzinfo=_SHANGHAI
            )
            rows.append(
                MarketChartBar(
                    trade_date=day.isoformat(),
                    first_trade_date=day.isoformat(),
                    last_trade_date=day.isoformat(),
                    open=float(row["open"]),
                    high=float(row["high"]),
                    low=float(row["low"]),
                    close=float(row["close"]),
                    volume=float(row["volume"]),
                    amount=float(row["amount"]),
                    source_snapshot_ids=("snap-1",),
                    available_at=knowledge_at.astimezone(UTC),
                    published_at=knowledge_at.astimezone(UTC),
                    partial=False,
                )
            )
        return MarketChartView(
            instrument_id=request.instrument_id,
            period=request.period,
            adjustment=request.adjustment,
            as_of=cutoff,
            knowledge_cutoff=cutoff,
            publication_cutoff=cutoff,
            timezone="Asia/Shanghai",
            calendar_snapshot_ids=("cal-1",),
            source_snapshot_ids=("snap-1",),
            sources=("tushare",),
            latest_price_date=rows[-1].trade_date if rows else None,
            stale_reason=None,
            missing_sessions=(),
            bars=tuple(rows),
        )


class _StubMarketContextFacade:
    def get_context(self, request: MarketContextRequest) -> MarketContextView:
        raise AssertionError(f"Should not reach facade on invalid input: {request}")


@pytest.mark.integration
def test_system_v2_routes_watchlist_query_clock_and_exchange_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref_store = ReferenceStore(tmp_path)
    cat_store = LakeCatalogStore(tmp_path)
    ref_store.upsert_trading_calendar(
        "SSE",
        [(date(2026, 6, 8), True), (date(2026, 6, 9), True), (date(2026, 6, 10), True)],
    )
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    ws_db = tmp_path / "workstation" / "workstation.sqlite"
    ws_db.parent.mkdir(parents=True, exist_ok=True)
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(ws_db)) as conn:
        conn.execute("CREATE TABLE account_events (id INTEGER PRIMARY KEY)")
        conn.commit()
    backup = WorkstationBackupService(
        ditto_backup_layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
    )
    fallback_guard = FuyaoEmergencyFallbackGuard(state_root=tmp_path)
    doctor = DataLakeDoctor(
        lake_reader=reader,
        catalog_store=cat_store,
        reference_store=ref_store,
        backup_service=backup,
    )

    def _cn_bond_handler(day: date) -> WaveTaskPayload:
        return WaveTaskPayload(
            frame=pl.DataFrame(
                {
                    "indicator_code": ["CN_BOND_YIELD_10Y"],
                    "obs_date": [day],
                    "period_end": [day],
                    "available_date": [day],
                    "value": [0.0155],
                    "frequency": ["daily"],
                    "source": ["eastmoney"],
                }
            ),
            partition_key="all",
            source="eastmoney",
        )

    scheduler = DataLakeWaveScheduler(
        reference_store=ref_store,
        catalog_store=cat_store,
        lake_writer=writer,
        backup_service=backup,
        task_handlers={"macro_cn_indicators_pit": _cn_bond_handler},
    )
    operator_actions = SystemOperatorActions(
        wave_scheduler=scheduler,
        doctor=doctor,
        backup_service=backup,
        fallback_guard=fallback_guard,
    )
    health_service = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=fallback_guard,
    )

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
            "instrument_id": [1, 1, 1, 2_000_001, 2_000_002],
            "trade_date": [
                date(2026, 6, 8),
                date(2026, 6, 9),
                date(2026, 6, 10),
                date(2026, 6, 9),
                date(2026, 6, 8),
            ],
            "open": [9.8, 10.0, 10.5, 4.1, 1.0],
            "high": [10.1, 10.6, 11.1, 4.3, 1.06],
            "low": [9.7, 9.9, 10.4, 4.0, 0.99],
            "close": [10.0, 10.5, 11.0, 4.2, 1.05],
            "volume": [900.0, 1000.0, 1200.0, 5000.0, 3000.0],
            "amount": [9000.0, 10500.0, 13200.0, 21000.0, 3150.0],
            "turnover_rate": [0.009, 0.01, 0.012, None, None],
        }
    )
    # QDII ETF 2_000_002 NAV for 2026-06-08 is NOT disclosed until 2026-06-09 22:00 CST!
    etf_nav_df = pl.DataFrame(
        {
            "instrument_id": [2_000_002],
            "trade_date": [date(2026, 6, 8)],
            "unit_nav": [1.52],
            "available_at": [
                datetime(2026, 6, 9, 22, 0, tzinfo=_SHANGHAI).astimezone(UTC)
            ],
        }
    )
    market_facade = _FakeMarketFacade(bars_df, etf_nav_df)
    chart_facade = _RecordingChartFacade(bars_df)
    seed_instruments(ref_store, [1], asset_class="stock", ts_codes={1: "600000.SH"})
    seed_instruments(
        ref_store,
        [2_000_001, 2_000_002],
        asset_class="etf",
        ts_codes={2_000_001: "510300.SH", 2_000_002: "513100.SH"},
    )
    write_equity_bars(writer, bars_df.filter(pl.col("instrument_id") == 1))
    write_etf_bars(writer, bars_df.filter(pl.col("instrument_id") >= 2_000_000))
    lake_cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=lake_cache, reference_store=ref_store)
    lake_market = LakeMarketReader(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
    )
    watchlist_service = WatchlistQuotesQueryService(
        lake_market=lake_market,
        metadata_facade=cast(MetadataQueryFacade, meta_facade),
    )

    class _TestProvider(Provider):
        scope = Scope.APP

        @provide
        def market(self) -> MarketQueryFacade:
            return cast(MarketQueryFacade, market_facade)

        @provide
        def chart(self) -> MarketChartQueryFacade:
            return cast(MarketChartQueryFacade, chart_facade)

        @provide
        def market_context(self) -> MarketContextFacade:
            return cast(MarketContextFacade, _StubMarketContextFacade())

        @provide
        def metadata(self) -> MetadataQueryFacade:
            return cast(MetadataQueryFacade, meta_facade)

        @provide
        def health(self) -> SystemDataHealthQueryService:
            return health_service

        @provide
        def backup(self) -> WorkstationBackupService:
            return backup

        @provide
        def optional_intraday_ops(self) -> IntradayOpsQueryService | None:
            return None

        @provide
        def actions(self) -> SystemOperatorActions:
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
        _assert_pit_chart_etf_nav_and_context_routes(
            client, market_facade, chart_facade, monkeypatch
        )


def _assert_system_v2_routes(client: TestClient) -> None:
    r_health = client.get("/api/v1/system/data-health")
    assert r_health.status_code == 200
    health_body = r_health.json()["data"]
    assert len(health_body["datasets"]) == 27
    # The outlook mirrors the nightly core backup's own 2x-estimate breaker.
    assert health_body["core_backup_estimated_bytes"] > 0
    assert (
        health_body["core_backup_required_free_bytes"]
        == health_body["core_backup_estimated_bytes"] * 2
    )
    assert health_body["disk_free_bytes"] > 0
    assert health_body["sqlite_within_budget"] is True
    assert health_body["service_alive"] is True
    assert health_body["lake_initialized"] is False
    assert health_body["overall_status"] == "degraded"
    assert health_body["latest_available_date"] == "2026-06-10"
    assert health_body["recommended_action"] is not None
    assert len(health_body["use_readiness"]) == 5
    assert {u["use_key"] for u in health_body["use_readiness"]} == {
        "market_watch",
        "selection",
        "factor_research",
        "next_day_signals",
        "review",
    }

    r_bak = client.post("/api/v1/system/actions/backup-sqlite")
    assert r_bak.status_code == 200
    assert r_bak.json()["data"]["ok"] is True
    assert r_bak.json()["data"]["integrity_ok"] is True

    r_doc = client.post("/api/v1/system/actions/doctor")
    assert r_doc.status_code == 200
    assert r_doc.json()["data"]["sqlite_integrity"] == "ok"
    assert r_doc.json()["data"]["latest_backup_valid"] is True

    r_fb = client.post(
        "/api/v1/system/actions/fallback-source",
        json={"enabled": True, "reason": "tushare maintenance"},
    )
    assert r_fb.status_code == 200
    assert r_fb.json()["data"]["active_source"] == "fuyao_fallback"

    # Unconfigured dataset returns skipped + ok=False (never silently ok=True)
    r_ref_skip = client.post(
        "/api/v1/system/actions/refetch",
        json={"dataset_key": "eq_bars_daily", "target_date": "2026-06-10"},
    )
    assert r_ref_skip.status_code == 200
    assert r_ref_skip.json()["data"]["status"] == "skipped"
    assert r_ref_skip.json()["data"]["ok"] is False

    # Configured dataset supports explicit date-range refetch
    r_ref_range = client.post(
        "/api/v1/system/actions/refetch",
        json={
            "dataset_key": "macro_cn_indicators_pit",
            "start_date": "2026-06-08",
            "end_date": "2026-06-10",
        },
    )
    assert r_ref_range.status_code == 200
    assert r_ref_range.json()["data"]["ok"] is True
    assert r_ref_range.json()["data"]["rows_written"] == 3

    # Inverted date range fails closed with HTTP 422
    r_ref_bad = client.post(
        "/api/v1/system/actions/refetch",
        json={
            "dataset_key": "macro_cn_indicators_pit",
            "start_date": "2026-06-10",
            "end_date": "2026-06-08",
        },
    )
    assert r_ref_bad.status_code == 422


def _assert_market_and_metadata_v2_routes(client: TestClient) -> None:
    r_bars = client.post(
        "/api/v1/market/bars",
        json={
            "instrument_ids": [1],
            "as_of_date": "2026-06-10",
            "phase": "PRE_OPEN",
        },
    )
    assert r_bars.status_code == 200
    assert [b["trade_date"] for b in r_bars.json()["data"]] == [
        "2026-06-08",
        "2026-06-09",
    ]
    assert r_bars.json()["read_semantics"] == "pit_asof"

    r_bad_clock = client.post(
        "/api/v1/market/bars",
        json={"instrument_ids": [1], "as_of_date": "2026-06-10"},
    )
    assert r_bad_clock.status_code == 422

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

    r_sum = client.get(
        "/api/v1/metadata/instruments/summary", params={"asset_class": "stock"}
    )
    assert r_sum.status_code == 200
    assert r_sum.json()["data"] == {
        "total": 150,
        "exchange_counts": {"SSE": 100, "SZSE": 50},
    }


def _assert_pit_chart_etf_nav_and_context_routes(
    client: TestClient,
    market_facade: _FakeMarketFacade,
    chart_facade: _RecordingChartFacade,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. QDII ETF NAV with QueryClock: disclosed 2026-06-09 22:00 CST
    r_nav_hidden = client.post(
        "/api/v1/market/etf-nav",
        json={
            "instrument_id": 2_000_002,
            "start_date": "2026-06-08",
            "end_date": "2026-06-10",
            "as_of_date": "2026-06-09",
            "phase": "POST_CLOSE",
        },
    )
    assert r_nav_hidden.status_code == 200
    assert r_nav_hidden.json()["read_semantics"] == "pit_asof"
    assert r_nav_hidden.json()["data"]["read_semantics"] == "pit_asof"
    assert r_nav_hidden.json()["data"]["points"] == []
    assert market_facade.last_etf_nav_cutoff == datetime(
        2026, 6, 9, 20, 30, tzinfo=_SHANGHAI
    )

    r_nav_visible = client.post(
        "/api/v1/market/etf-nav",
        json={
            "instrument_id": 2_000_002,
            "start_date": "2026-06-08",
            "end_date": "2026-06-10",
            "as_of_date": "2026-06-10",
            "phase": "PRE_OPEN",
        },
    )
    assert r_nav_visible.status_code == 200
    assert [p["nav_date"] for p in r_nav_visible.json()["data"]["points"]] == [
        "2026-06-08"
    ]

    # 2. POST /api/v1/market/chart QueryClock semantics (evening 2026-06-10 20:45 CST)
    class _EveningClock(datetime):
        @classmethod
        def now(cls, tz: Any = None):
            return cls.fromtimestamp(
                datetime(2026, 6, 10, 20, 45, tzinfo=_SHANGHAI).timestamp(),
                tz=tz or UTC,
            )

    monkeypatch.setattr("ditto_apps.api.routes.market.datetime", _EveningClock)

    # 2a) POST_CLOSE(today) succeeds (never HTTP 422) and returns today's bar
    r_today_post = client.post(
        "/api/v1/market/chart",
        json={
            "instrument_id": 1,
            "start_date": "2026-06-08",
            "end_date": "2026-06-10",
            "as_of_date": "2026-06-10",
            "phase": "POST_CLOSE",
        },
    )
    assert r_today_post.status_code == 200
    assert r_today_post.json()["data"]["latest_price_date"] == "2026-06-10"

    # 2b) Historical POST_CLOSE(06-09) includes 06-09; PRE_OPEN(06-09) excludes it
    r_hist_post = client.post(
        "/api/v1/market/chart",
        json={
            "instrument_id": 1,
            "start_date": "2026-06-08",
            "end_date": "2026-06-10",
            "as_of_date": "2026-06-09",
            "phase": "POST_CLOSE",
        },
    )
    assert r_hist_post.status_code == 200
    assert r_hist_post.json()["data"]["latest_price_date"] == "2026-06-09"

    r_hist_pre = client.post(
        "/api/v1/market/chart",
        json={
            "instrument_id": 1,
            "start_date": "2026-06-08",
            "end_date": "2026-06-10",
            "as_of_date": "2026-06-09",
            "phase": "PRE_OPEN",
        },
    )
    assert r_hist_pre.status_code == 200
    assert r_hist_pre.json()["data"]["latest_price_date"] == "2026-06-08"

    # 2c) Combined later as_of + earlier PRE_OPEN QueryClock clamps to stricter clock
    r_combined = client.post(
        "/api/v1/market/chart",
        json={
            "instrument_id": 1,
            "start_date": "2026-06-08",
            "end_date": "2026-06-10",
            "as_of": "2026-06-10T18:00:00+08:00",
            "as_of_date": "2026-06-09",
            "phase": "PRE_OPEN",
        },
    )
    assert r_combined.status_code == 200
    assert r_combined.json()["data"]["latest_price_date"] == "2026-06-08"
    assert chart_facade.requests[-1].end_date == date(2026, 6, 8)

    # 2d) Future date fails closed with HTTP 422
    r_future = client.post(
        "/api/v1/market/chart",
        json={
            "instrument_id": 1,
            "start_date": "2026-06-08",
            "end_date": "2026-06-10",
            "as_of_date": "2026-06-11",
            "phase": "PRE_OPEN",
        },
    )
    assert r_future.status_code == 422

    # 3. GET /api/v1/market/context naive + QueryClock returns HTTP 422 (never 500)
    r_ctx_naive = client.get(
        "/api/v1/market/context",
        params={
            "as_of": "2026-06-09T15:00:00",
            "knowledge_cutoff": "2026-06-09T15:00:00",
            "publication_cutoff": "2026-06-09T15:00:00",
            "as_of_date": "2026-06-09",
            "phase": "POST_CLOSE",
        },
    )
    assert r_ctx_naive.status_code == 422
    assert r_ctx_naive.json()["error_code"] == "MARKET_CONTEXT_INVALID"


@pytest.mark.integration
def test_cli_bootstrap_validates_year_range_and_fails_closed_without_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ditto data bootstrap must reject inverted years and never silently no-op."""
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    runner = CliRunner()
    data_root = str(tmp_path / "data")
    state_root = str(tmp_path / "state")

    # Inverted year range fails closed with exit code 2
    bad_range = runner.invoke(
        data_cli_app,
        [
            "bootstrap",
            "--start-year",
            "2026",
            "--end-year",
            "2020",
            "--data-root",
            data_root,
            "--state-root",
            state_root,
        ],
    )
    assert bad_range.exit_code == 2

    # Missing credentials without --dry-run must NOT silently exit 0
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data.resolve_runtime_secret",
        lambda *_args, **_kwargs: None,
    )
    no_creds = runner.invoke(
        data_cli_app,
        [
            "bootstrap",
            "--start-year",
            "2025",
            "--end-year",
            "2026",
            "--data-root",
            data_root,
            "--state-root",
            state_root,
        ],
    )
    assert no_creds.exit_code == 2

    # --dry-run initializes roots, creates backup, runs doctor, and exits 0
    dry_run = runner.invoke(
        data_cli_app,
        [
            "bootstrap",
            "--start-year",
            "2025",
            "--end-year",
            "2026",
            "--data-root",
            data_root,
            "--state-root",
            state_root,
            "--dry-run",
        ],
    )
    assert dry_run.exit_code == 0
    assert '"doctor_ok": true' in dry_run.stdout

    # doctor, backup, wave, and probe-proxy CLI subcommands
    backup_res = runner.invoke(
        data_cli_app,
        ["backup", "--data-root", data_root, "--state-root", state_root],
    )
    assert backup_res.exit_code == 0
    assert (
        '"status": "skipped_unchanged"' in backup_res.stdout
        or '"status": "completed"' in backup_res.stdout
    )

    doc_res = runner.invoke(
        data_cli_app,
        ["doctor", "--data-root", data_root, "--state-root", state_root],
    )
    assert doc_res.exit_code == 0
    assert '"ok": true' in doc_res.stdout

    bad_wave = runner.invoke(
        data_cli_app,
        [
            "wave",
            "--wave",
            "invalid",
            "--data-root",
            data_root,
            "--state-root",
            state_root,
        ],
    )
    assert bad_wave.exit_code == 2

    # Stub CnBondYieldProvider.fetch so offline CLI wave3 validation never hits
    # live ChinaBond/EastMoney endpoints (local-206 B24 added macro_cn_macro to wave3).
    from ditto_data.sources.bond.cn_bond_yield import (
        CnBondYieldFetchResult,
        CnBondYieldProvider,
    )

    def _offline_cn_bond_fetch(
        self: CnBondYieldProvider,
        *,
        start_date: date,
        end_date: date,
        prior_frame: object = None,
    ) -> CnBondYieldFetchResult:
        del self, start_date, prior_frame
        return CnBondYieldFetchResult(
            frame=pl.DataFrame(
                {
                    "indicator_code": ["CN_BOND_YIELD_10Y"],
                    "obs_date": [end_date],
                    "period_end": [end_date],
                    "available_date": [end_date],
                    "value": [0.0215],
                    "frequency": ["D"],
                    "source": ["chinabond"],
                }
            ),
            provider_used="chinabond",
            degraded=False,
        )

    monkeypatch.setattr(CnBondYieldProvider, "fetch", _offline_cn_bond_fetch)

    wave_res = runner.invoke(
        data_cli_app,
        [
            "wave",
            "--wave",
            "wave3",
            "--date",
            "2026-06-05",
            "--data-root",
            data_root,
            "--state-root",
            state_root,
        ],
    )
    assert wave_res.exit_code == 0
    assert '"backup_created": true' in wave_res.stdout

    no_tok_probe = runner.invoke(data_cli_app, ["probe-proxy"])
    assert no_tok_probe.exit_code == 2

    monkeypatch.setattr(
        "ditto_apps.cli.commands.data.resolve_runtime_secret",
        lambda *_args, **_kwargs: "demo-tok",
    )
    monkeypatch.setattr(
        "ditto_apps.cli.commands.data.run_readonly_proxy_probe",
        lambda **_kwargs: {"ok": True, "endpoints": 5},
    )
    ok_probe = runner.invoke(data_cli_app, ["probe-proxy", "--date", "2026-06-05"])
    assert ok_probe.exit_code == 0
    assert '"endpoints": 5' in ok_probe.stdout
