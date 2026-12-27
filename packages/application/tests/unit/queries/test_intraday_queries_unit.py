"""Unit tests for isolated ditto_application.queries.intraday services."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_application.queries.intraday import (
    IntradayBarsQueryRequest,
    IntradayMarketQueryService,
    IntradayOpsQueryService,
    IntradaySourceHealthSnapshot,
    IntradayTcaQueryService,
    LakeAdjFactorReader,
    LivePulseQueryService,
    PreOpenCheckItemInput,
    PreOpenCheckQueryService,
    WatchlistEntryTarget,
    evaluate_live_intraday_stop_breaches,
    evaluate_live_preopen_anomalies,
    evaluate_live_watchlist_breakouts,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.errors import SourceFetchError
from ditto_data.intraday_cache import (
    BARS_5M_SCHEMA,
    TICKS_SCHEMA,
    EphemeralLiveStore,
    IntradayBarCacheStore,
    IntradayBarFetchResult,
    IntradayTickCacheStore,
    IntradayTickFetchResult,
    LiveAuctionData,
    LiveAuctionPoint,
    LiveBatchQuote,
    LiveFullQuote,
    LiveMarketStat,
    LiveVolumeComparison,
    LiveVolumeComparisonPoint,
    OrderBookLevel,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db import SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


class _SpyBarSource:
    def __init__(self, frame: pl.DataFrame, *, fail: bool = False) -> None:
        self.frame = frame
        self.fail = fail
        self.calls: list[str] = []

    def fetch_5m_bars(
        self,
        symbol: str,
        *,
        count: int = 800,
        now_cst: datetime | None = None,
    ) -> IntradayBarFetchResult:
        del count
        self.calls.append(symbol)
        if self.fail:
            raise SourceFetchError("primary offline", source="eltdx")
        cutoff = now_cst or datetime(2026, 12, 11, 15, 0, tzinfo=SHANGHAI)
        closed = self.frame.filter(pl.col("bar_end") <= cutoff)
        live = self.frame.filter(pl.col("bar_end") > cutoff)
        return IntradayBarFetchResult(
            closed_bars=closed,
            in_progress_bar=live if live.height > 0 else None,
            source="eltdx",
            fetched_at=cutoff,
        )


class _SpyTickSource:
    def __init__(self, ticks: pl.DataFrame) -> None:
        self.ticks = ticks
        self.calls: list[tuple[str, date | None, str, float | None]] = []

    def fetch_history_ticks(
        self,
        symbol: str,
        trade_date: date,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        self.calls.append((symbol, trade_date, asset_class, ref_price))
        return IntradayTickFetchResult(
            ticks=self.ticks.filter(pl.col("trade_date") == trade_date),
            scale_normalized=1.0,
            source="eltdx",
            fetched_at=datetime(2026, 12, 11, 15, 10, tzinfo=SHANGHAI),
        )

    def fetch_today_ticks(
        self,
        symbol: str,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        self.calls.append((symbol, None, asset_class, ref_price))
        return IntradayTickFetchResult(
            ticks=self.ticks,
            scale_normalized=1.0,
            source="eltdx",
            fetched_at=datetime(2026, 12, 11, 10, 30, tzinfo=SHANGHAI),
        )


class _SpyLiveSource:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.now = datetime(2026, 12, 11, 9, 25, tzinfo=SHANGHAI)
        self.batch_quotes: dict[str, LiveBatchQuote] = {}
        self.full_quotes: dict[str, LiveFullQuote] = {}
        self.auctions: dict[str, LiveAuctionData] = {}
        self.suspended: frozenset[str] = frozenset()
        self.st: frozenset[str] = frozenset()

    def fetch_batch_quotes(self, symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        self.calls.append(f"batch:{','.join(symbols)}")
        return {s: self.batch_quotes[s] for s in symbols if s in self.batch_quotes}

    def fetch_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
        self.calls.append(f"full:{','.join(symbols)}")
        return {s: self.full_quotes[s] for s in symbols if s in self.full_quotes}

    def fetch_auction_data(
        self,
        symbol: str,
        *,
        trade_date: date | None = None,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> LiveAuctionData:
        del asset_class, ref_price
        self.calls.append(f"auction:{symbol}")
        if symbol in self.auctions:
            return self.auctions[symbol]
        return LiveAuctionData(
            symbol=symbol,
            trade_date=trade_date or date(2026, 12, 11),
            pre_close=10.0,
            open_price=10.1,
            open_volume_shares=100_000.0,
            open_amount_cny=1_010_000.0,
            open_change_rate=0.01,
            series=(
                LiveAuctionPoint(
                    "09:20:00", 9 * 3600 + 20 * 60, 10.02, 50_000.0, 5_000.0, 1
                ),
                LiveAuctionPoint(
                    "09:24:30", 9 * 3600 + 24 * 60 + 30, 10.10, 100_000.0, 10_000.0, 1
                ),
            ),
            scale_normalized=1.0,
            frozen=False,
            fetched_at=self.now,
        )

    def fetch_market_stat(self) -> LiveMarketStat:
        self.calls.append("market_stat")
        return LiveMarketStat(
            up_count=3200,
            down_count=1500,
            neutral_count=300,
            suspended_count=40,
            total_count=5040,
            total_amount_cny=950_000_000_000.0,
            total_volume_shares=80_000_000_000.0,
            total_market_cap_cny=85_000_000_000_000.0,
            limit_up_count=88,
            limit_down_count=9,
            fetched_at=self.now,
        )

    def fetch_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
        self.calls.append(f"volcmp:{symbol}")
        return LiveVolumeComparison(
            symbol=symbol,
            points=(LiveVolumeComparisonPoint(0, "09:35", 100_000.0, 160_000.0),),
            fetched_at=self.now,
        )

    def fetch_suspended_codes(self) -> frozenset[str]:
        self.calls.append("suspended")
        return self.suspended

    def fetch_st_codes(self) -> frozenset[str]:
        self.calls.append("st")
        return self.st


def _seed_lake_and_store(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeQueryService]:
    state_root = tmp_path / "state"
    store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="000001.SZ",
                ticker="000001",
                name="PingAn",
                asset_class="stock",
                exchange="SZSE",
                is_active=True,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=202,
                vendor_code="510300.SH",
                ticker="510300",
                name="HS300ETF",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
                price_limit_rate=0.10,
            ),
        ]
    )
    store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 12, 9), True),
            (date(2026, 12, 10), True),
            (date(2026, 12, 11), True),
            (date(2026, 12, 12), False),
        ],
    )
    writer = LakePartitionWriter(lake_root=state_root / "lake", catalog_store=cat_store)
    eq_rows = []
    for day, px, adj in (
        (date(2026, 12, 9), 9.8, 1.0),
        (date(2026, 12, 10), 10.0, 2.0),
        (date(2026, 12, 11), 10.4, 2.0),
    ):
        eq_rows.append(
            {
                "instrument_id": 101,
                "trade_date": day,
                "open": px - 0.1,
                "high": px + 0.2,
                "low": px - 0.2,
                "close": px,
                "pre_close": px - 0.1,
                "volume": 2_000_000.0,
                "amount": px * 2_000_000.0,
                "adj_factor": adj,
                "up_limit": round((px - 0.1) * 1.1, 2),
                "down_limit": round((px - 0.1) * 0.9, 2),
                "limit_rule": "10%",
                "is_suspended": False,
                "adj_status": "OK",
            }
        )
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(eq_rows),
        partition_key="2026",
        source="tushare",
    )
    etf_rows = [
        {
            "instrument_id": 202,
            "trade_date": date(2026, 12, 10),
            "open": 4.00,
            "high": 4.05,
            "low": 3.98,
            "close": 4.02,
            "pre_close": 4.00,
            "volume": 5_000_000.0,
            "amount": 20_100_000.0,
            "adj_factor": 1.0,
            "adj_status": "OK",
        },
        {
            "instrument_id": 202,
            "trade_date": date(2026, 12, 11),
            "open": 4.03,
            "high": 4.08,
            "low": 4.01,
            "close": 4.06,
            "pre_close": 4.02,
            "volume": 5_000_000.0,
            "amount": 20_300_000.0,
            "adj_factor": 1.0,
            "adj_status": "OK",
        },
    ]
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(etf_rows),
        partition_key="2026",
        source="tushare",
    )
    reader = LakePartitionReader(state_root / "lake")
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=store,
    )
    return store, lake_query


def _sample_5m_bars() -> pl.DataFrame:
    d1 = date(2026, 12, 10)
    d2 = date(2026, 12, 11)
    rows = [
        {
            "bar_end": datetime(2026, 12, 10, 9, 35, tzinfo=SHANGHAI),
            "trade_date": d1,
            "open": 9.9,
            "high": 10.1,
            "low": 9.8,
            "close": 10.0,
            "volume": 10_000.0,
            "amount": 100_000.0,
        },
        {
            "bar_end": datetime(2026, 12, 10, 9, 45, tzinfo=SHANGHAI),
            "trade_date": d1,
            "open": 10.0,
            "high": 10.2,
            "low": 9.9,
            "close": 10.1,
            "volume": 15_000.0,
            "amount": 151_500.0,
        },
        {
            "bar_end": datetime(2026, 12, 11, 9, 35, tzinfo=SHANGHAI),
            "trade_date": d2,
            "open": 10.1,
            "high": 10.3,
            "low": 10.0,
            "close": 10.2,
            "volume": 12_000.0,
            "amount": 122_400.0,
        },
        {
            "bar_end": datetime(2026, 12, 11, 10, 5, tzinfo=SHANGHAI),
            "trade_date": d2,
            "open": 10.2,
            "high": 10.6,
            "low": 9.9,
            "close": 10.5,
            "volume": 20_000.0,
            "amount": 210_000.0,
        },
    ]
    return pl.DataFrame(rows, schema=BARS_5M_SCHEMA)


def _sample_ticks() -> pl.DataFrame:
    d2 = date(2026, 12, 11)
    rows = [
        {
            "trade_date": d2,
            "time_label": "09:25",
            "time_minutes": 9 * 60 + 25,
            "price": 10.20,
            "volume": 1000.0,
            "amount": 10_200.0,
            "side": "buy",
            "order_count": 5,
        },
        {
            "trade_date": d2,
            "time_label": "10:00",
            "time_minutes": 10 * 60,
            "price": 10.50,
            "volume": 3000.0,
            "amount": 31_500.0,
            "side": "buy",
            "order_count": 12,
        },
    ]
    return pl.DataFrame(rows, schema=TICKS_SCHEMA)


@pytest.mark.parametrize("gap_at_0940", [False, True])
def test_live_queries_short_circuit_with_zero_network_in_historical_and_closed(
    tmp_path: Path,
    gap_at_0940: bool,
) -> None:
    store, lake_query = _seed_lake_and_store(tmp_path)
    settings = IntradayCacheSettings(cache_dir=tmp_path / "cache" / "intraday")
    bars = _sample_5m_bars()
    if not gap_at_0940:
        middle = bars.head(1).with_columns(
            pl.lit(datetime(2026, 12, 10, 9, 40, tzinfo=SHANGHAI)).alias("bar_end"),
            pl.lit(10.0).alias("open"),
            pl.lit(5_000.0).alias("volume"),
            pl.lit(50_000.0).alias("amount"),
        )
        bars = pl.concat([bars, middle.cast(bars.schema)]).sort("bar_end")
    bar_spy = _SpyBarSource(bars)
    tick_spy = _SpyTickSource(_sample_ticks())
    live_spy = _SpyLiveSource()

    live_now = datetime(2026, 12, 11, 10, 0, tzinfo=SHANGHAI)
    closed_now = datetime(2026, 12, 11, 16, 30, tzinfo=SHANGHAI)
    live_store = EphemeralLiveStore(
        settings=settings,
        source=live_spy,
        cst_clock=lambda: live_now,
    )
    bar_store = IntradayBarCacheStore(
        settings=settings,
        primary_source=bar_spy,
        adj_factor_reader=LakeAdjFactorReader(lake_query, store),
        cst_clock=lambda: live_now,
    )
    tick_store = IntradayTickCacheStore(
        settings=settings,
        source=tick_spy,
        cst_clock=lambda: datetime(2026, 12, 11, 15, 30, tzinfo=SHANGHAI),
    )

    market_svc = IntradayMarketQueryService(
        bar_store=bar_store,
        tick_store=tick_store,
        live_store=live_store,
        reference_store=store,
        lake_query=lake_query,
        cst_clock=lambda: live_now,
    )
    pulse_svc = LivePulseQueryService(
        live_store=live_store,
        reference_store=store,
        cst_clock=lambda: live_now,
    )
    precheck_svc = PreOpenCheckQueryService(
        live_store=live_store,
        reference_store=store,
        lake_query=lake_query,
        cst_clock=lambda: live_now,
    )

    # Historical clock mode -> ZERO upstream network calls across all live paths!
    hist_quotes = market_svc.get_live_quotes(
        instrument_ids=[101],
        clock_mode="historical",
        as_of_date=date(2026, 12, 10),
    )
    assert hist_quotes.short_circuited is True
    assert hist_quotes.freshness_semantics == "intraday_live_ephemeral"
    assert hist_quotes.items == ()

    hist_micro = market_svc.get_live_microstructure(
        instrument_ids=[101],
        clock_mode="historical",
        as_of_date=date(2026, 12, 10),
    )
    assert hist_micro.short_circuited is True
    assert hist_micro.items == ()

    hist_pulse = pulse_svc.get_live_pulse(
        clock_mode="historical",
        as_of_date=date(2026, 12, 10),
    )
    assert hist_pulse.short_circuited is True
    assert hist_pulse.market_session == "HISTORICAL"

    hist_pre = precheck_svc.run_pre_open_check(
        as_of_date=date(2026, 12, 10),
        items=[
            PreOpenCheckItemInput(
                instrument_id=101, side="buy", planned_order_cny=10_000.0
            )
        ],
        clock_mode="historical",
    )
    assert hist_pre.short_circuited is True
    assert live_spy.calls == []

    # Closed session (16:30 CST) -> ALSO zero network calls!
    closed_pulse_svc = LivePulseQueryService(
        live_store=live_store,
        reference_store=store,
        cst_clock=lambda: closed_now,
    )
    closed_pulse = closed_pulse_svc.get_live_pulse(clock_mode="live")
    assert closed_pulse.short_circuited is True
    assert closed_pulse.market_session == "CLOSED"
    assert live_spy.calls == []

    # Historical bars with as_of_date=2026-12-10 MUST hard-truncate 2026-12-11 bars!
    bars_resp = market_svc.get_intraday_bars(
        IntradayBarsQueryRequest(
            instrument_id=101,
            period="15m",
            adjustment="none",
            as_of_date=date(2026, 12, 10),
            clock_mode="historical",
            overlays=("reference_lines", "vwap"),
        )
    )
    assert bars_resp.freshness_semantics == "intraday_cached_non_pit"
    assert all(b.trade_date <= date(2026, 12, 10) for b in bars_resp.bars)
    if gap_at_0940:
        # A historical view cannot turn two partial bars into a closed 15m price.
        assert not bars_resp.bars
        assert not bars_resp.session_reference_levels
    else:
        assert len(bars_resp.bars) == 1
        assert bars_resp.bars[0].close == pytest.approx(10.1)
        assert len(bars_resp.session_reference_levels) == 1
    assert len(bars_resp.vwap_bands) == len(bars_resp.bars)

    # Volume profile during open session 10:00 -> intraday_live_ephemeral;
    # after close (16:30) -> intraday_cached_non_pit
    vp_live = market_svc.get_volume_profile(
        instrument_id=101,
        trade_date=date(2026, 12, 11),
        num_bins=32,
    )
    assert vp_live.freshness_semantics == "intraday_live_ephemeral"
    assert vp_live.profile.tick_count == 2
    assert vp_live.profile.tick_vwap == pytest.approx(
        (10.20 * 1000 + 10.50 * 3000) / 4000
    )

    closed_market_svc = IntradayMarketQueryService(
        bar_store=bar_store,
        tick_store=tick_store,
        live_store=live_store,
        reference_store=store,
        lake_query=lake_query,
        cst_clock=lambda: closed_now,
    )
    vp_closed = closed_market_svc.get_volume_profile(
        instrument_id=101,
        trade_date=date(2026, 12, 11),
        num_bins=32,
    )
    assert vp_closed.freshness_semantics == "intraday_cached_non_pit"


@pytest.mark.pit
def test_intraday_tca_query_preserves_missing_executed_at_without_imputation(
    tmp_path: Path,
) -> None:
    store, lake_query = _seed_lake_and_store(tmp_path)
    settings = IntradayCacheSettings(cache_dir=tmp_path / "cache" / "intraday")
    bar_store = IntradayBarCacheStore(
        settings=settings,
        primary_source=_SpyBarSource(_sample_5m_bars()),
        cst_clock=lambda: datetime(2026, 12, 11, 16, 0, tzinfo=SHANGHAI),
    )
    tick_store = IntradayTickCacheStore(
        settings=settings,
        source=_SpyTickSource(_sample_ticks()),
        cst_clock=lambda: datetime(2026, 12, 11, 16, 0, tzinfo=SHANGHAI),
    )
    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    acct = AccountDefinition(
        account_id="manual-1",
        kind=AccountKind.MANUAL,
        name="Live Manual",
        opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(acct)

    # Funding + 2 buys on 2026-12-11: one WITH executed_at, one WITHOUT executed_at
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="ev-open-1",
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-12-10",
                settlement_date="2026-12-10",
                recorded_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
                idempotency_key="open-1",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("100000"),
                net_cash=Decimal("100000"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="ev-buy-ts",
                event_type=AccountEventType.BUY,
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                recorded_at=datetime(2026, 12, 11, 2, 10, tzinfo=UTC),
                idempotency_key="buy-with-ts",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                quantity=Decimal("1000"),
                price=Decimal("10.10"),
                gross_amount=Decimal("10100"),
                fees=Decimal("5"),
                net_cash=Decimal("-10105"),
                executed_at="10:02:00",
                risk_1r=Decimal("500"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="ev-buy-nots",
                event_type=AccountEventType.BUY,
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                recorded_at=datetime(
                    2026, 12, 11, 6, 30, tzinfo=UTC
                ),  # MUST NOT BE IMPUTED!
                idempotency_key="buy-no-ts",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                quantity=Decimal("2000"),
                price=Decimal("10.50"),
                gross_amount=Decimal("21000"),
                fees=Decimal("10"),
                net_cash=Decimal("-21010"),
                executed_at=None,
            ),
        )
    )

    tca_svc = IntradayTcaQueryService(
        account_journal=journal,
        bar_store=bar_store,
        tick_store=tick_store,
        reference_store=store,
        lake_query=lake_query,
    )
    view = tca_svc.get_period_tca(
        account_id="manual-1",
        start_date=date(2026, 12, 1),
        end_date=date(2026, 12, 31),
    )
    assert view.freshness_semantics == "intraday_cached_non_pit"
    assert view.report.total_trades == 2
    assert view.report.with_executed_at_count == 1
    assert view.report.missing_executed_at_count == 1
    assert view.report.executed_at_coverage_ratio == pytest.approx(0.5)
    no_ts_row = next(t for t in view.report.trades if not t.has_exact_timestamp)
    assert no_ts_row.executed_at is None
    assert no_ts_row.session_bucket == "missing_timestamp"
    assert no_ts_row.t0_lockin_mae_pct is None
    # Future trade-date controls cannot suppress an earlier visible fill.
    for original, trade in (("ev-buy-ts", "2026-12-14"), ("ev-buy-nots", "2026-12-11")):
        journal.append(
            create_account_event(
                account=acct,
                draft=AccountEventDraft(
                    event_id=f"cancel-{original}",
                    event_type=AccountEventType.REVERSAL,
                    reverses_event_id=original,
                    trade_date=trade,
                    settlement_date=trade,
                    recorded_at=datetime(2026, 12, 14, 4, 0, tzinfo=UTC),
                    idempotency_key=f"undo-{original}",
                    actor="trader",
                    source=AccountEventSource.MANUAL_ENTRY,
                ),
            )
        )
    for as_of, expected in [
        (date(2026, 12, 11), 2),
        (None, 1),
        (date(2026, 12, 14), 0),
    ]:
        historical = tca_svc.get_period_tca(
            account_id="manual-1",
            start_date=date(2026, 12, 1),
            end_date=date(2026, 12, 31) if as_of else date(2026, 12, 11),
            as_of_date=as_of,
        )
        assert historical.report.total_trades == expected
    journal.close()


def test_live_scheduler_evaluators_and_ops_health(tmp_path: Path) -> None:
    store, lake_query = _seed_lake_and_store(tmp_path)
    settings = IntradayCacheSettings(cache_dir=tmp_path / "cache" / "intraday")
    live_spy = _SpyLiveSource()
    live_spy.auctions["000001.SZ"] = LiveAuctionData(
        symbol="000001.SZ",
        trade_date=date(2026, 12, 11),
        pre_close=10.0,
        open_price=10.90,  # ATR ~ 0.40 -> Gap_ATR = 2.25 > 1.5!
        open_volume_shares=300_000.0,
        open_amount_cny=3_270_000.0,
        open_change_rate=0.09,
        series=(),
        scale_normalized=1.0,
        frozen=False,
        fetched_at=datetime(2026, 12, 11, 9, 24, tzinfo=SHANGHAI),
    )
    live_spy.full_quotes["000001.SZ"] = LiveFullQuote(
        symbol="000001.SZ",
        last_price=10.90,
        pre_close=10.0,
        open_price=10.90,
        high_price=10.90,
        low_price=10.90,
        change_rate=0.09,
        volume_shares=300_000.0,
        amount_cny=3_270_000.0,
        inside_dish_shares=0.0,
        outer_disc_shares=300_000.0,
        buy_levels=(OrderBookLevel(10.89, 50_000.0, 544_500.0),),
        sell_levels=(OrderBookLevel(10.90, 50_000.0, 545_000.0),),
        fetched_at=datetime(2026, 12, 11, 9, 24, tzinfo=SHANGHAI),
    )
    live_spy.batch_quotes["000001.SZ"] = LiveBatchQuote(
        symbol="000001.SZ",
        last_price=9.40,  # breaches 9.50 planned_stop!
        pre_close=10.0,
        open_price=9.9,
        high_price=10.0,
        low_price=9.4,
        change_rate=-0.06,
        volume_shares=100_000.0,
        amount_cny=950_000.0,
        inside_dish_shares=60_000.0,
        outer_disc_shares=40_000.0,
        fetched_at=datetime(2026, 12, 11, 10, 15, tzinfo=SHANGHAI),
    )
    live_spy.batch_quotes["510300.SH"] = LiveBatchQuote(
        symbol="510300.SH",
        last_price=4.15,  # breaks above 4.10 planned_entry!
        pre_close=4.02,
        open_price=4.05,
        high_price=4.16,
        low_price=4.04,
        change_rate=0.032,
        volume_shares=500_000.0,
        amount_cny=2_050_000.0,
        inside_dish_shares=200_000.0,
        outer_disc_shares=300_000.0,
        fetched_at=datetime(2026, 12, 11, 10, 15, tzinfo=SHANGHAI),
    )

    live_store = EphemeralLiveStore(settings=settings, source=live_spy)
    sig_pool = SQLitePool(str(tmp_path / "metadata.sqlite"))
    sig_store = SQLiteEodSignalStore(sig_pool)
    sig_store.init_schema()
    sig_store.save_package(
        EodSignalPackage(
            package_id="pkg-1",
            strategy_id="strat-1",
            strategy_version=1,
            strategy_name="Momentum",
            signal_date=date(2026, 12, 10),
            intended_trade_date=date(2026, 12, 11),
            spec_hash="hash-1",
            created_at=datetime(2026, 12, 10, 20, 20, tzinfo=SHANGHAI),
            items=(
                EodSignalItem(
                    signal_id="sig-1",
                    instrument_id=101,
                    ticker="000001.SZ",
                    name="PingAn",
                    direction="buy",
                    target_weight=0.1,
                    score=1.5,
                    rank=1,
                    reference_price=10.0,
                ),
            ),
        )
    )

    anomalies = evaluate_live_preopen_anomalies(
        signal_store=sig_store,
        reference_store=store,
        lake_query=lake_query,
        live_store=live_store,
        trade_date=date(2026, 12, 11),
    )
    assert len(anomalies) == 1
    assert anomalies[0].ticker == "000001.SZ"
    assert anomalies[0].gap_atr is not None
    assert anomalies[0].gap_atr > 1.5

    # Intraday 1R stop breach
    journal = SqliteAccountEventJournal(str(tmp_path / "trading_eval.sqlite"))
    acct = AccountDefinition(
        account_id="manual-eval",
        kind=AccountKind.MANUAL,
        name="Live",
        opened_at=datetime(2026, 1, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(acct)
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="ev-eval-open",
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-12-09",
                settlement_date="2026-12-09",
                recorded_at=datetime(2026, 12, 9, 1, 0, tzinfo=UTC),
                idempotency_key="open",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("100000"),
                net_cash=Decimal("100000"),
            ),
        )
    )
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="ev-eval-buy",
                event_type=AccountEventType.BUY,
                trade_date="2026-12-10",
                settlement_date="2026-12-10",
                recorded_at=datetime(2026, 12, 10, 2, 0, tzinfo=UTC),
                idempotency_key="buy-1",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                quantity=Decimal("1000"),
                price=Decimal("10.00"),
                gross_amount=Decimal("10000"),
                net_cash=Decimal("-10000"),
                planned_stop=Decimal("9.50"),
            ),
        )
    )
    breaches = evaluate_live_intraday_stop_breaches(
        account_journal=journal,
        reference_store=store,
        live_store=live_store,
        trade_date=date(2026, 12, 11),
    )
    assert len(breaches) == 1
    assert breaches[0].ticker == "000001.SZ"
    assert breaches[0].last_price == pytest.approx(9.40)
    assert breaches[0].stop_price == pytest.approx(9.50)

    # Watchlist breakout
    breakouts = evaluate_live_watchlist_breakouts(
        live_store=live_store,
        targets=[
            WatchlistEntryTarget(
                instrument_id=202,
                ticker="510300.SH",
                name="HS300ETF",
                entry_price=4.10,
                direction="above",
            )
        ],
    )
    assert len(breakouts) == 1
    assert breakouts[0].ticker == "510300.SH"

    # Ops prune + health diagnostics
    bar_store = IntradayBarCacheStore(
        settings=settings,
        primary_source=_SpyBarSource(_sample_5m_bars()),
    )
    ops = IntradayOpsQueryService(
        bar_store=bar_store,
        source_health_provider=lambda: (
            IntradaySourceHealthSnapshot(
                provider="eltdx",
                enabled=True,
                status="ready",
                circuit_open=False,
                consecutive_failures=0,
                cooldown_remaining_seconds=0.0,
                connected_clients=1,
                last_latency_ms=42.5,
                last_error=None,
            ),
            IntradaySourceHealthSnapshot(
                provider="tencent_ifzq",
                enabled=True,
                status="standby",
                circuit_open=False,
                consecutive_failures=0,
                cooldown_remaining_seconds=0.0,
                connected_clients=0,
                last_latency_ms=None,
                last_error=None,
            ),
        ),
    )
    from ditto_application.processes.intraday_cache_maintenance import (
        PruneIntradayCacheHandler,
    )

    health = ops.get_health()
    assert health.primary_source.last_latency_ms == pytest.approx(42.5)
    assert health.cache.max_total_bytes == settings.max_total_bytes
    assert not hasattr(ops, "prune_cache")
    prune_handler = PruneIntradayCacheHandler(pruner=bar_store)
    prune = prune_handler.prune_cache(blocking=True)
    assert prune.freshness_semantics == "intraday_cached_non_pit"
    sig_pool.close()
    journal.close()


def test_tca_and_stop_breach_exclude_corrected_then_reversed_event_chain(
    tmp_path: Path,
) -> None:
    """Regression (#8): [E1, C1(CORRECTION->E1), R1(REVERSAL->E1)] leaks zero fills."""
    store, lake_query = _seed_lake_and_store(tmp_path)
    settings = IntradayCacheSettings(cache_dir=tmp_path / "cache" / "intraday")
    live_store = EphemeralLiveStore(
        settings=settings,
        source=_SpyLiveSource(),
        cst_clock=lambda: datetime(2026, 12, 11, 10, 30, tzinfo=SHANGHAI),
    )
    bar_store = IntradayBarCacheStore(
        settings=settings,
        primary_source=_SpyBarSource(_sample_5m_bars()),
        cst_clock=lambda: datetime(2026, 12, 11, 15, 10, tzinfo=SHANGHAI),
    )
    tick_store = IntradayTickCacheStore(
        settings=settings,
        source=_SpyTickSource(_sample_ticks()),
        cst_clock=lambda: datetime(2026, 12, 11, 15, 10, tzinfo=SHANGHAI),
    )
    journal = SqliteAccountEventJournal(str(tmp_path / "trading_c1_rev.sqlite"))
    acct = AccountDefinition(
        account_id="manual-c1-rev",
        kind=AccountKind.MANUAL,
        name="Manual C1 Rev",
        opened_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    journal.create_account(acct)
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="evt-open",
                event_type=AccountEventType.OPENING_CASH,
                trade_date="2026-12-09",
                settlement_date="2026-12-09",
                recorded_at=datetime(2026, 12, 9, 9, 0, tzinfo=UTC),
                idempotency_key="open-c1-rev",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("200000"),
                net_cash=Decimal("200000"),
            ),
        )
    )
    # E0: active 500-share holding without planned_stop (keeps iid=101 in active_ids)
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="evt-e0",
                event_type=AccountEventType.BUY,
                trade_date="2026-12-10",
                settlement_date="2026-12-10",
                recorded_at=datetime(2026, 12, 10, 2, 0, tzinfo=UTC),
                idempotency_key="buy-e0",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                quantity=Decimal("500"),
                price=Decimal("10.00"),
                gross_amount=Decimal("5000"),
                net_cash=Decimal("-5000"),
                planned_stop=None,
            ),
        )
    )
    # E1 on 2026-12-11 -> corrected by C1 (with planned_stop=9.80) -> reversed by R1!
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="evt-e1",
                event_type=AccountEventType.BUY,
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                recorded_at=datetime(2026, 12, 11, 2, 0, tzinfo=UTC),
                idempotency_key="buy-e1",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                quantity=Decimal("1000"),
                price=Decimal("10.00"),
                gross_amount=Decimal("10000"),
                net_cash=Decimal("-10000"),
                planned_stop=Decimal("9.00"),
                executed_at="10:00:00",
            ),
        )
    )
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="evt-c1",
                event_type=AccountEventType.CORRECTION,
                replacement_event_type=AccountEventType.BUY,
                corrects_event_id="evt-e1",
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                recorded_at=datetime(2026, 12, 11, 2, 5, tzinfo=UTC),
                idempotency_key="corr-c1",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(101),
                quantity=Decimal("1000"),
                price=Decimal("10.10"),
                gross_amount=Decimal("10100"),
                net_cash=Decimal("-10100"),
                planned_stop=Decimal("9.80"),
                executed_at="10:00:00",
            ),
        )
    )
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id="evt-r1",
                event_type=AccountEventType.REVERSAL,
                reverses_event_id="evt-e1",
                trade_date="2026-12-11",
                settlement_date="2026-12-11",
                recorded_at=datetime(2026, 12, 11, 2, 10, tzinfo=UTC),
                idempotency_key="rev-r1",
                actor="trader",
                source=AccountEventSource.MANUAL_ENTRY,
            ),
        )
    )

    # 1) TCA over 2026-12-11 MUST report 0 fills (C1 must NOT leak!)
    tca_svc = IntradayTcaQueryService(
        account_journal=journal,
        bar_store=bar_store,
        tick_store=tick_store,
        reference_store=store,
        lake_query=lake_query,
        cst_clock=lambda: datetime(2026, 12, 11, 15, 10, tzinfo=SHANGHAI),
    )
    tca = tca_svc.get_period_tca(
        account_id="manual-c1-rev",
        start_date=date(2026, 12, 11),
        end_date=date(2026, 12, 11),
    )
    assert tca.report.total_trades == 0

    # 2) Live stop-breach evaluator (last_price=9.40 < C1's 9.80) MUST fire 0 alerts!
    breaches = evaluate_live_intraday_stop_breaches(
        account_journal=journal,
        reference_store=store,
        live_store=live_store,
        trade_date=date(2026, 12, 11),
    )
    assert breaches == ()
    journal.close()
