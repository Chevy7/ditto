"""ASGI HTTP tests for the 8 intraday endpoints, data-health, and executed_at."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.commands.account_ledger import (
    CreateAccountHandler,
    ManualAccountCommandHandler,
)
from ditto_application.config.backup_spec import (
    ditto_backup_layout,
)
from ditto_application.processes.intraday_cache_maintenance import (
    PruneIntradayCacheHandler,
)
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_application.queries.intraday import (
    IntradayMarketQueryService,
    IntradayOpsQueryService,
    IntradaySourceHealthSnapshot,
    IntradayTcaQueryService,
    LakeAdjFactorReader,
    LivePulseQueryService,
    PreOpenCheckQueryService,
)
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_apps.openapi_contract import create_openapi_app
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config.intraday_cache import IntradayCacheSettings
from ditto_data.errors import SourceFetchError
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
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
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupService,
)
from fastapi.testclient import TestClient

SHANGHAI = ZoneInfo("Asia/Shanghai")


class _StubBarSource:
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
            raise SourceFetchError("eltdx offline", source="eltdx")
        cutoff = now_cst or datetime(2026, 12, 11, 15, 0, tzinfo=SHANGHAI)
        closed = self.frame.filter(pl.col("bar_end") <= cutoff)
        live = self.frame.filter(pl.col("bar_end") > cutoff)
        return IntradayBarFetchResult(
            closed_bars=closed,
            in_progress_bar=live if live.height > 0 else None,
            source="eltdx",
            fetched_at=cutoff,
        )


class _StubTickSource:
    def __init__(self, ticks: pl.DataFrame) -> None:
        self.ticks = ticks
        self.calls: list[tuple[str, date | None]] = []

    def fetch_history_ticks(
        self,
        symbol: str,
        trade_date: date,
        *,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> IntradayTickFetchResult:
        del asset_class, ref_price
        self.calls.append((symbol, trade_date))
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
        del asset_class, ref_price
        self.calls.append((symbol, None))
        return IntradayTickFetchResult(
            ticks=self.ticks,
            scale_normalized=1.0,
            source="eltdx",
            fetched_at=datetime(2026, 12, 11, 10, 30, tzinfo=SHANGHAI),
        )


class _StubLiveSource:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.now = datetime(2026, 12, 11, 9, 25, tzinfo=SHANGHAI)

    def fetch_batch_quotes(self, symbols: Sequence[str]) -> dict[str, LiveBatchQuote]:
        self.calls.append(f"batch:{','.join(symbols)}")
        out: dict[str, LiveBatchQuote] = {}
        for sym in symbols:
            out[sym] = LiveBatchQuote(
                symbol=sym,
                last_price=10.20,
                pre_close=10.00,
                open_price=10.10,
                high_price=10.30,
                low_price=10.05,
                change_rate=0.02,
                volume_shares=250_000.0,
                amount_cny=2_550_000.0,
                inside_dish_shares=100_000.0,
                outer_disc_shares=150_000.0,
                fetched_at=self.now,
            )
        return out

    def fetch_full_quotes(self, symbols: Sequence[str]) -> dict[str, LiveFullQuote]:
        self.calls.append(f"full:{','.join(symbols)}")
        out: dict[str, LiveFullQuote] = {}
        for sym in symbols:
            out[sym] = LiveFullQuote(
                symbol=sym,
                last_price=10.12,
                pre_close=10.00,
                open_price=10.10,
                high_price=10.15,
                low_price=10.05,
                change_rate=0.012,
                volume_shares=200_000.0,
                amount_cny=2_024_000.0,
                inside_dish_shares=90_000.0,
                outer_disc_shares=110_000.0,
                buy_levels=(
                    OrderBookLevel(10.10, 1000.0, 10_100.0),
                    OrderBookLevel(10.09, 1000.0, 10_090.0),
                ),
                sell_levels=(
                    OrderBookLevel(10.14, 1000.0, 10_140.0),
                    OrderBookLevel(10.15, 1000.0, 10_150.0),
                ),
                fetched_at=self.now,
            )
        return out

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
        return LiveAuctionData(
            symbol=symbol,
            trade_date=trade_date or date(2026, 12, 11),
            pre_close=10.00,
            open_price=10.10,
            open_volume_shares=100_000.0,
            open_amount_cny=1_010_000.0,
            open_change_rate=0.01,
            series=(
                LiveAuctionPoint(
                    "09:20:00", 9 * 3600 + 20 * 60, 10.05, 50_000.0, 5_000.0, 1
                ),
                LiveAuctionPoint(
                    "09:24:30", 9 * 3600 + 24 * 60 + 30, 10.10, 100_000.0, 8_000.0, 1
                ),
            ),
            scale_normalized=1.0,
            frozen=False,
            fetched_at=self.now,
        )

    def fetch_market_stat(self) -> LiveMarketStat:
        self.calls.append("market_stat")
        return LiveMarketStat(
            up_count=3100,
            down_count=1700,
            neutral_count=200,
            suspended_count=30,
            total_count=5030,
            total_amount_cny=880_000_000_000.0,
            total_volume_shares=72_000_000_000.0,
            total_market_cap_cny=82_000_000_000_000.0,
            limit_up_count=75,
            limit_down_count=6,
            fetched_at=self.now,
        )

    def fetch_volume_comparison(self, symbol: str) -> LiveVolumeComparison:
        self.calls.append(f"volcmp:{symbol}")
        return LiveVolumeComparison(
            symbol=symbol,
            points=(LiveVolumeComparisonPoint(0, "09:35", 100_000.0, 180_000.0),),
            fetched_at=self.now,
        )

    def fetch_suspended_codes(self) -> frozenset[str]:
        self.calls.append("suspended")
        return frozenset()

    def fetch_st_codes(self) -> frozenset[str]:
        self.calls.append("st")
        return frozenset()


def _build_test_harness(
    tmp_path: Path,
    *,
    now_cst: datetime = datetime(2026, 12, 11, 10, 30, tzinfo=SHANGHAI),
    fail_bars: bool = False,
) -> tuple[TestClient, _StubLiveSource, _StubBarSource, SqliteAccountEventJournal]:
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    ref_store.upsert_instruments(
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
        ]
    )
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 12, 10), True),
            (date(2026, 12, 11), True),
            (date(2026, 12, 12), False),
        ],
    )
    writer = LakePartitionWriter(lake_root=state_root / "lake", catalog_store=cat_store)
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 101,
                    "trade_date": date(2026, 12, 10),
                    "open": 9.9,
                    "high": 10.2,
                    "low": 9.8,
                    "close": 10.0,
                    "pre_close": 9.9,
                    "volume": 2_000_000.0,
                    "amount": 20_000_000.0,
                    "adj_factor": 1.0,
                    "up_limit": 10.89,
                    "down_limit": 8.91,
                    "limit_rule": "10%",
                    "is_suspended": False,
                    "adj_status": "OK",
                },
                {
                    "instrument_id": 101,
                    "trade_date": date(2026, 12, 11),
                    "open": 10.1,
                    "high": 10.5,
                    "low": 10.0,
                    "close": 10.4,
                    "pre_close": 10.0,
                    "volume": 2_500_000.0,
                    "amount": 25_750_000.0,
                    "adj_factor": 1.0,
                    "up_limit": 11.00,
                    "down_limit": 9.00,
                    "limit_rule": "10%",
                    "is_suspended": False,
                    "adj_status": "OK",
                },
            ]
        ),
        partition_key="2026",
        source="tushare",
    )
    reader = LakePartitionReader(state_root / "lake")
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    bars_df = pl.DataFrame(
        [
            {
                "bar_end": datetime(2026, 12, 10, 9, 35, tzinfo=SHANGHAI),
                "trade_date": date(2026, 12, 10),
                "open": 9.7,
                "high": 9.9,
                "low": 9.6,
                "close": 9.8,
                "volume": 10_000.0,
                "amount": 98_000.0,
            },
            {
                "bar_end": datetime(2026, 12, 10, 9, 40, tzinfo=SHANGHAI),
                "trade_date": date(2026, 12, 10),
                "open": 9.8,
                "high": 10.3,
                "low": 9.8,
                "close": 9.9,
                "volume": 20_000.0,
                "amount": 198_000.0,
            },
            {
                "bar_end": datetime(2026, 12, 10, 9, 45, tzinfo=SHANGHAI),
                "trade_date": date(2026, 12, 10),
                "open": 9.9,
                "high": 10.2,
                "low": 9.8,
                "close": 10.0,
                "volume": 50_000.0,
                "amount": 500_000.0,
            },
            {
                # A terminal atom without 09:50 and 09:55 is not a full bar.
                "bar_end": datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI),
                "trade_date": date(2026, 12, 10),
                "open": 10.0,
                "high": 10.6,
                "low": 10.0,
                "close": 10.5,
                "volume": 30_000.0,
                "amount": 315_000.0,
            },
            {
                "bar_end": datetime(2026, 12, 11, 9, 45, tzinfo=SHANGHAI),
                "trade_date": date(2026, 12, 11),
                "open": 10.1,
                "high": 10.3,
                "low": 10.0,
                "close": 10.2,
                "volume": 60_000.0,
                "amount": 612_000.0,
            },
            {
                "bar_end": datetime(2026, 12, 11, 10, 15, tzinfo=SHANGHAI),
                "trade_date": date(2026, 12, 11),
                "open": 10.2,
                "high": 10.5,
                "low": 9.95,
                "close": 10.4,
                "volume": 70_000.0,
                "amount": 728_000.0,
            },
        ],
        schema=BARS_5M_SCHEMA,
    )
    ticks_df = pl.DataFrame(
        [
            {
                "trade_date": date(2026, 12, 10),
                "time_label": "09:35",
                "time_minutes": 9 * 60 + 35,
                "price": 10.00,
                "volume": 2000.0,
                "amount": 20_000.0,
                "side": "buy",
                "order_count": 4,
            },
            {
                "trade_date": date(2026, 12, 10),
                "time_label": "10:10",
                "time_minutes": 10 * 60 + 10,
                "price": 10.20,
                "volume": 3000.0,
                "amount": 30_600.0,
                "side": "sell",
                "order_count": 6,
            },
            {
                "trade_date": date(2026, 12, 11),
                "time_label": "10:00",
                "time_minutes": 10 * 60,
                "price": 10.30,
                "volume": 4000.0,
                "amount": 41_200.0,
                "side": "buy",
                "order_count": 8,
            },
        ],
        schema=TICKS_SCHEMA,
    )

    cache_settings = IntradayCacheSettings(cache_dir=tmp_path / "cache" / "intraday")
    bar_spy = _StubBarSource(bars_df, fail=fail_bars)
    tick_spy = _StubTickSource(ticks_df)
    live_spy = _StubLiveSource()

    bar_store = IntradayBarCacheStore(
        settings=cache_settings,
        primary_source=bar_spy,
        adj_factor_reader=LakeAdjFactorReader(lake_query, ref_store),
        cst_clock=lambda: now_cst,
    )
    tick_store = IntradayTickCacheStore(
        settings=cache_settings,
        source=tick_spy,
        cst_clock=lambda: now_cst,
    )
    live_store = EphemeralLiveStore(
        settings=cache_settings,
        source=live_spy,
        cst_clock=lambda: now_cst,
    )

    journal = SqliteAccountEventJournal(str(tmp_path / "trading.sqlite"))
    now_utc = now_cst.astimezone(UTC)

    market_svc = IntradayMarketQueryService(
        bar_store=bar_store,
        tick_store=tick_store,
        live_store=live_store,
        reference_store=ref_store,
        lake_query=lake_query,
        cst_clock=lambda: now_cst,
    )
    tca_svc = IntradayTcaQueryService(
        account_journal=journal,
        bar_store=bar_store,
        tick_store=tick_store,
        reference_store=ref_store,
        lake_query=lake_query,
        cst_clock=lambda: now_cst,
    )
    precheck_svc = PreOpenCheckQueryService(
        live_store=live_store,
        reference_store=ref_store,
        lake_query=lake_query,
        cst_clock=lambda: now_cst,
    )
    pulse_svc = LivePulseQueryService(
        live_store=live_store,
        reference_store=ref_store,
        cst_clock=lambda: now_cst,
    )
    ops_svc = IntradayOpsQueryService(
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
                last_latency_ms=38.4,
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
        cst_clock=lambda: now_cst,
    )
    prune_handler = PruneIntradayCacheHandler(
        pruner=bar_store,
        cst_clock=lambda: now_cst,
    )
    data_health_svc = SystemDataHealthQueryService(
        reference_store=ref_store,
        catalog_store=cat_store,
        fallback_guard=FuyaoEmergencyFallbackGuard(state_root=state_root),
        backup_service=WorkstationBackupService(ditto_backup_layout(state_root)),
    )
    create_acct_handler = CreateAccountHandler(journal=journal)
    manual_cmd_handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: now_utc,
    )
    ledger_query = AccountLedgerQuery(journal=journal)

    class _OverrideProvider(Provider):
        scope = Scope.APP

        @provide
        def provide_market(self) -> IntradayMarketQueryService:
            return market_svc

        @provide
        def provide_tca(self) -> IntradayTcaQueryService:
            return tca_svc

        @provide
        def provide_precheck(self) -> PreOpenCheckQueryService:
            return precheck_svc

        @provide
        def provide_pulse(self) -> LivePulseQueryService:
            return pulse_svc

        @provide
        def provide_ops(self) -> IntradayOpsQueryService:
            return ops_svc

        @provide
        def provide_optional_ops(self) -> IntradayOpsQueryService | None:
            return ops_svc

        @provide
        def provide_prune_handler(self) -> PruneIntradayCacheHandler:
            return prune_handler

        @provide
        def provide_data_health(self) -> SystemDataHealthQueryService:
            return data_health_svc

        @provide
        def provide_backup(self) -> WorkstationBackupService:
            return WorkstationBackupService(ditto_backup_layout(state_root))

        @provide
        def provide_create_acct(self) -> CreateAccountHandler:
            return create_acct_handler

        @provide
        def provide_manual_cmd(self) -> ManualAccountCommandHandler:
            return manual_cmd_handler

        @provide
        def provide_ledger_query(self) -> AccountLedgerQuery:
            return ledger_query

    app = create_openapi_app(include_debug=False)
    container = make_async_container(_OverrideProvider())
    setup_dishka(container=container, app=app)
    return TestClient(app), live_spy, bar_spy, journal


@pytest.mark.integration
def test_openapi_declares_all_eight_intraday_operations_and_maturity() -> None:
    schema = create_openapi_app(include_debug=False).openapi()
    paths = schema["paths"]

    expected = [
        (
            "/api/v1/markets/live/quotes",
            "post",
            "markets_query_live_quotes",
            "initial-focus",
        ),
        (
            "/api/v1/instruments/{instrument_id}/intraday/bars",
            "get",
            "instruments_get_intraday_bars",
            "initial-focus",
        ),
        (
            "/api/v1/instruments/{instrument_id}/intraday/volume-profile",
            "get",
            "instruments_get_intraday_volume_profile",
            "initial-focus",
        ),
        (
            "/api/v1/markets/live/microstructure",
            "post",
            "markets_query_live_microstructure",
            "initial-focus",
        ),
        (
            "/api/v1/portfolio/reviews/intraday-tca",
            "get",
            "portfolio_reviews_get_intraday_tca",
            "initial-focus",
        ),
        (
            "/api/v1/portfolio/signals/pre-open-check",
            "post",
            "portfolio_signals_pre_open_check",
            "initial-focus",
        ),
        ("/api/v1/today/live-pulse", "get", "today_get_live_pulse", "initial-focus"),
        (
            "/api/v1/system/actions/prune-intraday-cache",
            "post",
            "system_action_prune_intraday_cache",
            "infrastructure",
        ),
    ]
    for path, method, op_id, maturity in expected:
        assert path in paths, f"missing OpenAPI path {path}"
        op = paths[path][method]
        assert op["operationId"] == op_id
        assert op["x-ditto-maturity"] == maturity


@pytest.mark.integration
def test_historical_short_circuit_and_market_intraday_endpoints(
    tmp_path: Path,
) -> None:
    client, live_spy, _bar_spy, journal = _build_test_harness(tmp_path)
    try:
        # 1. Historical mode short-circuits ALL live endpoints with ZERO network calls!
        r_hq = client.post(
            "/api/v1/markets/live/quotes",
            json={
                "instrument_ids": [101],
                "clock_mode": "historical",
                "as_of_date": "2026-12-10",
            },
        )
        assert r_hq.status_code == 200, r_hq.text
        assert r_hq.json()["read_semantics"] != "pit_asof"
        assert r_hq.json()["data"]["short_circuited"] is True
        assert r_hq.json()["data"]["freshness_semantics"] == "intraday_live_ephemeral"

        r_hm = client.post(
            "/api/v1/markets/live/microstructure",
            json={
                "instrument_ids": [101],
                "clock_mode": "historical",
                "as_of_date": "2026-12-10",
            },
        )
        assert r_hm.status_code == 200
        assert r_hm.json()["data"]["short_circuited"] is True

        r_hp = client.get(
            "/api/v1/today/live-pulse",
            params={"clock_mode": "historical", "as_of_date": "2026-12-10"},
        )
        assert r_hp.status_code == 200
        assert r_hp.json()["data"]["short_circuited"] is True
        assert r_hp.json()["data"]["market_session"] == "HISTORICAL"

        r_hpre = client.post(
            "/api/v1/portfolio/signals/pre-open-check",
            json={
                "as_of_date": "2026-12-10",
                "clock_mode": "historical",
                "items": [
                    {"instrument_id": 101, "side": "buy", "planned_order_cny": 10000.0}
                ],
            },
        )
        assert r_hpre.status_code == 200
        assert r_hpre.json()["data"]["short_circuited"] is True
        assert live_spy.calls == []  # ZERO upstream network calls!

        # 2. Live quotes (success + >120 validation)
        r_lq = client.post(
            "/api/v1/markets/live/quotes",
            json={"instrument_ids": [101], "clock_mode": "live"},
        )
        assert r_lq.status_code == 200, r_lq.text
        lq_data = r_lq.json()["data"]
        assert lq_data["short_circuited"] is False
        assert lq_data["freshness_semantics"] == "intraday_live_ephemeral"
        assert lq_data["items"][0]["ticker"] == "000001.SZ"

        r_lq_over = client.post(
            "/api/v1/markets/live/quotes",
            json={"instrument_ids": list(range(1, 122))},
        )
        assert r_lq_over.status_code == 422

        # 3. Intraday bars (historical hard truncation + overlays)
        r_bars = client.get(
            "/api/v1/instruments/101/intraday/bars",
            params={
                "period": "15m",
                "adjustment": "none",
                "as_of_date": "2026-12-10",
                "clock_mode": "historical",
                "overlays": ["reference_lines", "vwap", "structure_events"],
            },
        )
        assert r_bars.status_code == 200, r_bars.text
        bars_data = r_bars.json()["data"]
        assert bars_data["freshness_semantics"] == "intraday_cached_non_pit"
        assert len(bars_data["bars"]) == 1
        assert bars_data["bars"][0] == {
            "trade_date": "2026-12-10",
            "bar_end": "2026-12-10T09:45:00+08:00",
            "open": 9.7,
            "high": 10.3,
            "low": 9.6,
            "close": 10.0,
            "volume": 80_000.0,
            "amount": 796_000.0,
            "is_complete": True,
        }
        assert len(bars_data["vwap_bands"]) == 1
        before_open = client.get(
            "/api/v1/instruments/101/intraday/bars",
            params={
                "period": "15m",
                "adjustment": "none",
                "as_of_date": "2026-12-10",
                "clock_mode": "historical",
                "phase": "PRE_OPEN",
                "overlays": ["vwap"],
            },
        )
        assert before_open.status_code == 200
        assert before_open.json()["data"]["bars"] == []
        assert before_open.json()["data"]["vwap_bands"] == []

        # 4. Volume profile (32-bin 70% VPOC + future trade_date rejected)
        r_vp = client.get(
            "/api/v1/instruments/101/intraday/volume-profile",
            params={"trade_date": "2026-12-10", "num_bins": 32},
        )
        assert r_vp.status_code == 200, r_vp.text
        vp_data = r_vp.json()["data"]
        assert vp_data["freshness_semantics"] == "intraday_cached_non_pit"
        assert vp_data["profile"]["num_bins"] == 32
        assert vp_data["profile"]["tick_vwap"] == pytest.approx(10.12)

        r_vp_future = client.get(
            "/api/v1/instruments/101/intraday/volume-profile",
            params={
                "trade_date": "2026-12-11",
                "as_of_date": "2026-12-10",
            },
        )
        assert r_vp_future.status_code == 422
    finally:
        journal.close()


@pytest.mark.integration
def test_microstructure_precheck_pulse_and_system_ops_endpoints(
    tmp_path: Path,
) -> None:
    client, _live_spy, _bar_spy, journal = _build_test_harness(tmp_path)
    try:
        # 5. Live microstructure (<=30 + spread/OBI_5/liquidity warning)
        r_micro = client.post(
            "/api/v1/markets/live/microstructure",
            json={
                "instrument_ids": [101],
                "planned_order_cny_by_id": {"101": 15000.0},
                "clock_mode": "live",
            },
        )
        assert r_micro.status_code == 200, r_micro.text
        micro_data = r_micro.json()["data"]
        assert micro_data["freshness_semantics"] == "intraday_live_ephemeral"
        assert micro_data["items"][0]["liquidity_warning"] is True
        assert micro_data["items"][0]["spread_bps"] > 30.0

        r_micro_over = client.post(
            "/api/v1/markets/live/microstructure",
            json={"instrument_ids": list(range(1, 32))},
        )
        assert r_micro_over.status_code == 422

        # 6. Pre-open check (<=50 + 4-level traffic light)
        r_pre = client.post(
            "/api/v1/portfolio/signals/pre-open-check",
            json={
                "as_of_date": "2026-12-11",
                "clock_mode": "live",
                "items": [
                    {"instrument_id": 101, "side": "buy", "planned_order_cny": 10000.0}
                ],
            },
        )
        assert r_pre.status_code == 200, r_pre.text
        pre_data = r_pre.json()["data"]
        assert pre_data["freshness_semantics"] == "intraday_live_ephemeral"
        assert pre_data["items"][0]["verdict"] == "tight_liquidity"

        r_pre_over = client.post(
            "/api/v1/portfolio/signals/pre-open-check",
            json={
                "as_of_date": "2026-12-11",
                "items": [{"instrument_id": i, "side": "buy"} for i in range(1, 52)],
            },
        )
        assert r_pre_over.status_code == 422

        # 7. Live pulse
        r_pulse = client.get("/api/v1/today/live-pulse", params={"clock_mode": "live"})
        assert r_pulse.status_code == 200, r_pulse.text
        pulse_data = r_pulse.json()["data"]
        assert pulse_data["freshness_semantics"] == "intraday_live_ephemeral"
        assert pulse_data["short_circuited"] is False
        assert pulse_data["up_count"] == 3100

        # 8. System prune + data-health intraday diagnostics
        r_prune = client.post(
            "/api/v1/system/actions/prune-intraday-cache",
            json={"blocking": True},
        )
        assert r_prune.status_code == 200, r_prune.text
        assert (
            r_prune.json()["data"]["freshness_semantics"] == "intraday_cached_non_pit"
        )

        r_health = client.get("/api/v1/system/data-health")
        assert r_health.status_code == 200, r_health.text
        intraday_health = r_health.json()["data"]["intraday"]
        assert intraday_health is not None
        assert intraday_health["primary_source"]["provider"] == "eltdx"
        assert intraday_health["primary_source"]["last_latency_ms"] == pytest.approx(
            38.4
        )
        assert intraday_health["primary_source"]["circuit_open"] is False
        assert intraday_health["cache"]["max_total_bytes"] == 512 * 1024 * 1024
    finally:
        journal.close()


@pytest.mark.integration
@pytest.mark.pit
def test_manual_ledger_executed_at_api_and_intraday_tca_endpoint(
    tmp_path: Path,
) -> None:
    client, _live_spy, _bar_spy, journal = _build_test_harness(tmp_path)
    try:
        # Manual ledger executed_at API + future-time guard + Intraday TCA
        r_acct = client.post(
            "/api/v1/portfolio/accounts",
            json={
                "account_id": "manual-api-1",
                "name": "Live API Manual",
                "opened_at": "2026-01-01T00:00:00Z",
                "currency": "CNY",
            },
        )
        assert r_acct.status_code == 201, r_acct.text

        r_fund = client.post(
            "/api/v1/portfolio/accounts/manual-api-1/events",
            headers={"Idempotency-Key": "fund-1"},
            json={
                "event_type": "opening_cash",
                "trade_date": "2026-12-10",
                "settlement_date": "2026-12-10",
                "actor": "trader",
                "gross_amount": "100000",
                "net_cash": "100000",
            },
        )
        assert r_fund.status_code == 201, r_fund.text

        # Historical day buy WITH executed_at -> 201 and echoed back
        r_buy_ts = client.post(
            "/api/v1/portfolio/accounts/manual-api-1/events",
            headers={"Idempotency-Key": "buy-ts-1"},
            json={
                "event_type": "buy",
                "trade_date": "2026-12-10",
                "settlement_date": "2026-12-10",
                "actor": "trader",
                "instrument_id": 101,
                "quantity": "1000",
                "price": "10.00",
                "gross_amount": "10000",
                "fees": "5",
                "executed_at": "09:35:00",
            },
        )
        assert r_buy_ts.status_code == 201, r_buy_ts.text
        assert r_buy_ts.json()["data"]["event"]["executed_at"] == "09:35:00"

        # Historical day buy WITHOUT executed_at -> 201 and null
        r_buy_nots = client.post(
            "/api/v1/portfolio/accounts/manual-api-1/events",
            headers={"Idempotency-Key": "buy-nots-1"},
            json={
                "event_type": "buy",
                "trade_date": "2026-12-10",
                "settlement_date": "2026-12-10",
                "actor": "trader",
                "instrument_id": 101,
                "quantity": "1000",
                "price": "10.10",
                "gross_amount": "10100",
                "fees": "5",
            },
        )
        assert r_buy_nots.status_code == 201, r_buy_nots.text
        assert r_buy_nots.json()["data"]["event"]["executed_at"] is None

        # Same-day (2026-12-11, clock=10:30) future executed_at 14:00:00 -> HTTP 422!
        r_future = client.post(
            "/api/v1/portfolio/accounts/manual-api-1/events",
            headers={"Idempotency-Key": "buy-future-1"},
            json={
                "event_type": "buy",
                "trade_date": "2026-12-11",
                "settlement_date": "2026-12-11",
                "actor": "trader",
                "instrument_id": 101,
                "quantity": "100",
                "price": "10.20",
                "gross_amount": "1020",
                "fees": "1",
                "executed_at": "14:00:00",
            },
        )
        assert r_future.status_code == 422

        # Ledger read echoes executed_at
        r_ledger = client.get(
            "/api/v1/portfolio/accounts/manual-api-1/ledger",
            params={"as_of_date": "2026-12-11"},
        )
        assert r_ledger.status_code == 200
        exec_times = [e["executed_at"] for e in r_ledger.json()["data"]["events"]]
        assert "09:35:00" in exec_times

        # GET /api/v1/portfolio/reviews/intraday-tca
        r_tca = client.get(
            "/api/v1/portfolio/reviews/intraday-tca",
            params={
                "account_id": "manual-api-1",
                "start_date": "2026-12-01",
                "end_date": "2026-12-31",
            },
        )
        assert r_tca.status_code == 200, r_tca.text
        tca_data = r_tca.json()["data"]
        assert tca_data["freshness_semantics"] == "intraday_cached_non_pit"
        assert tca_data["total_trades"] == 2
        assert tca_data["with_executed_at_count"] == 1
        assert tca_data["missing_executed_at_count"] == 1
        assert tca_data["insufficient_sample_warning"] is True
        assert len(tca_data["time_buckets"]) == 5
        assert "VWAP" in tca_data["orthogonality_note"]
        # Both trades took place yesterday but were first recorded at 10:30 today.
        for phase, expected in (("PRE_OPEN", 0), ("POST_CLOSE", 2)):
            historical = client.get(
                "/api/v1/portfolio/reviews/intraday-tca",
                params={
                    "account_id": "manual-api-1",
                    "start_date": "2026-12-01",
                    "end_date": "2026-12-31",
                    "as_of_date": "2026-12-11",
                    "phase": phase,
                },
            )
            assert historical.status_code == 200, historical.text
            assert historical.json()["data"]["total_trades"] == expected
            # The historical ledger is cutoff-bound. Intraday bars are a non-PIT cache.
            assert historical.json()["read_semantics"] == "latest_available"
            assert (
                historical.json()["data"]["freshness_semantics"]
                == "intraday_cached_non_pit"
            )
    finally:
        journal.close()


@pytest.mark.integration
def test_closed_session_zero_network_and_degraded_bars_fallback(tmp_path: Path) -> None:
    closed_client, live_spy, _bar_spy, journal = _build_test_harness(
        tmp_path,
        now_cst=datetime(2026, 12, 11, 16, 15, tzinfo=SHANGHAI),
        fail_bars=True,
    )
    try:
        r_q = closed_client.post(
            "/api/v1/markets/live/quotes",
            json={"instrument_ids": [101], "clock_mode": "live"},
        )
        assert r_q.status_code == 200
        assert r_q.json()["data"]["short_circuited"] is True
        assert r_q.json()["data"]["market_session"] == "CLOSED"

        r_p = closed_client.get(
            "/api/v1/today/live-pulse", params={"clock_mode": "live"}
        )
        assert r_p.status_code == 200
        assert r_p.json()["data"]["short_circuited"] is True
        assert live_spy.calls == []

        r_b = closed_client.get(
            "/api/v1/instruments/101/intraday/bars",
            params={"period": "5m", "adjustment": "none"},
        )
        assert r_b.status_code == 200
        b_data = r_b.json()["data"]
        assert b_data["fallback_to_daily"] is True
        assert b_data["freshness_semantics"] == "degraded_daily_fallback"
        assert b_data["degraded_reason"] is not None
    finally:
        journal.close()
