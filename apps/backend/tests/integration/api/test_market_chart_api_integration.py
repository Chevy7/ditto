"""HTTP integration tests for Lake v2 QueryClock-enforced market charts."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.market_chart import MarketChartQueryFacade
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_apps.api.routes.market import router
from ditto_apps.middleware import configure_exception_handlers
from ditto_data.services.market_service import MarketService
from ditto_data.services.metadata_service import MetadataService
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation import DataCache, SQLiteClient, SQLitePool
from fastapi import FastAPI
from fastapi.testclient import TestClient
from packages.application.tests.lake_v2_test_support import (
    LakeV2Fixture,
    build_lake_fixture,
    seed_weekday_calendar,
    write_equity_bars,
    write_etf_bars,
)


def _build_chart_app(
    tmp_path: Path,
    *,
    instruments: list[InstrumentMasterRow] | None = None,
    stock_bars: list[dict[str, Any]] | None = None,
    etf_bars: list[dict[str, Any]] | None = None,
    calendar_range: tuple[date, date] | None = (date(2026, 8, 1), date(2026, 10, 31)),
    calendar_exchanges: tuple[str, ...] = ("SSE",),
) -> tuple[FastAPI, LakeV2Fixture, SQLitePool]:
    fx = build_lake_fixture(tmp_path, name="market_chart_lake")
    if calendar_range is not None:
        for exchange in calendar_exchanges:
            seed_weekday_calendar(
                fx.reference_store,
                calendar_range[0],
                calendar_range[1],
                exchange=exchange,
            )

    default_instruments = [
        InstrumentMasterRow(
            instrument_id=1000001,
            ts_code="600519.SH",
            ticker="600519",
            name="贵州茅台",
            asset_class="stock",
            exchange="SSE",
            list_date=date(2001, 8, 27),
            is_active=True,
        ),
        InstrumentMasterRow(
            instrument_id=2000001,
            ts_code="510300.SH",
            ticker="510300",
            name="沪深300ETF",
            asset_class="etf",
            exchange="SSE",
            list_date=date(2012, 5, 28),
            is_active=True,
        ),
    ]
    fx.reference_store.upsert_instruments(
        instruments if instruments is not None else default_instruments
    )
    if stock_bars:
        write_equity_bars(fx.writer, pl.DataFrame(stock_bars))
    if etf_bars:
        write_etf_bars(fx.writer, pl.DataFrame(etf_bars))

    pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    client = SQLiteClient(pool)
    metadata_svc = MetadataService(
        reference_store=fx.reference_store,
        catalog_store=fx.catalog_store,
        lake_query=fx.lake_query,
        sqlite_client=client,
        cache=DataCache(),
    )
    market_svc = MarketService(lake_query=fx.lake_query, catalog_store=fx.catalog_store)
    metadata_facade = MetadataQueryFacade(metadata_svc, lake_market=fx.lake_market)
    market_facade = MarketQueryFacade(market_svc, fx.lake_market)
    chart_facade = MarketChartQueryFacade(
        fx.lake_market,
        metadata=metadata_facade,
        market=market_facade,
    )

    class _Provider(Provider):
        scope = Scope.APP

        @provide
        def provide_chart(self) -> MarketChartQueryFacade:
            return chart_facade

        @provide
        def provide_metadata(self) -> MetadataQueryFacade:
            return metadata_facade

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(router, prefix="/api/v1")
    setup_dishka(make_async_container(_Provider()), app)
    return app, fx, pool


@pytest.mark.integration
@pytest.mark.pit
def test_chart_query_clock_pit_isolation_pre_open_and_post_close(
    tmp_path: Path,
) -> None:
    """PRE_OPEN hides same-day bar; POST_CLOSE exposes it and hides future."""
    bars = [
        {
            "instrument_id": 1000001,
            "ticker": "600519.SH",
            "trade_date": date(2026, 9, 14),
            "open": 100.0,
            "high": 102.0,
            "low": 99.0,
            "close": 101.0,
            "volume": 10_000.0,
            "amount": 1_010_000.0,
            "adj_factor": 1.0,
        },
        {
            "instrument_id": 1000001,
            "ticker": "600519.SH",
            "trade_date": date(2026, 9, 15),
            "open": 101.0,
            "high": 105.0,
            "low": 100.5,
            "close": 104.0,
            "volume": 12_000.0,
            "amount": 1_248_000.0,
            "adj_factor": 1.0,
        },
        {
            "instrument_id": 1000001,
            "ticker": "600519.SH",
            "trade_date": date(2026, 9, 16),
            "open": 104.0,
            "high": 110.0,
            "low": 103.0,
            "close": 109.0,
            "volume": 15_000.0,
            "amount": 1_635_000.0,
            "adj_factor": 1.0,
        },
    ]
    app, fx, pool = _build_chart_app(tmp_path, stock_bars=bars)
    version_id = fx.lake_market.version_id("eq_bars_daily")
    try:
        with TestClient(app) as client:
            pre_open = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 1000001,
                    "start_date": "2026-09-14",
                    "end_date": "2026-09-16",
                    "period": "daily",
                    "adjustment": "none",
                    "as_of_date": "2026-09-15",
                    "phase": "PRE_OPEN",
                },
            )
            assert pre_open.status_code == 200, pre_open.text
            payload = pre_open.json()
            assert payload["read_semantics"] == "pit_asof"
            data = payload["data"]
            assert [b["trade_date"] for b in data["bars"]] == ["2026-09-14"]
            assert data["latest_price_date"] == "2026-09-14"
            assert data["source_snapshot_ids"] == [version_id]
            assert data["calendar_snapshot_ids"] == ["lake-v2:trading_calendar:SSE"]

            post_close = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 1000001,
                    "start_date": "2026-09-14",
                    "end_date": "2026-09-16",
                    "period": "daily",
                    "adjustment": "none",
                    "as_of_date": "2026-09-15",
                    "phase": "POST_CLOSE",
                },
            )
            assert post_close.status_code == 200, post_close.text
            data_after = post_close.json()["data"]
            assert [b["trade_date"] for b in data_after["bars"]] == [
                "2026-09-14",
                "2026-09-15",
            ]
            assert data_after["latest_price_date"] == "2026-09-15"
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_chart_weekly_and_monthly_aggregation_and_partial_status(
    tmp_path: Path,
) -> None:
    """Weekly/monthly OHLCV aggregate daily sessions and report closed status."""
    # Full week 2026-09-07..2026-09-11 (Mon..Fri) + Mon 2026-09-14 (forming week).
    days = [
        date(2026, 9, 7),
        date(2026, 9, 8),
        date(2026, 9, 9),
        date(2026, 9, 10),
        date(2026, 9, 11),
        date(2026, 9, 14),
    ]
    bars = [
        {
            "instrument_id": 1000001,
            "ticker": "600519.SH",
            "trade_date": day,
            "open": 10.0 + idx,
            "high": 12.0 + idx,
            "low": 9.0 + idx,
            "close": 11.0 + idx,
            "volume": 1000.0,
            "amount": 10_000.0,
            "adj_factor": 1.0,
        }
        for idx, day in enumerate(days)
    ]
    app, _fx, pool = _build_chart_app(tmp_path, stock_bars=bars)
    try:
        with TestClient(app) as client:
            weekly = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 1000001,
                    "start_date": "2026-09-07",
                    "end_date": "2026-09-14",
                    "period": "weekly",
                    "adjustment": "none",
                    "as_of_date": "2026-09-14",
                    "phase": "POST_CLOSE",
                },
            )
            assert weekly.status_code == 200, weekly.text
            w_bars = weekly.json()["data"]["bars"]
            assert len(w_bars) == 2

            first_week, second_week = w_bars
            assert first_week["first_trade_date"] == "2026-09-07"
            assert first_week["last_trade_date"] == "2026-09-11"
            assert first_week["open"] == pytest.approx(10.0)
            assert first_week["high"] == pytest.approx(16.0)
            assert first_week["low"] == pytest.approx(9.0)
            assert first_week["close"] == pytest.approx(15.0)
            assert first_week["volume"] == pytest.approx(5000.0)
            assert first_week["partial"] is False
            assert first_week["week"]["status"] == "closed"

            assert second_week["first_trade_date"] == "2026-09-14"
            assert second_week["partial"] is True
            assert second_week["week"]["status"] == "forming"
            assert weekly.json()["data"]["latest_week"]["status"] == "forming"

            monthly = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 1000001,
                    "start_date": "2026-09-07",
                    "end_date": "2026-09-14",
                    "period": "monthly",
                    "adjustment": "none",
                    "as_of_date": "2026-09-14",
                    "phase": "POST_CLOSE",
                },
            )
            assert monthly.status_code == 200, monthly.text
            m_bars = monthly.json()["data"]["bars"]
            assert len(m_bars) == 1
            assert m_bars[0]["open"] == pytest.approx(10.0)
            assert m_bars[0]["close"] == pytest.approx(16.0)
            assert m_bars[0]["partial"] is True
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_chart_stock_and_etf_qfq_hfq_adjustment_factors(tmp_path: Path) -> None:
    """Stock adj_factor and ETF fund_adj compute PIT QFQ/HFQ candles accurately."""
    stock_bars = [
        {
            "instrument_id": 1000001,
            "ticker": "600519.SH",
            "trade_date": date(2026, 9, 14),
            "open": 100.0,
            "high": 100.0,
            "low": 100.0,
            "close": 100.0,
            "volume": 1000.0,
            "amount": 100_000.0,
            "adj_factor": 1.0,
        },
        {
            "instrument_id": 1000001,
            "ticker": "600519.SH",
            "trade_date": date(2026, 9, 15),
            "open": 50.0,
            "high": 50.0,
            "low": 50.0,
            "close": 50.0,
            "volume": 2000.0,
            "amount": 100_000.0,
            "adj_factor": 2.0,
        },
    ]
    etf_bars = [
        {
            "instrument_id": 2000001,
            "ticker": "510300.SH",
            "trade_date": date(2026, 9, 14),
            "open": 4.0,
            "high": 4.0,
            "low": 4.0,
            "close": 4.0,
            "volume": 5000.0,
            "amount": 20_000.0,
            "adj_factor": 1.0,
        },
        {
            "instrument_id": 2000001,
            "ticker": "510300.SH",
            "trade_date": date(2026, 9, 15),
            "open": 2.0,
            "high": 2.0,
            "low": 2.0,
            "close": 2.0,
            "volume": 10_000.0,
            "amount": 20_000.0,
            "adj_factor": 2.0,
        },
    ]
    app, _fx, pool = _build_chart_app(
        tmp_path, stock_bars=stock_bars, etf_bars=etf_bars
    )
    try:
        with TestClient(app) as client:
            stock_qfq = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 1000001,
                    "start_date": "2026-09-14",
                    "end_date": "2026-09-15",
                    "period": "daily",
                    "adjustment": "qfq",
                    "as_of_date": "2026-09-15",
                    "phase": "POST_CLOSE",
                },
            )
            assert stock_qfq.status_code == 200, stock_qfq.text
            sq = stock_qfq.json()["data"]
            assert sq["adjustment_anchor_date"] == "2026-09-15"
            assert [b["close"] for b in sq["bars"]] == pytest.approx([50.0, 50.0])

            stock_hfq = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 1000001,
                    "start_date": "2026-09-14",
                    "end_date": "2026-09-15",
                    "period": "daily",
                    "adjustment": "hfq",
                    "as_of_date": "2026-09-15",
                    "phase": "POST_CLOSE",
                },
            )
            assert stock_hfq.status_code == 200, stock_hfq.text
            assert [
                b["close"] for b in stock_hfq.json()["data"]["bars"]
            ] == pytest.approx([100.0, 100.0])

            etf_qfq = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 2000001,
                    "start_date": "2026-09-14",
                    "end_date": "2026-09-15",
                    "period": "daily",
                    "adjustment": "qfq",
                    "as_of_date": "2026-09-15",
                    "phase": "POST_CLOSE",
                },
            )
            assert etf_qfq.status_code == 200, etf_qfq.text
            assert [
                b["close"] for b in etf_qfq.json()["data"]["bars"]
            ] == pytest.approx([2.0, 2.0])
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_chart_suspensions_missing_sessions_and_exchange_calendar(
    tmp_path: Path,
) -> None:
    """Suspended days are not missing; unpriced open sessions trigger stale_reason."""
    szse_stock = InstrumentMasterRow(
        instrument_id=1000002,
        ts_code="000001.SZ",
        ticker="000001",
        name="平安银行",
        asset_class="stock",
        exchange="SZSE",
        list_date=date(1991, 4, 3),
        is_active=True,
    )
    bars = [
        {
            "instrument_id": 1000002,
            "ticker": "000001.SZ",
            "trade_date": date(2026, 9, 7),
            "open": 10.0,
            "high": 10.5,
            "low": 9.8,
            "close": 10.2,
            "volume": 5000.0,
            "amount": 51_000.0,
            "is_suspended": False,
        },
        {
            "instrument_id": 1000002,
            "ticker": "000001.SZ",
            "trade_date": date(2026, 9, 8),
            "open": 10.2,
            "high": 10.2,
            "low": 10.2,
            "close": 10.2,
            "volume": 0.0,
            "amount": 0.0,
            "is_suspended": True,
        },
        # 2026-09-09 intentionally missing from Lake -> must report
        # missing_sessions + stale_reason.
    ]
    app, _fx, pool = _build_chart_app(
        tmp_path,
        instruments=[szse_stock],
        stock_bars=bars,
        calendar_exchanges=("SSE", "SZSE"),
    )
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 1000002,
                    "start_date": "2026-09-07",
                    "end_date": "2026-09-09",
                    "period": "weekly",
                    "adjustment": "none",
                    "as_of_date": "2026-09-09",
                    "phase": "POST_CLOSE",
                },
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data["calendar_snapshot_ids"] == ["lake-v2:trading_calendar:SZSE"]
            assert data["missing_sessions"] == ["2026-09-09"]
            assert data["stale_reason"] == "missing_expected_session"
            week = data["bars"][0]["week"]
            assert week["no_trade_sessions"] == ["2026-09-08"]
            assert week["status"] == "incomplete"

            # Unknown instrument -> 404.
            missing = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 9999999,
                    "start_date": "2026-09-07",
                    "end_date": "2026-09-09",
                },
            )
            assert missing.status_code == 404
    finally:
        pool.close_all()


@pytest.mark.integration
@pytest.mark.pit
def test_chart_empty_calendar_returns_empty_without_fabricating_sessions(
    tmp_path: Path,
) -> None:
    """Without trading calendar rows for the window, chart returns empty bars."""
    app, _fx, pool = _build_chart_app(
        tmp_path,
        calendar_range=(date(2026, 1, 1), date(2026, 1, 10)),
    )
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 1000001,
                    "start_date": "2026-09-14",
                    "end_date": "2026-09-18",
                    "as_of_date": "2026-09-18",
                    "phase": "POST_CLOSE",
                },
            )
            assert resp.status_code == 200, resp.text
            data = resp.json()["data"]
            assert data["bars"] == []
            assert data["latest_price_date"] is None
    finally:
        pool.close_all()


@pytest.mark.integration
def test_chart_rejects_excessive_date_range_and_non_equity_asset(
    tmp_path: Path,
) -> None:
    """Overly wide range or unsupported asset class fails closed with 422."""
    index_row = InstrumentMasterRow(
        instrument_id=3000001,
        ts_code="000300.SH",
        ticker="000300",
        name="沪深300",
        asset_class="index",
        exchange="SSE",
        list_date=date(2005, 4, 8),
        is_active=True,
    )
    app, _fx, pool = _build_chart_app(tmp_path, instruments=[index_row])
    try:
        with TestClient(app) as client:
            unsupported = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 3000001,
                    "start_date": "2026-09-14",
                    "end_date": "2026-09-18",
                },
            )
            assert unsupported.status_code == 422

            too_wide_end = date(2010, 1, 1) + timedelta(days=4000)
            wide = client.post(
                "/api/v1/market/chart",
                json={
                    "instrument_id": 3000001,
                    "start_date": "2010-01-01",
                    "end_date": too_wide_end.isoformat(),
                },
            )
            assert wide.status_code == 422
    finally:
        pool.close_all()
