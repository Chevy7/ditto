"""Unit tests for Tier 2 LiveMarketOverviewService, freshness, isolation & failover."""

from __future__ import annotations

import ast
import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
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
from ditto_data.sources.cnbc import CnbcQuoteItem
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
) -> list[CnbcQuoteItem]:
    t = now - timedelta(seconds=15)
    t_del = now - timedelta(minutes=10)
    dxy_ts = dxy_time if dxy_time is not None else t
    raw = [
        ("US2Y", 0.0412, True, 0.0003, 0.0073, t, True),
        ("US10Y", 0.0438, True, 0.0005, 0.0115, t, True),
        ("US30Y", 0.0459, True, 0.0004, 0.0088, t, True),
        ("XAU=", 2685.4, False, 18.2, 0.0068, t, True),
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
    ) -> None:
        self.now = now
        self.fail = fail
        self.delay_seconds = delay_seconds
        self.dxy_time = dxy_time
        self.calls = 0

    async def afetch_batch_quotes(self, symbols: Sequence[str]) -> list[CnbcQuoteItem]:
        assert tuple(symbols) == CNBC_DASHBOARD_SYMBOLS
        self.calls += 1
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        if self.fail:
            raise SourceFetchError("cnbc timeout", source="cnbc_batch")
        return _make_cnbc_rows(self.now, dxy_time=self.dxy_time)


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
                "16:GC00W", 2699.2, 2679.5, 19.7, 0.0074, 2706.0, 2678.0, t
            ),
            "16:SI00W": EldtxExQuote(
                "16:SI00W", 31.80, 31.42, 0.38, 0.0121, 32.00, 31.35, t
            ),
            "18:YM00W": EldtxExQuote(
                "18:YM00W", 43968.0, 43808.0, 160.0, 0.0037, 44020.0, 43800.0, t
            ),
            "12:CNY0": EldtxExQuote(
                "12:CNY0", 13420.0, 13280.0, 140.0, 0.0105, 13460.0, 13250.0, t
            ),
            "46:Au99.99": EldtxExQuote(
                "46:Au99.99", 624.80, 620.10, 4.70, 0.0076, 626.50, 619.20, t
            ),
            "10:USDCNH": EldtxExQuote(
                "10:USDCNH", 7.2485, 7.2605, -0.012, -0.0017, 7.2620, 7.2410, t
            ),
            "10:USDCNY": EldtxExQuote(
                "10:USDCNY", 7.2410, 7.2490, -0.008, -0.0011, 7.2510, 7.2380, t
            ),
            "12:A_NDX": EldtxExQuote(
                "12:A_NDX", 21125.0, 20935.5, 189.5, 0.0091, 21180.0, 20920.0, t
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
    ) -> None:
        self.now = now
        self.quotes = quotes or {}
        self.fail = fail
        self.calls: list[str] = []

    async def afetch_quote(self, symbol: str) -> YahooQuoteSnapshot | None:
        self.calls.append(symbol)
        if self.fail:
            raise SourceFetchError(f"yahoo failed for {symbol}", source="yahoo_chart")
        return self.quotes.get(symbol)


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
    assert snap.cache_hit is False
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

    # Reference ID resolution
    assert by_ticker["BTCUSDT"].instrument_id == 9001
    assert by_ticker["US10Y"].instrument_id == 9012

    # eltdx 0-delay upgrades delayed CNBC GC/SI/YM to live, while ES/NQ stay delayed_10m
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
    assert sum(1 for r in results if not r.cache_hit) == 1
    assert sum(1 for r in results if r.cache_hit) == 9

    # Subsequent call inside TTL stays cached
    cached = await service.get_overview()
    assert cached.cache_hit is True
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

    # Even on Saturday (closed), a 120-day-old quote MUST be stale, not market_closed.
    saturday_utc = datetime(2026, 6, 13, 12, 0, 0, tzinfo=UTC)
    state, needs_fb = classify_quote_freshness(
        session_kind="cme_23x5",
        quote_time=saturday_utc - timedelta(days=120),
        is_realtime=True,
        market_state="CLOSED",
        now_utc=saturday_utc,
    )
    assert state == "stale"
    assert needs_fb is True


@pytest.mark.asyncio
async def test_cnbc_outage_fails_over_to_eltdx_yahoo_and_last_good() -> None:
    """CNBC outage rescues eltdx/Yahoo, scales Yahoo yields & marks cached stale."""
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
                now - timedelta(seconds=30),
                "REGULAR",
                "USD",
                "NYB",
            ),
            "DX-Y.NYB": YahooQuoteSnapshot(
                "DX-Y.NYB",
                104.50,
                104.60,
                -0.10,
                -0.10 / 104.60,
                104.80,
                104.10,
                now - timedelta(seconds=30),
                "REGULAR",
                "USD",
                "ICE",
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

    # First healthy snapshot populates _last_good_by_ticker
    healthy = await service.get_overview()
    assert healthy.degraded_sources == ()

    # Expire cache and simulate total CNBC outage
    service._cache.clear()
    cnbc.fail = True

    degraded = await service.get_overview()
    assert "cnbc_batch" in degraded.degraded_sources
    by_ticker = {item.ticker: item for grp in degraded.groups for item in grp.items}

    # Rescued by Yahoo (yield normalized from 4.41% -> 0.0441)
    assert by_ticker["US10Y"].source_badge == "Yahoo"
    assert by_ticker["US10Y"].last_price == pytest.approx(0.0441)
    assert by_ticker["US10Y"].freshness_state == "live"
    assert by_ticker["DXY"].source_badge == "Yahoo"
    assert by_ticker["DXY"].last_price == pytest.approx(104.50)

    # Rescued by eltdx extra failover (NDX via 12:A_NDX)
    assert by_ticker["NDX"].source_badge == "eltdx"
    assert by_ticker["NDX"].last_price == pytest.approx(21125.0)

    # Unrescued CNBC-only symbol (US2Y / XAUUSD) falls back to last_good marked STALE
    assert by_ticker["US2Y"].last_price == pytest.approx(0.0412)
    assert by_ticker["US2Y"].freshness_state == "stale"
    assert by_ticker["XAUUSD"].last_price == pytest.approx(2685.4)
    assert by_ticker["XAUUSD"].freshness_state == "stale"


def test_trading_session_schedule_and_eltdx_alias_helpers() -> None:
    """Verify weekend/session rules and eltdx alias parser/disabled client behavior."""
    sat = datetime(2026, 6, 13, 12, 0, 0, tzinfo=UTC)
    assert is_expect_active_trading("crypto_24x7", sat) is True
    assert is_expect_active_trading("cme_23x5", sat) is False
    assert is_expect_active_trading("us_cash", sat) is False
    assert is_expect_active_trading("hk_cash", sat) is False
    assert is_expect_active_trading("eu_cash", sat) is False

    assert parse_eltdx_ex_alias("16:GC00W") == (16, "GC00W")
    with pytest.raises(ValueError, match="Invalid eltdx"):
        parse_eltdx_ex_alias("GC00W")


@pytest.mark.asyncio
async def test_eltdx_ex_client_disabled_and_valid_mock_quote() -> None:
    """Disabled client opens 0 sockets; mock client parses valid quotes."""
    factory_called = False

    def _boom_factory() -> object:
        nonlocal factory_called
        factory_called = True
        raise AssertionError("must not connect when disabled")

    disabled = EldtxExQuoteClient(enabled=False, client_factory=_boom_factory)
    assert await disabled.afetch_quotes(["16:GC00W"]) == {}
    assert factory_called is False
    disabled.close()

    @dataclass
    class _RawQuote:
        price: float
        pre_close: float
        high: float
        low: float

    class _FakeExClient:
        def get_instrument_quote(self, market: int, code: str) -> object | None:
            if (market, code) == (16, "GC00W"):
                return _RawQuote(
                    price=2700.0, pre_close=2680.0, high=2710.0, low=2675.0
                )
            return None

        def close(self) -> None:
            pass

    client = EldtxExQuoteClient(
        enabled=True,
        client_factory=_FakeExClient,
        clock=lambda: _ACTIVE_NOW,
    )
    try:
        quotes = await client.afetch_quotes(["16:GC00W", "16:MISSING"])
        assert "16:GC00W" in quotes
        assert "16:MISSING" not in quotes
        q = quotes["16:GC00W"]
        assert q.last_price == pytest.approx(2700.0)
        assert q.change_amount == pytest.approx(20.0)
        assert q.change_rate == pytest.approx(20.0 / 2680.0)
    finally:
        client.close()
