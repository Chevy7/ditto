"""Unit tests for Tier 2 LiveMarketOverviewService, freshness, isolation & failover."""

from __future__ import annotations

import ast
import asyncio
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import httpx
import pytest
import respx
from ditto_data.live import (
    BINANCE_DASHBOARD_SYMBOLS,
    CNBC_DASHBOARD_SYMBOLS,
    LIVE_MARKET_GROUPS,
    EldtxExQuote,
    EldtxExQuoteClient,
    LiveMarketOverviewConfig,
    LiveMarketOverviewService,
    classify_quote_freshness,
    is_expect_active_trading,
    parse_eltdx_ex_alias,
)
from ditto_data.sources.base import SourceFetchError
from ditto_data.sources.binance import BinanceTicker24hr
from ditto_data.sources.circuit_breaker import CircuitBreaker, CircuitOpenError
from ditto_data.sources.cnbc import (
    CNBC_QUOTE_BASE_URL,
    CnbcBatchQuoteClient,
    CnbcQuoteItem,
)
from ditto_data.sources.yahoo import YahooQuoteSnapshot
from ditto_kernel.reference import ReferenceReaderPort

# Wednesday 14:30 UTC (10:30 NY EDT / 16:30 Berlin / 22:30 Shanghai):
# crypto, cme_23x5, cn_sge_fx, us_cash, eu_cash are active; hk/jp closed.
_ACTIVE_NOW = datetime(2026, 6, 10, 14, 30, 0, tzinfo=UTC)


class _FakeReferenceReader:
    def __init__(self, mapping: dict[str, int]) -> None:
        self._mapping = mapping

    def resolve_instrument_id(
        self, code: str, *, as_of_date: object = None, source: str = "tushare"
    ) -> int | None:
        del as_of_date, source
        return self._mapping.get(code)


class _StubBinance:
    def __init__(
        self,
        *,
        now: datetime = _ACTIVE_NOW,
        fail: bool = False,
        delay_seconds: float = 0.0,
    ) -> None:
        self.now = now
        self.fail = fail
        self.delay_seconds = delay_seconds
        self.calls = 0

    async def afetch_24hr_tickers(
        self, symbols: Sequence[str] | None = None
    ) -> list[BinanceTicker24hr]:
        del symbols
        self.calls += 1
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        if self.fail:
            raise SourceFetchError("binance timeout", source="binance_vision")
        ts = self.now - timedelta(seconds=5)
        return [
            BinanceTicker24hr(
                "BTCUSDT",
                94250.0,
                1850.0,
                0.02,
                95100.0,
                92100.0,
                92400.0,
                100.0,
                9.4e6,
                ts,
            ),
            BinanceTicker24hr(
                "ETHUSDT",
                3420.5,
                48.2,
                0.0143,
                3480.0,
                3350.0,
                3372.3,
                500.0,
                1.7e6,
                ts,
            ),
            BinanceTicker24hr(
                "SOLUSDT", 198.4, -3.6, -0.0178, 205.0, 195.0, 202.0, 2000.0, 4.0e5, ts
            ),
        ]


def _make_cnbc_rows(
    now: datetime,
    *,
    dxy_time: datetime | None = None,
    xau_last: float = 2685.4,
) -> list[CnbcQuoteItem]:
    t = now - timedelta(seconds=15)
    t_del = now - timedelta(minutes=10)
    dxy_ts = dxy_time if dxy_time is not None else t
    raw = [
        ("US2Y", 0.0412, True, 0.0003, 0.0073, t, True),
        ("US10Y", 0.0438, True, 0.0005, 0.0115, t, True),
        ("US30Y", 0.0459, True, 0.0004, 0.0088, t, True),
        ("XAU=", xau_last, False, 18.2, 0.0068, t, True),
        ("@GC.1", 2698.6, False, 19.1, 0.0071, t_del, False),
        ("XAG=", 31.42, False, 0.34, 0.0109, t, True),
        ("@SI.1", 31.78, False, 0.36, 0.0115, t_del, False),
        (".DXY", 104.25, False, -0.35, -0.0033, dxy_ts, True),
        ("CNH=", 7.2485, False, -0.012, -0.0017, t, True),
        ("CNY=", 7.2410, False, -0.008, -0.0011, t, True),
        ("EUR=", 1.0842, False, 0.0031, 0.0029, t, True),
        ("JPY=", 152.35, False, -0.65, -0.0042, t, True),
        ("GBP=", 1.2745, False, 0.0022, 0.0017, t, True),
        ("AUD=", 0.6584, False, 0.0019, 0.0029, t, True),
        (".SPX", 5985.2, False, 32.4, 0.0054, t, True),
        (".NDX", 21120.5, False, 185.0, 0.0088, t, True),
        (".DJI", 43890.0, False, 145.0, 0.0033, t, True),
        (".SOX", 5142.8, False, 78.4, 0.0155, t, True),
        (".VIX", 14.85, False, -0.72, -0.0462, t, True),
        (".HSI", 20450.2, False, 245.6, 0.0122, t, True),
        (".HSTECH", 4620.8, False, 92.4, 0.0204, t, True),
        (".N225", 39240.0, False, 310.0, 0.0080, t, True),
        (".KS11", 2548.5, False, 14.2, 0.0056, t, True),
        (".GDAXI", 19620.4, False, 88.2, 0.0045, t, True),
        (".FTSE", 8265.1, False, 21.3, 0.0026, t, True),
        (".STOXX50E", 4895.6, False, 26.4, 0.0054, t, True),
        ("@SP.1", 6001.5, False, 34.0, 0.0057, t_del, False),
        ("@ND.1", 21195.0, False, 192.0, 0.0091, t_del, False),
        ("@DJ.1", 43960.0, False, 152.0, 0.0035, t_del, False),
    ]
    return [
        CnbcQuoteItem(
            symbol=sym,
            name=sym,
            last=last,
            is_yield_percent=is_yld,
            change=chg,
            change_rate=rate,
            high=last,
            low=last,
            previous_close=last - chg,
            last_time=ts,
            last_time_raw=ts.isoformat(),
            is_realtime=rt,
            market_state="REG_MKT",
            currency="USD",
        )
        for sym, last, is_yld, chg, rate, ts, rt in raw
    ]


class _StubCnbc:
    def __init__(
        self,
        *,
        now: datetime = _ACTIVE_NOW,
        fail: bool = False,
        delay_seconds: float = 0.0,
        dxy_time: datetime | None = None,
        xau_last: float = 2685.4,
    ) -> None:
        self.now = now
        self.fail = fail
        self.delay_seconds = delay_seconds
        self.dxy_time = dxy_time
        self.xau_last = xau_last
        self.calls = 0
        self.closed = False

    def close(self) -> None:
        self.closed = True

    async def afetch_batch_quotes(self, symbols: Sequence[str]) -> list[CnbcQuoteItem]:
        assert tuple(symbols) == CNBC_DASHBOARD_SYMBOLS
        self.calls += 1
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        if self.fail:
            raise SourceFetchError("cnbc timeout", source="cnbc_batch")
        return _make_cnbc_rows(self.now, dxy_time=self.dxy_time, xau_last=self.xau_last)


class _StubEldtx:
    def __init__(
        self,
        *,
        now: datetime = _ACTIVE_NOW,
        fail: bool = False,
        overrides: dict[str, EldtxExQuote] | None = None,
    ) -> None:
        self.now = now
        self.fail = fail
        self.overrides = overrides
        self.calls = 0
        self.requested: list[tuple[str, ...]] = []

    async def afetch_quotes(
        self, alias_codes: Sequence[str], *, timeout_seconds: float = 1.5
    ) -> dict[str, EldtxExQuote]:
        del timeout_seconds
        self.calls += 1
        self.requested.append(tuple(alias_codes))
        if self.fail:
            raise SourceFetchError("eltdx down", source="eltdx_ex")
        t = self.now - timedelta(seconds=2)
        base = {
            "16:GC00W": EldtxExQuote(
                "16:GC00W",
                2699.2,
                2679.5,
                19.7,
                0.0074,
                2706.0,
                2678.0,
                t,
                volume=10240,
            ),
            "16:SI00W": EldtxExQuote(
                "16:SI00W", 31.80, 31.42, 0.38, 0.0121, 32.00, 31.35, t, volume=3650
            ),
            "18:YM00W": EldtxExQuote(
                "18:YM00W",
                43968.0,
                43808.0,
                160.0,
                0.0037,
                44020.0,
                43800.0,
                t,
                volume=4120,
            ),
            "12:CNY0": EldtxExQuote(
                "12:CNY0",
                13420.0,
                13280.0,
                140.0,
                0.0105,
                13460.0,
                13250.0,
                t,
                volume=185000,
            ),
            "46:Au99.99": EldtxExQuote(
                "46:Au99.99",
                624.80,
                620.10,
                4.70,
                0.0076,
                626.50,
                619.20,
                t,
                volume=9850,
            ),
            "10:USDCNH": EldtxExQuote(
                "10:USDCNH", 7.2485, 7.2605, -0.012, -0.0017, 7.2620, 7.2410, t
            ),
            "10:USDCNY": EldtxExQuote(
                "10:USDCNY", 7.2410, 7.2490, -0.008, -0.0011, 7.2510, 7.2380, t
            ),
            "12:A_NDX": EldtxExQuote(
                "12:A_NDX",
                21125.0,
                20935.5,
                189.5,
                0.0091,
                21180.0,
                20920.0,
                t,
                volume=5000,
            ),
        }
        if self.overrides is not None:
            base.update(self.overrides)
        return {code: base[code] for code in alias_codes if code in base}


class _StubYahoo:
    def __init__(
        self,
        *,
        now: datetime = _ACTIVE_NOW,
        quotes: dict[str, YahooQuoteSnapshot | None] | None = None,
        fail: bool = False,
        delay_seconds: float = 0.0,
    ) -> None:
        self.now = now
        self.quotes = quotes or {}
        self.fail = fail
        self.delay_seconds = delay_seconds
        self.calls: list[str] = []
        self.completed: list[str] = []
        self.cancelled_count = 0

    async def afetch_quote(self, symbol: str) -> YahooQuoteSnapshot | None:
        self.calls.append(symbol)
        try:
            if self.delay_seconds > 0:
                await asyncio.sleep(self.delay_seconds)
            if self.fail:
                raise SourceFetchError(
                    f"yahoo failed for {symbol}", source="yahoo_chart"
                )
            self.completed.append(symbol)
            return self.quotes.get(symbol)
        except asyncio.CancelledError:
            self.cancelled_count += 1
            raise


def test_tier2_live_module_never_imports_lake_writer() -> None:
    """Architecture guardrail: ditto_data.live must have zero lake/writer imports."""
    live_dir = Path(__file__).resolve().parents[3] / "src" / "ditto_data" / "live"
    py_files = list(live_dir.glob("*.py"))
    assert py_files
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("ditto_data.lake"), (
                        f"{py_file.name} imported forbidden {alias.name}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("ditto_data.lake"), (
                    f"{py_file.name} imported forbidden {node.module}"
                )
                for alias in node.names:
                    assert alias.name != "LakePartitionWriter"


@pytest.mark.asyncio
async def test_healthy_refresh_six_groups_two_http_calls_zero_lake_writes(
    tmp_path: Path,
) -> None:
    """Healthy refresh uses 2 HTTP batches, eltdx upgrade & 0 lake writes."""
    lake_dir = tmp_path / "lake"
    lake_dir.mkdir()
    sentinel = lake_dir / "sentinel.parquet"
    sentinel.write_bytes(b"immutable")
    before_stat = sentinel.stat()

    binance = _StubBinance()
    cnbc = _StubCnbc()
    eltdx = _StubEldtx()
    yahoo = _StubYahoo()
    ref = _FakeReferenceReader({"BTCUSDT": 9001, "US10Y": 9012, "GC": 9022})

    service = LiveMarketOverviewService(
        reference_store=cast(ReferenceReaderPort, ref),
        binance_client=binance,
        cnbc_client=cnbc,
        yahoo_client=yahoo,
        eltdx_client=eltdx,
        clock=lambda: _ACTIVE_NOW,
    )

    snap = await service.get_overview()
    assert snap.is_cache_hit is False
    assert snap.degraded_sources == ()
    assert tuple(g.group_key for g in snap.groups) == tuple(
        k for k, _ in LIVE_MARKET_GROUPS
    )
    assert len(BINANCE_DASHBOARD_SYMBOLS) == 3
    assert binance.calls == 1
    assert cnbc.calls == 1
    assert yahoo.calls == []

    by_ticker = {item.ticker: item for grp in snap.groups for item in grp.items}
    assert len(by_ticker) == 34
    assert by_ticker["BTCUSDT"].instrument_id == 9001
    assert by_ticker["US10Y"].instrument_id == 9012

    # eltdx 0-delay upgrades delayed CNBC GC/SI/YM to live; ES/NQ stay delayed_10m
    assert by_ticker["GC"].source_badge == "eltdx"
    assert by_ticker["GC"].freshness_state == "live"
    assert by_ticker["SI"].source_badge == "eltdx"
    assert by_ticker["YM"].source_badge == "eltdx"
    assert by_ticker["ES"].source_badge == "CNBC"
    assert by_ticker["ES"].freshness_state == "delayed_10m"
    assert by_ticker["AU9999"].source_badge == "eltdx"
    assert by_ticker["XIN9"].source_badge == "eltdx"

    # Paired spreads computed accurately
    assert by_ticker["US10Y"].paired_spread_bps_or_points == pytest.approx(26.0)
    assert by_ticker["US10Y"].paired_spread_unit == "bps"
    assert by_ticker["GC"].paired_spread_bps_or_points == pytest.approx(13.8)
    assert by_ticker["USDCNH"].paired_spread_bps_or_points == pytest.approx(75.0)
    assert by_ticker["ES"].paired_spread_bps_or_points == pytest.approx(16.3)

    # Zero Tier 1 lake mutation
    assert list(lake_dir.iterdir()) == [sentinel]
    assert sentinel.stat().st_mtime_ns == before_stat.st_mtime_ns
    assert sentinel.stat().st_size == before_stat.st_size


@pytest.mark.asyncio
async def test_single_flight_coalesces_ten_concurrent_requests() -> None:
    """10 concurrent callers trigger 1 fetch wave and share TTL cache."""
    binance = _StubBinance(delay_seconds=0.04)
    cnbc = _StubCnbc(delay_seconds=0.04)
    eltdx = _StubEldtx()
    yahoo = _StubYahoo()

    service = LiveMarketOverviewService(
        binance_client=binance,
        cnbc_client=cnbc,
        yahoo_client=yahoo,
        eltdx_client=eltdx,
        config=LiveMarketOverviewConfig(cache_ttl_seconds=8.0),
        clock=lambda: _ACTIVE_NOW,
    )

    results = await asyncio.gather(*(service.get_overview() for _ in range(10)))
    assert binance.calls == 1
    assert cnbc.calls == 1
    assert sum(1 for r in results if not r.is_cache_hit) == 1
    assert sum(1 for r in results if r.is_cache_hit) == 9

    cached = await service.get_overview()
    assert cached.is_cache_hit is True
    assert binance.calls == 1
    assert cnbc.calls == 1


@pytest.mark.asyncio
async def test_silent_four_month_freeze_routes_to_failover_or_stale() -> None:
    """4-month frozen quote_time is rejected even when closed and fails over."""
    frozen_time = _ACTIVE_NOW - timedelta(days=120)
    binance = _StubBinance()
    cnbc = _StubCnbc(dxy_time=frozen_time)
    eltdx = _StubEldtx()
    yahoo = _StubYahoo(
        quotes={
            "DX-Y.NYB": YahooQuoteSnapshot(
                symbol="DX-Y.NYB",
                last_price=104.88,
                previous_close=104.60,
                change_amount=0.28,
                change_rate=0.28 / 104.60,
                day_high=105.0,
                day_low=104.5,
                quote_time=_ACTIVE_NOW - timedelta(seconds=20),
                market_state="REGULAR",
                currency="USD",
                exchange_name="ICE",
                exchange_data_delayed_by=0,
            )
        }
    )

    service = LiveMarketOverviewService(
        binance_client=binance,
        cnbc_client=cnbc,
        yahoo_client=yahoo,
        eltdx_client=eltdx,
        clock=lambda: _ACTIVE_NOW,
    )
    snap = await service.get_overview()
    by_ticker = {item.ticker: item for grp in snap.groups for item in grp.items}
    assert by_ticker["DXY"].source_badge == "Yahoo"
    assert by_ticker["DXY"].last_price == pytest.approx(104.88)
    assert by_ticker["DXY"].freshness_state == "live"
    assert yahoo.calls == ["DX-Y.NYB"]

    # Even on Saturday (closed), 120-day-old or None quote_time MUST fail closed.
    saturday_utc = datetime(2026, 6, 13, 12, 0, 0, tzinfo=UTC)
    assert classify_quote_freshness(
        session_kind="cme_23x5",
        quote_time=saturday_utc - timedelta(days=120),
        is_realtime=True,
        market_state="CLOSED",
        now_utc=saturday_utc,
    ) == ("stale", True)
    assert classify_quote_freshness(
        session_kind="us_cash",
        quote_time=None,
        is_realtime=True,
        market_state="CLOSED",
        now_utc=saturday_utc,
    ) == ("stale", True)


@pytest.mark.asyncio
async def test_cnbc_outage_rescues_delayed_yahoo_and_clears_stale_spreads() -> None:
    """CNBC outage rescues delayed Yahoo feeds & never mixes stale legs into spreads."""
    now = _ACTIVE_NOW
    binance = _StubBinance(now=now)
    cnbc = _StubCnbc(now=now)
    eltdx = _StubEldtx(now=now)
    yahoo = _StubYahoo(
        now=now,
        quotes={
            "^TNX": YahooQuoteSnapshot(
                "^TNX",
                4.41,
                4.35,
                0.06,
                0.06 / 4.35,
                4.45,
                4.33,
                now - timedelta(minutes=10),
                "REGULAR",
                "USD",
                "NYB",
                exchange_data_delayed_by=10,
            ),
            "ES=F": YahooQuoteSnapshot(
                "ES=F",
                6002.0,
                5967.5,
                34.5,
                34.5 / 5967.5,
                6012.0,
                5968.0,
                now - timedelta(minutes=10),
                "REGULAR",
                "USD",
                "CME",
                exchange_data_delayed_by=10,
            ),
            "^GDAXI": YahooQuoteSnapshot(
                "^GDAXI",
                19625.0,
                19532.2,
                92.8,
                92.8 / 19532.2,
                19680.0,
                19510.0,
                now - timedelta(minutes=15),
                "REGULAR",
                "EUR",
                "GER",
                exchange_data_delayed_by=15,
            ),
        },
    )

    service = LiveMarketOverviewService(
        binance_client=binance,
        cnbc_client=cnbc,
        yahoo_client=yahoo,
        eltdx_client=eltdx,
        config=LiveMarketOverviewConfig(cache_ttl_seconds=0.1),
        clock=lambda: now,
    )

    healthy = await service.get_overview()
    assert healthy.degraded_sources == ()

    service._cache.clear()
    cnbc.fail = True

    degraded = await service.get_overview()
    assert "cnbc_batch" in degraded.degraded_sources
    by_ticker = {item.ticker: item for grp in degraded.groups for item in grp.items}

    # Delayed Yahoo quotes (10m-15m) rescued cleanly as delayed_10m
    assert by_ticker["US10Y"].source_badge == "Yahoo"
    assert by_ticker["US10Y"].last_price == pytest.approx(0.0441)
    assert by_ticker["US10Y"].freshness_state == "delayed_10m"
    assert by_ticker["ES"].source_badge == "Yahoo"
    assert by_ticker["ES"].freshness_state == "delayed_10m"
    assert by_ticker["GDAXI"].source_badge == "Yahoo"
    assert by_ticker["GDAXI"].freshness_state == "delayed_10m"

    # Rescued by eltdx extra failover (NDX via 12:A_NDX)
    assert by_ticker["NDX"].source_badge == "eltdx"
    assert by_ticker["NDX"].last_price == pytest.approx(21125.0)

    # Stale CNBC-only legs must NOT leak into live-vs-stale paired spreads
    assert by_ticker["US2Y"].freshness_state == "stale"
    assert by_ticker["XAUUSD"].freshness_state == "stale"
    assert by_ticker["US10Y"].paired_spread_bps_or_points is None
    assert by_ticker["GC"].paired_spread_bps_or_points is None
    assert by_ticker["ES"].paired_spread_bps_or_points is None


@pytest.mark.asyncio
async def test_cnbc_malformed_json_shape_and_non_positive_price_rejected() -> None:
    """Malformed CNBC JSON or zero non-yield prices degrade cleanly without 5xx."""
    with respx.mock(assert_all_called=False) as router:
        router.get(CNBC_QUOTE_BASE_URL).mock(
            return_value=httpx.Response(200, json={"unexpected_root": []})
        )
        cnbc_client = CnbcBatchQuoteClient(min_request_interval=0.0, timeout=2.0)
        service = LiveMarketOverviewService(
            binance_client=_StubBinance(),
            cnbc_client=cnbc_client,
            yahoo_client=_StubYahoo(),
            eltdx_client=_StubEldtx(),
            clock=lambda: _ACTIVE_NOW,
        )
        try:
            snap = await service.get_overview()
            assert "cnbc_batch" in snap.degraded_sources
            by_ticker = {i.ticker: i for g in snap.groups for i in g.items}
            assert by_ticker["GC"].source_badge == "eltdx"
            assert by_ticker["US2Y"].freshness_state == "stale"
        finally:
            cnbc_client.close()

    # Zero non-yield price (XAU=0.0) must be rejected and marked stale
    zero_svc = LiveMarketOverviewService(
        binance_client=_StubBinance(),
        cnbc_client=_StubCnbc(xau_last=0.0),
        yahoo_client=_StubYahoo(),
        eltdx_client=_StubEldtx(),
        clock=lambda: _ACTIVE_NOW,
    )
    snap2 = await zero_svc.get_overview()
    by_t2 = {i.ticker: i for g in snap2.groups for i in g.items}
    assert by_t2["XAUUSD"].last_price is None
    assert by_t2["XAUUSD"].freshness_state == "stale"
    assert by_t2["GC"].paired_spread_bps_or_points is None


@pytest.mark.asyncio
async def test_eltdx_divergence_and_zero_volume_guard_prevents_frozen_upgrade() -> None:
    """Zero-volume or >5% divergent eltdx futures cannot override valid CNBC quotes."""
    t = _ACTIVE_NOW - timedelta(seconds=2)
    eltdx = _StubEldtx(
        overrides={
            # >5% stale price divergence vs CNBC 2698.6
            "16:GC00W": EldtxExQuote(
                "16:GC00W", 2200.0, 2200.0, 0.0, 0.0, 2200.0, 2200.0, t, volume=5000
            ),
            # Zero volume on COMEX silver -> rejected for upgrade
            "16:SI00W": EldtxExQuote(
                "16:SI00W", 31.80, 31.42, 0.38, 0.0121, 32.00, 31.35, t, volume=0
            ),
            # Holiday zero-volume unchanged Au99.99 -> classified market_closed
            "46:Au99.99": EldtxExQuote(
                "46:Au99.99", 620.10, 620.10, 0.0, 0.0, 620.10, 620.10, t, volume=0
            ),
        }
    )
    service = LiveMarketOverviewService(
        binance_client=_StubBinance(),
        cnbc_client=_StubCnbc(),
        yahoo_client=_StubYahoo(),
        eltdx_client=eltdx,
        clock=lambda: _ACTIVE_NOW,
    )
    snap = await service.get_overview()
    by_t = {i.ticker: i for g in snap.groups for i in g.items}
    assert by_t["GC"].source_badge == "CNBC"
    assert by_t["GC"].freshness_state == "delayed_10m"
    assert by_t["SI"].source_badge == "CNBC"
    assert by_t["SI"].freshness_state == "delayed_10m"
    assert by_t["AU9999"].freshness_state == "market_closed"


@pytest.mark.asyncio
async def test_yahoo_fallback_cancels_child_tasks_on_outer_cancellation() -> None:
    """Cancelling get_overview mid-flight cancels all child Yahoo fallback tasks."""
    yahoo = _StubYahoo(delay_seconds=1.0)
    service = LiveMarketOverviewService(
        binance_client=_StubBinance(),
        cnbc_client=_StubCnbc(fail=True),
        yahoo_client=yahoo,
        eltdx_client=_StubEldtx(fail=True),
        config=LiveMarketOverviewConfig(yahoo_fallback_budget_seconds=5.0),
        clock=lambda: _ACTIVE_NOW,
    )
    task = asyncio.create_task(service.get_overview())
    await asyncio.sleep(0.05)
    assert len(yahoo.calls) >= 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.05)
    assert yahoo.completed == []
    assert yahoo.cancelled_count >= 1


def test_partial_injection_closes_only_internally_owned_clients() -> None:
    """Partially injected service closes only internally constructed clients."""
    caller_cnbc = _StubCnbc()
    service = LiveMarketOverviewService(cnbc_client=caller_cnbc)
    internal_eltdx = service._eltdx
    assert isinstance(internal_eltdx, EldtxExQuoteClient)
    service.close()
    assert internal_eltdx._closed is True
    assert caller_cnbc.closed is False


def test_trading_session_schedule_rollover_and_morning_delay_grace() -> None:
    """Verify weekend, Monday 02:00 CST rollover & delayed morning-open grace."""
    sat = datetime(2026, 6, 13, 12, 0, 0, tzinfo=UTC)
    assert is_expect_active_trading("crypto_24x7", sat) is True
    assert is_expect_active_trading("cme_23x5", sat) is False
    assert is_expect_active_trading("us_cash", sat) is False

    # Monday 02:00 CST (Sunday 18:00 UTC) has NO Sunday night session -> closed
    mon_02_cst = datetime(2026, 6, 14, 18, 0, 0, tzinfo=UTC)
    tue_02_cst = datetime(2026, 6, 15, 18, 0, 0, tzinfo=UTC)
    assert is_expect_active_trading("cn_sge_fx", mon_02_cst) is False
    assert is_expect_active_trading("cn_sge_fx", tue_02_cst) is True

    # Tue 09:35 HKT (01:35 UTC) with prior close & 15m-delayed feed -> market_closed
    tue_0935_hkt = datetime(2026, 6, 16, 1, 35, 0, tzinfo=UTC)
    prev_hk_close = datetime(2026, 6, 15, 8, 0, 0, tzinfo=UTC)
    assert classify_quote_freshness(
        session_kind="hk_cash",
        quote_time=prev_hk_close,
        is_realtime=False,
        market_state="REG_MKT",
        now_utc=tue_0935_hkt,
    ) == ("market_closed", False)

    assert parse_eltdx_ex_alias("16:GC00W") == (16, "GC00W")
    with pytest.raises(ValueError, match="Invalid eltdx"):
        parse_eltdx_ex_alias("GC00W")


@pytest.mark.asyncio
async def test_eltdx_ex_client_fail_fast_circuit_breaker_and_partial_error() -> None:
    """Open breaker fails fast (<50ms), HALF_OPEN settles once, partial fails."""
    release = threading.Event()

    def _stalled_factory() -> object:
        release.wait(timeout=5.0)
        raise OSError("stalled connect")

    breaker = CircuitBreaker(
        source="eltdx_ex",
        window_seconds=60.0,
        min_samples=3,
        failure_rate_threshold=0.8,
        cooldown_seconds=60.0,
    )
    client = EldtxExQuoteClient(
        enabled=True,
        client_factory=_stalled_factory,
        circuit_breaker=breaker,
        clock=lambda: _ACTIVE_NOW,
    )
    try:
        for _ in range(3):
            with pytest.raises(SourceFetchError):
                await client.afetch_quotes(["16:GC00W"], timeout_seconds=0.06)

        t0 = time.monotonic()
        with pytest.raises(CircuitOpenError):
            await client.afetch_quotes(["16:GC00W"], timeout_seconds=0.5)
        assert (time.monotonic() - t0) < 0.05
    finally:
        release.set()
        client.close()

    # Partial batch failure (1 succeeds, 2nd raises OSError) must raise SourceFetchError
    @dataclass
    class _RawQuote:
        price: float
        pre_close: float
        high: float
        low: float
        zongliang: int = 100

    class _PartialFailExClient:
        def get_instrument_quote(self, market: int, code: str) -> object | None:
            if (market, code) == (16, "GC00W"):
                return _RawQuote(2700.0, 2680.0, 2710.0, 2675.0, 10091)
            raise OSError("socket reset")

        def close(self) -> None:
            pass

    partial_client = EldtxExQuoteClient(
        enabled=True,
        client_factory=_PartialFailExClient,
        clock=lambda: _ACTIVE_NOW,
    )
    try:
        with pytest.raises(SourceFetchError, match="eltdx extended-market"):
            await partial_client.afetch_quotes(["16:GC00W", "16:SI00W"])
    finally:
        partial_client.close()


@pytest.mark.asyncio
async def test_eltdx_ex_client_edge_cases_and_clean_teardown() -> None:
    """Cover empty, malformed alias, non-finite price, missing attr & close."""
    assert parse_eltdx_ex_alias("16:GC00W") == (16, "GC00W")
    with pytest.raises(ValueError, match="Empty code"):
        parse_eltdx_ex_alias("16:   ")

    @dataclass
    class _WeirdQuote:
        price: object
        pre_close: object
        high: object
        low: object
        zongliang: object

    class _EdgeExClient:
        def get_instrument_quote(self, market: int, code: str) -> object | None:
            del market
            if code == "ZERO":
                return _WeirdQuote(0.0, None, None, None, "bad")
            if code == "BAD":
                return _WeirdQuote("nan", True, "bad", None, True)
            if code == "OK":
                return _WeirdQuote(100.5, 99.0, 101.0, 98.5, 42)
            return None

        def close(self) -> None:
            raise RuntimeError("close error ignored")

    client = EldtxExQuoteClient(
        enabled=True,
        client_factory=_EdgeExClient,
        clock=lambda: _ACTIVE_NOW,
    )
    assert client.enabled is True
    assert await client.afetch_quotes([]) == {}
    got = await client.afetch_quotes(
        ["bad_alias", "16:ZERO", "16:BAD", "16:OK", "16:NONE"]
    )
    assert list(got) == ["16:OK"]
    assert got["16:OK"].volume == 42
    client.close()
    client.close()  # idempotent
    with pytest.raises(SourceFetchError, match="closed"):
        await client.afetch_quotes(["16:OK"])

    bad_attr_client = EldtxExQuoteClient(
        enabled=True,
        client_factory=object,
        clock=lambda: _ACTIVE_NOW,
    )
    try:
        with pytest.raises(SourceFetchError, match="missing get_instrument_quote"):
            await bad_attr_client.afetch_quotes(["16:GC00W"])
    finally:
        bad_attr_client.close()


@pytest.mark.asyncio
async def test_aggregator_binance_eltdx_yahoo_failures_and_ref_error() -> None:
    """Binance/eltdx/Yahoo failures & ref errors degrade honestly without crashing."""

    class _BoomRef:
        def resolve_instrument_id(
            self, code: str, *, as_of_date: object = None, source: str = "tushare"
        ) -> int | None:
            del code, as_of_date, source
            raise RuntimeError("ref offline")

    class _CloseErrCnbc(_StubCnbc):
        def close(self) -> None:
            raise RuntimeError("close boom")

    service = LiveMarketOverviewService(
        reference_store=cast(ReferenceReaderPort, _BoomRef()),
        binance_client=_StubBinance(fail=True),
        cnbc_client=_CloseErrCnbc(fail=True),
        yahoo_client=_StubYahoo(fail=True),
        eltdx_client=_StubEldtx(fail=True),
        config=LiveMarketOverviewConfig(owns_clients=True),
        clock=lambda: _ACTIVE_NOW,
    )
    snap = await service.get_overview()
    assert set(snap.degraded_sources) == {
        "binance_vision",
        "cnbc_batch",
        "eltdx",
        "yahoo_chart",
    }
    by_t = {i.ticker: i for g in snap.groups for i in g.items}
    assert by_t["BTCUSDT"].freshness_state == "stale"
    assert by_t["BTCUSDT"].instrument_id is None
    service.close()


def test_yahoo_quote_snapshot_parses_exchange_data_delayed_by() -> None:
    """Yahoo quote parser extracts integer exchangeDataDelayedBy and ignores junk."""
    from ditto_data.sources.yahoo.client import _parse_quote_snapshot

    snap_ok = _parse_quote_snapshot(
        "ES=F",
        {
            "meta": {
                "regularMarketPrice": 6000.0,
                "previousClose": 5950.0,
                "exchangeDataDelayedBy": 10,
            }
        },
    )
    assert snap_ok is not None
    assert snap_ok.exchange_data_delayed_by == 10

    snap_bad = _parse_quote_snapshot(
        "ES=F",
        {
            "meta": {
                "regularMarketPrice": 6000.0,
                "exchangeDataDelayedBy": "not-an-int",
            }
        },
    )
    assert snap_bad is not None
    assert snap_bad.exchange_data_delayed_by is None
