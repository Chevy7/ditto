"""Batch 1B-2 seeded fixture: Today v2, Markets v2, and Instrument Hub v2.

Runs the production FastAPI app over isolated Data Layer v2 Parquet partitions,
Tier 2 SQLite control store, and SQLite manual account journal (zero mocks).
"""

from __future__ import annotations

import importlib
import math
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
from ditto_apps.registry.fresh_runtime import create_fresh_runtime
from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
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

from tests.system.fixtures.intraday_stub_provider import (
    SHANGHAI_TZ,
    StubIntradaySource,
    install_fixture_intraday_provider,
)

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("today_markets_v2 fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("today_markets_v2 fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "DITTO_WORKSTATION_SQLITE_PATH": str(_state / "workstation/workstation.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

D_PREV = date(2026, 6, 1)
D_CURR = date(2026, 6, 2)
D_HIST = date(2026, 5, 20)
D_FUTURE = date(2026, 6, 5)

STOCK_A_ID = 100001
STOCK_B_ID = 100002
STOCK_C_ID = 100003
STOCK_FLAT_ID = 100004
STOCK_SUSP_ID = 100005
STOCK_MISS_ID = 100006
STOCK_UNCL_ID = 100007
ETF_BROAD_ID = 200001
ETF_QDII_ID = 200002
ETF_GOLD_ID = 200003
BULK_ELECTRONICS_COUNT = 5000
BULK_START_ID = 500001


def _seed_calendar(store: ReferenceStore) -> list[date]:
    days: list[tuple[date, bool]] = []
    open_days: list[date] = []
    cur = date(2025, 12, 15)
    while cur <= date(2026, 6, 15):
        is_open = cur.weekday() < 5
        days.append((cur, is_open))
        if is_open:
            open_days.append(cur)
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    return open_days


def _eq_row(
    iid: int,
    td: date,
    ts_code: str,
    close: float,
    pre_close: float,
    *,
    amount: float = 1e8,
    volume: float = 1e6,
    is_suspended: bool = False,
    is_limit_up: bool = False,
    is_limit_down: bool = False,
    adj_status: str = "OK",
) -> dict[str, object]:
    return {
        "instrument_id": iid,
        "trade_date": td,
        "ticker": ts_code,
        "board": "main",
        "open": pre_close,
        "high": max(close, pre_close),
        "low": min(close, pre_close),
        "close": close,
        "pre_close": pre_close,
        "volume": volume,
        "amount": amount,
        "adj_factor": 1.0,
        "up_limit": round(pre_close * 1.1, 2),
        "down_limit": round(pre_close * 0.9, 2),
        "limit_rule": "main_10pct",
        "is_suspended": is_suspended,
        "is_st": False,
        "is_limit_up": is_limit_up,
        "is_limit_down": is_limit_down,
        "is_one_word_limit": False,
        "adj_status": adj_status,
        "source": "tushare",
    }


def _seed_accounts(state_root: Path) -> None:
    trading_db = state_root / "workstation/workstation.sqlite"
    trading_db.parent.mkdir(parents=True, exist_ok=True)
    with SqliteAccountEventJournal(str(trading_db)) as journal:
        manual = AccountDefinition(
            account_id="manual-main",
            kind=AccountKind.MANUAL,
            name="主手工实盘",
            currency="CNY",
            opened_at=datetime(2026, 6, 1, tzinfo=UTC),
        )
        journal.create_account(manual)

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
                account=manual,
                draft=AccountEventDraft(
                    event_id=event_id,
                    event_type=event_type,
                    trade_date=trade_date,
                    settlement_date=trade_date,
                    recorded_at=datetime(2026, 6, 2, 16, 0, tzinfo=UTC),
                    idempotency_key=f"1b2-{event_id}",
                    actor="system-1b2",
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

        # Day 1 opening: 10,000 cash + 100 A@10 + 100 B@20 + 80 C@10 = 13,800 equity.
        # Day 2 prices: A=13.80 (+380), B=21.00 (+100), C=9.00 (-80) => gross=+400,
        # fees=-10 => +390 holding PnL; +1,000 deposit => +1,390 equity change.
        for ev in (
            _ev(
                "e1",
                AccountEventType.OPENING_CASH,
                D_PREV.isoformat(),
                gross_amount=Decimal("10000.00"),
                net_cash=Decimal("10000.00"),
            ),
            _ev(
                "e2",
                AccountEventType.OPENING_POSITION,
                D_PREV.isoformat(),
                instrument_id=InstrumentId(STOCK_A_ID),
                quantity=Decimal("100"),
                price=Decimal("10.00"),
                gross_amount=Decimal("1000.00"),
                net_cash=Decimal("0.00"),
            ),
            _ev(
                "e3",
                AccountEventType.OPENING_POSITION,
                D_PREV.isoformat(),
                instrument_id=InstrumentId(STOCK_B_ID),
                quantity=Decimal("100"),
                price=Decimal("20.00"),
                gross_amount=Decimal("2000.00"),
                net_cash=Decimal("0.00"),
            ),
            _ev(
                "e4",
                AccountEventType.OPENING_POSITION,
                D_PREV.isoformat(),
                instrument_id=InstrumentId(STOCK_C_ID),
                quantity=Decimal("80"),
                price=Decimal("10.00"),
                gross_amount=Decimal("800.00"),
                net_cash=Decimal("0.00"),
            ),
            _ev(
                "e5",
                AccountEventType.DEPOSIT,
                D_CURR.isoformat(),
                gross_amount=Decimal("1000.00"),
                net_cash=Decimal("1000.00"),
            ),
            _ev(
                "e6",
                AccountEventType.SELL,
                D_CURR.isoformat(),
                instrument_id=InstrumentId(STOCK_A_ID),
                quantity=Decimal("50"),
                price=Decimal("13.80"),
                gross_amount=Decimal("690.00"),
                fees=Decimal("6.00"),
                tax=Decimal("4.00"),
                net_cash=Decimal("680.00"),
            ),
        ):
            journal.append(ev)


def _seed_instruments_and_equity(
    store: ReferenceStore,
    writer: LakePartitionWriter,
    open_days: list[date],
) -> None:
    instruments: list[InstrumentMasterRow] = [
        InstrumentMasterRow(
            STOCK_A_ID, "000001.SZ", "000001", "平安银行", "stock", "SZSE", board="main"
        ),
        InstrumentMasterRow(
            STOCK_B_ID, "600519.SH", "600519", "贵州茅台", "stock", "SSE", board="main"
        ),
        InstrumentMasterRow(
            STOCK_C_ID, "920627.BJ", "920627", "隔离测试股", "stock", "BSE", board="bse"
        ),
        InstrumentMasterRow(
            STOCK_FLAT_ID,
            "600004.SH",
            "600004",
            "平盘样本",
            "stock",
            "SSE",
            board="main",
        ),
        InstrumentMasterRow(
            STOCK_SUSP_ID,
            "600005.SH",
            "600005",
            "停牌样本",
            "stock",
            "SSE",
            board="main",
        ),
        InstrumentMasterRow(
            STOCK_MISS_ID,
            "600006.SH",
            "600006",
            "缺值样本",
            "stock",
            "SSE",
            board="main",
        ),
        InstrumentMasterRow(
            STOCK_UNCL_ID,
            "600007.SH",
            "600007",
            "未归类样本",
            "stock",
            "SSE",
            board="main",
        ),
        InstrumentMasterRow(
            ETF_BROAD_ID,
            "510300.SH",
            "510300",
            "沪深300ETF",
            "etf",
            "SSE",
            etf_category="broad_equity",
            settlement_cycle=1,
            price_limit_rate=0.10,
            nav_lag_days=0,
        ),
        InstrumentMasterRow(
            ETF_QDII_ID,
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
        InstrumentMasterRow(
            ETF_GOLD_ID,
            "518880.SH",
            "518880",
            "黄金ETF",
            "etf",
            "SSE",
            etf_category="gold_commodity",
            settlement_cycle=0,
            price_limit_rate=0.10,
            nav_lag_days=0,
        ),
    ]
    for idx in range(BULK_ELECTRONICS_COUNT):
        iid = BULK_START_ID + idx
        ticker = f"{300000 + idx:06d}"
        instruments.append(
            InstrumentMasterRow(
                iid,
                f"{ticker}.SZ",
                ticker,
                f"电子成分{idx + 1}",
                "stock",
                "SZSE",
                board="chinext",
            )
        )
    store.upsert_instruments(instruments)

    chart_days = [d for d in open_days if date(2026, 4, 1) <= d <= D_CURR]
    eq_rows: list[dict[str, object]] = []
    for day_idx, td in enumerate(chart_days):
        if td == D_PREV:
            eq_rows.append(_eq_row(STOCK_A_ID, td, "000001.SZ", 10.0, 9.8, amount=2e8))
            eq_rows.append(_eq_row(STOCK_B_ID, td, "600519.SH", 20.0, 19.8, amount=3e8))
            eq_rows.append(_eq_row(STOCK_C_ID, td, "920627.BJ", 10.0, 10.0, amount=1e8))
        elif td == D_CURR:
            eq_rows.append(
                _eq_row(
                    STOCK_A_ID,
                    td,
                    "000001.SZ",
                    13.8,
                    10.0,
                    amount=8e8,
                    is_limit_up=True,
                )
            )
            eq_rows.append(_eq_row(STOCK_B_ID, td, "600519.SH", 21.0, 20.0, amount=5e8))
            eq_rows.append(
                _eq_row(
                    STOCK_C_ID,
                    td,
                    "920627.BJ",
                    9.0,
                    10.0,
                    amount=1.2e8,
                    adj_status="SUSPECT_JUMP",
                )
            )
            eq_rows.append(
                _eq_row(STOCK_FLAT_ID, td, "600004.SH", 10.0, 10.0, amount=2e8)
            )
            eq_rows.append(
                _eq_row(
                    STOCK_SUSP_ID,
                    td,
                    "600005.SH",
                    10.0,
                    10.0,
                    amount=0.0,
                    volume=0.0,
                    is_suspended=True,
                )
            )
            eq_rows.append(
                _eq_row(STOCK_UNCL_ID, td, "600007.SH", 9.5, 10.0, amount=1e8)
            )
        else:
            px_a = round(9.2 + (day_idx % 9) * 0.1, 2)
            eq_rows.append(
                _eq_row(
                    STOCK_A_ID,
                    td,
                    "000001.SZ",
                    px_a,
                    round(px_a - 0.05, 2),
                    amount=1.5e8,
                )
            )
            px_c = round(9.8 + (day_idx % 5) * 0.05, 2)
            eq_rows.append(
                _eq_row(
                    STOCK_C_ID,
                    td,
                    "920627.BJ",
                    px_c,
                    round(px_c - 0.02, 2),
                    amount=8e7,
                )
            )

    bulk_ids = [BULK_START_ID + i for i in range(BULK_ELECTRONICS_COUNT)]
    bulk_codes = [f"{300000 + i:06d}.SZ" for i in range(BULK_ELECTRONICS_COUNT)]
    bulk_pre = [10.0 + (i % 40) * 0.5 for i in range(BULK_ELECTRONICS_COUNT)]
    bulk_pct = [((i % 19) - 9) * 0.009 for i in range(BULK_ELECTRONICS_COUNT)]
    bulk_close = [
        round(p * (1.0 + r), 2) for p, r in zip(bulk_pre, bulk_pct, strict=True)
    ]
    bulk_amount = [
        1e7 + ((i * 7919) % 500) * 1e6 for i in range(BULK_ELECTRONICS_COUNT)
    ]
    bulk_df = pl.DataFrame(
        {
            "instrument_id": bulk_ids,
            "trade_date": [D_CURR] * BULK_ELECTRONICS_COUNT,
            "ticker": bulk_codes,
            "board": ["chinext"] * BULK_ELECTRONICS_COUNT,
            "open": bulk_pre,
            "high": [max(c, p) for c, p in zip(bulk_close, bulk_pre, strict=True)],
            "low": [min(c, p) for c, p in zip(bulk_close, bulk_pre, strict=True)],
            "close": bulk_close,
            "pre_close": bulk_pre,
            "volume": [1e5] * BULK_ELECTRONICS_COUNT,
            "amount": bulk_amount,
            "adj_factor": [1.0] * BULK_ELECTRONICS_COUNT,
            "up_limit": [round(p * 1.2, 2) for p in bulk_pre],
            "down_limit": [round(p * 0.8, 2) for p in bulk_pre],
            "limit_rule": ["chinext_20pct"] * BULK_ELECTRONICS_COUNT,
            "is_suspended": [False] * BULK_ELECTRONICS_COUNT,
            "is_st": [False] * BULK_ELECTRONICS_COUNT,
            "is_limit_up": [False] * BULK_ELECTRONICS_COUNT,
            "is_limit_down": [False] * BULK_ELECTRONICS_COUNT,
            "is_one_word_limit": [False] * BULK_ELECTRONICS_COUNT,
            "adj_status": ["OK"] * BULK_ELECTRONICS_COUNT,
            "source": ["tushare"] * BULK_ELECTRONICS_COUNT,
        }
    )
    writer.write_partition(
        "eq_bars_daily",
        pl.concat([pl.DataFrame(eq_rows), bulk_df], how="vertical_relaxed"),
        partition_key="2026",
    )

    bank_ids = [
        STOCK_A_ID,
        STOCK_B_ID,
        STOCK_C_ID,
        STOCK_FLAT_ID,
        STOCK_SUSP_ID,
        STOCK_MISS_ID,
    ]
    bank_codes = [
        "000001.SZ",
        "600519.SH",
        "920627.BJ",
        "600004.SH",
        "600005.SH",
        "600006.SH",
    ]
    total_mem = len(bank_ids) + BULK_ELECTRONICS_COUNT
    writer.write_partition(
        "ref_industry_membership_intervals",
        pl.DataFrame(
            {
                "instrument_id": [*bank_ids, *bulk_ids],
                "ticker": [*bank_codes, *bulk_codes],
                "industry_code": (
                    ["801780.SI"] * len(bank_ids)
                    + ["801080.SI"] * BULK_ELECTRONICS_COUNT
                ),
                "industry_name": (
                    ["银行"] * len(bank_ids) + ["电子"] * BULK_ELECTRONICS_COUNT
                ),
                "effective_from": [date(2020, 1, 1)] * total_mem,
                "effective_to": [None] * total_mem,
            }
        ),
    )

    basic_ids = [*bank_ids, STOCK_UNCL_ID, *bulk_ids]
    basic_codes = [*bank_codes, "600007.SH", *bulk_codes]
    basic_circ_mv = [
        4e11,
        2e12,
        1e10,
        3e10,
        2e10,
        1e10,
        1.5e10,
        *[5e9 + ((i * 104729) % 200) * 1e8 for i in range(BULK_ELECTRONICS_COUNT)],
    ]
    n_basic = len(basic_ids)
    writer.write_partition(
        "eq_valuation_daily",
        pl.DataFrame(
            {
                "instrument_id": basic_ids,
                "trade_date": [D_CURR] * n_basic,
                "ticker": basic_codes,
                "pe": [12.0] * n_basic,
                "pe_ttm": [12.0] * n_basic,
                "pb": [1.5] * n_basic,
                "ps": [2.0] * n_basic,
                "ps_ttm": [2.0] * n_basic,
                "dividend_yield": [0.02] * n_basic,
                "dividend_yield_ttm": [0.02] * n_basic,
                "total_market_cap": basic_circ_mv,
                "float_market_cap": basic_circ_mv,
                "free_float_shares": [1e8] * n_basic,
                "free_float_turnover_rate": [0.02] * n_basic,
                "volume_ratio": [1.0] * n_basic,
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "idx_ths_sector_moneyflow_daily",
        pl.DataFrame(
            {
                "trade_date": [D_CURR, D_CURR],
                "sector_code": ["801780.SI", "801080.SI"],
                "sector_name": ["银行", "电子"],
                "lead_stock": ["000001.SZ", "300000.SZ"],
                "change_rate": [0.04, 0.015],
                "constituent_count": [6, BULK_ELECTRONICS_COUNT],
                "net_buy_amount": [9e8, 2.4e9],
                "net_sell_amount": [4e8, 1.8e9],
                "net_amount": [5e8, 6e8],
            }
        ),
        partition_key="2026",
    )


def _seed_macro(writer: LakePartitionWriter) -> None:
    writer.write_partition(
        "idx_bars_daily",
        pl.DataFrame(
            {
                "index_code": [
                    "IXIC",
                    "000300.SH",
                    "000905.SH",
                    "000852.SH",
                    "399006.SZ",
                    "000300.SH",
                ],
                "trade_date": [D_PREV, D_CURR, D_CURR, D_CURR, D_CURR, D_HIST],
                "market": ["US", "CN", "CN", "CN", "CN", "CN"],
                "open": [17000.0, 3500.0, 5200.0, 5600.0, 1900.0, 3400.0],
                "high": [17100.0, 3550.0, 5260.0, 5660.0, 1950.0, 3440.0],
                "low": [16900.0, 3480.0, 5180.0, 5580.0, 1890.0, 3380.0],
                "close": [17050.0, 3535.0, 5226.0, 5656.0, 1938.0, 3420.0],
                "pre_close": [17000.0, 3500.0, 5200.0, 5600.0, 1900.0, 3400.0],
                "volume": [1e9, 1e8, 1e8, 1e8, 1e8, 1e8],
                "amount": [1e11, 3e11, 2e11, 5e11, 2e11, 2.5e11],
                "change_rate": [0.003, 0.01, 0.005, 0.01, 0.02, 0.006],
            }
        ),
        partition_key="2026",
    )
    writer.write_dataset_frame(
        "idx_valuation_daily",
        pl.DataFrame(
            {
                "index_code": ["000300.SH", "000300.SH", "000300.SH"],
                "trade_date": [D_HIST, D_PREV, D_CURR],
                "total_market_cap": [4.8e13, 5.0e13, 5.1e13],
                "float_market_cap": [2.9e13, 3.0e13, 3.1e13],
                "pe": [12.8, 12.5, 11.8],
                "pe_ttm": [13.0, 12.5, 12.0],
                "pb": [1.3, 1.3, 1.35],
                "turnover_rate": [0.01, 0.01, 0.012],
            }
        ),
    )
    writer.write_partition(
        "macro_cn_indicators_pit",
        pl.DataFrame(
            {
                "indicator_code": ["CN_BOND_YIELD_10Y"] * 3,
                "obs_date": [D_HIST, D_PREV, D_CURR],
                "period_end": [D_HIST, D_PREV, D_CURR],
                "available_date": [D_HIST, D_PREV, D_CURR],
                "value": [0.021, 0.020, 0.019],
                "frequency": ["daily"] * 3,
                "source": ["eastmoney"] * 3,
            }
        ),
    )
    writer.write_partition(
        "macro_us_indicators_pit",
        pl.DataFrame(
            {
                "indicator_code": [
                    "US_BOND_YIELD_10Y",
                    "US_FED_BALANCE_SHEET",
                    "US_TREASURY_TGA",
                    "US_FED_ON_RRP",
                    "US_TIPS_REAL_YIELD_10Y",
                    "US_PAYEMS",
                    "US_PAYEMS",
                ],
                "series_id": [
                    "DGS10",
                    "WALCL",
                    "WTREGEN",
                    "RRPONTSYD",
                    "DFII10",
                    "PAYEMS",
                    "PAYEMS",
                ],
                "obs_date": [
                    D_PREV,
                    D_PREV,
                    D_PREV,
                    D_PREV,
                    D_PREV,
                    date(2026, 4, 1),
                    date(2026, 4, 1),
                ],
                "realtime_start": [
                    D_HIST,
                    D_HIST,
                    D_HIST,
                    D_HIST,
                    D_HIST,
                    date(2026, 5, 1),
                    D_PREV,
                ],
                "realtime_end": [date(9999, 12, 31)] * 7,
                "value": [
                    4.50,
                    7_500_000.0,
                    800_000.0,
                    200.0,
                    2.10,
                    158_000.0,
                    158_250.0,
                ],
                "is_pit_revised": [False, False, False, False, False, True, True],
                "frequency": [
                    "daily",
                    "weekly",
                    "weekly",
                    "daily",
                    "daily",
                    "monthly",
                    "monthly",
                ],
                "unit": [
                    "%",
                    "百万美元",
                    "百万美元",
                    "十亿美元",
                    "%",
                    "千人",
                    "千人",
                ],
            }
        ),
    )
    writer.write_yearly_frame(
        "mkt_fx_commodity_bars_daily",
        pl.DataFrame(
            {
                "symbol": ["USDCNY", "XAUUSD"],
                "trade_date": [D_PREV, D_PREV],
                "category": ["fx", "commodity"],
                "close": [7.22, 2350.0],
                "change_rate": [0.001, 0.005],
                "source": ["tushare", "tushare"],
            }
        ),
    )
    writer.write_partition(
        "fut_index_basis_daily",
        pl.DataFrame(
            {
                "trade_date": [D_CURR] * 4,
                "product": ["IM", "IC", "IF", "IH"],
                "ticker": [
                    "IM2606.CFX",
                    "IC2606.CFX",
                    "IF2606.CFX",
                    "IH2606.CFX",
                ],
                "spot_index_code": [
                    "000852.SH",
                    "000905.SH",
                    "000300.SH",
                    "000016.SH",
                ],
                "futures_close": [5580.0, 5190.0, 3505.0, 2405.0],
                "futures_settle": [5580.0, 5190.0, 3505.0, 2405.0],
                "spot_close": [5610.0, 5210.0, 3510.0, 2400.0],
                "basis": [-30.0, -20.0, -5.0, 5.0],
                "basis_rate": [-0.0053, -0.0038, -0.0014, 0.0021],
                "annualized_basis_rate": [-0.08, -0.05, -0.02, 0.03],
                "volume": [1e5] * 4,
                "open_interest": [2e5] * 4,
            }
        ),
    )
    writer.write_partition(
        "eq_limit_hit_daily",
        pl.DataFrame(
            {
                "instrument_id": [STOCK_A_ID, STOCK_C_ID],
                "trade_date": [D_CURR, D_CURR],
                "ticker": ["000001.SZ", "920627.BJ"],
                "limit_type": ["U", "D"],
                "close": [13.8, 9.0],
                "change_rate": [0.10, -0.10],
                "amount": [8e8, 1.2e8],
                "limit_turnover_amount": [1e7, 1e7],
                "open_times": [0, 0],
                "limit_times": [1, 1],
            }
        ),
        partition_key="2026",
    )


def _seed_etfs(writer: LakePartitionWriter, open_days: list[date]) -> None:
    series_days = [d for d in open_days if d <= D_CURR][-65:]
    lag2_day = series_days[-3]
    etf_rows: list[dict[str, object]] = []
    for idx, td in enumerate(series_days):
        px = round(3.8 * math.exp(0.002 * idx), 4)
        pre_px = round(3.8 * math.exp(0.002 * (idx - 1)), 4) if idx > 0 else px
        etf_rows.append(
            {
                "instrument_id": ETF_BROAD_ID,
                "trade_date": td,
                "ticker": "510300.SH",
                "etf_category": "broad_equity",
                "open": px,
                "high": px,
                "low": px,
                "close": px,
                "pre_close": pre_px,
                "volume": 1e6,
                "amount": 5e8,
                "adj_factor": 1.0,
                "adj_status": "OK",
                "unit_nav": px,
                "accum_nav": px,
                "nav_as_of_date": td,
                "nav_available_date": td,
                "nav_premium_rate": 0.001,
                "lagged_premium_rate": None,
                "fund_shares": 1e9,
                "share_as_of_date": td,
                "share_change_1d": 1e6,
                "est_net_flow_cny": 1e7,
                "settlement_cycle": 1,
                "price_limit_rate": 0.10,
                "source": "tushare",
            }
        )
        q_px = round(1.40 + idx * 0.002, 4)
        q_nav = round(q_px - 0.02, 4)
        nav_avail = D_CURR if td <= lag2_day else D_FUTURE
        etf_rows.append(
            {
                "instrument_id": ETF_QDII_ID,
                "trade_date": td,
                "ticker": "513100.SH",
                "etf_category": "cross_border_qdii",
                "open": q_px,
                "high": q_px,
                "low": q_px,
                "close": q_px,
                "pre_close": round(q_px - 0.002, 4),
                "volume": 5e5,
                "amount": 1.5e8,
                "adj_factor": 1.0,
                "adj_status": "OK",
                "unit_nav": q_nav,
                "accum_nav": q_nav,
                "nav_as_of_date": td,
                "nav_available_date": nav_avail,
                "nav_premium_rate": (q_px - q_nav) / q_nav,
                "lagged_premium_rate": None,
                "fund_shares": 5e8,
                "share_as_of_date": td,
                "share_change_1d": 2e5,
                "est_net_flow_cny": 5e6,
                "settlement_cycle": 0,
                "price_limit_rate": 0.10,
                "source": "tushare",
            }
        )
        etf_rows.append(
            {
                "instrument_id": ETF_GOLD_ID,
                "trade_date": td,
                "ticker": "518880.SH",
                "etf_category": "gold_commodity",
                "open": 5.2,
                "high": 5.25,
                "low": 5.18,
                "close": 5.22,
                "pre_close": 5.20,
                "volume": 4e5,
                "amount": 1.2e8,
                "adj_factor": 1.0,
                "adj_status": "OK",
                "unit_nav": 5.21,
                "accum_nav": 5.21,
                "nav_as_of_date": td,
                "nav_available_date": td,
                "nav_premium_rate": 0.002,
                "lagged_premium_rate": None,
                "fund_shares": 2e8,
                "share_as_of_date": td,
                "share_change_1d": 1e5,
                "est_net_flow_cny": 2e6,
                "settlement_cycle": 0,
                "price_limit_rate": 0.10,
                "source": "tushare",
            }
        )
    writer.write_yearly_frame("etf_bars_nav_daily", pl.DataFrame(etf_rows))


def _seed_risk_and_fundamentals(
    store: LakeCatalogStore, writer: LakePartitionWriter
) -> None:
    store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="eq_bars_daily",
            trade_date=D_CURR,
            instrument_id=STOCK_C_ID,
            ts_code="920627.BJ",
            severity="L2_QUARANTINE_ROW",
            rule_code="ADJ_SUSPECT_JUMP",
            reason="BSE anchor reset to 1.0",
            disposition="quarantined",
        )
    )
    writer.write_partition(
        "corp_share_unlock_events",
        pl.DataFrame(
            {
                "instrument_id": [STOCK_A_ID],
                "ticker": ["000001.SZ"],
                "ann_date": [date(2026, 5, 25)],
                "unlock_date": [date(2026, 6, 15)],
                "unlock_shares": [5_000_000.0],
                "unlock_share_ratio": [0.032],
                "holder_name": ["首发股东甲"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
    )
    writer.write_partition(
        "corp_insider_trade_events",
        pl.DataFrame(
            {
                "instrument_id": [STOCK_A_ID],
                "ticker": ["000001.SZ"],
                "ann_date": [date(2026, 5, 28)],
                "holder_name": ["高管甲"],
                "holder_type": ["P"],
                "trade_direction": ["decrease"],
                "change_shares": [100_000.0],
                "change_ratio": [0.012],
                "post_trade_shares": [900_000.0],
                "post_trade_holding_ratio": [0.09],
                "avg_price": [12.0],
                "total_shares": [10_000_000.0],
                "begin_date": [date(2026, 5, 27)],
                "close_date": [date(2026, 5, 28)],
            }
        ),
    )
    writer.write_partition(
        "corp_repurchase_events",
        pl.DataFrame(
            {
                "instrument_id": [STOCK_A_ID],
                "ticker": ["000001.SZ"],
                "ann_date": [date(2026, 5, 29)],
                "cutoff_date": [date(2026, 5, 29)],
                "expiration_date": [date(2026, 12, 31)],
                "stage": ["实施"],
                "repurchased_shares": [200_000.0],
                "amount": [2_400_000.0],
            }
        ),
    )
    writer.write_partition(
        "fin_earnings_events",
        pl.DataFrame(
            {
                "instrument_id": [STOCK_A_ID],
                "ticker": ["000001.SZ"],
                "event_type": ["forecast"],
                "period_end_date": [date(2026, 6, 30)],
                "ann_date": [date(2026, 6, 1)],
                "net_profit_yoy_min": [0.18],
                "net_profit_yoy_max": [0.28],
                "net_profit_min": [5e8],
                "net_profit_max": [6e8],
                "total_revenue": [2e9],
                "net_profit_parent": [5.5e8],
                "summary": ["略增"],
            }
        ),
    )
    writer.write_partition(
        "fin_metrics_ttm",
        pl.DataFrame(
            {
                "instrument_id": [STOCK_A_ID],
                "ticker": ["000001.SZ"],
                "period_end_date": [date(2026, 3, 31)],
                "first_ann_date": [date(2026, 4, 28)],
                "ann_date": [date(2026, 4, 28)],
                "available_date": [date(2026, 4, 28)],
                "revenue_q": [4.5e10],
                "net_profit_q": [1.3e10],
                "revenue_ttm": [1.8e11],
                "net_profit_ttm": [5.0e10],
                "deducted_net_profit_ttm": [4.8e10],
                "roe_q": [0.038],
                "fcff_ttm": [1.8e9],
                "op_profit_q": [1.5e10],
                "op_profit_ttm": [5.8e10],
                "ocf_q": [1.4e10],
                "ocf_ttm": [5.2e10],
                "deducted_net_profit_q": [1.2e10],
                "fcff_q": [4.5e8],
                "eps_q": [0.65],
                "eps_ttm": [2.55],
                "total_assets": [5.5e12],
                "total_liab": [5.0e12],
                "total_equity": [5.0e11],
                "roe_ttm": [0.148],
                "roa_ttm": [0.012],
                "gross_margin": [0.425],
                "net_margin": [0.283],
                "debt_to_assets": [0.881],
                "current_ratio": [1.2],
                "bps": [25.0],
                "ocfps": [2.6],
                "revenue_yoy_q": [0.086],
                "net_profit_yoy_q": [0.112],
                "op_profit_yoy_q": [0.101],
                "deducted_net_profit_yoy_q": [0.108],
                "eps_yoy_q": [0.095],
                "roe_delta_yoy": [0.004],
                "roe_stability_8q": [0.92],
                "operating_leverage_yoy": [1.15],
                "earnings_smoothness_8q": [0.88],
                "growth_stability_8q": [0.90],
            }
        ),
    )


def _seed(root: Path) -> None:
    state = root / "state"
    create_fresh_runtime(state)
    ref_store = ReferenceStore(state)
    catalog_store = LakeCatalogStore(state)
    writer = LakePartitionWriter(lake_root=state / "lake", catalog_store=catalog_store)
    open_days = _seed_calendar(ref_store)
    _seed_instruments_and_equity(ref_store, writer, open_days)
    _seed_macro(writer)
    _seed_etfs(writer, open_days)
    _seed_risk_and_fundamentals(catalog_store, writer)
    _seed_accounts(state)


_seed(_root)

app = importlib.import_module("ditto_apps.main").app
_live_now = datetime(2026, 6, 4, 10, 15, 0, tzinfo=SHANGHAI_TZ)
install_fixture_intraday_provider(
    app,
    stub=StubIntradaySource(
        now_cst=_live_now,
        default_price_by_symbol={
            "000001.SZ": 102.50,
            "600519.SH": 1520.00,
            "920627.BJ": 18.40,
            "510300.SH": 3.92,
            "513100.SH": 1.48,
            "518880.SH": 5.22,
        },
    ),
    now_cst=_live_now,
)
