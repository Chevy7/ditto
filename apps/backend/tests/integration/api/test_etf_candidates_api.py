"""ETF candidate comparison through the real HTTP and Lake v2 read path."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_apps.api.routes.metadata import markets_router, router
from ditto_apps.middleware import configure_exception_handlers
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from fastapi import FastAPI
from fastapi.testclient import TestClient
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    seed_weekday_calendar,
    write_etf_bars,
)


def _trading_sessions(start: date, count: int) -> list[date]:
    days: list[date] = []
    cursor = start
    while len(days) < count:
        if cursor.weekday() < 5:
            days.append(cursor)
        cursor += timedelta(days=1)
    return days


def _setup_etf_app(
    tmp_path: Path,
    *,
    sessions: list[date] | None = None,
    bars_rows: list[dict[str, Any]] | None = None,
) -> tuple[FastAPI, LakeV2Fixture, SQLitePool, str]:
    """Build an isolated Lake v2 + MetadataService ETF HTTP test app."""
    fx = build_lake_fixture(tmp_path, name="etf_candidates_lake")
    seed_weekday_calendar(fx.reference_store, date(2026, 8, 1), date(2026, 10, 31))
    fx.reference_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=2000001,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300甲 ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2020, 1, 1),
                is_active=True,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=2000002,
                vendor_code="510310.SH",
                ticker="510310",
                name="沪深300乙 ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2020, 1, 1),
                is_active=True,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=2000003,
                vendor_code="513100.SH",
                ticker="513100",
                name="跨境 QDII ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2020, 1, 1),
                is_active=True,
                etf_category="qdii",
                settlement_cycle=0,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=2000004,
                vendor_code="510900.SH",
                ticker="510900",
                name="退市 ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2020, 1, 1),
                delist_date=date(2026, 9, 25),
                is_active=False,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=2000005,
                vendor_code="510999.SH",
                ticker="510999",
                name="未来上市 ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2026, 10, 5),
                is_active=True,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
            ),
        ]
    )

    if bars_rows is None:
        days = (
            sessions
            if sessions is not None
            else _trading_sessions(date(2026, 9, 1), 22)
        )
        rows: list[dict[str, Any]] = []
        # 2000001 has full 20+ sessions with growing amount, nav, share.
        for idx, day in enumerate(days):
            rows.append(
                {
                    "instrument_id": 2000001,
                    "ticker": "510300.SH",
                    "trade_date": day,
                    "close": 4.0 + idx * 0.01,
                    "amount": float(100 + idx),
                    "unit_nav": 4.0,
                    "nav_as_of_date": day,
                    "nav_available_date": day,
                    "fund_shares": 1_000_000.0,
                    "share_as_of_date": day - timedelta(days=1),
                }
            )
        # 2000002 has only 5 sessions (incomplete 20-session liquidity window)
        # + bigger AUM.
        for idx, day in enumerate(days[-5:]):
            rows.append(
                {
                    "instrument_id": 2000002,
                    "ticker": "510310.SH",
                    "trade_date": day,
                    "close": 2.0 + idx * 0.01,
                    "amount": 500.0,
                    "unit_nav": 2.0,
                    "nav_as_of_date": day,
                    "nav_available_date": day,
                    "fund_shares": 5_000_000.0,
                    "share_as_of_date": day - timedelta(days=1),
                }
            )
        # 2000003 is QDII T+0 with a future bar on 2026-10-02 that must be
        # excluded before cutoff.
        for day in (*days[-20:], date(2026, 10, 2)):
            rows.append(
                {
                    "instrument_id": 2000003,
                    "ticker": "513100.SH",
                    "trade_date": day,
                    "close": 9.99 if day == date(2026, 10, 2) else 1.20,
                    "amount": 99999.0 if day == date(2026, 10, 2) else 250.0,
                    "unit_nav": 1.15,
                    "nav_as_of_date": day,
                    "nav_available_date": day,
                    "fund_shares": 2_000_000.0,
                    "share_as_of_date": day - timedelta(days=1),
                }
            )
        bars_rows = rows

    if bars_rows:
        write_etf_bars(fx.writer, pl.DataFrame(bars_rows))

    version_id = fx.lake_market.version_id("etf_bar_daily")
    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    metadata = MetadataService(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_query=fx.lake_query,
        sqlite_client=client,
        cache=DataCache(),
    )
    facade = MetadataQueryFacade(metadata, lake_market=fx.lake_market)

    class _Provider(Provider):
        scope = Scope.APP

        @provide
        def metadata_facade(self) -> MetadataQueryFacade:
            return facade

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    app.include_router(markets_router, prefix="/api/v1")
    setup_dishka(make_async_container(_Provider()), app)
    return app, fx, pool, version_id


@pytest.mark.integration
@pytest.mark.pit
def test_etf_candidate_snapshot_and_20_session_comparison(tmp_path: Path) -> None:
    """HTTP snapshots and candidate comparison respect PIT listing and cutoff."""
    app, _fx, pool, version_id = _setup_etf_app(tmp_path)
    try:
        with TestClient(app) as client:
            snap_resp = client.get(
                "/api/v1/markets/etf-reference-snapshots",
                params={"cutoff": "2026-09-30T10:00:00Z"},
            )
            assert snap_resp.status_code == 200, snap_resp.text
            snaps = snap_resp.json()["data"]
            assert snaps == [version_id]

            # Naive cutoff is rejected.
            naive = client.get(
                "/api/v1/markets/etf-reference-snapshots",
                params={"cutoff": "2026-09-30T10:00:00"},
            )
            assert naive.status_code == 400

            resp = client.get(
                "/api/v1/markets/etf-candidates",
                params={
                    "as_of_date": "2026-09-30",
                    "cutoff": "2026-09-30T10:00:00Z",
                    "source_snapshot_id": version_id,
                    "sort_field": "ticker",
                },
            )
            assert resp.status_code == 200, resp.text
            items = resp.json()["data"]
            tickers = [row["ticker"] for row in items]
            # Delisted (510900 on 2026-09-25) and not-yet-listed
            # (510999 on 2026-10-05) excluded!
            assert tickers == ["510300", "510310", "513100"]

            by_ticker = {row["ticker"]: row for row in items}

            # 510300: 20 full sessions -> median daily_amount populated,
            # AUM = share * nav.
            c300 = by_ticker["510300"]
            assert c300["fields"]["daily_amount"]["value"] is not None
            assert c300["fields"]["daily_amount"]["sample_count"] == 20
            assert c300["fields"]["aum"]["value"] == pytest.approx(4_000_000.0)
            assert c300["fields"]["settlement_cycle"]["value"] == pytest.approx(1.0)
            assert c300["tracking"]["status"] == "unavailable"
            assert (
                c300["tracking"]["reason"]
                == "benchmark_total_return_series_not_materialized"
            )

            # 510310: only 5 sessions -> incomplete_20_session_window.
            c310 = by_ticker["510310"]
            assert c310["fields"]["daily_amount"]["value"] is None
            assert (
                c310["fields"]["daily_amount"]["missing_reason"]
                == "incomplete_20_session_window"
            )
            assert c310["fields"]["daily_amount"]["sample_count"] == 5

            # 513100: future 2026-10-02 close=9.99 / amount=99999 MUST NOT
            # leak at 2026-09-30!
            c_qdii = by_ticker["513100"]
            assert c_qdii["fields"]["price_close"]["value"] == pytest.approx(1.20)
            assert c_qdii["fields"]["daily_amount"]["value"] == pytest.approx(250.0)
            assert c_qdii["fields"]["settlement_cycle"]["value"] == pytest.approx(0.0)
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_etf_candidates_pit_pre_open_excludes_same_day_close(tmp_path: Path) -> None:
    """PRE_OPEN cutoff on decision date excludes same-day close (QueryClock)."""
    days = _trading_sessions(date(2026, 9, 1), 21)
    last_day = days[-1]
    rows = [
        {
            "instrument_id": 2000001,
            "ticker": "510300.SH",
            "trade_date": day,
            "close": 9.99 if day == last_day else 4.00,
            "amount": 200.0,
            "unit_nav": 4.0,
            "fund_shares": 1_000_000.0,
        }
        for day in days
    ]
    app, _fx, pool, version_id = _setup_etf_app(tmp_path, bars_rows=rows)
    try:
        with TestClient(app) as client:
            # 01:00 UTC == 09:00 CST (PRE_OPEN): must NOT see last_day's close=9.99.
            pre_open = client.get(
                "/api/v1/markets/etf-candidates",
                params={
                    "as_of_date": last_day.isoformat(),
                    "cutoff": f"{last_day.isoformat()}T01:00:00Z",
                    "source_snapshot_id": version_id,
                },
            )
            assert pre_open.status_code == 200, pre_open.text
            c300 = next(r for r in pre_open.json()["data"] if r["ticker"] == "510300")
            assert c300["fields"]["price_close"]["value"] == pytest.approx(4.00)
            assert c300["fields"]["price_close"]["observed_on"] == days[-2].isoformat()

            # 09:00 UTC == 17:00 CST (POST_CLOSE): sees last_day's close=9.99.
            post_close = client.get(
                "/api/v1/markets/etf-candidates",
                params={
                    "as_of_date": last_day.isoformat(),
                    "cutoff": f"{last_day.isoformat()}T09:00:00Z",
                    "source_snapshot_id": version_id,
                },
            )
            assert post_close.status_code == 200, post_close.text
            c300_after = next(
                r for r in post_close.json()["data"] if r["ticker"] == "510300"
            )
            assert c300_after["fields"]["price_close"]["value"] == pytest.approx(9.99)
            assert (
                c300_after["fields"]["price_close"]["observed_on"]
                == last_day.isoformat()
            )
    finally:
        pool.close_all()


@pytest.mark.integration
def test_etf_candidates_filtering_sorting_and_validation(tmp_path: Path) -> None:
    """Filter by exposure/search, sort by AUM desc, and reject invalid parameters."""
    app, _fx, pool, version_id = _setup_etf_app(tmp_path)
    try:
        with TestClient(app) as client:
            # Filter by asset_exposure=qdii.
            qdii = client.get(
                "/api/v1/markets/etf-candidates",
                params={
                    "as_of_date": "2026-09-30",
                    "cutoff": "2026-09-30T10:00:00Z",
                    "source_snapshot_id": version_id,
                    "asset_exposure": "qdii",
                },
            )
            assert qdii.status_code == 200, qdii.text
            assert [r["ticker"] for r in qdii.json()["data"]] == ["513100"]

            # Search by name substring.
            searched = client.get(
                "/api/v1/markets/etf-candidates",
                params={
                    "as_of_date": "2026-09-30",
                    "cutoff": "2026-09-30T10:00:00Z",
                    "source_snapshot_id": version_id,
                    "search": "沪深300乙",
                },
            )
            assert searched.status_code == 200, searched.text
            assert [r["ticker"] for r in searched.json()["data"]] == ["510310"]

            # Sort by AUM desc: 510310 (10M) > 510300 (4M) > 513100 (2.3M).
            by_aum = client.get(
                "/api/v1/markets/etf-candidates",
                params={
                    "as_of_date": "2026-09-30",
                    "cutoff": "2026-09-30T10:00:00Z",
                    "source_snapshot_id": version_id,
                    "sort_field": "aum",
                },
            )
            assert by_aum.status_code == 200, by_aum.text
            assert [r["ticker"] for r in by_aum.json()["data"]] == [
                "510310",
                "510300",
                "513100",
            ]

            # Cutoff preceding asof -> 400.
            bad_cutoff = client.get(
                "/api/v1/markets/etf-candidates",
                params={
                    "as_of_date": "2026-09-30",
                    "cutoff": "2026-09-29T10:00:00Z",
                    "source_snapshot_id": version_id,
                },
            )
            assert bad_cutoff.status_code == 400

            # Invalid sort_field -> 400/422.
            bad_sort = client.get(
                "/api/v1/markets/etf-candidates",
                params={
                    "as_of_date": "2026-09-30",
                    "cutoff": "2026-09-30T10:00:00Z",
                    "source_snapshot_id": version_id,
                    "sort_field": "nonexistent",
                },
            )
            assert bad_sort.status_code in (400, 422)
    finally:
        pool.close_all()
