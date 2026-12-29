"""
Integration & PIT tests for Stage S5C:
- D3: 09:20 auction + Wave 4 overnight diff pre-open check (fail-closed pending gate,
  PRE_OPEN(D) PIT visibility zero POST_CLOSE(D) leakage, eltdx -> Tencent fallback,
  near up_limit <= 0.5%, ETF unit_nav premium, 1R stop gap, cross-market jump)
- D4: LotSizeDiagnosticsQueryService for Draft -> Active promotion & signal basket.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from zoneinfo import ZoneInfo

import polars as pl
import pytest
from ditto_application.queries.intraday.precheck_query import (
    PreOpenCheckItemInput,
    PreOpenCheckQueryService,
)
from ditto_application.queries.lot_diagnostics import (
    LotBasketItemInput,
    LotSizeDiagnosticsQueryService,
)
from ditto_data.catalog.lake_catalog_store import (
    DatasetWatermarkRow,
    IngestionRunInput,
    LakeCatalogStore,
)
from ditto_data.errors import SourceFetchError
from ditto_data.intraday_cache import (
    EphemeralLiveStore,
    LiveAuctionData,
    LiveAuctionPoint,
    LiveBatchQuote,
    LiveFullQuote,
    OrderBookLevel,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import get_lake_schema
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaRankingBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.store import (
    EodDataLineageSummary,
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")


class _StubLiveStore:
    """In-memory stub for EphemeralLiveStore supporting fault injection."""

    def __init__(
        self,
        *,
        quotes: dict[str, LiveFullQuote],
        auctions: dict[str, LiveAuctionData],
        fail_quotes: bool = False,
    ) -> None:
        self._quotes = quotes
        self._auctions = auctions
        self._fail_quotes = fail_quotes

    def get_full_quotes(self, symbols: list[str]) -> dict[str, LiveFullQuote]:
        if self._fail_quotes:
            raise SourceFetchError("eltdx timeout", source="eltdx")
        return {s: self._quotes[s] for s in symbols if s in self._quotes}

    def get_suspended_codes(self) -> frozenset[str]:
        return frozenset()

    def get_st_codes(self) -> frozenset[str]:
        return frozenset()

    def get_auction_data(
        self,
        symbol: str,
        *,
        trade_date: date,
        asset_class: str = "stock",
        ref_price: float | None = None,
    ) -> LiveAuctionData | None:
        return self._auctions.get(symbol)


class _StubFallbackQuotes:
    """Stub Tencent fallback quote source when eltdx fails."""

    def __init__(self, quotes: dict[str, LiveFullQuote]) -> None:
        self._quotes = quotes

    def fetch_live_quotes(
        self,
        symbols: Sequence[str],
        *,
        now_cst: datetime | None = None,
    ) -> dict[str, LiveBatchQuote]:
        _ = now_cst
        out: dict[str, LiveBatchQuote] = {}
        for s in symbols:
            q = self._quotes.get(s)
            if q is None:
                continue
            out[s] = LiveBatchQuote(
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


def _setup_s5c_lake(tmp_path: Path):
    state_dir = tmp_path / "state"
    lake_dir = tmp_path / "lake"
    ref_store = ReferenceStore(state_dir)
    cat_store = LakeCatalogStore(state_dir)
    cal_rows = [
        (
            date(2026, 6, 1) + timedelta(days=i),
            (date(2026, 6, 1) + timedelta(days=i)).weekday() < 5,
        )
        for i in range(30)
    ]
    ref_store.upsert_trading_calendar("SSE", cal_rows)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2010, 1, 1),
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=201,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="etf",
                list_date=date(2012, 5, 1),
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=301,
                vendor_code="688981.SH",
                ticker="688981",
                name="中芯国际",
                asset_class="stock",
                exchange="SSE",
                board="star",
                list_date=date(2020, 7, 16),
                price_limit_rate=0.20,
            ),
            InstrumentMasterRow(
                instrument_id=9001,
                vendor_code="NDX.GI",
                ticker="NDX",
                name="纳斯达克100",
                asset_class="index",
                exchange="GLOBAL",
                board="global_index",
                list_date=date(2000, 1, 1),
            ),
        ]
    )
    writer = LakePartitionWriter(lake_root=lake_dir, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_dir)
    lake_query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    return ref_store, cat_store, writer, lake_query


def _write_rows(
    writer: LakePartitionWriter,
    dataset: str,
    rows: list[dict[str, Any]],
    *,
    partition_key: str = "2026",
) -> None:
    schema = get_lake_schema(dataset)
    full_rows: list[dict[str, Any]] = []
    for r in rows:
        base = dict.fromkeys(schema)
        base.update(r)
        full_rows.append(base)
    writer.write_partition(
        dataset,
        pl.DataFrame(full_rows, schema=schema),
        partition_key=partition_key,
        source="tushare",
    )


def _make_quote(sym: str, *, pre_close: float, price: float) -> LiveFullQuote:
    return LiveFullQuote(
        symbol=sym,
        last_price=price,
        pre_close=pre_close,
        open_price=price,
        high_price=price,
        low_price=price,
        change_rate=(price - pre_close) / pre_close if pre_close > 0 else 0.0,
        volume_shares=100_000.0,
        amount_cny=price * 100_000.0,
        inside_dish_shares=50_000.0,
        outer_disc_shares=50_000.0,
        buy_levels=(
            OrderBookLevel(
                price=price,
                volume_shares=50_000.0,
                amount_cny=price * 50_000.0,
            ),
        ),
        sell_levels=(
            OrderBookLevel(
                price=price,
                volume_shares=50_000.0,
                amount_cny=price * 50_000.0,
            ),
        ),
        fetched_at=datetime(2026, 6, 9, 9, 22, tzinfo=_SHANGHAI),
    )


@pytest.mark.pit
@pytest.mark.integration
def test_preopen_wave4_pending_fail_closed_and_ready_pit_diff_with_fallback(
    tmp_path: Path,
) -> None:
    """
    S5C D3 exit gate:
    1. When Wave 4 is not yet ready, returns wave4_status='pending' (never false green)
       while still returning live 09:20 auction/quote verdicts.
    2. When Wave 4 is ready at PRE_OPEN(2026-06-09), sees available_date <= 2026-06-09
       disclosures & 2026-06-08 ETF unit_nav (no 2026-06-10 / POST_CLOSE(D) leakage),
       flags near up_limit (<=0.5%), ETF premium >1.5%, 1R stop gap, and cross-market.
    3. When eltdx fails, Tencent fallback smoothly serves quotes.
    """
    ref_store, cat_store, writer, lake_query = _setup_s5c_lake(tmp_path)
    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()

    # Previous EOD bars on 2026-06-08 (D-1)
    _write_rows(
        writer,
        "eq_bar_daily",
        [
            {
                "instrument_id": 101,
                "trade_date": date(2026, 6, 8),
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "pre_close": 99.0,
                "volume": 1_000_000.0,
                "amount": 100_000_000.0,
                "turnover_rate": 0.01,
                "adj_factor": 1.0,
                "is_suspended": False,
                "is_st": False,
                "up_limit": 110.0,
                "down_limit": 90.0,
            },
            {
                "instrument_id": 301,
                "trade_date": date(2026, 6, 8),
                "open": 50.0,
                "high": 51.0,
                "low": 49.0,
                "close": 50.0,
                "pre_close": 50.0,
                "volume": 1_000_000.0,
                "amount": 50_000_000.0,
                "turnover_rate": 0.01,
                "adj_factor": 1.0,
                "is_suspended": False,
                "is_st": False,
                "up_limit": 60.0,
                "down_limit": 40.0,
            },
        ],
    )
    _write_rows(
        writer,
        "etf_bar_daily",
        [
            {
                "instrument_id": 201,
                "trade_date": date(2026, 6, 8),
                "open": 4.00,
                "high": 4.02,
                "low": 3.98,
                "close": 4.00,
                "pre_close": 4.00,
                "volume": 5_000_000.0,
                "amount": 20_000_000.0,
                "adj_factor": 1.0,
                "is_suspended": False,
            }
        ],
    )

    sig_store.save_package(
        EodSignalPackage(
            package_id="pkg-20260608",
            strategy_id="strat-s5c",
            strategy_version=1,
            strategy_name="S5C 测试策略",
            signal_date=date(2026, 6, 8),
            intended_trade_date=date(2026, 6, 9),
            spec_hash="hash-1",
            created_at=datetime(2026, 6, 8, 20, 20, tzinfo=_SHANGHAI).astimezone(UTC),
            items=(
                EodSignalItem(
                    signal_id="sig-101",
                    instrument_id=101,
                    ticker="600519.SH",
                    name="贵州茅台",
                    target_weight=0.5,
                    score=1.0,
                    rank=1,
                    reference_price=100.0,
                    direction="buy",
                ),
            ),
            data_lineage_summary=EodDataLineageSummary(
                aligned_business_date=date(2026, 6, 8),
                max_lake_generation_id=10,
                referenced_dataset_count=2,
            ),
        )
    )

    # 09:22 live quotes & auction:
    # - 600519.SH (buy): auction 109.60 vs up_limit 110.00 -> dist = 0.36% <= 0.50%!
    # - 510300.SH (buy ETF): auction 4.10 vs unit_nav 4.00 -> +2.50% premium!
    # - 688981.SH (sell holding): auction 46.50 < stop_loss_price 48.00!
    quotes = {
        "600519.SH": _make_quote("600519.SH", pre_close=100.0, price=109.60),
        "510300.SH": _make_quote("510300.SH", pre_close=4.00, price=4.10),
        "688981.SH": _make_quote("688981.SH", pre_close=50.0, price=46.50),
    }
    auctions = {
        "600519.SH": LiveAuctionData(
            symbol="600519.SH",
            trade_date=date(2026, 6, 9),
            pre_close=100.0,
            open_price=109.60,
            open_change_rate=0.096,
            open_volume_shares=200_000.0,
            open_amount_cny=21_920_000.0,
            scale_normalized=True,
            frozen=False,
            fetched_at=datetime(2026, 6, 9, 9, 22, tzinfo=_SHANGHAI),
            series=(
                LiveAuctionPoint(
                    time_label="09:22:00",
                    time_seconds=9 * 3600 + 22 * 60,
                    price=109.60,
                    matched_volume_shares=200_000.0,
                    unmatched_volume_shares=10_000.0,
                    unmatched_direction=1,
                ),
            ),
        )
    }

    preopen_time = datetime(2026, 6, 9, 9, 22, tzinfo=_SHANGHAI)
    live_stub = _StubLiveStore(quotes=quotes, auctions=auctions)
    svc = PreOpenCheckQueryService(
        live_store=cast(EphemeralLiveStore, live_stub),
        reference_store=ref_store,
        lake_query=lake_query,
        fallback_quote_source=_StubFallbackQuotes(quotes),
        catalog_store=cat_store,
        signal_store=sig_store,
        cst_clock=lambda: preopen_time,
    )

    items = (
        PreOpenCheckItemInput(
            instrument_id=101, side="buy", planned_order_cny=50_000.0
        ),
        PreOpenCheckItemInput(
            instrument_id=201, side="buy", planned_order_cny=50_000.0
        ),
        PreOpenCheckItemInput(
            instrument_id=301,
            side="sell",
            planned_order_cny=50_000.0,
            stop_loss_price=48.0,
        ),
    )

    # Phase 1: Wave 4 watermarks NOT ready -> MUST return wave4_status='pending',
    # NEVER blocking live 09:20 quotes!
    res_pending = svc.run_pre_open_check(
        as_of_date=date(2026, 6, 9),
        strategy_id="strat-s5c",
        items=items,
    )
    assert res_pending.wave4_status == "pending"
    assert set(res_pending.wave4_pending_datasets) >= {
        "fin_earnings_events",
        "etf_nav_daily",
    }
    assert len(res_pending.items) == 3
    by_id_p = {it.instrument_id: it for it in res_pending.items}
    assert by_id_p[101].assessment.has_near_up_limit_warning is True
    assert by_id_p[301].assessment.has_gap_below_stop_loss_warning is True

    # Phase 2: Write Wave 4 datasets (including non-standard audit & FUTURE sentinel!)
    _write_rows(
        writer,
        "fin_earnings_events",
        [
            {
                "event_key": "earn-101-overnight",
                "instrument_id": 101,
                "event_type": "forecast",
                "period_end_date": date(2026, 6, 30),
                "ann_date": date(2026, 6, 8),
                "available_date": date(2026, 6, 9),
                "superseded_date": date(9999, 12, 31),
                "is_cancelled": False,
                "event_stage": "initial",
                "update_flag": 0,
                "forecast_type": "首亏",
                "net_profit_yoy_min": -0.45,
            },
            # Non-standard audit opinion disclosed overnight (must trigger minefield!)
            {
                "event_key": "audit-101-qualified",
                "instrument_id": 101,
                "event_type": "audit",
                "period_end_date": date(2025, 12, 31),
                "ann_date": date(2026, 6, 8),
                "available_date": date(2026, 6, 9),
                "superseded_date": date(9999, 12, 31),
                "is_cancelled": False,
                "event_stage": "initial",
                "update_flag": 0,
                "is_audit": True,
                "audit_result": "保留意见",
            },
            # Future sentinel: available_date=2026-06-10 must not leak at PRE_OPEN!
            {
                "event_key": "earn-301-future",
                "instrument_id": 301,
                "event_type": "forecast",
                "period_end_date": date(2026, 6, 30),
                "ann_date": date(2026, 6, 9),
                "available_date": date(2026, 6, 10),
                "superseded_date": date(9999, 12, 31),
                "is_cancelled": False,
                "event_stage": "initial",
                "update_flag": 0,
                "forecast_type": "首亏",
                "net_profit_yoy_min": -0.80,
            },
        ],
        partition_key="all",
    )
    _write_rows(
        writer,
        "corp_insider_trade_events",
        [
            {
                "event_key": "ins-101-dec",
                "instrument_id": 101,
                "ann_date": date(2026, 6, 8),
                "available_date": date(2026, 6, 9),
                "superseded_date": date(9999, 12, 31),
                "is_cancelled": False,
                "event_stage": "plan",
                "holder_name": "控股股东",
                "trade_direction": "decrease",
                "begin_date": date(2026, 6, 15),
                "close_date": date(2026, 9, 15),
                "change_ratio": 0.02,
            }
        ],
        partition_key="all",
    )
    _write_rows(
        writer,
        "corp_share_unlock_events",
        [
            {
                "event_key": key,
                "instrument_id": 101,
                "ann_date": date(2026, 6, ann),
                "available_date": date(2026, 6, available),
                "superseded_date": date.max,
                "is_cancelled": False,
                "unlock_date": date(2026, 6, day),
                "unlock_shares": shares,
                "unlock_share_ratio": ratio,
                "holder_name": holder,
                "share_type": "首发原股东限售股份",
            }
            for key, ann, available, day, shares, ratio, holder in (
                # Equal amounts across dates may represent a renamed holder.
                ("a", 5, 8, 20, 1_000_000.0, 0.05, "甲"),
                ("b", 8, 9, 20, 1_000_000.0, 0.05, "甲更名"),
                # Only one row is new, but the whole active day is the denominator.
                ("c", 5, 8, 21, 400_000.0, 0.02, "乙"),
                ("d", 8, 9, 21, 599_980.0, 0.029999, "丙"),
                ("e", 9, 10, 21, 100_000.0, 0.005, "未来"),
                ("f", 5, 8, 22, 400_000.0, 0.02, "未变"),
            )
        ],
        partition_key="all",
    )
    _write_rows(
        writer,
        "etf_nav_daily",
        [
            {
                "instrument_id": 201,
                "trade_date": date(2026, 6, 8),
                "available_date": date(2026, 6, 9),
                "unit_nav": 4.00,
                "accum_nav": 4.00,
            },
            # Future POST_CLOSE(D) NAV row: available_date = 2026-06-10 MUST NOT leak!
            {
                "instrument_id": 201,
                "trade_date": date(2026, 6, 9),
                "available_date": date(2026, 6, 10),
                "unit_nav": 4.10,
                "accum_nav": 4.10,
            },
        ],
    )
    _write_rows(
        writer,
        "idx_global_bar_daily",
        [
            {
                "instrument_id": 9001,
                "trade_date": date(2026, 6, 5),
                "available_date": date(2026, 6, 8),
                "open": 20000.0,
                "high": 20000.0,
                "low": 20000.0,
                "close": 20000.0,
            },
            {
                "instrument_id": 9001,
                "trade_date": date(2026, 6, 8),
                "available_date": date(2026, 6, 9),
                "open": 19500.0,
                "high": 19600.0,
                "low": 19300.0,
                "close": 19400.0,  # -3.0% overnight plunge!
            },
        ],
    )

    # Phase 2a: BEFORE morning Wave 4 runs for target_date=2026-06-09, even with
    # D-1 rows written by Wave 2/3, wave4_status MUST remain 'pending' (no false green).
    res_before_wave4 = svc.run_pre_open_check(
        as_of_date=date(2026, 6, 9),
        strategy_id="strat-s5c",
        items=items,
    )
    assert res_before_wave4.wave4_status == "pending"
    assert "etf_nav_daily" in res_before_wave4.wave4_pending_datasets
    assert "idx_global_bar_daily" in res_before_wave4.wave4_pending_datasets

    # Phase 2b: Morning 08:45 Wave 4 completes for target_date=2026-06-09.
    for ds in ("etf_nav_daily", "idx_global_bar_daily"):
        cat_store.record_ingestion_run(
            IngestionRunInput(
                wave="wave4",
                dataset_key=ds,
                target_date=date(2026, 6, 9),
                status="success",
                source="tushare",
                rows_fetched=1,
                rows_written=1,
            )
        )

    res_ready = svc.run_pre_open_check(
        as_of_date=date(2026, 6, 9),
        strategy_id="strat-s5c",
        items=items,
    )
    assert res_ready.wave4_status == "ready"
    assert res_ready.signal_package_date == date(2026, 6, 8)
    assert res_ready.signal_package_lake_generation_id == 10
    assert len(res_ready.cross_market_overnight_alerts) == 1
    assert res_ready.cross_market_overnight_alerts[0].ticker == "NDX.GI"
    assert res_ready.cross_market_overnight_alerts[0].change_rate == pytest.approx(
        -0.03
    )

    by_id_r = {it.instrument_id: it for it in res_ready.items}
    # 101 sees overnight forecast, non-standard audit, insider reduction & unlock
    assert {m.category for m in by_id_r[101].overnight_minefields} == {
        "earnings_warning",
        "insider_reduction",
        "share_unlock",
    }
    assert any("保留意见" in m.summary for m in by_id_r[101].overnight_minefields)
    unlocks = [
        m for m in by_id_r[101].overnight_minefields if m.category == "share_unlock"
    ]
    assert [m.available_date for m in unlocks] == [date(2026, 6, 9)] * 2
    assert sorted(m.summary for m in unlocks) == [
        "隔夜新披露解禁 2026-06-20 · 合计占比待核",
        "隔夜新披露解禁 2026-06-21 · 合计占比 4.9999%",
    ]
    # 301 future sentinel (available_date=2026-06-10) MUST NOT leak!
    assert by_id_r[301].overnight_minefields == ()
    # 201 ETF uses D-1 unit_nav=4.00 (NOT future 4.10) -> +2.5% premium warning!
    assert by_id_r[201].assessment.etf_nav_premium_rate == pytest.approx(0.025)
    assert by_id_r[201].assessment.has_etf_nav_premium_warning is True

    # Phase 3: eltdx fails -> Tencent fallback seamlessly supplies quotes!
    svc_fallback = PreOpenCheckQueryService(
        live_store=cast(
            EphemeralLiveStore,
            _StubLiveStore(quotes={}, auctions={}, fail_quotes=True),
        ),
        reference_store=ref_store,
        lake_query=lake_query,
        fallback_quote_source=_StubFallbackQuotes(quotes),
        catalog_store=cat_store,
        signal_store=sig_store,
        cst_clock=lambda: preopen_time,
    )
    res_fb = svc_fallback.run_pre_open_check(
        as_of_date=date(2026, 6, 9),
        strategy_id="strat-s5c",
        items=items,
    )
    assert res_fb.wave4_status == "ready"
    assert len(res_fb.items) == 3
    assert res_fb.items[0].last_price == pytest.approx(109.60)
    assert isinstance(cat_store.list_watermarks()[0], DatasetWatermarkRow)


@pytest.mark.integration
def test_lot_size_diagnostics_service_promotion_and_real_account_nav(
    tmp_path: Path,
) -> None:
    """LotSizeDiagnosticsQueryService resolves real Manual NAV & signal package."""
    ref_store, _cat_store, writer, lake_query = _setup_s5c_lake(tmp_path)
    _write_rows(
        writer,
        "eq_bar_daily",
        [
            {
                "instrument_id": 101,
                "trade_date": date(2026, 6, 8),
                "open": 1800.0,
                "high": 1800.0,
                "low": 1800.0,
                "close": 1800.0,
                "pre_close": 1800.0,
                "volume": 100_000.0,
                "amount": 180_000_000.0,
                "adj_factor": 1.0,
                "is_suspended": False,
                "is_st": False,
            },
            {
                "instrument_id": 301,
                "trade_date": date(2026, 6, 8),
                "open": 150.0,
                "high": 150.0,
                "low": 150.0,
                "close": 150.0,
                "pre_close": 150.0,
                "volume": 100_000.0,
                "amount": 15_000_000.0,
                "adj_factor": 1.0,
                "is_suspended": False,
                "is_st": False,
            },
        ],
    )

    ws_pool = SQLitePool(str(tmp_path / "workstation.sqlite"))
    ws_client = SQLiteClient(ws_pool)
    journal = SqliteAccountEventJournal(ws_client)
    strat_store = SQLiteStrategySpecStore(ws_pool)
    strat_store.init_schema()
    sig_store = SQLiteEodSignalStore(ws_pool)
    sig_store.init_schema()

    acct = AccountDefinition(
        account_id="manual-small",
        kind=AccountKind.MANUAL,
        name="10万小账户",
        opened_at=datetime(2026, 6, 1, 0, 0, tzinfo=UTC),
    )
    journal.create_account(acct)
    journal.append(
        create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_type=AccountEventType.OPENING_CASH,
                event_id="ev-open-small",
                trade_date="2026-06-01",
                settlement_date="2026-06-01",
                recorded_at=datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
                idempotency_key="open-small",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                gross_amount=Decimal("100000.00"),
            ),
        )
    )

    now = datetime(2026, 6, 8, 12, 0, tzinfo=UTC)
    spec = StrategySpec(
        strategy_id="strat-high-px",
        version=1,
        name="高价股策略",
        universe=UniverseMaskBlock(),
        alpha=AlphaRankingBlock(
            composite_expression="close / ref(close, 20) - 1",
            top_k=2,
        ),
        allocation=AllocationRebalanceBlock(max_single_weight=0.25),
        created_at=now,
        updated_at=now,
    )
    strat_store.save(spec)

    svc = LotSizeDiagnosticsQueryService(
        reference_store=ref_store,
        lake_query=lake_query,
        account_journal=journal,
        strategy_store=strat_store,
        signal_store=sig_store,
    )
    view = svc.diagnose_strategy_promotion(
        strategy_id="strat-high-px",
        as_of_date=date(2026, 6, 8),
        account_id="manual-small",
    )
    assert view.diagnostics.account_nav_cny == pytest.approx(100_000.0)
    # 600519.SH (100*1800=180k > 25k) and 688981.SH (200*150=30k > 25k)
    assert view.diagnostics.excluded_over_cap_count == 2
    assert view.diagnostics.is_adjustment_recommended is True

    # Board-filtered Draft (allowed_boards=('STAR',)) samples ONLY STAR instruments
    star_spec = StrategySpec(
        strategy_id="strat-star-only",
        version=1,
        name="科创板策略",
        universe=UniverseMaskBlock(allowed_boards=("STAR",)),
        alpha=AlphaRankingBlock(
            composite_expression="close / ref(close, 20) - 1",
            top_k=2,
        ),
        allocation=AllocationRebalanceBlock(max_single_weight=0.25),
        created_at=now,
        updated_at=now,
    )
    strat_store.save(star_spec)
    star_view = svc.diagnose_strategy_promotion(
        strategy_id="strat-star-only",
        as_of_date=date(2026, 6, 8),
        account_id="manual-small",
    )
    assert [it.instrument_id for it in star_view.diagnostics.items] == [301]
    assert star_view.diagnostics.excluded_over_cap_count == 1

    # Convertible bond (10+10) raw close resolution via cb_bar_daily
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=401,
                vendor_code="113050.SH",
                ticker="113050",
                name="南银转债",
                asset_class="cb",
                exchange="SSE",
                board="cb",
                list_date=date(2021, 7, 1),
            )
        ]
    )
    _write_rows(
        writer,
        "cb_bar_daily",
        [
            {
                "instrument_id": 401,
                "trade_date": date(2026, 6, 8),
                "open": 120.0,
                "high": 121.0,
                "low": 119.0,
                "close": 120.0,
                "pre_close": 119.5,
                "volume": 100_000.0,
                "amount": 12_000_000.0,
            }
        ],
    )
    cb_res = svc.diagnose_basket(
        as_of_date=date(2026, 6, 8),
        account_nav_cny=100_000.0,
        max_single_weight=0.50,
        items=(LotBasketItemInput(instrument_id=401, target_weight=0.50, price=None),),
    )
    assert cb_res.items[0].price == pytest.approx(120.0)
    assert cb_res.items[0].realized_qty == 410
    assert cb_res.items[0].min_buy_qty == 10
    assert cb_res.items[0].buy_step_qty == 10
    assert cb_res.excluded_over_cap_count == 0

    basket_res = svc.diagnose_basket(
        as_of_date=date(2026, 6, 8),
        account_id="ALL_MANUAL",
        max_single_weight=0.25,
        items=(LotBasketItemInput(instrument_id=301, target_weight=0.20),),
    )
    assert basket_res.account_nav_cny == pytest.approx(100_000.0)
    assert basket_res.excluded_over_cap_count == 1
    assert isinstance(EphemeralLiveStore, type)
