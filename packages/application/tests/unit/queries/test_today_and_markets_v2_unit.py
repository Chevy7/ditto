"""Unit & PIT future-sentinel tests for Today v2, Markets v2, and Risk Profile."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import polars as pl
import pytest
from ditto_application.exceptions import AppConflictError, AppQueryError
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
)
from ditto_application.queries.markets import MarketsQueryFacade
from ditto_application.queries.today_summary import (
    TodayStrategyDeps,
    TodaySummaryQueryService,
)
from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_features.market_context.etf_rotation import compute_etf_rotation_item_metrics
from ditto_kernel.etf_taxonomy import CANONICAL_ETF_ASSET_CLASSES
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)


class _InMemoryAccountJournal:
    """Minimal deterministic AccountEventJournalPort for unit tests."""

    def __init__(self) -> None:
        self._accounts: dict[str, AccountDefinition] = {}
        self._events: dict[str, list[AccountEvent]] = {}

    def create_account(self, account: AccountDefinition) -> AccountDefinition:
        self._accounts.setdefault(account.account_id, account)
        self._events.setdefault(account.account_id, [])
        return self._accounts[account.account_id]

    def get_account(self, account_id: str) -> AccountDefinition | None:
        return self._accounts.get(account_id)

    def list_accounts(self) -> tuple[AccountDefinition, ...]:
        return tuple(self._accounts[k] for k in sorted(self._accounts))

    def append(self, event: AccountEvent) -> AccountEvent:
        self._events.setdefault(event.account_id, []).append(event)
        return event

    def append_manual_if_revision(
        self, events: tuple[AccountEvent, ...], *, expected_ledger_hash: str
    ) -> None:
        raise AssertionError("read-only journal cannot post manual events")

    def append_if_revision(
        self,
        event: AccountEvent,
        *,
        expected_ledger_hash: str,
    ) -> AccountEvent:
        del expected_ledger_hash
        return self.append(event)

    def get_event(self, account_id: str, event_id: str) -> AccountEvent | None:
        for ev in self._events.get(account_id, ()):
            if ev.event_id == event_id:
                return ev
        return None

    def find_by_idempotency_key(
        self,
        account_id: str,
        idempotency_key: str,
    ) -> AccountEvent | None:
        for ev in self._events.get(account_id, ()):
            if ev.idempotency_key == idempotency_key:
                return ev
        return None

    def list_events(self, account_id: str) -> tuple[AccountEvent, ...]:
        return tuple(self._events.get(account_id, ()))


def _build_lake(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeCatalogStore, LakePartitionWriter, LakeQueryService]:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    query_svc = LakeQueryService(cache=cache, reference_store=ref_store)
    return ref_store, cat_store, writer, query_svc


def _seed_weekdays_calendar(
    store: ReferenceStore,
    start: date,
    end: date,
) -> list[date]:
    days: list[tuple[date, bool]] = []
    open_days: list[date] = []
    curr = start
    while curr <= end:
        is_open = curr.weekday() < 5
        days.append((curr, is_open))
        if is_open:
            open_days.append(curr)
        curr += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    return open_days


def _seed_390_account_journal() -> _InMemoryAccountJournal:
    journal = _InMemoryAccountJournal()
    account = AccountDefinition(
        account_id="manual-main",
        kind=AccountKind.MANUAL,
        name="主力手工账户",
        currency="CNY",
        opened_at=datetime(2026, 6, 1, tzinfo=UTC),
    )
    journal.create_account(account)

    def _ev(
        event_id: str,
        event_type: AccountEventType,
        trade_date: str,
        *,
        instrument_id: InstrumentId | None = None,
        quantity: Decimal = Decimal("0"),
        price: Decimal = Decimal("0"),
        gross_amount: Decimal = Decimal("0"),
        fees: Decimal = Decimal("0"),
        tax: Decimal = Decimal("0"),
        net_cash: Decimal | None = None,
    ) -> AccountEvent:
        return create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_id=event_id,
                event_type=event_type,
                trade_date=trade_date,
                settlement_date=trade_date,
                recorded_at=datetime(2026, 6, 2, 16, 0, tzinfo=UTC),
                idempotency_key=f"k-{event_id}",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=instrument_id,
                quantity=quantity,
                price=price,
                gross_amount=gross_amount,
                fees=fees,
                tax=tax,
                net_cash=net_cash,
            ),
        )

    inst_a = InstrumentId(100001)
    inst_b = InstrumentId(100002)
    for ev in (
        _ev(
            "e1",
            AccountEventType.OPENING_CASH,
            "2026-06-01",
            gross_amount=Decimal("10000.00"),
            net_cash=Decimal("10000.00"),
        ),
        _ev(
            "e2",
            AccountEventType.OPENING_POSITION,
            "2026-06-01",
            instrument_id=inst_a,
            quantity=Decimal("100"),
            price=Decimal("10.00"),
            gross_amount=Decimal("1000.00"),
            net_cash=Decimal("0.00"),
        ),
        _ev(
            "e3",
            AccountEventType.OPENING_POSITION,
            "2026-06-01",
            instrument_id=inst_b,
            quantity=Decimal("100"),
            price=Decimal("20.00"),
            gross_amount=Decimal("2000.00"),
            net_cash=Decimal("0.00"),
        ),
        _ev(
            "e4",
            AccountEventType.DEPOSIT,
            "2026-06-02",
            gross_amount=Decimal("1000.00"),
            net_cash=Decimal("1000.00"),
        ),
        _ev(
            "e5",
            AccountEventType.SELL,
            "2026-06-02",
            instrument_id=inst_a,
            quantity=Decimal("50"),
            price=Decimal("13.00"),
            gross_amount=Decimal("650.00"),
            fees=Decimal("6.00"),
            tax=Decimal("4.00"),
            net_cash=Decimal("640.00"),
        ),
    ):
        journal.append(ev)
    return journal


def _eq_row(
    iid: int,
    td: date,
    _ts_code: str,
    close: float,
    pre_close: float,
    *,
    amount: float = 1_000_000.0,
    volume: float = 100_000.0,
    is_suspended: bool = False,
    is_st: bool = False,
    is_limit_up: bool = False,
    is_limit_down: bool = False,
    adj_status: str = "OK",
) -> dict[str, object]:
    del is_st, is_limit_up, is_limit_down
    return {
        "instrument_id": iid,
        "trade_date": td,
        "open": pre_close,
        "high": max(close, pre_close),
        "low": min(close, pre_close),
        "close": close,
        "pre_close": pre_close,
        "volume": volume,
        "amount": amount,
        "adj_factor": 1.0,
        "up_limit": pre_close * 1.1,
        "down_limit": pre_close * 0.9,
        "limit_rule": "10pct",
        "is_suspended": is_suspended,
        "adj_status": adj_status,
    }


@pytest.mark.unit
def test_empty_lake_returns_data_available_false_without_date_today(
    tmp_path: Path,
) -> None:
    """All v2 query services fail closed to data_available=False on empty lake."""
    store, cat_store, _writer, lake_query = _build_lake(tmp_path)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=100001,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
            )
        ]
    )

    today_svc = TodaySummaryQueryService(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    summary = today_svc.get_summary()
    assert summary.clock is None
    assert summary.data_available is False
    assert summary.market_breadth.valid_count == 0
    assert summary.account_pnl is None

    markets_svc = MarketsQueryFacade(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    empty_overview = markets_svc.get_macro_overview()
    assert empty_overview.clock is None
    assert not empty_overview.data_available
    assert not empty_overview.price_points
    macro = markets_svc.get_macro_quadrants()
    assert macro.clock is None
    assert macro.data_available is False
    heatmap = markets_svc.get_industry_heatmap()
    assert heatmap.clock is None
    assert heatmap.data_available is False
    etf_rot = markets_svc.get_etf_rotation()
    assert etf_rot.clock is None
    assert etf_rot.data_available is False
    assert tuple(g.asset_class_group for g in etf_rot.groups) == (
        CANONICAL_ETF_ASSET_CLASSES
    )

    risk_svc = InstrumentRiskProfileQueryService(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    profile = risk_svc.get_risk_profile(100001)
    assert profile.clock is None
    assert profile.data_available is False

    with pytest.raises(AppQueryError):
        risk_svc.get_risk_profile(999999)


def _seed_today_summary_lake(
    store: ReferenceStore,
    writer: LakePartitionWriter,
    d1: date,
    d2: date,
    d3: date,
) -> None:
    _seed_weekdays_calendar(store, date(2026, 5, 25), date(2026, 6, 12))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=100001,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
            ),
            InstrumentMasterRow(
                instrument_id=100002,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
            ),
            InstrumentMasterRow(
                instrument_id=100003,
                vendor_code="000002.SZ",
                ticker="000002",
                name="万科A",
                asset_class="stock",
                exchange="SZSE",
            ),
            InstrumentMasterRow(
                instrument_id=100004,
                vendor_code="920627.BJ",
                ticker="920627",
                name="北交样例",
                asset_class="stock",
                exchange="BSE",
            ),
            InstrumentMasterRow(
                instrument_id=300001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
            ),
            InstrumentMasterRow(
                instrument_id=300002,
                vendor_code="000905.SH",
                ticker="000905",
                name="中证500",
                asset_class="index",
                exchange="SSE",
            ),
            InstrumentMasterRow(
                instrument_id=300003,
                vendor_code="000852.SH",
                ticker="000852",
                name="中证1000",
                asset_class="index",
                exchange="SSE",
            ),
            InstrumentMasterRow(
                instrument_id=300004,
                vendor_code="399006.SZ",
                ticker="399006",
                name="创业板指",
                asset_class="index",
                exchange="SZSE",
            ),
            InstrumentMasterRow(
                instrument_id=400001,
                vendor_code="CN_BOND_YIELD_10Y",
                ticker="CN_BOND_YIELD_10Y",
                name="中国10Y国债",
                asset_class="rate",
                exchange="CGB",
            ),
            InstrumentMasterRow(
                instrument_id=400002,
                vendor_code="DGS10",
                ticker="DGS10",
                name="美国10Y国债",
                asset_class="rate",
                exchange="FRED",
            ),
        ]
    )

    eq_rows = [
        _eq_row(100001, d1, "000001.SZ", 10.0, 9.8, amount=2e8),
        _eq_row(100002, d1, "600519.SH", 20.0, 20.0, amount=3e8),
        # Day 2: A +30%, B +5%, C -2%, D suspended + quarantined
        _eq_row(100001, d2, "000001.SZ", 13.0, 10.0, amount=5e8, is_limit_up=True),
        _eq_row(100002, d2, "600519.SH", 21.0, 20.0, amount=4e8),
        _eq_row(100003, d2, "000002.SZ", 9.8, 10.0, amount=1e8),
        _eq_row(
            100004,
            d2,
            "920627.BJ",
            15.0,
            15.0,
            amount=0.0,
            volume=0.0,
            is_suspended=True,
            adj_status="SUSPECT_JUMP",
        ),
        # Future sentinel on d3 with extreme price & turnover
        _eq_row(100001, d3, "000001.SZ", 99.0, 13.0, amount=9.9e11),
    ]
    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2026")
    writer.write_partition(
        "eq_limit_hit_daily",
        pl.DataFrame(
            {
                "instrument_id": [100001, 100003, 100001],
                "trade_date": [d2, d2, d3],
                "limit_type": ["U", "D", "U"],
                "limit_turnover_amount": [1e7, 1e7, 1e7],
                "open_times": [0, 0, 0],
                "limit_times": [1, 1, 2],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001, 300002, 300003, 300004, 300001],
                "trade_date": [d2, d2, d2, d2, d3],
                "open": [3500.0, 5200.0, 5600.0, 1900.0, 9999.0],
                "high": [3550.0, 5250.0, 5650.0, 1950.0, 9999.0],
                "low": [3480.0, 5180.0, 5580.0, 1890.0, 9999.0],
                "close": [3535.0, 5226.0, 5656.0, 1938.0, 9999.0],
                "pre_close": [3500.0, 5200.0, 5600.0, 1900.0, 3535.0],
                "volume": [1e8, 1e8, 1e8, 1e8, 9e9],
                "amount": [2.5e11, 1.5e11, 2.0e11, 1.8e11, 9e12],
                "change_rate": [0.01, 0.005, 0.01, 0.02, 1.82],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400001, 400001, 400001],
                "trade_date": [d1, d2, d3],
                "yield_rate": [0.02, 0.02, 0.99],
            }
        ),
    )
    writer.write_partition(
        "rate_us_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400002, 400002],
                "trade_date": [d1, d2],
                "available_date": [d2, d3],
                "yield_rate": [0.0425, 99.0],
            }
        ),
    )
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_FED_BALANCE_SHEET",
                    "US_TREASURY_TGA",
                    "US_FED_ON_RRP",
                ],
                "series_id": ["WALCL", "WTREGEN", "RRPONTSYD"],
                "obs_date": [d1, d1, d1],
                "available_date": [d2, d2, d2],
                "realtime_start": [d1, d1, d1],
                "value": [7_200_000.0, 700_000.0, 300.0],
                "is_pit_revised": [False] * 3,
                "frequency": ["weekly", "weekly", "daily"],
                "unit": ["百万美元", "百万美元", "十亿美元"],
            }
        ),
    )
    writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001, 300001],
                "trade_date": [d1, d2],
                "available_date": [d2, d3],
                "total_market_cap": [5e13, 9e13],
                "float_market_cap": [3e13, 9e13],
                "pe": [12.0, 99.0],
                "pe_ttm": [12.5, 99.0],
                "pb": [1.3, 9.9],
                "turnover_rate": [0.01, 0.99],
            }
        ),
        partition_key="2026",
    )


def _assert_390_pnl_reconciliation(pnl: object) -> None:
    from ditto_application.queries.today_summary import TodayAccountPnlView

    assert isinstance(pnl, TodayAccountPnlView)
    assert pnl.account_id == "manual-main"
    assert pnl.prev_as_of == "2026-06-01"
    assert pnl.as_of == "2026-06-02"
    assert pnl.prev_equity == Decimal("13000.00")
    assert pnl.curr_equity == Decimal("14390.00")
    assert pnl.equity_change == Decimal("1390.00")
    assert pnl.gross_holding_pnl == Decimal("400.00")
    assert pnl.fees_and_taxes == Decimal("-10.00")
    assert pnl.daily_holding_pnl_after_fees == Decimal("390.00")
    assert pnl.net_external_flow == Decimal("1000.00")
    assert pnl.reconciles is True
    assert pnl.valuation_complete is True
    by_id = {c.instrument_id: c for c in pnl.contributions}
    assert by_id[100001].sold_contribution == Decimal("150.00")
    assert by_id[100001].held_contribution == Decimal("150.00")
    assert by_id[100001].pre_fee_pnl == Decimal("300.00")
    assert by_id[100002].pre_fee_pnl == Decimal("100.00")


@pytest.mark.unit
@pytest.mark.pit
def test_today_summary_390_reconciliation_macro_alerts_and_pit_sentinel(
    tmp_path: Path,
) -> None:
    """Verify Today v2 +390 vs +1,390 reconciliation, breadth, macro, and PIT."""
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)
    _seed_today_summary_lake(store, writer, d1, d2, d3)

    journal = _seed_390_account_journal()
    svc = TodaySummaryQueryService(
        lake_query=lake_query,
        reference_store=store,
        catalog_store=cat_store,
        account_journal=journal,
    )

    # At POST_CLOSE(d2), d3 sentinels and d2 US close must not leak.
    summary = svc.get_summary(
        clock=QueryClock.post_close(d2),
        watchlist_ids=[100001, 100004],
    )
    assert summary.data_available is True
    assert summary.clock == QueryClock.post_close(d2)

    assert summary.market_breadth.trade_date == d2
    assert summary.market_breadth.up_count == 2
    assert summary.market_breadth.down_count == 1
    assert summary.market_breadth.flat_count == 0
    assert summary.market_breadth.valid_count == 3
    assert summary.market_breadth.up_ratio == pytest.approx(2 / 3)
    assert summary.market_breadth.total_turnover_cny == pytest.approx(1.0e9)
    assert summary.market_breadth.limit_up_count == 1
    assert summary.market_breadth.limit_down_count == 1
    assert len(summary.market_breadth.core_indices) == 4
    assert summary.market_breadth.core_indices[0].close == pytest.approx(3535.0)

    _assert_390_pnl_reconciliation(summary.account_pnl)

    pulse = summary.macro_pulse
    assert pulse.cn_10y_yield == pytest.approx(0.02)
    assert pulse.us_10y_yield == pytest.approx(0.0425)
    assert pulse.cn_us_10y_spread == pytest.approx(0.02 - 0.0425)
    assert pulse.fed_net_liquidity_bn_usd == pytest.approx(6200.0)
    assert pulse.csi300_pe_ttm == pytest.approx(12.5)
    assert pulse.csi300_erp == pytest.approx(0.08 - 0.02)

    alert_map = {a.instrument_id: a for a in summary.watchlist_alerts}
    assert "LARGE_MOVE_UP" in alert_map[100001].alert_flags
    assert "LIMIT_UP" in alert_map[100001].alert_flags
    assert "ADJ_QUARANTINED" in alert_map[100004].alert_flags
    assert "SUSPENDED" in alert_map[100004].alert_flags

    pre_d3 = svc.get_summary(clock=QueryClock.pre_open(d3))
    assert pre_d3.market_breadth.trade_date == d2
    assert pre_d3.macro_pulse.us_10y_yield == pytest.approx(0.99)


@pytest.mark.unit
@pytest.mark.pit
def test_markets_macro_quadrants_unit_normalization_and_alfred_vintages(
    tmp_path: Path,
) -> None:
    """Verify Q1-Q4 math, Fed liquidity unit normalization, and ALFRED PIT vintages."""
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    _seed_weekdays_calendar(store, date(2026, 4, 1), date(2026, 7, 10))

    d1, d2, d3, d4 = (
        date(2026, 6, 1),
        date(2026, 6, 2),
        date(2026, 6, 3),
        date(2026, 6, 4),
    )
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                300001, "000300.SH", "000300", "沪深300", "index", "SSE"
            ),
            InstrumentMasterRow(
                300002, "000905.SH", "000905", "中证500", "index", "SSE"
            ),
            InstrumentMasterRow(
                300003, "000852.SH", "000852", "中证1000", "index", "SSE"
            ),
            InstrumentMasterRow(310001, "IXIC", "IXIC", "纳斯达克", "index", "NASDAQ"),
            InstrumentMasterRow(
                400001,
                "CN_BOND_YIELD_10Y",
                "CN_BOND_YIELD_10Y",
                "中国10Y",
                "rate",
                "CGB",
            ),
            InstrumentMasterRow(400002, "DGS10", "DGS10", "美国10Y", "rate", "FRED"),
            InstrumentMasterRow(500001, "USDCNY", "USDCNY", "美元人民币", "fx", "FX"),
            InstrumentMasterRow(
                600001, "XAUUSD", "XAUUSD", "黄金现货", "commodity", "SGE"
            ),
            InstrumentMasterRow(
                700001, "IM.CFX", "IM", "中证1000期指", "futures", "CFFEX"
            ),
            InstrumentMasterRow(
                700002, "IC.CFX", "IC", "中证500期指", "futures", "CFFEX"
            ),
            InstrumentMasterRow(
                700003, "IF.CFX", "IF", "沪深300期指", "futures", "CFFEX"
            ),
            InstrumentMasterRow(
                700004, "IH.CFX", "IH", "上证50期指", "futures", "CFFEX"
            ),
        ]
    )
    writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001] * 4,
                "trade_date": [d1, d2, d3, d4],
                "available_date": [d2, d3, d4, date(2026, 6, 5)],
                "total_market_cap": [5e13, 5e13, 5e13, 5e13],
                "float_market_cap": [3e13, 3e13, 3e13, 3e13],
                "pe": [12.0, 11.0, 10.0, 5.0],
                # Earnings yield: 0.08, 0.09, 0.10, and future 0.20
                "pe_ttm": [12.5, 11.1111111111, 10.0, 5.0],
                "pb": [1.3, 1.3, 1.3, 1.3],
                "turnover_rate": [0.01, 0.01, 0.01, 0.01],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400001] * 4,
                "trade_date": [d1, d2, d3, d4],
                "yield_rate": [0.02, 0.02, 0.02, 0.01],
            }
        ),
    )
    writer.write_partition(
        "rate_us_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400002],
                "trade_date": [d1],
                "available_date": [d2],
                "yield_rate": [0.045],
            }
        ),
    )
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_FED_BALANCE_SHEET",
                    "US_TREASURY_TGA",
                    "US_FED_ON_RRP",
                    "US_TIPS_REAL_YIELD_10Y",
                    # ALFRED revised: initial May 1, rev June 2, sentinel June 5
                    "US_PAYEMS",
                    "US_PAYEMS",
                    "US_PAYEMS",
                ],
                "series_id": [
                    "WALCL",
                    "WTREGEN",
                    "RRPONTSYD",
                    "DFII10",
                    "PAYEMS",
                    "PAYEMS",
                    "PAYEMS",
                ],
                "obs_date": [
                    d1,
                    d1,
                    d1,
                    d1,
                    date(2026, 4, 1),
                    date(2026, 4, 1),
                    date(2026, 4, 1),
                ],
                "available_date": [
                    d2,
                    d2,
                    d2,
                    d2,
                    date(2026, 5, 4),
                    d3,
                    date(2026, 6, 8),
                ],
                "realtime_start": [
                    d1,
                    d1,
                    d1,
                    d1,
                    date(2026, 5, 1),
                    d2,
                    date(2026, 6, 5),
                ],
                "value": [
                    7_500_000.0,
                    800_000.0,
                    200.0,
                    2.10,
                    158_000.0,
                    158_250.0,
                    999_999.0,
                ],
                "is_pit_revised": [False, False, False, False, True, True, True],
                "frequency": [
                    "weekly",
                    "weekly",
                    "daily",
                    "daily",
                    "monthly",
                    "monthly",
                    "monthly",
                ],
                "unit": [
                    "百万美元",
                    "百万美元",
                    "十亿美元",
                    "%",
                    "千人",
                    "千人",
                    "千人",
                ],
            }
        ),
    )
    writer.write_partition(
        "fx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [500001],
                "trade_date": [d1],
                "available_date": [d2],
                "close": [7.22],
                "change_rate": [0.001],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "commodity_spot_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [600001],
                "trade_date": [d1],
                "available_date": [d2],
                "close": [2350.0],
                "change_rate": [0.005],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_global_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [310001, 310001],
                "trade_date": [d2, d3],
                "available_date": [d3, d4],
                "open": [17000.0, 990000.0],
                "high": [17100.0, 999999.0],
                "low": [16900.0, 989999.0],
                "close": [17050.0, 999999.0],
                "pre_close": [17000.0, 17050.0],
                "change_rate": [0.003, 0.9],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001, 300002, 300003],
                "trade_date": [d3, d3, d3],
                "open": [3500.0, 5200.0, 5600.0],
                "high": [3520.0, 5220.0, 5620.0],
                "low": [3490.0, 5190.0, 5590.0],
                "close": [3510.0, 5210.0, 5610.0],
                "pre_close": [3500.0, 5200.0, 5600.0],
                "volume": [1e8, 1e8, 1e8],
                "amount": [3e11, 2e11, 5e11],
                "change_rate": [0.003, 0.002, 0.002],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "fut_index_basis_daily",
        pl.DataFrame(
            {
                "instrument_id": [700001, 700002, 700003, 700004, 700001],
                "trade_date": [d3, d3, d3, d3, d4],
                "dominant_contract": [
                    "IM2606.CFX",
                    "IC2606.CFX",
                    "IF2606.CFX",
                    "IH2606.CFX",
                    "IM2606.CFX",
                ],
                "futures_close": [5580.0, 5190.0, 3505.0, 2405.0, 9999.0],
                "futures_settle": [5580.0, 5190.0, 3505.0, 2405.0, 9999.0],
                "spot_close": [5610.0, 5210.0, 3510.0, 2400.0, 5610.0],
                "basis": [-30.0, -20.0, -5.0, 5.0, 999.0],
                "basis_rate": [-0.0053, -0.0038, -0.0014, 0.0021, 0.99],
                "annualized_basis_rate": [-0.08, -0.05, -0.02, 0.03, 9.99],
                "volume": [1e5] * 5,
                "open_interest": [2e5] * 5,
            }
        ),
    )

    svc = MarketsQueryFacade(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    quad = svc.get_macro_quadrants(clock=QueryClock.post_close(d3), lookback_years=10)
    overview = svc.get_macro_overview(
        clock=QueryClock.post_close(d3), lookback_years=10
    )
    assert overview.clock == quad.clock
    assert overview.lake_generation_id == quad.lake_generation_id
    assert not overview.q1_erp_bands.points
    assert (
        overview.q1_erp_bands.current_percentile_rank
        == quad.q1_erp_bands.current_percentile_rank
    )
    assert overview.q1_erp_bands.p20 == quad.q1_erp_bands.p20
    assert overview.q1_erp_bands.p80 == quad.q1_erp_bands.p80
    assert overview.q1_erp_bands.effective_obs_count == 2
    assert overview.q1_erp_bands.cn_yield == quad.q1_erp_bands.cn_yield
    assert [
        (p.obs_date, p.gold_close, p.nasdaq_close) for p in overview.price_points
    ] == [(d1, 2350.0, None), (d2, None, 17050.0)]
    assert quad.data_available is True
    assert quad.lake_generation_id == lake_query.latest_generation_id()
    # The rate table has D3, but D2 is the most recent visible PE date.
    assert quad.q1_erp_bands.cn_yield_date == d2
    assert quad.q1_erp_bands.cn_yield is not None
    assert quad.q1_erp_bands.cn_yield.source == "rate_cn_yield_daily"
    assert quad.q1_erp_bands.cn_yield.status == "ready"

    # Q1: index_valuation follows next_pre_open_trade_date (T1.8):
    # at POST_CLOSE(d3), d1 and d2 are visible while d3/d4 are excluded!
    assert len(quad.q1_erp_bands.points) == 2
    assert quad.q1_erp_bands.latest_erp == pytest.approx(0.07)
    assert quad.q1_erp_bands.p50 == pytest.approx(0.065)
    assert quad.q1_erp_bands.current_percentile_rank == pytest.approx(1.0)

    # Q2: CN 2.0% - US 4.5% = -2.5% (-0.025), USDCNY = 7.22
    assert quad.q2_cn_us_spread.latest_spread == pytest.approx(-0.025)
    assert quad.q2_cn_us_spread.latest_usdcny == pytest.approx(7.22)

    # Q3: Fed Net Liquidity = 7500 - 800 - 200 = 6500 bn USD, DFII10 = 0.021
    q3 = quad.q3_fed_liquidity
    assert q3.latest_fed_net_liquidity_bn_usd == pytest.approx(6500.0)
    assert q3.latest_real_yield_10y == pytest.approx(0.021)
    assert q3.latest_gold_close == pytest.approx(2350.0)
    assert q3.latest_nasdaq_close == pytest.approx(17050.0)
    # Prices aligned solely through macro dates are not market observations.
    # These two series have no joint trading observation. D3 publishes on D4.
    quotes = {p.obs_date: (p.gold_close, p.nasdaq_close) for p in q3.points}
    assert quotes[d1] == (2350.0, None)
    assert quotes[d2] == (None, 17050.0)
    assert all(price != 999999.0 for _, price in quotes.values())

    # Q4: Futures basis excludes d4; small-cap turnover share = 5e11 / 10e11 = 0.5
    q4 = quad.q4_futures_sentiment
    assert len(q4.latest_basis) == 4
    im_basis = next(b for b in q4.latest_basis if b.product == "IM")
    assert im_basis.annualized_basis_rate == pytest.approx(-0.08)
    assert q4.latest_small_cap_turnover_share == pytest.approx(0.5)

    # ALFRED vintage: June 2 revision (+250) visible; June 5 future hidden
    assert len(q4.alfred_vintages) == 1
    vint = q4.alfred_vintages[0]
    assert vint.indicator_code == "US_PAYEMS"
    assert vint.realtime_start == d2
    assert vint.previous_realtime_start == date(2026, 5, 1)
    assert vint.revision_delta == pytest.approx(250.0)


@pytest.mark.unit
@pytest.mark.pit
def test_industry_overview_keeps_full_denominators_and_ties_at_24(
    tmp_path: Path,
) -> None:
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    day = date(2026, 6, 2)
    _seed_weekdays_calendar(store, date(2026, 6, 1), day)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                i, f"{600000 + i}.SH", str(600000 + i), f"股票{i}", "stock", "SSE"
            )
            for i in range(1, 29)
        ]
    )
    # 27 classified, 26 with quotes, one rising, 24 unchanged. 28 is unclassified.
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            [
                {
                    "taxonomy": "sw_pit",
                    "instrument_id": i,
                    "l1_code": f"{801000 + i}.SI",
                    "raw_effective_from": date(2020, 1, 1),
                    "effective_from": date(2020, 1, 1),
                    "effective_to": date.max,
                    "available_date": date(2020, 1, 1),
                }
                for i in range(1, 28)
            ]
        ),
    )
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                _eq_row(
                    i,
                    day,
                    f"{600000 + i}.SH",
                    {1: 11.0, 26: 9.0}.get(i, 10.0),
                    10.0,
                    amount=i * 1e6,
                )
                for i in range(1, 29)
                if i != 27
            ]
        ),
        partition_key="2026",
    )
    svc = MarketsQueryFacade(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    clock = QueryClock.post_close(day)
    with patch.object(
        svc, "_build_heatmap_constituent", wraps=svc._build_heatmap_constituent
    ) as build:
        overview = svc.get_industry_heatmap(clock=clock, overview=True)
        detail = svc.get_industry_heatmap(clock=clock)
    # Overview and detail need the same 28 valuations, not two passes or
    # a detail assembled from just the leading 24 industries.
    assert len(detail.industries) == 27
    assert sum(len(g.constituents) for g in detail.industries) == 27
    assert all(not g.constituents for g in overview.industries)
    assert build.call_count == 28
    assert overview.formal_industry_count == 27
    assert overview.effective_formal_count == 26
    assert overview.advancing_formal_count == 1
    assert overview.unclassified_summary is not None
    assert overview.unclassified_summary.stock_count == 1
    assert overview.unclassified_summary.sample_tickers == ("600028.SH",)
    assert [g.industry_code for g in overview.industries] == [
        f"{801000 + i}.SI" for i in [1, *range(25, 2, -1)]
    ]
    assert overview.top_formal_pct_change == pytest.approx(0.10)
    assert overview.total_amount == sum(range(1, 27)) * 1e6 + 28e6

    # A warm projection must still reject publication during a read.
    generation = lake_query.latest_generation_id()
    with (
        patch.object(
            lake_query, "latest_generation_id", side_effect=[generation, generation + 1]
        ),
        pytest.raises(AppConflictError, match="代际已更新"),
    ):
        svc.get_industry_heatmap(clock=clock)

    # The next opening has the same visible rows but a different query clock.
    next_open = QueryClock.pre_open(day + timedelta(days=1))
    at_open = svc.get_industry_heatmap(clock=next_open)
    assert at_open.clock == next_open
    assert at_open.industries == detail.industries
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame([_eq_row(1, day, "600001.SH", 9.0, 10.0)]),
        partition_key="2026",
        merge_existing=True,
    )
    corrected = svc.get_industry_heatmap(clock=next_open, overview=True)
    assert (
        corrected.lake_generation_id == lake_query.latest_generation_id() > generation
    )
    assert corrected.advancing_formal_count == 0


@pytest.mark.unit
@pytest.mark.pit
def test_industry_heatmap_explicit_statuses_and_half_open_membership(
    tmp_path: Path,
) -> None:
    """Verify all 5 heatmap statuses, dual metrics, concentration, and half-open PIT."""
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    _seed_weekdays_calendar(store, date(2026, 6, 1), date(2026, 6, 5))
    d2 = date(2026, 6, 2)

    store.upsert_instruments(
        [
            InstrumentMasterRow(1, "600001.SH", "600001", "活跃股A", "stock", "SSE"),
            InstrumentMasterRow(2, "600002.SH", "600002", "平盘股B", "stock", "SSE"),
            InstrumentMasterRow(3, "600003.SH", "600003", "停牌股C", "stock", "SSE"),
            InstrumentMasterRow(4, "600004.SH", "600004", "缺行情D", "stock", "SSE"),
            InstrumentMasterRow(5, "600005.SH", "600005", "未分类E", "stock", "SSE"),
            InstrumentMasterRow(6, "600006.SH", "600006", "已移出F", "stock", "SSE"),
        ]
    )

    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit"] * 5,
                "instrument_id": [1, 2, 3, 4, 6],
                "l1_code": ["801780.SI"] * 5,
                "raw_effective_from": [date(2020, 1, 1)] * 5,
                "effective_from": [date(2020, 1, 1)] * 5,
                # Instrument 6 has effective_to == d2 -> half-open excludes it on d2!
                "effective_to": [
                    date(9999, 12, 31),
                    date(9999, 12, 31),
                    date(9999, 12, 31),
                    date(9999, 12, 31),
                    d2,
                ],
                "available_date": [date(2020, 1, 1)] * 5,
            }
        ),
    )

    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                _eq_row(1, d2, "600001.SH", 11.0, 10.0, amount=8e8),
                _eq_row(2, d2, "600002.SH", 10.0, 10.0, amount=2e8),
                _eq_row(
                    3,
                    d2,
                    "600003.SH",
                    10.0,
                    10.0,
                    amount=0.0,
                    volume=0.0,
                    is_suspended=True,
                ),
                # Instrument 4 intentionally omitted -> missing_quote
                _eq_row(5, d2, "600005.SH", 9.5, 10.0, amount=1e8),
                _eq_row(6, d2, "600006.SH", 10.5, 10.0, amount=5e7),
            ]
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "eq_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 2, 3, 4, 5, 6],
                "trade_date": [d2] * 6,
                "pe": [10.0] * 6,
                "pe_ttm": [10.0] * 6,
                "pb": [1.0] * 6,
                "ps": [1.0] * 6,
                "ps_ttm": [1.0] * 6,
                "dividend_yield": [0.03] * 6,
                "dividend_yield_ttm": [0.03] * 6,
                "total_market_cap": [1e10] * 6,
                "float_market_cap": [3e9, 1e9, 5e8, 5e8, 2e9, 1e9],
                "free_float_shares": [1e8] * 6,
                "free_float_turnover_rate": [0.02] * 6,
                "volume_ratio": [1.0] * 6,
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_sector_moneyflow_daily",
        pl.DataFrame(
            {
                "taxonomy": ["ths"],
                "trade_date": [d2],
                "sector_code": ["801780.SI"],
                "change_rate": [0.075],
                "constituent_count": [4],
                "net_buy_amount": [5e8],
                "net_sell_amount": [2e8],
                "net_amount": [3e8],
            }
        ),
        partition_key="2026",
    )

    svc = MarketsQueryFacade(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    hm = svc.get_industry_heatmap(clock=QueryClock.post_close(d2))
    hm_summary = svc.get_industry_heatmap(
        clock=QueryClock.post_close(d2), overview=True
    )
    assert hm_summary.total_amount == hm.total_amount
    assert hm_summary.top_formal_industry_code == hm.top_formal_industry_code
    assert hm_summary.unclassified_summary == hm.unclassified_summary
    assert hm_summary.advancing_formal_count == hm.advancing_formal_count
    assert hm_summary.effective_formal_count == hm.effective_formal_count
    assert hm_summary.formal_industry_count == len(hm.industries)
    assert all(not g.constituents for g in hm_summary.industries)
    assert hm.data_available is True
    assert hm.trade_date == d2

    by_ind = {g.industry_code: g for g in hm.industries}
    bank = by_ind["801780.SI"]
    assert bank.industry_net_flow == pytest.approx(3e8)
    assert bank.up_count == 1
    assert bank.flat_count == 1
    assert bank.suspended_count == 1
    assert bank.missing_quote_count == 1
    # circ_mv weighted pct: (0.10 * 3e9 + 0.0 * 1e9) / 4e9 = 0.075
    assert bank.weighted_pct_change == pytest.approx(0.075)
    assert bank.leader_concentration == pytest.approx(1.0)

    c_map = {c.instrument_id: c for c in bank.constituents}
    assert c_map[1].status == "active"
    assert c_map[1].pct_change == pytest.approx(0.10)
    assert c_map[1].industry_net_flow == pytest.approx(3e8)
    assert c_map[2].status == "flat_zero"
    assert c_map[2].pct_change == pytest.approx(0.0)
    assert c_map[3].status == "suspended"
    assert c_map[3].pct_change is None
    assert c_map[4].status == "missing_quote"
    assert c_map[4].pct_change is None

    # Instrument 5 & expired Instrument 6 (effective_to == d2) are unclassified
    # and strictly excluded from formal SW L1 rankings!
    assert "UNCLASSIFIED" not in by_ind
    assert hm.unclassified_summary is not None
    assert hm.unclassified_summary.stock_count == 2
    assert hm.effective_formal_count == len(hm.industries)

    # A warm overview must not pin old names or reuse truncated industry rows.
    assert c_map[1].name == "活跃股A"
    store.upsert_instruments(
        [InstrumentMasterRow(1, "600001.SH", "600001", "已更名", "stock", "SSE")]
    )
    refreshed = svc.get_industry_heatmap(clock=QueryClock.post_close(d2))
    renamed = next(
        item
        for group in refreshed.industries
        for item in group.constituents
        if item.instrument_id == 1
    )
    assert (renamed.name, renamed.ticker) == ("已更名", "600001.SH")


@pytest.mark.unit
@pytest.mark.pit
def test_etf_rotation_6_groups_ols_slope_qdii_lag_and_share_pit(
    tmp_path: Path,
) -> None:
    """Verify ETF 6 buckets, slope*R^2, vol, QDII NAV lag, and share T+1 PIT."""
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    open_days = _seed_weekdays_calendar(store, date(2025, 12, 20), date(2026, 6, 15))
    # Pick 65 consecutive open days ending in 2026
    series_days = [d for d in open_days if d >= date(2025, 12, 29)][:65]
    last_day = series_days[-1]
    prev_day = series_days[-2]
    lag2_day = series_days[-3]

    store.upsert_instruments(
        [
            InstrumentMasterRow(
                200001,
                "510300.SH",
                "510300",
                "沪深300ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            ),
            InstrumentMasterRow(
                200002,
                "513100.SH",
                "513100",
                "纳指ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="cross_border_qdii",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=2,
            ),
            InstrumentMasterRow(
                200014,
                "510504.SH",
                "510504",
                "未报价",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="broad_equity",
            ),
            InstrumentMasterRow(
                200015,
                "510505.SH",
                "510505",
                "仅旧报价国债ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
            ),
            InstrumentMasterRow(
                200003,
                "518880.SH",
                "518880",
                "黄金ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="gold_commodity",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=0,
            ),
        ]
    )

    bar_rows: list[dict[str, object]] = []
    nav_rows: list[dict[str, object]] = []
    daily_growth = 0.01  # log-linear p_t = exp(0.01 * i)
    for idx, td in enumerate(series_days):
        px = math.exp(daily_growth * idx)
        pre_px = math.exp(daily_growth * (idx - 1)) if idx > 0 else px
        next_td = (
            series_days[idx + 1]
            if idx + 1 < len(series_days)
            else store.offset_trading_days(td, 1)
        )
        bar_rows.append(
            {
                "instrument_id": 200001,
                "trade_date": td,
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "pre_close": pre_px,
                "volume": 1e6,
                "amount": 5e8,
                "adj_factor": 1.0,
                "adj_status": "OK",
            }
        )
        nav_rows.append(
            {
                "instrument_id": 200001,
                "trade_date": td,
                "available_date": next_td,
                "unit_nav": 10.0,
                "accum_nav": 10.0,
                "fund_shares": 1e9 + idx * 1e6,
                "share_available_date": next_td,
            }
        )

    # QDII ETF: lag2_day NAV published evening of prev_day (visible PRE_OPEN(last_day));
    # prev_day NAV published evening of last_day (masked at POST_CLOSE(last_day));
    # last_day NAV published next_1_open evening.
    next_1_open = store.offset_trading_days(last_day, 1)
    next_2_open = store.offset_trading_days(last_day, 2)
    for td, close_v, nav_v, nav_avail in (
        (lag2_day, 1.40, 1.40, last_day),
        (prev_day, 1.44, 1.43, next_1_open),
        (last_day, 1.54, 1.50, next_2_open),
    ):
        bar_rows.append(
            {
                "instrument_id": 200002,
                "trade_date": td,
                "open": close_v,
                "high": close_v,
                "low": close_v,
                "close": close_v,
                "pre_close": 1.40,
                "volume": 5e5,
                "amount": 1e8,
                "adj_factor": 1.0,
                "adj_status": "OK",
            }
        )
        nav_rows.append(
            {
                "instrument_id": 200002,
                "trade_date": td,
                "available_date": nav_avail,
                "unit_nav": nav_v,
                "accum_nav": nav_v,
                "fund_shares": 5e8,
                "share_available_date": nav_avail,
            }
        )

    # Quarantined gold ETF -> adj_status="SUSPECT_JUMP" fails closed on returns
    bar_rows.append(
        {
            "instrument_id": 200003,
            "trade_date": last_day,
            "open": 5.0,
            "high": 5.1,
            "low": 4.9,
            "close": 5.05,
            "pre_close": 5.0,
            "volume": 1e5,
            "amount": 5e7,
            "adj_factor": 1.0,
            "adj_status": "SUSPECT_JUMP",
        }
    )
    nav_rows.append(
        {
            "instrument_id": 200003,
            "trade_date": last_day,
            "available_date": next_1_open,
            "unit_nav": 5.05,
            "accum_nav": 5.05,
            "fund_shares": 1e8,
            "share_available_date": next_1_open,
        }
    )

    bar_rows.append({**bar_rows[0], "instrument_id": 200015})
    # Seven identical momentum histories straddle rank six. Use group order,
    # then the existing instrument tie break. The missing-return control stays out.
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                i,
                f"{i + 310000}.SH",
                str(i + 310000),
                f"同收益{i}",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="broad_equity",
            )
            for i in range(200004, 200011)
        ]
    )
    control = [row for row in bar_rows if row["instrument_id"] == 200001]
    bar_rows.extend(
        {**row, "instrument_id": i} for row in control for i in range(200004, 200010)
    )
    writer.write_yearly_frame("etf_bar_daily", pl.DataFrame(bar_rows))
    writer.write_yearly_frame("etf_nav_daily", pl.DataFrame(nav_rows))

    svc = MarketsQueryFacade(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    rot = svc.get_etf_rotation(clock=QueryClock.post_close(last_day))
    with patch(
        "ditto_application.queries.markets.compute_etf_rotation_item_metrics",
        wraps=compute_etf_rotation_item_metrics,
    ) as metrics:
        overview = svc.get_etf_rotation(
            clock=QueryClock.post_close(last_day), overview=True
        )
    assert [g.count for g in overview.groups] == [g.count for g in rot.groups]
    assert next(g.count for g in overview.groups if g.asset_class_group == "bond") == 0
    assert overview.lake_generation_id == rot.lake_generation_id
    all_items = [item for grp in rot.groups for item in grp.items]
    # 7 tied leaders (200001 + 200004..200009), 200002 (1d), 200003 (quarantined);
    # 200010/200014 (missing quote) and 200015 (category_unverified) are excluded.
    assert rot.raw_candidate_count == 12
    assert rot.category_eligible_count == 11
    assert rot.target_date_eligible_count == 9
    assert rot.raw_candidate_count == rot.target_date_eligible_count + sum(
        rot.exclusion_counts.values()
    )
    assert rot.exclusion_counts["category_unverified"] == 1
    assert rot.exclusion_counts["missing_quote"] == 2
    assert len(all_items) == 9
    assert rot.data_available is True
    assert sum(group.count for group in rot.groups) == 9
    assert rot.current_quote_count == overview.current_quote_count == 9
    top_items = sorted(
        (it for it in all_items if it.adj_status == "OK" and it.return_20d is not None),
        key=lambda it: (
            -(it.return_20d if it.return_20d is not None else -math.inf),
            -(it.slope_r2_20d if it.slope_r2_20d is not None else -math.inf),
            -(it.amount if it.amount is not None else -1.0),
            it.ticker,
        ),
    )[:6]
    winners = [it for group in overview.groups for it in group.items]
    assert {it.instrument_id: it for it in winners} == {
        it.instrument_id: it for it in top_items
    }
    # Deterministic ticker tie-break puts 510004.SH..510009.SH before 510300.SH.
    assert [it.instrument_id for it in winners] == [
        200004,
        200005,
        200006,
        200007,
        200008,
        200009,
    ]
    # Seven tied leaders are eligible. Stale/missing/unverified rows count in
    # exclusion breakdowns without building full rotation metrics.
    assessed = [call.kwargs["instrument_id"] for call in metrics.call_args_list]
    assert set(assessed) <= {200001, *range(200004, 200010)}
    assert len(assessed) <= 7 + len(winners)
    assert tuple(g.asset_class_group for g in rot.groups) == CANONICAL_ETF_ASSET_CLASSES

    items_by_id = {it.instrument_id: it for grp in rot.groups for it in grp.items}
    csi_etf = items_by_id[200001]
    assert csi_etf.asset_class_group == "broad_index"
    assert csi_etf.return_5d == pytest.approx(math.exp(0.05) - 1.0, rel=1e-6)
    assert csi_etf.return_20d == pytest.approx(math.exp(0.20) - 1.0, rel=1e-6)
    assert csi_etf.return_60d == pytest.approx(math.exp(0.60) - 1.0, rel=1e-6)
    assert csi_etf.slope_r2_20d == pytest.approx(0.01, rel=1e-6)
    assert csi_etf.vol_20d == pytest.approx(0.0, abs=1e-12)
    # PIT share rule: last_day share hidden at POST_CLOSE -> last 5 visible days summed
    assert csi_etf.net_flow_5d_cny == pytest.approx(5e7)
    assert csi_etf.share_change_5d == pytest.approx(5e6)

    # QDII ETF: last_day NAV hidden at POST_CLOSE, lagged lag2_day NAV visible
    qdii = items_by_id[200002]
    assert qdii.asset_class_group == "cross_border_qdii"
    assert qdii.nav_premium_rate is None
    assert qdii.nav_as_of_date == lag2_day
    assert qdii.nav_lag_days == 2
    assert qdii.lagged_premium_rate == pytest.approx((1.54 - 1.40) / 1.40)

    # Quarantined gold ETF exposes adj_status and hides adjusted returns
    gold = items_by_id[200003]
    assert gold.adj_status == "SUSPECT_JUMP"
    assert gold.return_5d is None


@pytest.mark.unit
@pytest.mark.pit
def test_instrument_risk_profile_pit_and_quarantine_disclosure(
    tmp_path: Path,
) -> None:
    """Verify PIT truncation of minefield events, adj quarantine, and QDII NAV lag."""
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    _seed_weekdays_calendar(store, date(2026, 5, 1), date(2026, 7, 15))
    d_cut = date(2026, 6, 5)
    d_future = date(2026, 6, 8)

    store.upsert_instruments(
        [
            InstrumentMasterRow(
                100010,
                "920627.BJ",
                "920627",
                "风险测试股",
                "stock",
                "BSE",
                board="BSE",
            ),
            InstrumentMasterRow(
                200010,
                "513100.SH",
                "513100",
                "纳指ETF",
                "etf",
                "SSE",
                etf_category="cross_border_qdii",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=2,
            ),
        ]
    )

    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                _eq_row(
                    100010,
                    d_cut,
                    "920627.BJ",
                    12.0,
                    11.5,
                    adj_status="SUSPECT_JUMP",
                )
            ]
        ),
        partition_key="2026",
    )
    cat_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=d_cut,
            instrument_id=100010,
            severity="L2_QUARANTINE_ROW",
            rule_code="ADJ_SUSPECT_JUMP",
            reason="BSE anchor reset to 1.0",
            disposition="quarantined",
        )
    )
    # Future anomaly must NOT leak at d_cut
    cat_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=d_future,
            instrument_id=100010,
            severity="L3_DEGRADE_WITH_BADGE",
            rule_code="FUTURE_ANOMALY",
            reason="Should stay hidden at d_cut",
            disposition="open",
        )
    )

    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [100010, 100010],
                "ann_date": [date(2026, 6, 1), d_future],
                "available_date": [date(2026, 6, 2), date(2026, 6, 9)],
                "event_key": ["u-1", "u-2"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
                "unlock_date": [date(2026, 6, 15), date(2026, 6, 20)],
                "unlock_shares": [5_000_000.0, 9_000_000.0],
                "unlock_share_ratio": [0.08, 0.25],
                "holder_name": ["首发股东A", "未来公告股东B"],
                "share_type": ["首发原股东限售股份", "定增解禁"],
            }
        ),
    )
    writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [100010, 100010],
                "ann_date": [date(2026, 6, 3), d_future],
                "available_date": [date(2026, 6, 4), date(2026, 6, 9)],
                "event_key": ["it-1", "it-2"],
                "event_stage": ["actual", "actual"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
                "holder_name": ["高管甲", "未来高管乙"],
                "holder_type": ["P", "P"],
                "trade_direction": ["decrease", "decrease"],
                "change_shares": [100_000.0, 900_000.0],
                "change_ratio": [0.01, 0.09],
                "post_trade_shares": [900_000.0, 0.0],
                "post_trade_holding_ratio": [0.09, 0.0],
                "avg_price": [12.0, 12.5],
                "begin_date": [date(2026, 6, 3), d_future],
                "close_date": [date(2026, 6, 3), d_future],
            }
        ),
    )
    writer.write_partition(
        "corp_repurchase_events",
        pl.DataFrame(
            {
                "instrument_id": [100010, 100010],
                "ann_date": [date(2026, 6, 2), d_future],
                "available_date": [date(2026, 6, 3), date(2026, 6, 9)],
                "event_key": ["rep-1", "rep-2"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
                "cutoff_date": [date(2026, 6, 2), d_future],
                "expiration_date": [date(2026, 12, 31), date(2026, 12, 31)],
                "stage": ["实施", "完成"],
                "repurchased_shares": [200_000.0, 500_000.0],
                "amount": [2_400_000.0, 6_000_000.0],
            }
        ),
    )
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [100010, 100010],
                "event_type": ["forecast", "forecast"],
                "period_end_date": [date(2026, 6, 30), date(2026, 6, 30)],
                "ann_date": [date(2026, 6, 4), d_future],
                "available_date": [date(2026, 6, 5), date(2026, 6, 9)],
                "event_key": ["ee-1", "ee-2"],
                "event_stage": ["forecast", "forecast"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31), date(9999, 12, 31)],
                "net_profit_yoy_min": [-0.35, -0.90],
                "net_profit_yoy_max": [-0.20, -0.80],
                "net_profit_min": [-5e6, -5e7],
                "net_profit_max": [-2e6, -4e7],
                "total_revenue": [1e8, 1e8],
                "net_profit_parent": [-3e6, -4.5e7],
                "summary": ["预亏", "未来暴雷"],
            }
        ),
    )

    svc = InstrumentRiskProfileQueryService(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    prof = svc.get_risk_profile(
        100010, clock=QueryClock.post_close(d_cut), window_days=30
    )
    assert prof.data_available is True
    assert prof.adj_status == "SUSPECT_JUMP"
    assert prof.is_quarantined is True
    assert "BSE anchor reset to 1.0" in prof.quarantine_reasons
    assert prof.risk_level == "high"
    assert "ADJ_QUARANTINED" in prof.risk_flags
    assert "LARGE_SHARE_UNLOCK" in prof.risk_flags
    assert "INSIDER_REDUCTION" in prof.risk_flags
    assert "EARNINGS_NEGATIVE_ALERT" in prof.risk_flags

    # Strictly 1 visible event per table — future d_future announcements NEVER leak!
    assert [e.holder_name for e in prof.share_float_events] == ["首发股东A"]
    assert [e.holder_name for e in prof.holder_trade_events] == ["高管甲"]
    assert [e.proc for e in prof.repurchase_events] == ["实施"]
    assert [e.summary for e in prof.earnings_events] == ["预亏"]
    assert [a.rule_code for a in prof.open_dq_anomalies] == ["ADJ_SUSPECT_JUMP"]

    # QDII ETF risk profile exposes nav_lag_days, nav_as_of_date, lagged_premium_rate
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 200010,
                    "trade_date": date(2026, 6, 3),
                    "open": 1.40,
                    "high": 1.40,
                    "low": 1.40,
                    "close": 1.40,
                    "pre_close": 1.39,
                    "volume": 1e5,
                    "amount": 1.4e5,
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                },
                {
                    "instrument_id": 200010,
                    "trade_date": d_cut,
                    "open": 1.47,
                    "high": 1.47,
                    "low": 1.47,
                    "close": 1.47,
                    "pre_close": 1.40,
                    "volume": 1e5,
                    "amount": 1.47e5,
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                },
            ]
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 200010,
                    "trade_date": date(2026, 6, 3),
                    "available_date": date(2026, 6, 5),
                    "unit_nav": 1.40,
                    "accum_nav": 1.40,
                    "fund_shares": 1e8,
                    "share_available_date": date(2026, 6, 5),
                },
                {
                    "instrument_id": 200010,
                    "trade_date": d_cut,
                    "available_date": date(2026, 6, 10),
                    "unit_nav": 1.45,
                    "accum_nav": 1.45,
                    "fund_shares": 1e8,
                    "share_available_date": date(2026, 6, 10),
                },
            ]
        ),
        partition_key="2026",
    )
    etf_prof = svc.get_risk_profile(200010, clock=QueryClock.post_close(d_cut))
    assert etf_prof.nav_lag_days == 2
    assert etf_prof.nav_as_of_date == date(2026, 6, 3)
    assert etf_prof.nav_premium_rate is None
    assert etf_prof.lagged_premium_rate == pytest.approx((1.47 - 1.40) / 1.40)
    assert "QDII_NAV_LAG" in etf_prof.risk_flags


@pytest.mark.unit
def test_lake_v2_instrument_helpers_delegate_to_control_store() -> None:
    """get_instrument_master / load_instrument_master never open raw sqlite3."""
    from unittest.mock import MagicMock

    from ditto_application.queries._lake_frames import (
        get_instrument_master,
        load_instrument_master,
    )

    row = InstrumentMasterRow(
        instrument_id=100001,
        vendor_code="000001.SZ",
        ticker="000001",
        name="平安银行",
        asset_class="stock",
        exchange="SZSE",
    )
    store = MagicMock(spec=ReferenceStore)
    store.get_instrument.return_value = row
    store.list_instruments.return_value = [row]

    assert get_instrument_master(store, 100001) == row
    store.get_instrument.assert_called_once_with(100001)

    loaded = load_instrument_master(
        store, instrument_ids=[100001], asset_class="stock", is_active=True
    )
    assert loaded == [row]
    store.list_instruments.assert_called_once_with(
        asset_class="stock", is_active=True, instrument_ids=[100001]
    )


@pytest.mark.unit
@pytest.mark.pit
def test_today_pnl_includes_quarantined_and_carries_forward_suspended_closes(
    tmp_path: Path,
) -> None:
    """Neither SUSPECT_JUMP nor suspension falls back to average_cost."""
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    d0, d1, d2 = date(2026, 5, 29), date(2026, 6, 1), date(2026, 6, 2)
    _seed_weekdays_calendar(store, date(2026, 5, 25), date(2026, 6, 10))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                100001, "000001.SZ", "000001", "隔离股", "stock", "SZSE"
            ),
            InstrumentMasterRow(
                100002, "600519.SH", "600519", "停牌股", "stock", "SSE"
            ),
            InstrumentMasterRow(
                100003, "000002.SZ", "000002", "正常股", "stock", "SZSE"
            ),
        ]
    )
    # 100001 has SUSPECT_JUMP on d2 (raw close 15.0 is still valid MTM!).
    # 100002 traded on d0 at 30.0, then suspended (no bar on d1/d2!).
    # 100003 trades normally on d2 so market breadth advances to d2.
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                _eq_row(100001, d0, "000001.SZ", 14.0, 14.0),
                _eq_row(100002, d0, "600519.SH", 30.0, 30.0),
                _eq_row(100003, d0, "000002.SZ", 10.0, 10.0),
                _eq_row(100001, d1, "000001.SZ", 14.0, 14.0),
                _eq_row(100003, d1, "000002.SZ", 10.0, 10.0),
                _eq_row(
                    100001,
                    d2,
                    "000001.SZ",
                    15.0,
                    14.0,
                    adj_status="SUSPECT_JUMP",
                ),
                _eq_row(100003, d2, "000002.SZ", 10.2, 10.0),
            ]
        ),
        partition_key="2026",
    )

    journal = _InMemoryAccountJournal()
    account = AccountDefinition(
        account_id="acct-susp",
        kind=AccountKind.MANUAL,
        name="停牌隔离测试",
        currency="CNY",
        opened_at=datetime(2026, 5, 29, tzinfo=UTC),
    )
    journal.create_account(account)
    for eid, etype, iid, qty, px, gross, cash in (
        (
            "c0",
            AccountEventType.OPENING_CASH,
            None,
            Decimal("0"),
            Decimal("0"),
            Decimal("1000.00"),
            Decimal("1000.00"),
        ),
        (
            "p1",
            AccountEventType.OPENING_POSITION,
            InstrumentId(100001),
            Decimal("100"),
            Decimal("5.00"),
            Decimal("500.00"),
            Decimal("0.00"),
        ),
        (
            "p2",
            AccountEventType.OPENING_POSITION,
            InstrumentId(100002),
            Decimal("100"),
            Decimal("10.00"),
            Decimal("1000.00"),
            Decimal("0.00"),
        ),
    ):
        journal.append(
            create_account_event(
                account=account,
                draft=AccountEventDraft(
                    event_id=eid,
                    event_type=etype,
                    trade_date="2026-05-29",
                    settlement_date="2026-05-29",
                    recorded_at=datetime(2026, 5, 29, 16, 0, tzinfo=UTC),
                    idempotency_key=f"k-{eid}",
                    actor="user",
                    source=AccountEventSource.MANUAL_ENTRY,
                    instrument_id=iid,
                    quantity=qty,
                    price=px,
                    gross_amount=gross,
                    net_cash=cash,
                ),
            )
        )

    svc = TodaySummaryQueryService(
        lake_query=lake_query,
        reference_store=store,
        catalog_store=cat_store,
        account_journal=journal,
    )
    summary = svc.get_summary(clock=QueryClock.post_close(d2), account_id="acct-susp")
    pnl = summary.account_pnl
    assert pnl is not None
    # local-240 R01 / D01: open trading days exclude SUSPECT_JUMP rows and
    # require explicit suspension valuation rows instead of silent carry-forward.
    assert pnl.valuation_complete is False
    assert pnl.reconciles is False
    assert pnl.missing_price_instruments == (100001, 100002)

    # Adding explicit suspension valuation rows for 100002 (and a normal bar for 100001)
    # makes calendar-aware valuation complete again.
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                _eq_row(100001, d0, "000001.SZ", 14.0, 14.0),
                _eq_row(100002, d0, "600519.SH", 30.0, 30.0),
                _eq_row(100003, d0, "000002.SZ", 10.0, 10.0),
                _eq_row(100001, d1, "000001.SZ", 14.0, 14.0),
                _eq_row(
                    100002,
                    d1,
                    "600519.SH",
                    30.0,
                    30.0,
                    volume=0.0,
                    is_suspended=True,
                ),
                _eq_row(100003, d1, "000002.SZ", 10.0, 10.0),
                _eq_row(100001, d2, "000001.SZ", 15.0, 14.0),
                _eq_row(
                    100002,
                    d2,
                    "600519.SH",
                    30.0,
                    30.0,
                    volume=0.0,
                    is_suspended=True,
                ),
                _eq_row(100003, d2, "000002.SZ", 10.2, 10.0),
            ]
        ),
        partition_key="2026",
    )
    summary_ok = svc.get_summary(
        clock=QueryClock.post_close(d2), account_id="acct-susp"
    )
    pnl_ok = summary_ok.account_pnl
    assert pnl_ok is not None
    assert pnl_ok.valuation_complete is True
    assert pnl_ok.reconciles is True
    assert pnl_ok.missing_price_instruments == ()
    assert pnl_ok.prev_equity == Decimal("5400.00")
    assert pnl_ok.curr_equity == Decimal("5500.00")
    assert pnl_ok.gross_holding_pnl == Decimal("100.00")


@pytest.mark.unit
@pytest.mark.pit
def test_dq_anomalies_enforce_pre_open_phase_undated_exclusion_and_per_instrument_query(
    tmp_path: Path,
) -> None:
    """PRE_OPEN hides same-day anomalies; undated excluded; >500 noise safe."""
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    d1, d2 = date(2026, 6, 4), date(2026, 6, 5)
    _seed_weekdays_calendar(store, date(2026, 6, 1), date(2026, 6, 10))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                100010, "920627.BJ", "920627", "目标股", "stock", "BSE"
            ),
        ]
    )
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                _eq_row(100010, d1, "920627.BJ", 10.0, 10.0),
                _eq_row(100010, d2, "920627.BJ", 10.5, 10.0),
            ]
        ),
        partition_key="2026",
    )

    # Record d2 dated anomaly + undated anomaly for target 100010 FIRST...
    cat_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=d2,
            instrument_id=100010,
            severity="L2_QUARANTINE_ROW",
            rule_code="SAME_DAY_ANOMALY",
            reason="Detected at d2 close",
            disposition="open",
        )
    )
    cat_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=None,
            instrument_id=100010,
            severity="L3_DEGRADE_WITH_BADGE",
            rule_code="UNDATED_ANOMALY",
            reason="Missing trade date",
            disposition="open",
        )
    )
    # ...then insert 505 newer anomalies for another instrument so a global
    # list_dq_anomalies(limit=500) would silently drop 100010's anomalies!
    for idx in range(505):
        cat_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key="eq_bar_daily",
                trade_date=d2,
                instrument_id=999001,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code=f"NOISE_{idx}",
                reason="unrelated noise",
                disposition="open",
            )
        )

    today_svc = TodaySummaryQueryService(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    risk_svc = InstrumentRiskProfileQueryService(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )

    # At PRE_OPEN(d2): d2 anomaly and undated anomaly MUST BOTH be hidden!
    pre_summary = today_svc.get_summary(
        clock=QueryClock.pre_open(d2), watchlist_ids=[100010]
    )
    assert "DQ_ANOMALY" not in pre_summary.watchlist_alerts[0].alert_flags
    pre_prof = risk_svc.get_risk_profile(100010, clock=QueryClock.pre_open(d2))
    assert pre_prof.open_dq_anomalies == ()

    # At POST_CLOSE(d2): d2 anomaly IS visible despite >500 newer noise rows,
    # while undated anomaly remains excluded!
    post_summary = today_svc.get_summary(
        clock=QueryClock.post_close(d2), watchlist_ids=[100010]
    )
    assert "DQ_ANOMALY" in post_summary.watchlist_alerts[0].alert_flags
    post_prof = risk_svc.get_risk_profile(100010, clock=QueryClock.post_close(d2))
    assert [a.rule_code for a in post_prof.open_dq_anomalies] == ["SAME_DAY_ANOMALY"]


@pytest.mark.unit
@pytest.mark.pit
def test_today_summary_active_strategy_signals_respect_query_clock(
    tmp_path: Path,
) -> None:
    """TodaySummaryView exposes PIT-visible active_strategy_signals and hides future."""
    from datetime import UTC, datetime
    from unittest.mock import MagicMock

    from ditto_application.queries.today_summary import TodayStrategySignalView
    from ditto_strategy.models import (
        ArtifactKind,
        StrategyArtifactRecord,
    )
    from ditto_strategy.runs.models import StrategyRunRecord
    from ditto_strategy.services.strategy_artifact_service import (
        StrategyArtifactService,
    )
    from ditto_strategy.specs.models import (
        AlphaFactorTerm,
        AlphaRankingBlock,
        StrategySpec,
        UniverseMaskBlock,
    )
    from ditto_strategy.specs.store import StrategySpecStorePort

    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)
    _seed_today_summary_lake(store, writer, d1, d2, d3)

    # Unwired -> returns () cleanly
    unwired_svc = TodaySummaryQueryService(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    assert (
        unwired_svc.get_summary(clock=QueryClock.post_close(d2)).active_strategy_signals
        == ()
    )

    # Wired with recommendation runs on d2 and future d3, plus backtest run
    run_store = MagicMock()
    run_store.list_runs.return_value = [
        StrategyRunRecord(
            run_id="run-future",
            strategy_id="strat-alpha",
            mode="recommendation",
            status="completed",
            completed_at="2026-06-03T12:20:00Z",
        ),
        StrategyRunRecord(
            run_id="run-d2",
            strategy_id="strat-alpha",
            mode="recommendation",
            status="completed",
            completed_at="2026-06-02T12:20:00Z",
        ),
        StrategyRunRecord(
            run_id="run-bt",
            strategy_id="strat-bt",
            mode="backtest",
            status="completed",
            completed_at="2026-06-02T12:20:00Z",
        ),
    ]
    artifacts = MagicMock(spec=StrategyArtifactService)
    artifacts.list_for_runs.return_value = [
        StrategyArtifactRecord(
            artifact_id="signal-run-d2-2026-06-02",
            strategy_id="strat-alpha",
            run_id="run-d2",
            artifact_type=ArtifactKind.SIGNAL_SNAPSHOT,
            file_path="",
            metadata={
                "trade_date": "2026-06-02",
                "positions": {100001: 0.5, 100002: 0.5},
            },
        ),
        StrategyArtifactRecord(
            artifact_id="signal-run-future-2026-06-03",
            strategy_id="strat-alpha",
            run_id="run-future",
            artifact_type=ArtifactKind.SIGNAL_SNAPSHOT,
            file_path="",
            metadata={
                "trade_date": "2026-06-03",
                "positions": {100001: 1.0},
            },
        ),
    ]
    ts_now = datetime(2026, 6, 1, tzinfo=UTC)
    strategy_store = MagicMock(spec=StrategySpecStorePort)
    strategy_store.get.return_value = StrategySpec(
        strategy_id="strat-alpha",
        version=1,
        name="动量轮动一号",
        universe=UniverseMaskBlock(),
        alpha=AlphaRankingBlock(
            factors=(AlphaFactorTerm(name="mom", expression="close"),)
        ),
        created_at=ts_now,
        updated_at=ts_now,
    )

    svc = TodaySummaryQueryService(
        lake_query=lake_query,
        reference_store=store,
        catalog_store=cat_store,
        strategy_deps=TodayStrategyDeps(
            strategy_run_store=run_store,
            strategy_artifacts=artifacts,
            strategy_store=strategy_store,
        ),
    )
    post_d2 = svc.get_summary(clock=QueryClock.post_close(d2))
    assert post_d2.active_strategy_signals == (
        TodayStrategySignalView(
            strategy_id="strat-alpha",
            strategy_name="动量轮动一号",
            run_id="run-d2",
            signal_date="2026-06-02",
            summary="2026-06-02 目标持仓 2 只",
            target_count=2,
            status="completed",
        ),
    )

    # At PRE_OPEN(d2), EOD signal for d2 is not yet published!
    pre_d2 = svc.get_summary(clock=QueryClock.pre_open(d2))
    assert pre_d2.active_strategy_signals == ()


@pytest.mark.unit
@pytest.mark.pit
def test_markets_etf_rotation_no_adj_scale_mixing_and_alfred_cn_holiday_vintages(
    tmp_path: Path,
) -> None:
    """Verify ETF renamed symbols, no mixed adj scale, and ALFRED holidays."""
    from ditto_application.queries.markets import (
        ETFAssetClassGroup,
        ETFRotationGroupView,
        ETFRotationItemView,
        ETFRotationView,
    )

    assert ETFAssetClassGroup is not None
    assert ETFRotationItemView is not None
    assert ETFRotationGroupView is not None

    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    # Seed CN Golden Week holiday: May 1..May 5 closed, May 6 open!
    all_days: list[tuple[date, bool]] = []
    curr = date(2026, 4, 1)
    while curr <= date(2026, 5, 15):
        is_holiday = date(2026, 5, 1) <= curr <= date(2026, 5, 5)
        all_days.append((curr, curr.weekday() < 5 and not is_holiday))
        curr += timedelta(days=1)
    store.upsert_trading_calendar("SSE", all_days)
    open_days = [d for d, is_open in all_days if is_open]

    store.upsert_instruments(
        [
            InstrumentMasterRow(
                200050,
                "510300.SH",
                "510300",
                "混合复权测试ETF",
                "etf",
                "SSE",
                list_date=date(2020, 1, 1),
                etf_category="broad_equity",
            ),
        ]
    )
    # 10 open days: days 0..8 have fund_adj=2.0, last day has fund_adj=None!
    # Also put huge sentinel est_net_flow_cny=999e7 on last_day (masked at POST_CLOSE).
    etf_days = open_days[:10]
    last_etf_day = etf_days[-1]
    etf_bar_rows: list[dict[str, object]] = []
    etf_nav_rows: list[dict[str, object]] = []
    for idx, td in enumerate(etf_days):
        is_last = idx == len(etf_days) - 1
        next_td = (
            etf_days[idx + 1]
            if idx + 1 < len(etf_days)
            else store.offset_trading_days(td, 1)
        )
        etf_bar_rows.append(
            {
                "instrument_id": 200050,
                "trade_date": td,
                "open": 4.0,
                "high": 4.0,
                "low": 4.0,
                "close": 4.0,
                "pre_close": 4.0,
                "volume": 1e6,
                "amount": 4e6,
                "adj_factor": None if is_last else 2.0,
                "adj_status": "OK",
            }
        )
        etf_nav_rows.append(
            {
                "instrument_id": 200050,
                "trade_date": td,
                "available_date": next_td,
                "unit_nav": 10.0,
                "accum_nav": 10.0,
                "fund_shares": (1e8 + 999e6) if is_last else (1e8 + idx * 1e6),
                "share_available_date": next_td,
            }
        )
    writer.write_yearly_frame("etf_bar_daily", pl.DataFrame(etf_bar_rows))
    writer.write_yearly_frame("etf_nav_daily", pl.DataFrame(etf_nav_rows))

    # ALFRED: two vintages released during the SAME CN holiday window
    # (2026-05-01 and 2026-05-04 -> both become visible at PRE_OPEN(2026-05-06)),
    # plus a future vintage on 2026-05-06 (visible only on 2026-05-07!).
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_PAYEMS", "US_PAYEMS", "US_PAYEMS"],
                "series_id": ["PAYEMS", "PAYEMS", "PAYEMS"],
                "obs_date": [date(2026, 4, 1)] * 3,
                "available_date": [
                    date(2026, 5, 2),
                    date(2026, 5, 5),
                    date(2026, 5, 7),
                ],
                "realtime_start": [
                    date(2026, 5, 1),
                    date(2026, 5, 4),
                    date(2026, 5, 6),
                ],
                "value": [158_000.0, 158_250.0, 999_999.0],
                "is_pit_revised": [True, True, True],
                "frequency": ["monthly"] * 3,
                "unit": ["千人"] * 3,
            }
        ),
    )

    svc = MarketsQueryFacade(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    rot = svc.get_etf_rotation(clock=QueryClock.post_close(last_etf_day))
    assert isinstance(rot, ETFRotationView)
    item = next(
        it for grp in rot.groups for it in grp.items if it.instrument_id == 200050
    )
    # Missing fund_adj on latest bar must NOT mix with fund_adj=2.0 -> returns None!
    assert item.return_5d is None
    assert item.vol_20d is None
    assert item.slope_r2_20d is None
    # Last 5 PIT-visible flow/share days summed (5 * 1e7), last_day 999e7 masked out!
    assert item.net_flow_5d_cny == pytest.approx(5e7)
    assert item.share_change_5d == pytest.approx(5e6)

    # ALFRED revision between two holiday-window vintages IS detected at 2026-05-06,
    # while the 2026-05-06 future sentinel (999_999) stays hidden!
    quad = svc.get_macro_quadrants(
        clock=QueryClock.post_close(date(2026, 5, 6)), lookback_years=1
    )
    assert len(quad.q4_futures_sentiment.alfred_vintages) == 1
    vint = quad.q4_futures_sentiment.alfred_vintages[0]
    assert vint.previous_realtime_start == date(2026, 5, 1)
    assert vint.realtime_start == date(2026, 5, 4)
    assert vint.previous_value == pytest.approx(158_000.0)
    assert vint.revised_value == pytest.approx(158_250.0)
    assert vint.revision_delta == pytest.approx(250.0)


@pytest.mark.unit
@pytest.mark.pit
def test_alfred_future_obs_date_and_etf_rotation_dual_phase_pit_sentinels(
    tmp_path: Path,
) -> None:
    """E5 Invariant: PRE_OPEN vs POST_CLOSE ETF rotation & ALFRED obs_date sentinel."""
    from packages.application.tests.lake_v2_test_support import build_lake_fixture

    fx = build_lake_fixture(tmp_path, name="pit_dual_phase")
    store = fx.reference_store
    cat_store = fx.catalog_store
    writer = fx.writer
    lake_query = fx.lake_query
    store.upsert_trading_calendar(
        "SSE",
        [
            (d, True)
            for d in (
                date(2026, 6, 1),
                date(2026, 6, 2),
                date(2026, 6, 3),
                date(2026, 6, 4),
                date(2026, 6, 30),
                date(2026, 7, 1),
                date(2026, 7, 2),
            )
        ],
    )
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=200300,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                etf_category="broad_index",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
                list_date=date(2020, 1, 1),
            )
        ]
    )

    # Period-end stamped ALFRED indicator where obs_date (2026-06-30) > realtime_start
    # (2026-06-01/02) and available_date is 2026-07-01: MUST remain invisible on 06-03!
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["US_IND", "US_IND"],
                "series_id": ["USIND", "USIND"],
                "obs_date": [date(2026, 6, 30), date(2026, 6, 30)],
                "realtime_start": [date(2026, 6, 1), date(2026, 6, 2)],
                "available_date": [date(2026, 7, 1), date(2026, 7, 2)],
                "value": [100.0, 105.0],
                "is_pit_revised": [True, True],
                "frequency": ["monthly", "monthly"],
                "unit": ["index", "index"],
            }
        ),
    )
    assert lake_query.query_us_macro_vintage_revisions(
        clock=QueryClock.pre_open(date(2026, 6, 3))
    ).is_empty()
    assert lake_query.query_us_macro_vintage_revisions(
        clock=QueryClock.post_close(date(2026, 6, 3))
    ).is_empty()
    assert (
        lake_query.query_us_macro_vintage_revisions(
            clock=QueryClock.pre_open(date(2026, 7, 2))
        ).height
        == 2
    )

    # ETF rotation dual-phase: 06-03 bar visible at POST_CLOSE(06-03),
    # NOT PRE_OPEN(06-03), and 06-04 future sentinel (close=999.0) invisible!
    writer.write_yearly_frame(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [200300, 200300, 200300, 200300],
                "ticker": ["510300.SH"] * 4,
                "trade_date": [
                    date(2026, 6, 1),
                    date(2026, 6, 2),
                    date(2026, 6, 3),
                    date(2026, 6, 4),
                ],
                "open": [4.0, 4.05, 4.10, 999.0],
                "high": [4.05, 4.12, 4.25, 999.0],
                "low": [3.98, 4.02, 4.08, 999.0],
                "close": [4.00, 4.10, 4.20, 999.0],
                "pre_close": [3.98, 4.00, 4.10, 4.20],
                "volume": [1e7, 1e7, 1.2e7, 9e9],
                "amount": [4e7, 4.1e7, 5.04e7, 9e10],
                "adj_factor": [1.0, 1.0, 1.0, 1.0],
                "adj_status": ["OK"] * 4,
            }
        ),
    )
    svc = MarketsQueryFacade(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    pre_rot = svc.get_etf_rotation(clock=QueryClock.pre_open(date(2026, 6, 3)))
    post_rot = svc.get_etf_rotation(clock=QueryClock.post_close(date(2026, 6, 3)))
    pre_ov = svc.get_etf_rotation(clock=pre_rot.clock, overview=True)
    post_ov = svc.get_etf_rotation(clock=post_rot.clock, overview=True)
    # 1d-only rows stay in full eligible pool & change_rate denominator,
    # NOT in 20d overview top-6 ranking.
    assert pre_ov.groups[0].count == pre_rot.groups[0].count == 1
    assert pre_ov.ranked_count == 0
    assert pre_rot.metric_eligible_counts["change_rate"] == 1
    assert pre_rot.metric_eligible_counts["return_20d"] == 0
    assert post_ov.groups[0].count == post_rot.groups[0].count == 1
    assert post_ov.ranked_count == 0
    assert pre_rot.trade_date == date(2026, 6, 2)
    assert post_rot.trade_date == date(2026, 6, 3)
    pre_item = next(
        it for g in pre_rot.groups for it in g.items if it.instrument_id == 200300
    )
    post_item = next(
        it for g in post_rot.groups for it in g.items if it.instrument_id == 200300
    )
    assert pre_item.close == pytest.approx(4.10)
    assert post_item.close == pytest.approx(4.20)
    assert post_item.pct_change == pytest.approx((4.20 - 4.10) / 4.10)

    quad_june3 = svc.get_macro_quadrants(
        clock=QueryClock.pre_open(date(2026, 6, 3)), lookback_years=1
    )
    assert quad_june3.q4_futures_sentiment.alfred_vintages == ()
    quad_july2 = svc.get_macro_quadrants(
        clock=QueryClock.pre_open(date(2026, 7, 2)), lookback_years=1
    )
    assert len(quad_july2.q4_futures_sentiment.alfred_vintages) == 1


@pytest.mark.unit
@pytest.mark.pit
def test_instrument_risk_profile_zero_lag_etf_nav_matches_exact_date(
    tmp_path: Path,
) -> None:
    """Zero-lag ETF premium uses latest visible unit_nav matching nav_as_of_date."""
    store, cat_store, writer, lake_query = _build_lake(tmp_path)
    d_cut = date(2026, 6, 5)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=200999,
                ticker="510500.SH",
                vendor_code="510500.SH",
                exchange="SSE",
                asset_class="etf",
                name="中证500ETF",
                list_date=date(2020, 1, 1),
                nav_lag_days=0,
            )
        ]
    )
    writer.write_yearly_frame(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [200999],
                "ticker": ["510500.SH"],
                "trade_date": [d_cut],
                "open": [6.0],
                "high": [6.1],
                "low": [5.95],
                "close": [6.06],
                "pre_close": [6.0],
                "volume": [1e7],
                "amount": [6e7],
                "adj_factor": [1.0],
                "adj_status": ["OK"],
            }
        ),
    )
    writer.write_yearly_frame(
        "etf_nav_daily",
        pl.DataFrame(
            {
                "instrument_id": [200999, 200999],
                "ticker": ["510500.SH"] * 2,
                "trade_date": [d_cut, date(2026, 6, 6)],
                "available_date": [d_cut, date(2026, 6, 6)],
                "unit_nav": [6.00, 9.99],
                "accum_nav": [6.00, 9.99],
            }
        ),
    )

    svc = InstrumentRiskProfileQueryService(
        lake_query=lake_query, reference_store=store, catalog_store=cat_store
    )
    prof = svc.get_risk_profile(200999, clock=QueryClock.post_close(d_cut))
    assert prof.nav_lag_days == 0
    assert prof.nav_as_of_date == d_cut
    assert prof.lagged_premium_rate is None
    assert prof.nav_premium_rate == pytest.approx((6.06 - 6.00) / 6.00, abs=1e-6)

    # Direct helper check: trailing null or future row cannot override target_date NAV
    from ditto_features.market_context.etf_rotation import (
        latest_visible_unit_nav_for_date,
    )

    assert (
        latest_visible_unit_nav_for_date(
            [
                {"trade_date": d_cut, "available_date": d_cut, "unit_nav": 6.00},
                {"trade_date": d_cut, "available_date": d_cut, "unit_nav": None},
                {
                    "trade_date": d_cut,
                    "available_date": date(2026, 6, 6),
                    "unit_nav": 9.99,
                },
            ],
            d_cut,
            clock=QueryClock.post_close(d_cut),
        )
        == 6.00
    )


@pytest.mark.parametrize("stale", [None, 0.0, -1.0, float("nan")])
def test_market_prices_select_valid_quotes_within_window(stale: float | None) -> None:
    from ditto_features.market_context.macro_quadrants import (
        compute_fed_liquidity_series,
    )

    old, first, last = date(2020, 1, 3), date(2024, 1, 3), date(2026, 1, 5)
    gold = pl.DataFrame(
        {
            "symbol": ["XAUUSD", "XAUUSD", "AU9999", "AU9999"],
            "trade_date": [old, first, first, last],
            "close": [400.0, stale, 510.0, 520.0],
        }
    )
    index = pl.DataFrame(
        {
            "index_code": ["IXIC", "NDX", "NDX"],
            "trade_date": [old, first, last],
            "close": [1.0, 18000.0, 19000.0],
        }
    )
    prices = compute_fed_liquidity_series(
        lookback_start=first, fred_df=pl.DataFrame(), fx_df=gold, idx_df=index
    )
    assert (prices.gold_symbol, prices.latest_gold_close) == ("AU9999", 520.0)
    assert (prices.nasdaq_symbol, prices.latest_nasdaq_close) == ("NDX", 19000.0)
    assert [(p.gold_close, p.nasdaq_close) for p in prices.points] == [
        (510.0, 18000.0),
        (520.0, 19000.0),
    ]

    missing = compute_fed_liquidity_series(
        lookback_start=first, fred_df=pl.DataFrame(), fx_df=gold.head(2), idx_df=index
    )
    assert missing.gold_symbol is missing.latest_gold_close is None


def _valuation_with_no_daily_yield(
    tmp_path: Path,
) -> tuple[
    ReferenceStore,
    LakeCatalogStore,
    LakePartitionWriter,
    LakeQueryService,
    date,
    date,
    date,
]:
    store, catalog, writer, lake = _build_lake(tmp_path)
    d1, d2, d3 = date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 28)
    _seed_weekdays_calendar(store, date(2026, 12, 1), d3)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                300001, "000300.SH", "000300", "沪深300", "index", "SSE"
            ),
            InstrumentMasterRow(400001, "CN10Y", "CN10Y", "十年期国债", "rate", "CGB"),
        ]
    )
    writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300001],
                "trade_date": [d1],
                "available_date": [d2],
                "pe_ttm": [10.0],
                "pe": [10.0],
                "total_market_cap": [5e13],
                "float_market_cap": [3e13],
                "pb": [1.3],
                "turnover_rate": [0.01],
            }
        ),
        partition_key="2026",
    )
    return store, catalog, writer, lake, d1, d2, d3


@pytest.mark.pit
def test_overview_after_china_macro_repair_without_daily_quotes(tmp_path: Path) -> None:
    store, catalog, writer, lake, d1, d2, d3 = _valuation_with_no_daily_yield(tmp_path)
    markets = MarketsQueryFacade(
        lake_query=lake, reference_store=store, catalog_store=catalog
    )
    clock = QueryClock.post_close(d2)
    before = markets.get_macro_overview(clock=clock).q1_erp_bands
    assert before.latest_erp is None
    writer.write_partition(
        "macro_cn_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["CN_BOND_YIELD_10Y"] * 2,
                "obs_date": [d1, d3],
                "available_date": [d2, d3],
                "value": [0.025, 0.90],
                "frequency": ["daily"] * 2,
            }
        ),
    )
    repaired = markets.get_macro_overview(clock=clock).q1_erp_bands
    assert repaired.latest_erp == pytest.approx(0.075)
    assert repaired.cn_yield_date == d1
    assert repaired.cn_yield is not None
    assert repaired.cn_yield.source == "macro_cn_indicator_vintages"
    assert repaired.cn_yield.observation_count == 1


@pytest.mark.pit
@pytest.mark.parametrize("with_earlier_quote", [True, False])
def test_same_valuation_yields_in_today_and_markets(
    tmp_path: Path, *, with_earlier_quote: bool
) -> None:
    store, catalog, writer, lake, d1, d2, d3 = _valuation_with_no_daily_yield(tmp_path)
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            {
                "instrument_id": [400001] * 3,
                "trade_date": [d1, d2, d3],
                "yield_rate": [0.02, 0.03, 0.90],
            }
        ).tail(3 if with_earlier_quote else 2),
    )
    clock = QueryClock.post_close(d2)
    pulse = (
        TodaySummaryQueryService(
            lake_query=lake,
            reference_store=store,
            catalog_store=catalog,
            account_journal=_seed_390_account_journal(),
        )
        .get_summary(clock=clock)
        .macro_pulse
    )
    markets = MarketsQueryFacade(
        lake_query=lake, reference_store=store, catalog_store=catalog
    )
    macro = markets.get_macro_quadrants(clock=clock)
    assert pulse.cn_10y_date == d2
    assert pulse.cn_10y_yield == pytest.approx(0.03)
    assert pulse.csi300_valuation_date == d1
    assert pulse.csi300_erp == macro.q1_erp_bands.latest_erp
    if with_earlier_quote:
        assert pulse.csi300_erp == pytest.approx(0.08)
        assert pulse.erp_yield_date == macro.q1_erp_bands.cn_yield_date == d1
    else:
        assert pulse.csi300_erp is pulse.erp_yield_date is None
    assert (
        pulse.cn_yield == macro.q2_cn_us_spread.cn_yield == macro.q1_erp_bands.cn_yield
    )
    assert pulse.cn_yield is not None
    assert pulse.cn_yield.last_date == d2
    assert pulse.cn_yield.observation_count == (2 if with_earlier_quote else 1)
    pre = markets.get_macro_quadrants(clock=QueryClock.pre_open(d3))
    post = markets.get_macro_quadrants(clock=QueryClock.post_close(d3))
    assert pre.q2_cn_us_spread.cn_yield == pulse.cn_yield
    assert post.q2_cn_us_spread.cn_yield is not None
    assert post.q2_cn_us_spread.cn_yield.last_date == d3
    assert (
        post.q2_cn_us_spread.cn_yield.observation_count
        == pulse.cn_yield.observation_count + 1
    )


def test_summary_cannot_attach_a_new_generation_to_a_previous_valuation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, catalog, writer, lake = _build_lake(tmp_path)
    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)
    _seed_today_summary_lake(store, writer, d1, d2, d3)
    svc = TodaySummaryQueryService(
        lake_query=lake, reference_store=store, catalog_store=catalog
    )
    before = lake.latest_generation_id()
    from ditto_application.queries.market_yields import MarketYieldReader, YieldSeries

    original = MarketYieldReader.china

    def change_after_read(reader: MarketYieldReader, clock: QueryClock) -> YieldSeries:
        series = original(reader, clock)
        if lake.latest_generation_id() == before:
            writer.write_partition(
                "rate_cn_yield_daily",
                pl.DataFrame(
                    {
                        "instrument_id": [400001],
                        "trade_date": [d1],
                        "yield_rate": [0.03],
                    }
                ),
            )
        return series

    monkeypatch.setattr(MarketYieldReader, "china", change_after_read)
    with pytest.raises(AppConflictError, match="代际已更新"):
        svc.get_summary(clock=QueryClock.post_close(d2))
    fresh = svc.get_summary(clock=QueryClock.post_close(d2))
    assert fresh.lake_generation_id == lake.latest_generation_id() > before
    assert fresh.macro_pulse.csi300_erp == pytest.approx(0.05)


@pytest.mark.pit
def test_macro_overview_chooses_symbols_inside_three_years(tmp_path: Path) -> None:
    store, catalog, writer, lake = _build_lake(tmp_path)
    old, first, last = date(2020, 1, 3), date(2024, 1, 3), date(2026, 1, 5)
    end = date(2026, 1, 6)
    _seed_weekdays_calendar(store, old, end)
    store.upsert_instruments(
        [
            InstrumentMasterRow(310001, "IXIC", "IXIC", "纳斯达克", "index", "NASDAQ"),
            InstrumentMasterRow(310002, "NDX", "NDX", "纳斯达克100", "index", "NASDAQ"),
            InstrumentMasterRow(
                600001, "XAUUSD", "XAUUSD", "黄金现货", "commodity", "SGE"
            ),
            InstrumentMasterRow(600002, "AU9999", "AU9999", "黄金", "commodity", "SGE"),
        ]
    )
    for day, available, gold, nasdaq in (
        (old, date(2020, 1, 6), 400.0, 1.0),
        (first, date(2024, 1, 4), 100.0, 200.0),
        (last, end, 110.0, 180.0),
    ):
        writer.write_partition(
            "commodity_spot_bar_daily",
            pl.DataFrame(
                {
                    "instrument_id": [600001 if day == old else 600002],
                    "trade_date": [day],
                    "available_date": [available],
                    "close": [gold],
                    "change_rate": [0.005],
                }
            ),
            partition_key=str(day.year),
        )
        writer.write_partition(
            "idx_global_bar_daily",
            pl.DataFrame(
                {
                    "instrument_id": [310001 if day == old else 310002],
                    "trade_date": [day],
                    "available_date": [available],
                    "close": [nasdaq],
                    "change_rate": [0.005],
                    "open": [nasdaq],
                    "high": [nasdaq],
                    "low": [nasdaq],
                    "pre_close": [nasdaq],
                }
            ),
            partition_key=str(day.year),
        )
    markets = MarketsQueryFacade(
        lake_query=lake, reference_store=store, catalog_store=catalog
    )
    clock = QueryClock.post_close(end)
    detail = markets.get_macro_quadrants(clock=clock)
    assert (
        detail.q3_fed_liquidity.gold_symbol,
        detail.q3_fed_liquidity.nasdaq_symbol,
    ) == ("XAUUSD", "IXIC")
    with patch.object(lake, "query", wraps=lake.query) as query:
        preview = markets.get_macro_overview(clock=clock)
    assert {
        call.args[0]: call.kwargs.get("start_date")
        for call in query.call_args_list
        if call.args
        and call.args[0]
        in {"fx_bar_daily", "commodity_spot_bar_daily", "idx_global_bar_daily"}
    } == {
        key: date(2023, 1, 6)
        for key in ("fx_bar_daily", "commodity_spot_bar_daily", "idx_global_bar_daily")
    }
    assert preview.lookback_years == detail.lookback_years == 10
    assert (preview.gold_symbol, preview.nasdaq_symbol) == ("AU9999", "NDX")
    assert [
        (p.obs_date, p.gold_close, p.nasdaq_close) for p in preview.price_points
    ] == [(first, 100.0, 200.0), (last, 110.0, 180.0)]


@pytest.mark.pit
@pytest.mark.parametrize(
    ("stage", "earlier_label", "label"),
    [
        ("实施", "实施 · 披露关系待核", "实施 · 披露关系待核"),
        ("完成", "实施 · 披露关系待核", "来源标注“完成” · 办结待核 · 披露关系待核"),
        (" 完成 ", "实施 · 披露关系待核", "来源标注“ 完成 ” · 办结待核 · 披露关系待核"),
        ("", "实施", "股份回购公告"),
        ("  ", "实施", "股份回购公告 · 来源阶段“  ”待核"),
    ],
)
def test_buyback_disclosures_retain_competing_cutoffs_and_relationships(
    tmp_path: Path,
    stage: str,
    earlier_label: str,
    label: str,
) -> None:
    store, catalog, writer, lake = _build_lake(tmp_path)
    _seed_weekdays_calendar(store, date(2026, 5, 1), date(2026, 7, 15))
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                100010, "920627.BJ", "920627", "测试股", "stock", "BSE", board="BSE"
            )
        ]
    )
    day = date(2026, 6, 2)
    earlier = date(2026, 6, 1)
    tomorrow = date(2026, 6, 3)
    frame = pl.DataFrame(
        {
            "instrument_id": [100010] * 5,
            "ann_date": [day, day, day, day, tomorrow],
            "available_date": [tomorrow] * 4 + [date(2026, 6, 4)],
            "event_key": [
                "100010:repurchase:unlinked:1",
                "100010:repurchase:unlinked:2",
                "same",
                "same",
                "other",
            ],
            "is_cancelled": [False] * 4 + [True],
            "superseded_date": [date.max] * 5,
            "cutoff_date": [None, None, earlier, day, None],
            "expiration_date": [date(2026, 12, 31), None, None, None, None],
            "stage": ["预案", "预案", "实施", stage, "终止"],
            "repurchased_shares": [None, 0.0, 100.0, 100.0, None],
            "amount": [None, 0.0, 1500.0, 1500.0, None],
        }
    )
    writer.write_partition("corp_repurchase_events", frame)
    svc = InstrumentRiskProfileQueryService(
        lake_query=lake, reference_store=store, catalog_store=catalog
    )
    events = svc.get_risk_profile(
        100010, clock=QueryClock.post_close(tomorrow), window_days=30
    ).repurchase_events
    assert {(e.proc, e.end_date, e.exp_date, e.amount) for e in events} == {
        ("预案 · 披露关系待核", None, date(2026, 12, 31), None),
        ("预案 · 披露关系待核", None, None, 0),
        (earlier_label, earlier, None, 1500),
        (label, day, None, 1500),
    }
