"""Deterministic offline DI provider for isolated Playwright E2E intraday fixtures.

Replaces ONLY the external upstream network boundary (``IntradayBarSourcePort``,
``IntradayFallbackBarSourcePort``, ``IntradayTickSourcePort``,
``EphemeralLiveSourcePort``) and freezes the intraday session clock so every
FastAPI route, Pydantic serializer, Tier-2.5 Parquet cache store, Tier-3 live
store, and ``ditto_analysis.intraday`` computation executes end-to-end with
zero browser ``page.route()`` JSON mocks.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
from dishka import Provider, Scope, make_async_container, provide
from ditto_application.queries.intraday import (
    IntradayMarketQueryService,
    IntradayTcaQueryService,
    LivePulseQueryService,
    PreOpenCheckQueryService,
)
from ditto_application.queries.live_market_overview import (
    LiveMarketOverviewQueryService,
)
from ditto_application.queries.system_data_health import (
    SignalReadinessSources,
    SystemDataHealthQueryService,
)
from ditto_apps.registry.container import _get_base_providers
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.errors import SourceFetchError
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    IntradayBarCacheStore,
    IntradayTickCacheStore,
)
from ditto_data.intraday_cache.protocols import (
    BARS_5M_SCHEMA,
    TICKS_SCHEMA,
    AdjFactorReaderPort,
    EphemeralLiveSourcePort,
    IntradayBarFetchResult,
    IntradayBarSourcePort,
    IntradayFallbackBarSourcePort,
    IntradayFallbackPeriod,
    IntradayTickFetchResult,
    IntradayTickSourcePort,
    LiveAuctionData,
    LiveAuctionPoint,
    LiveBatchQuote,
    LiveFullQuote,
    LiveMarketStat,
    LiveVolumeComparison,
    LiveVolumeComparisonPoint,
    OrderBookLevel,
)
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.live import (
    EldtxExQuote,
    LiveMarketOverviewService,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.binance import BinanceTicker24hr
from ditto_data.sources.cnbc import CnbcQuoteItem
from ditto_data.sources.yahoo import YahooQuoteSnapshot
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_strategy.specs.store import SQLiteEodSignalStore, SQLiteStrategySpecStore
from fastapi import FastAPI
from pydantic import BaseModel

SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def make_5m_bars_frame(rows: Sequence[Mapping[str, object]]) -> pl.DataFrame:
    """Build a strictly typed Polars 5m bar DataFrame matching ``BARS_5M_SCHEMA``."""
    if not rows:
        return pl.DataFrame(schema=BARS_5M_SCHEMA)
    return pl.DataFrame(list(rows)).cast(BARS_5M_SCHEMA)


def make_ticks_frame(rows: Sequence[Mapping[str, object]]) -> pl.DataFrame:
    """Build a strictly typed Polars tick DataFrame matching ``TICKS_SCHEMA``."""
    if not rows:
        return pl.DataFrame(schema=TICKS_SCHEMA)
    return pl.DataFrame(list(rows)).cast(TICKS_SCHEMA)


def generate_session_5m_bars(
    trade_days: Sequence[date],
    *,
    base_price: float,
    cutoff_cst: datetime | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame | None]:
    """Generate deterministic A-share 5m bars split at ``cutoff_cst``."""
    closed_rows: list[dict[str, object]] = []
    in_flight_rows: list[dict[str, object]] = []
    # Morning: 09:35..11:30 (24 bars); Afternoon: 13:05..15:00 (24 bars)
    slot_times: list[time] = []
    for hour, minute in ((9, 35), (13, 5)):
        cur = datetime(2026, 1, 1, hour, minute)
        for _ in range(24):
            slot_times.append(cur.time())
            cur += timedelta(minutes=5)

    for day_idx, td in enumerate(trade_days):
        px = base_price + day_idx * 0.25
        for bar_idx, t in enumerate(slot_times):
            bar_end = datetime.combine(td, t, tzinfo=SHANGHAI_TZ)
            delta = ((bar_idx % 5) - 2) * 0.08
            open_px = round(px, 2)
            close_px = round(max(0.5, px + delta), 2)
            high_px = round(max(open_px, close_px) + 0.15, 2)
            low_px = round(max(0.2, min(open_px, close_px) - 0.12), 2)
            vol = float(100_000 + bar_idx * 5_000)
            row: dict[str, object] = {
                "bar_end": bar_end,
                "trade_date": td,
                "open": open_px,
                "high": high_px,
                "low": low_px,
                "close": close_px,
                "volume": vol,
                "amount": round(vol * close_px, 2),
            }
            px = close_px
            if cutoff_cst is None or bar_end <= cutoff_cst:
                closed_rows.append(row)
            elif bar_end - timedelta(minutes=5) < cutoff_cst < bar_end:
                in_flight_rows.append(row)
                break
            else:
                break

    closed_df = make_5m_bars_frame(closed_rows)
    in_flight_df = make_5m_bars_frame(in_flight_rows) if in_flight_rows else None
    return closed_df, in_flight_df


def generate_day_ticks(trade_date: date, *, base_price: float) -> pl.DataFrame:
    """Generate deterministic single-day L1 ticks for VPOC & VWAP."""
    rows: list[dict[str, object]] = []
    offsets = (-0.30, -0.15, 0.0, 0.05, 0.10, 0.20, 0.35, 0.15, -0.05, 0.08)
    minutes_list = (575, 585, 600, 615, 630, 660, 785, 815, 855, 885)
    for idx, (mins, off) in enumerate(zip(minutes_list, offsets, strict=True)):
        hh, mm = divmod(mins, 60)
        price = round(max(0.5, base_price + off), 2)
        vol = float(25_000 + (idx % 3) * 15_000)
        rows.append(
            {
                "trade_date": trade_date,
                "time_label": f"{hh:02d}:{mm:02d}",
                "time_minutes": mins,
                "price": price,
                "volume": vol,
                "amount": round(vol * price, 2),
                "side": "B" if idx % 2 == 0 else "S",
                "order_count": 12 + idx,
            }
        )
    return make_ticks_frame(rows)


_DEFAULT_BOOK_BUYS = (
    (102.45, 5_000.0),
    (102.40, 4_500.0),
    (102.35, 4_000.0),
    (102.30, 3_500.0),
    (102.25, 3_000.0),
)
_DEFAULT_BOOK_SELLS = (
    (102.55, 5_000.0),
    (102.60, 4_500.0),
    (102.65, 4_000.0),
    (102.70, 3_500.0),
    (102.75, 3_000.0),
)


def _default_full_quote(
    symbol: str, *, fetched_at: datetime, base_price: float | None = None
) -> LiveFullQuote:
    """A +2.5% quote with a five-level book, at the scale of ``base_price``.

    The scale follows the symbol's bar price, so a quote stays near its own bars.
    """
    scale = (100.0 if base_price is None else base_price) / 100.0

    def level(price: float, volume: float) -> OrderBookLevel:
        scaled = round(price * scale, 4)
        return OrderBookLevel(
            price=scaled, volume_shares=volume, amount_cny=scaled * volume
        )

    return LiveFullQuote(
        symbol=symbol,
        last_price=round(102.50 * scale, 4),
        pre_close=round(100.00 * scale, 4),
        open_price=round(100.20 * scale, 4),
        high_price=round(103.00 * scale, 4),
        low_price=round(99.80 * scale, 4),
        change_rate=0.025,
        volume_shares=500_000.0,
        amount_cny=round(51_250_000.0 * scale, 2),
        inside_dish_shares=200_000.0,
        outer_disc_shares=300_000.0,
        buy_levels=tuple(level(price, volume) for price, volume in _DEFAULT_BOOK_BUYS),
        sell_levels=tuple(
            level(price, volume) for price, volume in _DEFAULT_BOOK_SELLS
        ),
        fetched_at=fetched_at,
    )


@dataclass
class StubIntradaySource:
    """Offline deterministic intraday source implementing all 4 upstream protocols."""

    now_cst: datetime
    bars_by_symbol: dict[str, tuple[pl.DataFrame, pl.DataFrame | None]] = field(
        default_factory=dict
    )
    ticks_by_key: dict[tuple[str, date], pl.DataFrame] = field(default_factory=dict)
    default_price_by_symbol: dict[str, float] = field(default_factory=dict)
    quotes_by_symbol: dict[str, LiveFullQuote] = field(default_factory=dict)
    auctions_by_symbol: dict[str, LiveAuctionData] = field(default_factory=dict)
    market_stat: LiveMarketStat | None = None
    fail_bars: bool = False

    def _resolve_quote(self, symbol: str) -> LiveFullQuote:
        key = symbol.strip().upper()
        if key in self.quotes_by_symbol:
            return self.quotes_by_symbol[key]
        return _default_full_quote(
            key,
            fetched_at=self.now_cst,
            base_price=self.default_price_by_symbol.get(key),
        )

    # ── IntradayBarSourcePort ──
    def fetch_5m_bars(
        self,
        symbol: str,
        *,
        count: int = 800,
        now_cst: datetime | None = None,
    ) -> IntradayBarFetchResult:
        _ = count
        if self.fail_bars:
            raise SourceFetchError("eltdx intraday source offline", source="eltdx")
        key = symbol.strip().upper()
        ts = now_cst or self.now_cst
        if key in self.bars_by_symbol:
            closed_df, in_flight_df = self.bars_by_symbol[key]
        else:
            base_px = self.default_price_by_symbol.get(key, 100.0)
            closed_df, in_flight_df = generate_session_5m_bars(
                [ts.date() - timedelta(days=1), ts.date()],
                base_price=base_px,
                cutoff_cst=ts,
            )
        return IntradayBarFetchResult(
            closed_bars=closed_df,
            in_progress_bar=in_flight_df,
            source="eltdx",
            fetched_at=ts,
        )

    # ── IntradayFallbackBarSourcePort ──
    def fetch_bars(
        self,
        symbol: str,
        *,
        period: IntradayFallbackPeriod,
        count: int = 320,
        now_cst: datetime | None = None,
    ) -> IntradayBarFetchResult:
        _ = (symbol, period, count, now_cst)
        if self.fail_bars:
            raise SourceFetchError(
                "tencent ifzq fallback offline", source="tencent_ifzq"
            )
        return self.fetch_5m_bars(symbol, count=count, now_cst=now_cst)

    # ── IntradayTickSourcePort ──
    def fetch_history_ticks(
        self,
        symbol: str,
        trade_date: date,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        _ = asset_class
        key = symbol.strip().upper()
        ticks = self.ticks_by_key.get((key, trade_date))
        if ticks is None:
            base = (
                ref_price
                if ref_price is not None and ref_price > 0
                else self.default_price_by_symbol.get(key, 100.0)
            )
            ticks = generate_day_ticks(trade_date, base_price=base)
        return IntradayTickFetchResult(
            ticks=ticks,
            scale_normalized=1.0,
            source="eltdx",
            fetched_at=self.now_cst,
        )

    def fetch_today_ticks(
        self,
        symbol: str,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        return self.fetch_history_ticks(
            symbol,
            self.now_cst.date(),
            asset_class=asset_class,
            ref_price=ref_price,
        )

    # ── EphemeralLiveSourcePort ──
    def fetch_batch_quotes(self, symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        out: dict[str, LiveBatchQuote] = {}
        for sym in symbols:
            q = self._resolve_quote(sym)
            out[q.symbol] = LiveBatchQuote(
                symbol=q.symbol,
                last_price=q.last_price,
                pre_close=q.pre_close,
                open_price=q.open_price,
                high_price=q.high_price,
                low_price=q.low_price,
                change_rate=q.change_rate,
                volume_shares=q.volume_shares,
                amount_cny=q.amount_cny,
                inside_dish_shares=q.inside_dish_shares,
                outer_disc_shares=q.outer_disc_shares,
                fetched_at=q.fetched_at,
            )
        return out

    def fetch_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
        return {sym.strip().upper(): self._resolve_quote(sym) for sym in symbols}

    def fetch_auction_data(
        self,
        symbol: str,
        *,
        trade_date: date | None = None,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> LiveAuctionData:
        _ = asset_class
        key = symbol.strip().upper()
        if key in self.auctions_by_symbol:
            return self.auctions_by_symbol[key]
        q = self._resolve_quote(key)
        pre_close = (
            ref_price if ref_price is not None and ref_price > 0 else q.pre_close
        )
        open_px = q.open_price
        return LiveAuctionData(
            symbol=key,
            trade_date=trade_date or self.now_cst.date(),
            pre_close=pre_close,
            open_price=open_px,
            open_volume_shares=120_000.0,
            open_amount_cny=120_000.0 * open_px,
            open_change_rate=(
                ((open_px - pre_close) / pre_close) if pre_close > 0 else 0.0
            ),
            series=(
                LiveAuctionPoint(
                    time_label="09:20:00",
                    time_seconds=9 * 3600 + 20 * 60,
                    price=pre_close,
                    matched_volume_shares=50_000.0,
                    unmatched_volume_shares=5_000.0,
                    unmatched_direction=1,
                ),
                LiveAuctionPoint(
                    time_label="09:25:00",
                    time_seconds=9 * 3600 + 25 * 60,
                    price=open_px,
                    matched_volume_shares=120_000.0,
                    unmatched_volume_shares=8_000.0,
                    unmatched_direction=1,
                ),
            ),
            scale_normalized=1.0,
            frozen=True,
            fetched_at=self.now_cst,
        )

    def fetch_market_stat(self) -> LiveMarketStat:
        if self.market_stat is not None:
            return self.market_stat
        return LiveMarketStat(
            up_count=3420,
            down_count=1410,
            neutral_count=210,
            suspended_count=18,
            total_count=5058,
            total_amount_cny=682_000_000_000.0,
            total_volume_shares=48_500_000_000.0,
            total_market_cap_cny=85_000_000_000_000.0,
            limit_up_count=58,
            limit_down_count=4,
            fetched_at=self.now_cst,
        )

    def fetch_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
        key = symbol.strip().upper()
        return LiveVolumeComparison(
            symbol=key,
            points=(
                LiveVolumeComparisonPoint(
                    index=0,
                    time_label="09:35",
                    prev_cum_volume_shares=100_000.0,
                    curr_cum_volume_shares=115_000.0,
                ),
            ),
            fetched_at=self.now_cst,
        )

    def fetch_suspended_codes(self) -> frozenset[str]:
        return frozenset()

    def fetch_st_codes(self) -> frozenset[str]:
        return frozenset()


class _OutageToggleBody(BaseModel):
    fail_bars: bool
    clear_cache: bool = False


class _FixtureLiveBinanceClient:
    def __init__(self, now_utc: datetime) -> None:
        self._now = now_utc

    async def afetch_24hr_tickers(
        self, symbols: Sequence[str] | None = None
    ) -> list[BinanceTicker24hr]:
        del symbols
        t = self._now - timedelta(seconds=5)
        return [
            BinanceTicker24hr(
                "BTCUSDT",
                94250.0,
                1850.0,
                0.0200,
                95100.0,
                92100.0,
                92400.0,
                28500.0,
                2.68e9,
                t,
            ),
            BinanceTicker24hr(
                "ETHUSDT",
                3420.5,
                48.2,
                0.0143,
                3480.0,
                3350.0,
                3372.3,
                195000.0,
                6.67e8,
                t,
            ),
            BinanceTicker24hr(
                "SOLUSDT", 198.4, -3.6, -0.0178, 205.0, 195.0, 202.0, 3.2e6, 6.35e8, t
            ),
        ]


class _FixtureLiveCnbcClient:
    def __init__(self, now_utc: datetime) -> None:
        self._now = now_utc

    async def afetch_batch_quotes(self, symbols: Sequence[str]) -> list[CnbcQuoteItem]:
        del symbols
        t = self._now - timedelta(seconds=15)
        t_del = self._now - timedelta(minutes=10)
        rows = [
            (
                "US2Y",
                "US 2Y",
                0.0412,
                True,
                0.0003,
                0.0073,
                0.0415,
                0.0408,
                0.0409,
                t,
                True,
            ),
            (
                "US10Y",
                "US 10Y",
                0.0438,
                True,
                0.0005,
                0.0115,
                0.0441,
                0.0432,
                0.0433,
                t,
                True,
            ),
            (
                "US30Y",
                "US 30Y",
                0.0459,
                True,
                0.0004,
                0.0088,
                0.0462,
                0.0454,
                0.0455,
                t,
                True,
            ),
            (
                "XAU=",
                "Spot Gold",
                2685.4,
                False,
                18.2,
                0.0068,
                2692.0,
                2664.0,
                2667.2,
                t,
                True,
            ),
            (
                "@GC.1",
                "COMEX Gold",
                2698.6,
                False,
                19.1,
                0.0071,
                2705.0,
                2678.0,
                2679.5,
                t_del,
                False,
            ),
            (
                "XAG=",
                "Spot Silver",
                31.42,
                False,
                0.34,
                0.0109,
                31.65,
                31.02,
                31.08,
                t,
                True,
            ),
            (
                "@SI.1",
                "COMEX Silver",
                31.78,
                False,
                0.36,
                0.0115,
                31.98,
                31.35,
                31.42,
                t_del,
                False,
            ),
            (
                ".DXY",
                "DXY",
                104.25,
                False,
                -0.35,
                -0.0033,
                104.70,
                104.10,
                104.60,
                t,
                True,
            ),
            (
                "CNH=",
                "USD/CNH",
                7.2485,
                False,
                -0.012,
                -0.0017,
                7.2620,
                7.2410,
                7.2605,
                t,
                True,
            ),
            (
                "CNY=",
                "USD/CNY",
                7.2410,
                False,
                -0.008,
                -0.0011,
                7.2510,
                7.2380,
                7.2490,
                t,
                True,
            ),
            (
                "EUR=",
                "EUR/USD",
                1.0842,
                False,
                0.0031,
                0.0029,
                1.0860,
                1.0805,
                1.0811,
                t,
                True,
            ),
            (
                "JPY=",
                "USD/JPY",
                152.35,
                False,
                -0.65,
                -0.0042,
                153.20,
                152.10,
                153.00,
                t,
                True,
            ),
            (
                "GBP=",
                "GBP/USD",
                1.2745,
                False,
                0.0022,
                0.0017,
                1.2768,
                1.2712,
                1.2723,
                t,
                True,
            ),
            (
                "AUD=",
                "AUD/USD",
                0.6584,
                False,
                0.0019,
                0.0029,
                0.6601,
                0.6558,
                0.6565,
                t,
                True,
            ),
            (
                ".SPX",
                "S&P 500",
                5985.2,
                False,
                32.4,
                0.0054,
                5996.0,
                5951.0,
                5952.8,
                t,
                True,
            ),
            (
                ".NDX",
                "Nasdaq 100",
                21120.5,
                False,
                185.0,
                0.0088,
                21180.0,
                20920.0,
                20935.5,
                t,
                True,
            ),
            (
                ".DJI",
                "Dow Jones",
                43890.0,
                False,
                145.0,
                0.0033,
                43950.0,
                43720.0,
                43745.0,
                t,
                True,
            ),
            (
                ".SOX",
                "PHLX Semi",
                5142.8,
                False,
                78.4,
                0.0155,
                5170.0,
                5060.0,
                5064.4,
                t,
                True,
            ),
            (".VIX", "VIX", 14.85, False, -0.72, -0.0462, 15.65, 14.60, 15.57, t, True),
            (
                ".HSI",
                "Hang Seng",
                20450.2,
                False,
                245.6,
                0.0122,
                20520.0,
                20180.0,
                20204.6,
                t,
                True,
            ),
            (
                ".HSTECH",
                "HS Tech",
                4620.8,
                False,
                92.4,
                0.0204,
                4655.0,
                4520.0,
                4528.4,
                t,
                True,
            ),
            (
                ".N225",
                "Nikkei 225",
                39240.0,
                False,
                310.0,
                0.0080,
                39320.0,
                38910.0,
                38930.0,
                t,
                True,
            ),
            (
                ".KS11",
                "KOSPI",
                2548.5,
                False,
                14.2,
                0.0056,
                2556.0,
                2530.0,
                2534.3,
                t,
                True,
            ),
            (
                ".GDAXI",
                "DAX",
                19620.4,
                False,
                88.2,
                0.0045,
                19680.0,
                19510.0,
                19532.2,
                t,
                True,
            ),
            (
                ".FTSE",
                "FTSE 100",
                8265.1,
                False,
                21.3,
                0.0026,
                8290.0,
                8238.0,
                8243.8,
                t,
                True,
            ),
            (
                ".STOXX50E",
                "Euro Stoxx 50",
                4895.6,
                False,
                26.4,
                0.0054,
                4912.0,
                4862.0,
                4869.2,
                t,
                True,
            ),
            (
                "@SP.1",
                "S&P 500 Fut",
                6001.5,
                False,
                34.0,
                0.0057,
                6012.0,
                5968.0,
                5967.5,
                t_del,
                False,
            ),
            (
                "@ND.1",
                "Nasdaq 100 Fut",
                21195.0,
                False,
                192.0,
                0.0091,
                21240.0,
                20990.0,
                21003.0,
                t_del,
                False,
            ),
            (
                "@DJ.1",
                "Dow Fut",
                43960.0,
                False,
                152.0,
                0.0035,
                44010.0,
                43800.0,
                43808.0,
                t_del,
                False,
            ),
        ]
        return [
            CnbcQuoteItem(
                symbol=sym,
                name=name,
                last=last,
                is_yield_percent=is_yld,
                change=chg,
                change_rate=chg_r,
                high=hi,
                low=lo,
                previous_close=prev,
                last_time=ts,
                last_time_raw=ts.isoformat(),
                is_realtime=rt,
                market_state="REG_MKT",
                currency="USD",
            )
            for sym, name, last, is_yld, chg, chg_r, hi, lo, prev, ts, rt in rows
        ]


class _FixtureLiveEldtxExClient:
    def __init__(self, now_utc: datetime) -> None:
        self._now = now_utc

    async def afetch_quotes(
        self,
        alias_codes: Sequence[str],
        *,
        timeout_seconds: float = 1.5,
    ) -> dict[str, EldtxExQuote]:
        del timeout_seconds
        t = self._now - timedelta(seconds=2)
        catalog = {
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
        }
        return {code: catalog[code] for code in alias_codes if code in catalog}


class _FixtureLiveYahooClient:
    async def afetch_quote(self, symbol: str) -> YahooQuoteSnapshot | None:
        del symbol
        return None


def install_fixture_intraday_provider(
    app: FastAPI,
    *,
    stub: StubIntradaySource,
    now_cst: datetime,
    cache_dir: Path | None = None,
    allow_outage_toggle: bool = False,
    business_clock: Callable[[], datetime] | None = None,
) -> None:
    """Bind deterministic offline intraday sources & frozen clock into fixture DI."""
    if os.environ.get("DITTO_ENVIRONMENT") != "testing":
        raise RuntimeError(
            "install_fixture_intraday_provider requires DITTO_ENVIRONMENT=testing"
        )

    def clock_fn() -> datetime:
        return now_cst

    class _FixtureIntradayOverrideProvider(Provider):
        scope = Scope.APP

        @provide(override=True)
        def system_data_health_query(
            self,
            reference_store: ReferenceStore,
            catalog_store: LakeCatalogStore,
            fallback_guard: FuyaoEmergencyFallbackGuard,
            source_settings: DataSourceSettings,
            lake_reader: LakePartitionReader,
            strategy_store: SQLiteStrategySpecStore,
            signal_store: SQLiteEodSignalStore,
            backup: WorkstationBackupService,
        ) -> SystemDataHealthQueryService:
            return SystemDataHealthQueryService(
                reference_store=reference_store,
                catalog_store=catalog_store,
                fallback_guard=fallback_guard,
                tushare_configured=bool(source_settings.tushare_token),
                fred_configured=bool(source_settings.fred_api_key),
                lake_reader=lake_reader,
                signal_sources=SignalReadinessSources(strategy_store, signal_store),
                backup_service=backup,
                cst_clock=business_clock,
            )

        @provide(override=True)
        def intraday_bar_source_port(self) -> IntradayBarSourcePort:
            return stub

        @provide(override=True)
        def intraday_fallback_bar_source_port(self) -> IntradayFallbackBarSourcePort:
            return stub

        @provide(override=True)
        def intraday_tick_source_port(self) -> IntradayTickSourcePort:
            return stub

        @provide(override=True)
        def ephemeral_live_source_port(self) -> EphemeralLiveSourcePort:
            return stub

        @provide(override=True)
        def intraday_bar_cache_store(
            self,
            settings: IntradayCacheSettings,
            primary_source: IntradayBarSourcePort,
            fallback_source: IntradayFallbackBarSourcePort,
            adj_factor_reader: AdjFactorReaderPort,
        ) -> IntradayBarCacheStore:
            return IntradayBarCacheStore(
                settings=settings,
                primary_source=primary_source,
                fallback_source=fallback_source,
                adj_factor_reader=adj_factor_reader,
                cst_clock=clock_fn,
            )

        @provide(override=True)
        def intraday_tick_cache_store(
            self,
            settings: IntradayCacheSettings,
            source: IntradayTickSourcePort,
        ) -> IntradayTickCacheStore:
            return IntradayTickCacheStore(
                settings=settings,
                source=source,
                cst_clock=clock_fn,
            )

        @provide(override=True)
        def intraday_market_query_service(
            self,
            bar_store: IntradayBarCacheStore,
            tick_store: IntradayTickCacheStore,
            live_store: EphemeralLiveStore,
            reference_store: ReferenceReaderPort,
            lake_query: LakeQueryService,
        ) -> IntradayMarketQueryService:
            return IntradayMarketQueryService(
                bar_store=bar_store,
                tick_store=tick_store,
                live_store=live_store,
                reference_store=reference_store,
                lake_query=lake_query,
                cst_clock=clock_fn,
            )

        @provide(override=True)
        def intraday_tca_query_service(
            self,
            account_journal: AccountEventJournalPort,
            bar_store: IntradayBarCacheStore,
            tick_store: IntradayTickCacheStore,
            reference_store: ReferenceReaderPort,
            lake_query: LakeQueryService,
        ) -> IntradayTcaQueryService:
            return IntradayTcaQueryService(
                account_journal=account_journal,
                bar_store=bar_store,
                tick_store=tick_store,
                reference_store=reference_store,
                lake_query=lake_query,
                cst_clock=clock_fn,
            )

        @provide(override=True)
        def pre_open_check_query_service(
            self,
            live_store: EphemeralLiveStore,
            reference_store: ReferenceReaderPort,
            lake_query: LakeQueryService,
        ) -> PreOpenCheckQueryService:
            return PreOpenCheckQueryService(
                live_store=live_store,
                reference_store=reference_store,
                lake_query=lake_query,
                cst_clock=clock_fn,
            )

        @provide(override=True)
        def live_pulse_query_service(
            self,
            live_store: EphemeralLiveStore,
            reference_store: ReferenceReaderPort,
        ) -> LivePulseQueryService:
            return LivePulseQueryService(
                live_store=live_store,
                reference_store=reference_store,
                cst_clock=clock_fn,
            )

        @provide(override=True)
        def live_market_overview_service(
            self,
            reference_store: ReferenceReaderPort,
        ) -> LiveMarketOverviewService:
            now_utc = now_cst.astimezone(UTC)
            return LiveMarketOverviewService(
                reference_store=reference_store,
                binance_client=_FixtureLiveBinanceClient(now_utc),
                cnbc_client=_FixtureLiveCnbcClient(now_utc),
                yahoo_client=_FixtureLiveYahooClient(),
                eltdx_client=_FixtureLiveEldtxExClient(now_utc),
                clock=lambda: now_utc,
            )

        @provide(override=True)
        def live_market_overview_query_service(
            self,
            live_service: LiveMarketOverviewService,
        ) -> LiveMarketOverviewQueryService:
            return LiveMarketOverviewQueryService(live_service=live_service)

    app.state.dishka_container = make_async_container(
        *_get_base_providers(),
        _FixtureIntradayOverrideProvider(),
    )

    if allow_outage_toggle:

        @app.post("/__fixture__/intraday-outage", include_in_schema=False)
        async def _toggle_intraday_outage(
            body: _OutageToggleBody,
        ) -> dict[str, bool]:
            stub.fail_bars = body.fail_bars
            if body.clear_cache and cache_dir is not None:
                bars_dir = cache_dir / "intraday" / "bars_5m"
                if bars_dir.is_dir():
                    for pq in bars_dir.glob("*.parquet"):
                        pq.unlink(missing_ok=True)
            return {"fail_bars": stub.fail_bars}
