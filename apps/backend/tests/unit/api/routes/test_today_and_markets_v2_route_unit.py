"""HTTP route unit & PIT tests for Today v2, Markets v2, and Risk Profile routes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import ditto_apps.models.markets as markets_v2_models
import polars as pl
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
)
from ditto_application.queries.markets import MarketsQueryFacade
from ditto_application.queries.today_summary import (
    MacroSentimentPulseView,
    MarketBreadthView,
    TodaySummaryQueryService,
)
from ditto_apps.api.routes import instrument_risk, markets, today
from ditto_apps.middleware import configure_exception_handlers
from ditto_apps.models.markets import (
    ETFRotationGroupResponse,
    ETFRotationItemResponse,
    ETFRotationResponse,
)
from ditto_apps.models.today import TodayStrategySignalItem, TodaySummaryResponse
from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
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
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

_OP_ID_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")


def _iter_route_operation_ids(app: FastAPI) -> list[str | None]:
    result: list[str | None] = []

    def _walk(routes: list[object]) -> None:
        for route in routes:
            if isinstance(route, APIRoute):
                result.append(route.operation_id)
                continue
            inner = getattr(route, "original_router", None)
            if inner is not None:
                _walk(list(inner.routes))

    _walk(list(app.routes))
    return result


class _MemoryJournal:
    def __init__(self) -> None:
        self._accounts: dict[str, AccountDefinition] = {}
        self._events: dict[str, list[AccountEvent]] = {}

    def create_account(self, account: AccountDefinition) -> AccountDefinition:
        self._accounts[account.account_id] = account
        self._events.setdefault(account.account_id, [])
        return account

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


def _seed_app(tmp_path: Path) -> FastAPI:
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    days: list[tuple[date, bool]] = []
    curr = date(2026, 5, 1)
    while curr <= date(2026, 6, 15):
        days.append((curr, curr.weekday() < 5))
        curr += timedelta(days=1)
    ref_store.upsert_trading_calendar("SSE", days)

    lake_root = tmp_path / "data" / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=cat_store)
    lake_query = LakeQueryService(cache=cache, reference_store=ref_store)

    d1, d2, d3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)

    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                100001, "000001.SZ", "000001", "平安银行", "stock", "SZSE"
            ),
            InstrumentMasterRow(
                100002, "600519.SH", "600519", "贵州茅台", "stock", "SSE"
            ),
            InstrumentMasterRow(
                100003, "920627.BJ", "920627", "停牌样例", "stock", "BSE"
            ),
            InstrumentMasterRow(
                100004, "600036.SH", "600036", "缺失样例", "stock", "SSE"
            ),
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
                300300,
                "000300.SH",
                "000300",
                "沪深300",
                "index",
                "SSE",
            ),
        ]
    )

    def _eq(
        iid: int,
        td: date,
        _ts: str,
        close: float,
        pre: float,
        *,
        amount: float = 1e8,
        volume: float = 1e6,
        is_suspended: bool = False,
        adj_status: str = "OK",
    ) -> dict[str, object]:
        return {
            "instrument_id": iid,
            "trade_date": td,
            "open": pre,
            "high": max(close, pre),
            "low": min(close, pre),
            "close": close,
            "pre_close": pre,
            "volume": volume,
            "amount": amount,
            "adj_factor": 1.0,
            "up_limit": pre * 1.1,
            "down_limit": pre * 0.9,
            "limit_rule": "10pct",
            "is_suspended": is_suspended,
            "adj_status": adj_status,
        }

    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            [
                _eq(100001, d1, "000001.SZ", 10.0, 9.8, amount=2e8),
                _eq(100002, d1, "600519.SH", 20.0, 20.0, amount=3e8),
                _eq(100001, d2, "000001.SZ", 13.0, 10.0, amount=4e8),
                _eq(100002, d2, "600519.SH", 21.0, 20.0, amount=5e8),
                _eq(
                    100003,
                    d2,
                    "920627.BJ",
                    10.0,
                    10.0,
                    amount=0.0,
                    volume=0.0,
                    is_suspended=True,
                    adj_status="SUSPECT_JUMP",
                ),
                # Future sentinel on d3
                _eq(100001, d3, "000001.SZ", 88.0, 13.0, amount=9e10),
            ]
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_2021"] * 3,
                "instrument_id": [100001, 100003, 100004],
                "l1_code": ["801780.SI", "801780.SI", "801780.SI"],
                "raw_effective_from": [date(2020, 1, 1)] * 3,
                "effective_from": [date(2020, 1, 1)] * 3,
                "effective_to": [date(9999, 12, 31)] * 3,
                "available_date": [date(2020, 1, 1)] * 3,
            }
        ),
    )
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 200001,
                    "trade_date": d2,
                    "open": 4.0,
                    "high": 4.1,
                    "low": 3.95,
                    "close": 4.08,
                    "pre_close": 4.0,
                    "volume": 1e6,
                    "amount": 4e8,
                    "adj_factor": 1.0,
                    "adj_status": "OK",
                }
            ]
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_nav_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 200001,
                    "trade_date": d2,
                    "available_date": d2,
                    "unit_nav": 4.07,
                    "accum_nav": 4.07,
                    "fund_shares": 1e9,
                    "share_available_date": d2,
                }
            ]
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": [300300, 300300],
                "trade_date": [d1, d2],
                "available_date": [d2, d3],
                "total_market_cap": [5e13, 9e13],
                "float_market_cap": [3e13, 9e13],
                "pe": [12.0, 99.0],
                "pe_ttm": [12.5, 99.0],
                "pb": [1.3, 9.9],
                "turnover_rate": [0.01, 0.09],
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "macro_cn_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["CN_BOND_YIELD_10Y", "CN_BOND_YIELD_10Y"],
                "obs_date": [d1, d2],
                "period_end_date": [d1, d2],
                "available_date": [d1, d2],
                "value": [0.02, 0.02],
                "frequency": ["daily", "daily"],
            }
        ),
    )
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_BOND_YIELD_10Y",
                    "US_FED_BALANCE_SHEET",
                    "US_TREASURY_TGA",
                    "US_FED_ON_RRP",
                ],
                "series_id": ["DGS10", "WALCL", "WTREGEN", "RRPONTSYD"],
                "obs_date": [d1, d1, d1, d1],
                "available_date": [d1, d1, d1, d1],
                "realtime_start": [d1, d1, d1, d1],
                "value": [4.25, 7_200_000.0, 700_000.0, 300.0],
                "is_pit_revised": [False] * 4,
                "frequency": ["daily", "weekly", "weekly", "daily"],
                "unit": ["%", "百万美元", "百万美元", "十亿美元"],
            }
        ),
    )
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [100003, 100003],
                "ann_date": [d1, d3],
                "available_date": [d1, d3],
                "event_key": ["unlock-1", "unlock-2"],
                "is_cancelled": [False, False],
                "superseded_date": [date(9999, 12, 31)] * 2,
                "unlock_date": [date(2026, 6, 12), date(2026, 6, 20)],
                "unlock_shares": [2e6, 8e6],
                "unlock_share_ratio": [0.06, 0.30],
                "holder_name": ["可见股东", "未来股东"],
                "share_type": ["首发限售", "定增限售"],
            }
        ),
    )
    cat_store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bar_daily",
            trade_date=d2,
            instrument_id=100003,
            severity="L2_QUARANTINE_ROW",
            rule_code="ADJ_SUSPECT_JUMP",
            reason="Unexplained adj jump",
            disposition="quarantined",
        )
    )

    journal = _MemoryJournal()
    acct = AccountDefinition(
        account_id="manual-main",
        kind=AccountKind.MANUAL,
        name="主力手工账户",
        currency="CNY",
        opened_at=datetime(2026, 6, 1, tzinfo=UTC),
    )
    journal.create_account(acct)

    def _ev(
        eid: str,
        etype: AccountEventType,
        td: str,
        *,
        iid: InstrumentId | None = None,
        qty: Decimal = Decimal("0"),
        px: Decimal = Decimal("0"),
        gross: Decimal = Decimal("0"),
        fees: Decimal = Decimal("0"),
        tax: Decimal = Decimal("0"),
        net_cash: Decimal | None = None,
    ) -> AccountEvent:
        return create_account_event(
            account=acct,
            draft=AccountEventDraft(
                event_id=eid,
                event_type=etype,
                trade_date=td,
                settlement_date=td,
                # Available by the Shanghai close. 16:00 UTC would be June 3.
                recorded_at=datetime(2026, 6, 2, 7, 0, tzinfo=UTC),
                idempotency_key=f"rk-{eid}",
                actor="user",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=iid,
                quantity=qty,
                price=px,
                gross_amount=gross,
                fees=fees,
                tax=tax,
                net_cash=net_cash,
            ),
        )

    for ev in (
        _ev(
            "e1",
            AccountEventType.OPENING_CASH,
            "2026-06-01",
            gross=Decimal("10000.00"),
            net_cash=Decimal("10000.00"),
        ),
        _ev(
            "e2",
            AccountEventType.OPENING_POSITION,
            "2026-06-01",
            iid=InstrumentId(100001),
            qty=Decimal("100"),
            px=Decimal("10.00"),
            gross=Decimal("1000.00"),
            net_cash=Decimal("0.00"),
        ),
        _ev(
            "e3",
            AccountEventType.OPENING_POSITION,
            "2026-06-01",
            iid=InstrumentId(100002),
            qty=Decimal("100"),
            px=Decimal("20.00"),
            gross=Decimal("2000.00"),
            net_cash=Decimal("0.00"),
        ),
        _ev(
            "e4",
            AccountEventType.DEPOSIT,
            "2026-06-02",
            gross=Decimal("1000.00"),
            net_cash=Decimal("1000.00"),
        ),
        _ev(
            "e5",
            AccountEventType.SELL,
            "2026-06-02",
            iid=InstrumentId(100001),
            qty=Decimal("50"),
            px=Decimal("13.00"),
            gross=Decimal("650.00"),
            fees=Decimal("6.00"),
            tax=Decimal("4.00"),
            net_cash=Decimal("640.00"),
        ),
    ):
        journal.append(ev)

    today_svc = TodaySummaryQueryService(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
        account_journal=journal,
    )
    markets_svc = MarketsQueryFacade(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
    )
    risk_svc = InstrumentRiskProfileQueryService(
        lake_query=lake_query,
        reference_store=ref_store,
        catalog_store=cat_store,
    )

    class _TestProvider(Provider):
        scope = Scope.APP

        @provide
        def provide_today(self) -> TodaySummaryQueryService:
            return today_svc

        @provide
        def provide_markets(self) -> MarketsQueryFacade:
            return markets_svc

        @provide
        def provide_risk(self) -> InstrumentRiskProfileQueryService:
            return risk_svc

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(today.router, prefix="/api/v1")
    app.include_router(markets.router, prefix="/api/v1")
    app.include_router(instrument_risk.router, prefix="/api/v1")
    setup_dishka(make_async_container(_TestProvider()), app)
    return app


@pytest.mark.unit
@pytest.mark.pit
def test_today_route_390_reconciliation_and_operation_ids(
    tmp_path: Path,
) -> None:
    """Verify exact +390 vs +1,390 HTTP JSON response and explicit operation_ids."""
    app = _seed_app(tmp_path)

    raw_ops = _iter_route_operation_ids(app)
    assert all(op is not None for op in raw_ops)
    op_ids = [op for op in raw_ops if op is not None]
    assert sorted(op_ids) == [
        "instruments_get_risk_profile",
        "markets_get_etf_rotation",
        "markets_get_industry_heatmap",
        "markets_get_live_overview",
        "markets_get_macro_quadrants",
        "today_get_summary",
    ]
    assert all(_OP_ID_PATTERN.fullmatch(op) for op in op_ids)

    with TestClient(app) as client:
        r_today = client.get(
            "/api/v1/today/summary",
            params={
                "as_of_date": "2026-06-02",
                "phase": "POST_CLOSE",
                "watchlist_ids": "100001,100003",
            },
        )
        assert r_today.status_code == 200
        body = r_today.json()
        assert body["read_semantics"] == "pit_asof"
        data = body["data"]
        assert data["clock"] == {"as_of_date": "2026-06-02", "phase": "POST_CLOSE"}
        assert data["data_available"] is True

        pnl = data["account_pnl"]
        assert pnl["account_id"] == "manual-main"
        assert Decimal(pnl["prev_equity"]) == Decimal("13000.00")
        assert Decimal(pnl["curr_equity"]) == Decimal("14390.00")
        assert Decimal(pnl["equity_change"]) == Decimal("1390.00")
        assert Decimal(pnl["gross_holding_pnl"]) == Decimal("400.00")
        assert Decimal(pnl["fees_and_taxes"]) == Decimal("-10.00")
        assert Decimal(pnl["daily_holding_pnl_after_fees"]) == Decimal("390.00")
        assert Decimal(pnl["net_external_flow"]) == Decimal("1000.00")
        assert pnl["reconciles"] is True
        assert pnl["valuation_complete"] is True
        assert len(pnl["contributions"]) == 2
        assert data["macro_pulse"]["fed_net_liquidity_bn_usd"] == pytest.approx(6200.0)
        assert data["lake_generation_id"] > 0
        pulse = data["macro_pulse"]
        assert pulse["erp_yield_date"] == "2026-06-01"
        assert pulse["cn_yield"]["source"] == "macro_cn_indicator_vintages"
        assert pulse["cn_yield"]["last_date"] == "2026-06-02"
        assert pulse["us_yield"]["source"] == "macro_us_indicator_vintages"
        alert_flags = {
            a["instrument_id"]: a["alert_flags"] for a in data["watchlist_alerts"]
        }
        assert "LARGE_MOVE_UP" in alert_flags[100001]
        assert "ADJ_QUARANTINED" in alert_flags[100003]
        assert data["active_strategy_signals"] == []

        r_no_acct = client.get(
            "/api/v1/today/summary",
            params={"account_id": "missing-acct"},
        )
        assert r_no_acct.status_code == 404


@dataclass(frozen=True)
class _StrategySignalStub:
    strategy_id: str
    strategy_name: str
    run_id: str
    signal_date: str | date
    summary: str
    target_count: int = 0
    status: str = "completed"


@dataclass(frozen=True)
class _TodaySummaryViewStub:
    clock: QueryClock | None
    data_available: bool
    market_breadth: MarketBreadthView
    account_pnl: None
    macro_pulse: MacroSentimentPulseView
    watchlist_alerts: tuple[object, ...]
    active_strategy_signals: tuple[_StrategySignalStub, ...]
    lake_generation_id: int | None = None
    data_lineage_summary: object | None = None


@pytest.mark.unit
def test_today_route_maps_active_strategy_signals() -> None:
    """GET /api/v1/today/summary maps active_strategy_signals cleanly."""
    view = _TodaySummaryViewStub(
        clock=QueryClock(as_of_date=date(2026, 6, 2), phase="POST_CLOSE"),
        data_available=True,
        market_breadth=MarketBreadthView(
            trade_date=date(2026, 6, 2),
            up_count=1,
            down_count=0,
            flat_count=0,
            valid_count=1,
            suspended_count=0,
            up_ratio=1.0,
            total_turnover_cny=1e9,
            limit_up_count=0,
            limit_down_count=0,
            broken_limit_count=0,
            core_indices=(),
        ),
        account_pnl=None,
        macro_pulse=MacroSentimentPulseView(
            cn_10y_yield=None,
            cn_10y_date=None,
            us_10y_yield=None,
            us_10y_date=None,
            cn_us_10y_spread=None,
            fed_net_liquidity_bn_usd=None,
            fed_liquidity_date=None,
            csi300_pe_ttm=None,
            csi300_erp=None,
            csi300_valuation_date=None,
            a_share_turnover_cny=None,
            limit_up_count=0,
            limit_down_count=0,
        ),
        watchlist_alerts=(),
        active_strategy_signals=(
            _StrategySignalStub(
                strategy_id="strat-etf-rot",
                strategy_name="ETF轮动主力",
                run_id="run-20260602-01",
                signal_date="2026-06-02",
                summary="买入 510300.SH 等 3 只标的",
                target_count=3,
                status="completed",
            ),
            _StrategySignalStub(
                strategy_id="strat-csi300",
                strategy_name="沪深300质量精选",
                run_id="run-20260602-02",
                signal_date=date(2026, 6, 2),
                summary="持有 10 只标的",
                target_count=10,
                status="pending",
            ),
        ),
    )

    class _StubService:
        def get_summary(
            self,
            *,
            clock: QueryClock | None = None,
            account_id: str | None = None,
            watchlist_ids: list[int] | None = None,
            working_ledger_date: date | None = None,
            historical_at: datetime | None = None,
        ) -> _TodaySummaryViewStub:
            del clock, account_id, watchlist_ids
            assert working_ledger_date is None
            assert historical_at == datetime(2026, 6, 2, 12, 30, tzinfo=UTC)
            return view

    class _StubProvider(Provider):
        scope = Scope.APP

        @provide
        def provide_today(self) -> TodaySummaryQueryService:
            return cast(TodaySummaryQueryService, _StubService())

    app = FastAPI()
    configure_exception_handlers(app)
    app.include_router(today.router, prefix="/api/v1")
    setup_dishka(make_async_container(_StubProvider()), app)

    with TestClient(app) as client:
        resp = client.get(
            "/api/v1/today/summary",
            params={"as_of_date": "2026-06-02", "phase": "POST_CLOSE"},
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        validated = TodaySummaryResponse.model_validate(data)
        assert validated.active_strategy_signals == [
            TodayStrategySignalItem(
                strategy_id="strat-etf-rot",
                strategy_name="ETF轮动主力",
                run_id="run-20260602-01",
                signal_date="2026-06-02",
                summary="买入 510300.SH 等 3 只标的",
                target_count=3,
                status="completed",
            ),
            TodayStrategySignalItem(
                strategy_id="strat-csi300",
                strategy_name="沪深300质量精选",
                run_id="run-20260602-02",
                signal_date="2026-06-02",
                summary="持有 10 只标的",
                target_count=10,
                status="pending",
            ),
        ]


@pytest.mark.unit
@pytest.mark.pit
def test_markets_v2_and_risk_profile_routes(tmp_path: Path) -> None:
    """Verify Markets v2 (3 views) and Instrument Risk Profile HTTP routes + PIT."""
    app = _seed_app(tmp_path)
    with TestClient(app) as client:
        r_macro = client.get(
            "/api/v1/markets/macro-quadrants",
            params={"as_of_date": "2026-06-02", "phase": "POST_CLOSE"},
        )
        assert r_macro.status_code == 200
        macro_data = r_macro.json()["data"]
        assert macro_data["q1_erp_bands"]["latest_erp"] == pytest.approx(0.06)
        q1, q2 = macro_data["q1_erp_bands"], macro_data["q2_cn_us_spread"]
        assert q1["cn_yield"] == q2["cn_yield"]
        assert q1["cn_yield_date"] == "2026-06-01"
        assert q2["cn_yield"]["source"] == "macro_cn_indicator_vintages"
        assert q2["cn_yield"]["observation_count"] == 2
        assert q2["cn_yield"]["generation_id"] is not None
        assert q2["cn_yield"]["status"] == "ready"
        assert q2["us_yield"]["source"] == "macro_us_indicator_vintages"
        assert macro_data["q3_fed_liquidity"]["latest_fed_net_liquidity_bn_usd"] == (
            pytest.approx(6200.0)
        )

        r_hm = client.get(
            "/api/v1/markets/industry-heatmap",
            params={"as_of_date": "2026-06-02", "phase": "POST_CLOSE"},
        )
        assert r_hm.status_code == 200
        hm_data = r_hm.json()["data"]
        by_ind = {g["industry_code"]: g for g in hm_data["industries"]}
        bank_c = {c["instrument_id"]: c for c in by_ind["801780.SI"]["constituents"]}
        assert bank_c[100001]["status"] == "active"
        assert bank_c[100003]["status"] == "suspended"
        assert bank_c[100003]["change_rate"] is None
        assert bank_c[100004]["status"] == "missing_quote"
        assert bank_c[100004]["change_rate"] is None
        assert "UNCLASSIFIED" not in by_ind
        assert hm_data["unclassified_summary"] is not None
        assert hm_data["unclassified_summary"]["stock_count"] == 1
        assert hm_data["expected_formal_count"] == 31

        r_etf = client.get(
            "/api/v1/markets/etf-rotation",
            params={"as_of_date": "2026-06-02", "phase": "POST_CLOSE"},
        )
        assert r_etf.status_code == 200
        etf_data = r_etf.json()["data"]
        for slug, detail in (
            ("macro-quadrants", macro_data),
            ("industry-heatmap", hm_data),
            ("etf-rotation", etf_data),
        ):
            path = f"/api/v1/markets/{slug}"
            args = {
                "as_of_date": "2026-06-02",
                "phase": "POST_CLOSE",
                "projection": "overview",
            }
            response = client.get(path, params=args)
            assert response.status_code == 200
            preview = response.json()["data"]
            assert preview["projection"] == "overview"
            assert preview["clock"] == detail["clock"]
            assert preview["lake_generation_id"] == detail["lake_generation_id"]
            if slug == "macro-quadrants":
                assert "q2_cn_us_spread" not in preview
                assert "q4_futures_sentiment" not in preview
                assert preview["q1_erp_bands"] == dict(
                    detail["q1_erp_bands"], points=[]
                )
                assert "price_points" in preview
            elif slug == "industry-heatmap":
                assert preview["unclassified_summary"] == detail["unclassified_summary"]
                assert all(not g["constituents"] for g in preview["industries"])
                assert preview["formal_industry_count"] == len(detail["industries"])
            else:
                assert [g["count"] for g in preview["groups"]] == [
                    g["count"] for g in detail["groups"]
                ]
                assert sum(len(g["items"]) for g in preview["groups"]) <= 6
            assert (
                client.get(path, params={**args, "projection": "invalid"}).status_code
                == 422
            )
        validated_etf = ETFRotationResponse.model_validate(etf_data)
        assert isinstance(validated_etf.groups[0], ETFRotationGroupResponse)
        assert len(etf_data["groups"]) == 6
        assert etf_data["current_quote_count"] == 1
        broad = next(
            g for g in etf_data["groups"] if g["asset_class_group"] == "broad_index"
        )
        assert broad["count"] == 1
        assert broad["items"][0]["ticker"] == "510300.SH"
        assert isinstance(
            next(
                g for g in validated_etf.groups if g.asset_class_group == "broad_index"
            ).items[0],
            ETFRotationItemResponse,
        )
        assert {
            "ETFRotationGroupResponse",
            "ETFRotationItemResponse",
            "ETFRotationResponse",
        }.issubset(markets_v2_models.__all__)
        assert not hasattr(markets_v2_models, "EtfRotationResponse")

        r_risk = client.get(
            "/api/v1/instruments/100003/risk-profile",
            params={
                "as_of_date": "2026-06-02",
                "phase": "POST_CLOSE",
                "window_days": "30",
            },
        )
        assert r_risk.status_code == 200
        risk_data = r_risk.json()["data"]
        assert risk_data["adj_status"] == "SUSPECT_JUMP"
        assert risk_data["is_quarantined"] is True
        assert [e["holder_name"] for e in risk_data["share_float_events"]] == [
            "可见股东"
        ]

        r_risk_404 = client.get("/api/v1/instruments/999999/risk-profile")
        assert r_risk_404.status_code == 404


@pytest.mark.unit
@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/v1/today/summary",
        "/api/v1/markets/macro-quadrants",
        "/api/v1/markets/industry-heatmap",
        "/api/v1/markets/etf-rotation",
        "/api/v1/instruments/100001/risk-profile",
    ],
)
def test_v2_routes_reject_partial_or_invalid_query_clock_with_422(
    tmp_path: Path,
    endpoint: str,
) -> None:
    """Every v2 route fails closed with HTTP 422 on partial or invalid QueryClock."""
    app = _seed_app(tmp_path)
    with TestClient(app) as client:
        # Partial clock: as_of_date without phase
        r1 = client.get(endpoint, params={"as_of_date": "2026-06-02"})
        assert r1.status_code == 422

        # Partial clock: phase without as_of_date
        r2 = client.get(endpoint, params={"phase": "POST_CLOSE"})
        assert r2.status_code == 422

        # Invalid phase token
        r3 = client.get(
            endpoint,
            params={"as_of_date": "2026-06-02", "phase": "MIDDAY"},
        )
        assert r3.status_code == 422

        # Malformed date
        r4 = client.get(
            endpoint,
            params={"as_of_date": "2026-13-45", "phase": "POST_CLOSE"},
        )
        assert r4.status_code == 422
