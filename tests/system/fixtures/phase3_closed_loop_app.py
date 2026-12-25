"""Batch 3C Phase 3 closed-loop fixture: Screener v2 -> Strategy Studio v3 -> Signals v2
-> Unified 3-Account Ledger (Model/Paper/Manual) -> Review Cockpit -> Portfolio Risk v2.

Runs the real production FastAPI app over isolated Data Layer v2 Parquet partitions,
Tier 2 SQLite control store, SQLite StrategySpec/ScreenerV2/EodSignalV3/NextDayPlan
stores, and SQLite Paper/Manual event journals (zero mocks).
"""

from __future__ import annotations

import importlib
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import polars as pl
from apps.backend.tests.fixtures.fresh_runtime import create_fresh_runtime
from ditto_analysis.research.plans import (
    NextDayPlan,
    PlanCandidateNote,
    PlanScreenerSource,
)
from ditto_analysis.storage.sqlite.research import SQLiteNextDayPlanStore
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.intraday_cache.protocols import (
    LiveAuctionData,
    LiveAuctionPoint,
    LiveFullQuote,
    OrderBookLevel,
)
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.intervals import OPEN_ENDED_SENTINEL
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.paper.session import (
    PaperAutoFollowBinding,
    PaperSession,
    PaperSessionMutation,
    PaperSessionStatus,
)
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.signal_vetoes import SignalVetoInput
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow
from ditto_platform.foundation import SQLiteClient, SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    ScreenerFilterRule,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import (
    ScreenerCandidate,
    ScreenerRunSnapshot,
    ScreenerSpec,
)
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteScreenerStore,
    SQLiteStrategySpecStore,
)

from tests.system.fixtures.intraday_stub_provider import (
    SHANGHAI_TZ,
    StubIntradaySource,
    generate_day_ticks,
    generate_session_5m_bars,
    install_fixture_intraday_provider,
)

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("phase3_closed_loop fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("phase3_closed_loop fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "DITTO_WORKSTATION_SQLITE_PATH": str(_state / "workstation/workstation.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

D_PRIOR = date(2026, 5, 29)
D_START = date(2026, 6, 1)
D_DAY2 = date(2026, 6, 2)
D_DAY3 = date(2026, 6, 3)
D_DAY4 = date(2026, 6, 4)
D_END = date(2026, 6, 5)

PINGAN_ID = 100001
MAOTAI_ID = 100002
STAR_ID = 100003
VETO_ID = 100004

# 12 deterministic A-share stocks across 3 SW L1 industries so cross-sectional
# Rank IC (20d/60d) and Screener v2 ranking have real non-degenerate variance.
_STOCKS: tuple[tuple[int, str, str, str, str, str, str, float, float], ...] = (
    (100001, "000001.SZ", "000001", "平安银行", "SZSE", "main", "银行", 4.0e11, 10.0),
    (
        100002,
        "600519.SH",
        "600519",
        "贵州茅台",
        "SSE",
        "main",
        "食品饮料",
        2.0e12,
        20.0,
    ),
    (100003, "688001.SH", "688001", "华兴源创", "SSE", "star", "电子", 1.5e10, 30.0),
    (100004, "600036.SH", "600036", "招商银行", "SSE", "main", "银行", 9.0e11, 35.0),
    (
        100005,
        "000858.SZ",
        "000858",
        "五粮液",
        "SZSE",
        "main",
        "食品饮料",
        5.5e11,
        140.0,
    ),
    (100006, "002475.SZ", "002475", "立讯精密", "SZSE", "main", "电子", 2.6e11, 38.0),
    (100007, "601398.SH", "601398", "工商银行", "SSE", "main", "银行", 1.8e12, 6.0),
    (
        100008,
        "600887.SH",
        "600887",
        "伊利股份",
        "SSE",
        "main",
        "食品饮料",
        1.7e11,
        28.0,
    ),
    (100009, "002371.SZ", "002371", "北方华创", "SZSE", "main", "电子", 1.9e11, 310.0),
    (100010, "601166.SH", "601166", "兴业银行", "SSE", "main", "银行", 3.8e11, 18.0),
    (
        100011,
        "603288.SH",
        "603288",
        "海天味业",
        "SSE",
        "main",
        "食品饮料",
        2.1e11,
        42.0,
    ),
    (
        100012,
        "300750.SZ",
        "300750",
        "宁德时代",
        "SZSE",
        "chinext",
        "电子",
        9.5e11,
        210.0,
    ),
)

_IND_CODE = {
    "银行": "801780.SI",
    "食品饮料": "801120.SI",
    "电子": "801080.SI",
}


def _seed_calendar(store: ReferenceStore) -> list[date]:
    days: list[tuple[date, bool]] = []
    open_days: list[date] = []
    cur = date(2025, 11, 3)
    while cur <= date(2026, 6, 30):
        is_open = cur.weekday() < 5
        days.append((cur, is_open))
        if is_open:
            open_days.append(cur)
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    return open_days


def _limit_rule(board: str) -> tuple[str, float]:
    if board == "star":
        return "star_20pct", 0.20
    if board == "chinext":
        return "chinext_20pct", 0.20
    return "main_10pct", 0.10


def _seed_lake(
    store: ReferenceStore,
    writer: LakePartitionWriter,
    open_days: list[date],
) -> None:
    instruments = [
        InstrumentMasterRow(
            instrument_id=iid,
            vendor_code=ts_code,
            ticker=symbol,
            name=name,
            asset_class="stock",
            exchange=exchange,
            list_date=date(2015, 1, 5),
            board=board,
        )
        for iid, ts_code, symbol, name, exchange, board, _ind, _mv, _base in _STOCKS
    ]
    instruments.append(
        InstrumentMasterRow(
            instrument_id=3000001,
            vendor_code="000300.SH",
            ticker="000300",
            name="沪深300",
            asset_class="index",
            exchange="SSE",
            list_date=date(2005, 4, 8),
        )
    )
    store.upsert_instruments(instruments)
    store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="sw_pit",
                sector_code=code,
                sector_name=name,
                level=1,
            )
            for name, code in _IND_CODE.items()
        ]
    )

    # Exact OHLC overrides for 000001.SZ & 600519.SH around 2026-05-27..2026-06-05:
    # - 000001.SZ forms a clean 3-bar bullish FVG (May 27 high 9.40 < May 29 low 9.80)
    #   and closes at 10.00 (May 29), 12.00 (Jun 3/5) for exact 248k cash identity.
    # - 600519.SH closes at 20.00 (May 29), 16.00 (Jun 4), 16.20 (Jun 5).
    # - 688001.SH closes at 32.50 (Jun 5) for STAR 200-lot 1R sizing verification.
    exact_ohlc: dict[tuple[int, date], tuple[float, float, float, float, float]] = {
        (PINGAN_ID, date(2026, 5, 25)): (9.50, 9.65, 9.20, 9.35, 1.0e6),
        (PINGAN_ID, date(2026, 5, 26)): (9.35, 9.45, 9.05, 9.20, 1.1e6),
        (PINGAN_ID, date(2026, 5, 27)): (9.20, 9.40, 9.10, 9.35, 1.2e6),
        (PINGAN_ID, date(2026, 5, 28)): (9.45, 9.85, 9.40, 9.75, 2.4e6),
        (PINGAN_ID, D_PRIOR): (9.85, 10.15, 9.80, 10.00, 2.8e6),
        (PINGAN_ID, D_START): (10.00, 10.60, 9.70, 10.50, 3.0e6),
        (PINGAN_ID, D_DAY2): (10.50, 11.50, 10.40, 11.30, 3.2e6),
        (PINGAN_ID, D_DAY3): (11.40, 12.50, 11.20, 12.00, 3.5e6),
        (PINGAN_ID, D_DAY4): (11.90, 12.20, 11.70, 11.90, 2.2e6),
        (PINGAN_ID, D_END): (11.95, 12.30, 11.85, 12.00, 2.6e6),
        (MAOTAI_ID, D_PRIOR): (19.90, 20.20, 19.70, 20.00, 1.8e6),
        (MAOTAI_ID, D_START): (20.00, 20.40, 19.60, 20.10, 1.9e6),
        (MAOTAI_ID, D_DAY2): (20.10, 20.80, 19.20, 19.50, 2.1e6),
        (MAOTAI_ID, D_DAY3): (19.40, 19.60, 17.50, 18.00, 2.5e6),
        (MAOTAI_ID, D_DAY4): (17.80, 18.10, 15.60, 16.00, 2.9e6),
        (MAOTAI_ID, D_END): (16.00, 16.40, 15.80, 16.20, 1.7e6),
        (STAR_ID, D_DAY4): (31.00, 31.80, 30.60, 31.40, 1.6e6),
        (STAR_ID, D_END): (31.60, 33.10, 31.50, 32.50, 2.1e6),
    }

    series_days = [d for d in open_days if date(2026, 1, 5) <= d <= D_END]
    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []

    for stock_idx, (
        iid,
        ts_code,
        _symbol,
        _name,
        _exchange,
        board,
        _ind,
        circ_mv,
        base,
    ) in enumerate(_STOCKS):
        rule_name, lim_pct = _limit_rule(board)
        # Distinct deterministic drift + cyclic modulation per stock so rolling 20d/60d
        # cross-sectional Rank IC produces real finite non-zero IC values.
        drift = 0.0022 * ((stock_idx % 5) - 1.5)
        pre_close = base
        for day_idx, td in enumerate(series_days):
            override = exact_ohlc.get((iid, td))
            if override is not None:
                op, hi, lo, cl, vol = override
            else:
                wave = 1.0 + 0.015 * (((day_idx + stock_idx * 3) % 7) - 3) / 3.0
                cl = round(max(1.0, base * (1.0 + drift * day_idx) * wave), 2)
                op = round(pre_close, 2)
                hi = round(max(op, cl) * 1.015, 2)
                lo = round(min(op, cl) * 0.985, 2)
                vol = 1.2e6 + (stock_idx * 80_000) + ((day_idx % 5) * 90_000)
            eq_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": td,
                    "ticker": ts_code,
                    "board": board,
                    "open": op,
                    "high": hi,
                    "low": lo,
                    "close": cl,
                    "pre_close": pre_close,
                    "volume": vol,
                    "amount": round(vol * cl, 2),
                    "adj_factor": 1.0,
                    "up_limit": round(pre_close * (1.0 + lim_pct), 2),
                    "down_limit": round(pre_close * (1.0 - lim_pct), 2),
                    "limit_rule": rule_name,
                    "is_suspended": False,
                    "is_st": False,
                    "is_limit_up": False,
                    "is_limit_down": False,
                    "is_one_word_limit": False,
                    "adj_status": "OK",
                    "source": "tushare",
                }
            )
            basic_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": td,
                    "ticker": ts_code,
                    "pe": round(10.0 + stock_idx * 2.5, 2),
                    "pe_ttm": round(10.0 + stock_idx * 2.5, 2),
                    "pb": round(1.2 + stock_idx * 0.3, 2),
                    "ps": round(1.8 + stock_idx * 0.2, 2),
                    "ps_ttm": round(1.8 + stock_idx * 0.2, 2),
                    "dividend_yield": 0.025,
                    "dividend_yield_ttm": 0.025,
                    "total_market_cap": circ_mv * 1.05,
                    "float_market_cap": circ_mv,
                    "free_float_shares": circ_mv / max(cl, 1.0),
                    "free_float_turnover_rate": round(
                        0.015 + (stock_idx % 4) * 0.005, 4
                    ),
                    "volume_ratio": 1.15,
                }
            )
            pre_close = cl

    writer.write_partition("eq_bar_daily", pl.DataFrame(eq_rows), partition_key="2026")
    writer.write_partition(
        "eq_valuation_daily", pl.DataFrame(basic_rows), partition_key="2026"
    )
    writer.write_partition(
        "ref_industry_intervals",
        pl.DataFrame(
            {
                "taxonomy": ["sw_pit"] * len(_STOCKS),
                "instrument_id": [s[0] for s in _STOCKS],
                "l1_code": [_IND_CODE[s[6]] for s in _STOCKS],
                "raw_effective_from": [date(2020, 1, 1)] * len(_STOCKS),
                "effective_from": [date(2020, 1, 1)] * len(_STOCKS),
                "effective_to": [OPEN_ENDED_SENTINEL] * len(_STOCKS),
                "available_date": [date(2020, 1, 1)] * len(_STOCKS),
            }
        ),
    )

    idx_rows = []
    idx_prev = 3500.0
    for day_idx, td in enumerate(series_days):
        idx_close = round(3500.0 + day_idx * 1.2, 2)
        idx_rows.append(
            {
                "instrument_id": 3000001,
                "trade_date": td,
                "open": idx_prev,
                "high": round(max(idx_prev, idx_close) + 8.0, 2),
                "low": round(min(idx_prev, idx_close) - 8.0, 2),
                "close": idx_close,
                "pre_close": idx_prev,
                "volume": 1.2e8,
                "amount": 3.0e11,
                "change_rate": round((idx_close - idx_prev) / idx_prev, 6),
            }
        )
        idx_prev = idx_close
    writer.write_partition(
        "idx_bar_daily", pl.DataFrame(idx_rows), partition_key="2026"
    )
    # Seed ready minefield tables with aged benign rows so strict readiness guard passes
    # without excluding any active test stocks in the 30-day window.
    aged_date = date(2025, 1, 15)
    writer.write_partition(
        "corp_share_unlock_events",
        enrich_event_lifecycle_columns(
            "corp_share_unlock_events",
            pl.DataFrame(
                {
                    "instrument_id": [_STOCKS[0][0]],
                    "ann_date": [aged_date],
                    "unlock_date": [date(2025, 2, 1)],
                    "unlock_shares": [100_000.0],
                    "unlock_share_ratio": [0.001],
                    "holder_name": ["历史解禁样本"],
                    "share_type": ["首发原股东限售股份"],
                }
            ),
            reference_store=store,
        ),
    )
    writer.write_partition(
        "corp_insider_trade_events",
        enrich_event_lifecycle_columns(
            "corp_insider_trade_events",
            pl.DataFrame(
                {
                    "instrument_id": [_STOCKS[0][0]],
                    "ann_date": [aged_date],
                    "holder_name": ["历史增持样本"],
                    "holder_type": ["C"],
                    "trade_direction": ["increase"],
                    "change_shares": [50_000.0],
                    "change_ratio": [0.001],
                    "post_trade_shares": [1_000_000.0],
                    "post_trade_holding_ratio": [0.05],
                    "avg_price": [10.0],
                    "begin_date": [aged_date],
                    "close_date": [aged_date],
                }
            ),
            reference_store=store,
        ),
    )
    writer.write_partition(
        "fin_earnings_events",
        enrich_event_lifecycle_columns(
            "fin_earnings_events",
            pl.DataFrame(
                {
                    "instrument_id": [_STOCKS[0][0]],
                    "event_type": ["forecast"],
                    "period_end_date": [date(2024, 12, 31)],
                    "ann_date": [aged_date],
                    "net_profit_yoy_min": [0.15],
                    "net_profit_yoy_max": [0.25],
                    "net_profit_min": [5e8],
                    "net_profit_max": [6e8],
                    "total_revenue": [None],
                    "net_profit_parent": [None],
                    "summary": ["历史预增样本"],
                },
                schema_overrides={
                    "total_revenue": pl.Float64,
                    "net_profit_parent": pl.Float64,
                },
            ),
            reference_store=store,
        ),
    )


def _seed_strategies_screeners_and_signals(
    state_root: Path, store: ReferenceStore
) -> None:
    del store
    workstation_db = state_root / "workstation/workstation.sqlite"
    pool = SQLitePool(str(workstation_db))
    client = SQLiteClient(pool)
    try:
        strategy_store = SQLiteStrategySpecStore(pool)
        strategy_store.init_schema()
        screener_store = SQLiteScreenerStore(pool)
        screener_store.init_schema()
        signal_store = SQLiteEodSignalStore(pool)
        signal_store.init_schema()
        plan_store = SQLiteNextDayPlanStore(client)
        plan_store.init_schema()

        created_ts = datetime(2026, 5, 25, 8, 0, tzinfo=UTC)
        live_spec = StrategySpec(
            strategy_id="strat-v3-live",
            version=1,
            name="A股动量精选 Live",
            description="Phase 3 验收活跃策略: 开启 Paper 自动跟跑与因子 IC 监测",
            universe=UniverseMaskBlock(
                asset_class="stock",
                exclude_st=True,
                exclude_suspended=True,
                min_listing_days=0,
                exclude_one_word_limit=True,
                min_adv_20d=0.0,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="mom_5d",
                        expression="ts_slope(eq.close, 5)",
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                holding_period=5,
                top_k=5,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="weekly",
                enter_rank=5,
                exit_rank=8,
            ),
            execution=ExecutionAssumptionsBlock(),
            state="active",
            auto_follow_paper=True,
            paper_price_mode="next_open",
            created_at=created_ts,
            updated_at=created_ts,
        )
        strategy_store.save(live_spec)

        draft_spec = StrategySpec(
            strategy_id="strat-v3-draft",
            version=1,
            name="趋势反转观察 Draft",
            description="Phase 3 验收草稿策略: 支持 5 积木编辑/快速初筛/激活与克隆",
            universe=UniverseMaskBlock(
                asset_class="stock",
                exclude_st=True,
                exclude_suspended=True,
                min_listing_days=0,
                exclude_one_word_limit=True,
                min_adv_20d=0.0,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="mom_5d",
                        expression="ts_slope(eq.close, 5)",
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                holding_period=5,
                top_k=4,
            ),
            regime=RegimeExitBlock(),
            allocation=AllocationRebalanceBlock(
                allocation_method="equal_weight",
                rebalance_freq="weekly",
                enter_rank=4,
                exit_rank=7,
            ),
            execution=ExecutionAssumptionsBlock(),
            state="draft",
            auto_follow_paper=False,
            paper_price_mode="next_open",
            created_at=created_ts,
            updated_at=created_ts,
        )
        strategy_store.save(draft_spec)

        # Two watched screeners with saved runs on D_DAY4 and D_END -> Added & Exited
        scr_mom = ScreenerSpec(
            screener_id="scr-momentum",
            name="短期强势动量池",
            description="Block 1+2 动量突破观察",
            universe=UniverseMaskBlock(
                asset_class="stock",
                exclude_st=True,
                exclude_suspended=True,
                min_listing_days=0,
                exclude_one_word_limit=True,
                min_adv_20d=0.0,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="mom_5d",
                        expression="ts_slope(eq.close, 5)",
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                top_k=5,
            ),
            filter_rules=(
                ScreenerFilterRule(
                    column="score",
                    operator="gte",
                    threshold=0.0,
                    label="score >= 0.0",
                ),
            ),
        )
        scr_val = ScreenerSpec(
            screener_id="scr-quality",
            name="低估值质量池",
            description="Block 1+2 PE 估值筛选",
            universe=UniverseMaskBlock(
                asset_class="stock",
                exclude_st=True,
                exclude_suspended=True,
                min_listing_days=0,
                exclude_one_word_limit=True,
                min_adv_20d=0.0,
            ),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="val_pe",
                        expression="-eq.pe_ttm",
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                top_k=5,
            ),
            filter_rules=(
                ScreenerFilterRule(
                    column="score",
                    operator="gte",
                    threshold=-50.0,
                    label="score >= -50.0",
                ),
            ),
        )
        screener_store.upsert_watched_filter(scr_mom, updated_at=created_ts)
        screener_store.upsert_watched_filter(scr_val, updated_at=created_ts)

        # Prior (D_DAY4): 000001.SZ + 600519.SH; Current (D_END): 000001.SZ + 688001.SH
        # => 688001.SH is ADDED, 600519.SH is EXITED!
        for run_id, spec, td, cands in (
            (
                "scr-run-mom-d4",
                scr_mom,
                D_DAY4,
                (
                    ScreenerCandidate(
                        PINGAN_ID,
                        "000001.SZ",
                        "平安银行",
                        1,
                        0.85,
                        0.85,
                        0.0,
                        "score",
                        True,
                        11.90,
                    ),
                    ScreenerCandidate(
                        MAOTAI_ID,
                        "600519.SH",
                        "贵州茅台",
                        2,
                        0.42,
                        0.42,
                        0.0,
                        "score",
                        True,
                        16.00,
                    ),
                ),
            ),
            (
                "scr-run-mom-d5",
                scr_mom,
                D_END,
                (
                    ScreenerCandidate(
                        PINGAN_ID,
                        "000001.SZ",
                        "平安银行",
                        1,
                        0.92,
                        0.92,
                        0.0,
                        "score",
                        True,
                        12.00,
                    ),
                    ScreenerCandidate(
                        STAR_ID,
                        "688001.SH",
                        "华兴源创",
                        2,
                        0.78,
                        0.78,
                        0.0,
                        "score",
                        True,
                        32.50,
                    ),
                ),
            ),
            (
                "scr-run-val-d4",
                scr_val,
                D_DAY4,
                (
                    ScreenerCandidate(
                        PINGAN_ID,
                        "000001.SZ",
                        "平安银行",
                        1,
                        -10.0,
                        -10.0,
                        -50.0,
                        "score",
                        True,
                        11.90,
                    ),
                ),
            ),
            (
                "scr-run-val-d5",
                scr_val,
                D_END,
                (
                    ScreenerCandidate(
                        PINGAN_ID,
                        "000001.SZ",
                        "平安银行",
                        1,
                        -10.0,
                        -10.0,
                        -50.0,
                        "score",
                        True,
                        12.00,
                    ),
                    ScreenerCandidate(
                        STAR_ID,
                        "688001.SH",
                        "华兴源创",
                        2,
                        -15.0,
                        -15.0,
                        -50.0,
                        "score",
                        True,
                        32.50,
                    ),
                ),
            ),
        ):
            screener_store.save_run(
                ScreenerRunSnapshot(
                    run_id=run_id,
                    screener_id=spec.screener_id,
                    screener_name=spec.name,
                    spec_hash=spec.spec_hash,
                    trade_date=td,
                    as_of_phase="POST_CLOSE",
                    candidates=cands,
                    created_at=datetime(2026, 6, td.day, 15, 30, tzinfo=UTC),
                )
            )

        # Wave 2 EOD signals for D_START (waterfall) and D_END (Signals Workbench)
        signal_store.save_package(
            EodSignalPackage(
                package_id="pkg-strat-v3-live-2026-06-01",
                strategy_id="strat-v3-live",
                strategy_version=1,
                strategy_name=live_spec.name,
                signal_date=D_START,
                intended_trade_date=D_DAY2,
                spec_hash=live_spec.spec_hash,
                created_at=datetime(2026, 6, 1, 15, 30, tzinfo=UTC),
                items=(
                    EodSignalItem(
                        signal_id="sig-2026-06-01-100001",
                        instrument_id=PINGAN_ID,
                        ticker="000001.SZ",
                        name="平安银行",
                        direction="buy",
                        target_weight=0.25,
                        score=0.91,
                        rank=1,
                        reference_price=10.00,
                        industry="银行",
                    ),
                    EodSignalItem(
                        signal_id="sig-2026-06-01-100004",
                        instrument_id=VETO_ID,
                        ticker="600036.SH",
                        name="招商银行",
                        direction="buy",
                        target_weight=0.20,
                        score=0.72,
                        rank=2,
                        reference_price=35.00,
                        industry="银行",
                    ),
                ),
            )
        )
        signal_store.save_package(
            EodSignalPackage(
                package_id="pkg-strat-v3-live-2026-06-05",
                strategy_id="strat-v3-live",
                strategy_version=1,
                strategy_name=live_spec.name,
                signal_date=D_END,
                intended_trade_date=date(2026, 6, 8),
                spec_hash=live_spec.spec_hash,
                created_at=datetime(2026, 6, 5, 15, 30, tzinfo=UTC),
                items=(
                    EodSignalItem(
                        signal_id="sig-2026-06-05-100001",
                        instrument_id=PINGAN_ID,
                        ticker="000001.SZ",
                        name="平安银行",
                        direction="buy",
                        target_weight=0.25,
                        score=0.92,
                        rank=1,
                        reference_price=12.00,
                        industry="银行",
                    ),
                    EodSignalItem(
                        signal_id="sig-2026-06-05-100003",
                        instrument_id=STAR_ID,
                        ticker="688001.SH",
                        name="华兴源创",
                        direction="buy",
                        target_weight=0.20,
                        score=0.78,
                        rank=2,
                        reference_price=32.50,
                        industry="电子",
                    ),
                ),
            )
        )

        # Persisted signal veto so the 4-leg waterfall has an explicit Veto leg
        veto_store = SQLiteSignalVetoStore(pool)
        veto_store.init_schema()
        veto_store.record_signal_veto(
            SignalVetoInput(
                veto_id="veto-2026-06-02-100004",
                signal_id="sig-2026-06-01-100004",
                strategy_id="strat-v3-live",
                signal_date=D_DAY2,
                instrument_id=VETO_ID,
                ticker="600036.SH",
                direction="buy",
                signal_weight=0.20,
                reference_price=35.00,
                veto_reason_code="ICT_FVG_Unfilled",
                veto_tags=("ICT_FVG",),
                note="前期缺口未回补, 主动否决信号",
                account_id="manual-review",
            )
        )

        # Next-day plans linked to manual-review:
        # - Plan 1 (600519.SH, tagged 违纪_追高) -> confirmed_deviation (sorted first!)
        # - Plan 2 (000001.SZ, tagged ICT_FVG) -> waiting_as_planned (collapsed/second!)
        plan_store.save(
            NextDayPlan(
                observation_date=D_DAY2,
                candidate_notes=(
                    PlanCandidateNote(
                        instrument_id=InstrumentId(MAOTAI_ID),
                        reason="等待回踩 19.0 支撑位, 禁止盘中追高",
                    ),
                ),
                next_day_plan="仅回踩 19.00 后低吸, 绝不突破追高",
                created_at=datetime(2026, 6, 2, 7, 30, tzinfo=UTC),
                account_id="manual-review",
                screener_sources=(
                    PlanScreenerSource(
                        screener_id="scr-momentum",
                        screener_name="短期强势动量池",
                        observation_date=D_DAY2,
                        comparison_date=D_START,
                        change_kind="exited",
                    ),
                ),
                structured_condition="price <= 19.00",
                planned_entry=Decimal("19.00"),
                planned_stop=Decimal("18.00"),
                planned_target=Decimal("22.00"),
                risk_1r=Decimal("1000.00"),
                tags=("PA_BOS_Retest",),
            )
        )
        plan_store.save(
            NextDayPlan(
                observation_date=D_START,
                candidate_notes=(
                    PlanCandidateNote(
                        instrument_id=InstrumentId(PINGAN_ID),
                        reason="多头 FVG 回补确认, 放量启动",
                    ),
                ),
                next_day_plan="10.00 附近按 1R 建仓, 止损 9.00, 目标 13.00",
                created_at=datetime(2026, 6, 1, 7, 30, tzinfo=UTC),
                account_id="manual-review",
                structured_condition="score >= 0.80",
                planned_entry=Decimal("10.00"),
                planned_stop=Decimal("9.00"),
                planned_target=Decimal("13.00"),
                risk_1r=Decimal("1000.00"),
                tags=("ICT_FVG",),
            )
        )
    finally:
        pool.close_all()


def _make_event(
    account: AccountDefinition,
    event_id: str,
    event_type: AccountEventType,
    trade_date: date,
    *,
    instrument_id: InstrumentId | None = None,
    quantity: Decimal = Decimal("0"),
    price: Decimal = Decimal("0"),
    gross_amount: Decimal = Decimal("0"),
    fees: Decimal = Decimal("0"),
    tax: Decimal = Decimal("0"),
    net_cash: Decimal | None = None,
    planned_entry: Decimal | None = None,
    planned_stop: Decimal | None = None,
    planned_target: Decimal | None = None,
    risk_1r: Decimal | None = None,
    tags: tuple[str, ...] = (),
    signal_id: str | None = None,
    executed_at: str | None = None,
    note: str = "",
) -> AccountEvent:
    return create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_id=event_id,
            event_type=event_type,
            trade_date=trade_date.isoformat(),
            settlement_date=trade_date.isoformat(),
            recorded_at=datetime(
                trade_date.year, trade_date.month, trade_date.day, 15, 0, tzinfo=UTC
            ),
            idempotency_key=f"p3-{account.account_id}-{event_id}",
            actor="phase3-fixture",
            source=(
                AccountEventSource.PAPER_ENGINE
                if account.kind is AccountKind.PAPER
                else AccountEventSource.MANUAL_ENTRY
            ),
            instrument_id=instrument_id,
            quantity=quantity,
            price=price,
            gross_amount=gross_amount,
            fees=fees,
            tax=tax,
            net_cash=net_cash,
            planned_entry=planned_entry,
            planned_stop=planned_stop,
            planned_target=planned_target,
            risk_1r=risk_1r,
            tags=tags,
            signal_id=signal_id,
            executed_at=executed_at,
            note=note,
        ),
    )


def _seed_accounts(state_root: Path) -> None:
    workstation_db = state_root / "workstation/workstation.sqlite"
    workstation_db.parent.mkdir(parents=True, exist_ok=True)
    with SqliteAccountEventJournal(str(workstation_db)) as journal:
        # 1. manual-review: exact 240,000 + 10,000 - 2,000 = 248,000 cash identity
        #    for 2026-06-01 ~ 2026-06-05, plus an open 500-share position on D_END
        #    for real /portfolio/risk exposures.
        manual_review = AccountDefinition(
            account_id="manual-review",
            kind=AccountKind.MANUAL,
            name="复盘主实盘账户",
            currency="CNY",
            opened_at=datetime(2026, 5, 29, tzinfo=UTC),
        )
        journal.create_account(manual_review)
        for ev in (
            _make_event(
                manual_review,
                "rev-open",
                AccountEventType.OPENING_CASH,
                D_PRIOR,
                gross_amount=Decimal("240000.00"),
                net_cash=Decimal("240000.00"),
                note="期初资金 240,000",
            ),
            _make_event(
                manual_review,
                "rev-buy-1",
                AccountEventType.BUY,
                D_START,
                instrument_id=InstrumentId(PINGAN_ID),
                quantity=Decimal("1000"),
                price=Decimal("10.00"),
                gross_amount=Decimal("10000.00"),
                net_cash=Decimal("-10000.00"),
                planned_entry=Decimal("10.00"),
                planned_stop=Decimal("9.00"),
                planned_target=Decimal("13.00"),
                risk_1r=Decimal("1000.00"),
                tags=("ICT_FVG",),
                signal_id="sig-2026-06-01-100001",
                executed_at="10:15:20",
                note="按 FVG 结构建仓平安银行",
            ),
            _make_event(
                manual_review,
                "rev-dep-1",
                AccountEventType.DEPOSIT,
                D_DAY2,
                gross_amount=Decimal("10000.00"),
                net_cash=Decimal("10000.00"),
                note="银证转入 +10,000",
            ),
            _make_event(
                manual_review,
                "rev-buy-2",
                AccountEventType.BUY,
                D_DAY2,
                instrument_id=InstrumentId(MAOTAI_ID),
                quantity=Decimal("1000"),
                price=Decimal("20.00"),
                gross_amount=Decimal("20000.00"),
                net_cash=Decimal("-20000.00"),
                planned_entry=Decimal("19.00"),
                planned_stop=Decimal("18.00"),
                planned_target=Decimal("24.00"),
                risk_1r=Decimal("2000.00"),
                tags=("违纪_追高",),
                executed_at="10:30:00",
                note="盘中冲动追高茅台",
            ),
            _make_event(
                manual_review,
                "rev-sell-1",
                AccountEventType.SELL,
                D_DAY3,
                instrument_id=InstrumentId(PINGAN_ID),
                quantity=Decimal("1000"),
                price=Decimal("12.00"),
                gross_amount=Decimal("12000.00"),
                net_cash=Decimal("12000.00"),
                tags=("ICT_FVG",),
                signal_id="sig-2026-06-01-100001",
                executed_at="14:15:00",
                note="达成 +2R 止盈平安银行",
            ),
            _make_event(
                manual_review,
                "rev-sell-2",
                AccountEventType.SELL,
                D_DAY4,
                instrument_id=InstrumentId(MAOTAI_ID),
                quantity=Decimal("1000"),
                price=Decimal("16.00"),
                gross_amount=Decimal("16000.00"),
                net_cash=Decimal("16000.00"),
                tags=("违纪_追高", "违纪_提前止盈"),
                executed_at="14:30:00",
                note="违纪追高后止损离场 -2R",
            ),
            _make_event(
                manual_review,
                "rev-buy-3",
                AccountEventType.BUY,
                D_END,
                instrument_id=InstrumentId(PINGAN_ID),
                quantity=Decimal("500"),
                price=Decimal("12.00"),
                gross_amount=Decimal("6000.00"),
                net_cash=Decimal("-6000.00"),
                planned_entry=Decimal("12.00"),
                planned_stop=Decimal("11.00"),
                planned_target=Decimal("15.00"),
                risk_1r=Decimal("500.00"),
                tags=("PA_BOS_Retest",),
                executed_at="14:45:00",
                note="尾盘留仓 500 股平安银行 (收盘价 12.00, MV=6,000)",
            ),
        ):
            journal.append(ev)

        # 2. manual-exec: isolated interactive account for Signals fill, Manual entry,
        #    CSV import, and reversal preview/confirm without mutating manual-review.
        manual_exec = AccountDefinition(
            account_id="manual-exec",
            kind=AccountKind.MANUAL,
            name="实盘演练手工账户",
            currency="CNY",
            opened_at=datetime(2026, 5, 29, tzinfo=UTC),
        )
        journal.create_account(manual_exec)
        journal.append(
            _make_event(
                manual_exec,
                "exec-open",
                AccountEventType.OPENING_CASH,
                D_PRIOR,
                gross_amount=Decimal("500000.00"),
                net_cash=Decimal("500000.00"),
                note="演练初始资金 500,000",
            )
        )

        # 3. paper-review: Paper account + auto-follow binding for 3-account comparison.
        paper_review = AccountDefinition(
            account_id="paper-review",
            kind=AccountKind.PAPER,
            name="自动跟跑模拟账户",
            currency="CNY",
            opened_at=datetime(2026, 5, 29, tzinfo=UTC),
        )
        journal.create_account(paper_review)
        for ev in (
            _make_event(
                paper_review,
                "pap-open",
                AccountEventType.OPENING_CASH,
                D_PRIOR,
                gross_amount=Decimal("240000.00"),
                net_cash=Decimal("240000.00"),
                note="Paper 初始资金 240,000",
            ),
            _make_event(
                paper_review,
                "pap-buy-1",
                AccountEventType.BUY,
                D_START,
                instrument_id=InstrumentId(PINGAN_ID),
                quantity=Decimal("1000"),
                price=Decimal("10.00"),
                gross_amount=Decimal("10000.00"),
                net_cash=Decimal("-10000.00"),
                signal_id="sig-2026-06-01-100001",
                note="Paper 机械买入",
            ),
            _make_event(
                paper_review,
                "pap-sell-1",
                AccountEventType.SELL,
                D_DAY3,
                instrument_id=InstrumentId(PINGAN_ID),
                quantity=Decimal("1000"),
                price=Decimal("12.00"),
                gross_amount=Decimal("12000.00"),
                net_cash=Decimal("12000.00"),
                signal_id="sig-2026-06-01-100001",
                note="Paper 机械卖出",
            ),
        ):
            journal.append(ev)

    with SqlitePaperSessionStore(str(workstation_db)) as paper_store:
        now = datetime(2026, 5, 29, 9, 0, tzinfo=UTC)
        paper_session = PaperSession(
            session_id="paper-session-review",
            account_id="paper-review",
            strategy_id="strat-v3-live",
            trade_date=D_PRIOR.isoformat(),
            status=PaperSessionStatus.RUNNING,
            revision=1,
            created_at=now,
            updated_at=now,
        )
        paper_store.create_session(
            paper_session,
            PaperSessionMutation(
                session_id="paper-session-review",
                action="create",
                idempotency_key="p3-paper-session-create",
                request_hash="phase3-paper-review",
                resulting_session=paper_session,
            ),
        )
        paper_store.upsert_auto_follow_binding(
            PaperAutoFollowBinding(
                account_id="paper-review",
                strategy_id="strat-v3-live",
                auto_follow=True,
                price_mode="next_open",
                slippage_bps=2.0,
                updated_at=now,
            )
        )


def _seed(root: Path) -> None:
    state = root / "state"
    create_fresh_runtime(state)
    ref_store = ReferenceStore(state)
    catalog_store = LakeCatalogStore(state)
    writer = LakePartitionWriter(lake_root=state / "lake", catalog_store=catalog_store)
    open_days = _seed_calendar(ref_store)
    _seed_lake(ref_store, writer, open_days)
    _seed_strategies_screeners_and_signals(state, ref_store)
    _seed_accounts(state)


_seed(_root)

app = importlib.import_module("ditto_apps.main").app
_p3_now = datetime(2026, 6, 5, 9, 24, 30, tzinfo=SHANGHAI_TZ)
_p3_trade_days = (D_START, D_DAY2, D_DAY3, D_DAY4, D_END)
_p3_pingan_bars = generate_session_5m_bars(_p3_trade_days, base_price=10.0)
_p3_maotai_bars = generate_session_5m_bars(_p3_trade_days, base_price=19.8)
_p3_star_bars = generate_session_5m_bars(_p3_trade_days, base_price=32.5)
install_fixture_intraday_provider(
    app,
    stub=StubIntradaySource(
        now_cst=_p3_now,
        bars_by_symbol={
            "000001.SZ": _p3_pingan_bars,
            "600519.SH": _p3_maotai_bars,
            "688001.SH": _p3_star_bars,
        },
        ticks_by_key={
            ("000001.SZ", td): generate_day_ticks(td, base_price=10.5)
            for td in _p3_trade_days
        }
        | {
            ("600519.SH", td): generate_day_ticks(td, base_price=19.8)
            for td in _p3_trade_days
        },
        default_price_by_symbol={
            "000001.SZ": 12.0,
            "600519.SH": 19.5,
            "688001.SH": 32.5,
            "600036.SH": 35.0,
        },
        quotes_by_symbol={
            "000001.SZ": LiveFullQuote(
                symbol="000001.SZ",
                last_price=12.06,
                pre_close=12.00,
                open_price=12.06,
                high_price=12.10,
                low_price=11.98,
                change_rate=0.005,
                volume_shares=600_000.0,
                amount_cny=7_236_000.0,
                inside_dish_shares=260_000.0,
                outer_disc_shares=340_000.0,
                buy_levels=(
                    OrderBookLevel(
                        price=12.05, volume_shares=50_000.0, amount_cny=602_500.0
                    ),
                    OrderBookLevel(
                        price=12.04, volume_shares=40_000.0, amount_cny=481_600.0
                    ),
                    OrderBookLevel(
                        price=12.03, volume_shares=40_000.0, amount_cny=481_200.0
                    ),
                ),
                sell_levels=(
                    OrderBookLevel(
                        price=12.07, volume_shares=50_000.0, amount_cny=603_500.0
                    ),
                    OrderBookLevel(
                        price=12.08, volume_shares=40_000.0, amount_cny=483_200.0
                    ),
                    OrderBookLevel(
                        price=12.09, volume_shares=40_000.0, amount_cny=483_600.0
                    ),
                ),
                fetched_at=_p3_now,
            ),
            "688001.SH": LiveFullQuote(
                symbol="688001.SH",
                last_price=33.80,
                pre_close=32.50,
                open_price=33.80,
                high_price=33.90,
                low_price=33.50,
                change_rate=0.04,
                volume_shares=420_000.0,
                amount_cny=14_196_000.0,
                inside_dish_shares=150_000.0,
                outer_disc_shares=270_000.0,
                buy_levels=(
                    OrderBookLevel(
                        price=33.78, volume_shares=25_000.0, amount_cny=844_500.0
                    ),
                    OrderBookLevel(
                        price=33.75, volume_shares=20_000.0, amount_cny=675_000.0
                    ),
                ),
                sell_levels=(
                    OrderBookLevel(
                        price=33.82, volume_shares=25_000.0, amount_cny=845_500.0
                    ),
                    OrderBookLevel(
                        price=33.85, volume_shares=20_000.0, amount_cny=677_000.0
                    ),
                ),
                fetched_at=_p3_now,
            ),
        },
        auctions_by_symbol={
            "000001.SZ": LiveAuctionData(
                symbol="000001.SZ",
                trade_date=D_END,
                pre_close=12.00,
                open_price=12.06,
                open_volume_shares=180_000.0,
                open_amount_cny=2_170_800.0,
                open_change_rate=0.005,
                series=(
                    LiveAuctionPoint(
                        time_label="09:20:00",
                        time_seconds=9 * 3600 + 20 * 60,
                        price=12.03,
                        matched_volume_shares=80_000.0,
                        unmatched_volume_shares=5_000.0,
                        unmatched_direction=1,
                    ),
                    LiveAuctionPoint(
                        time_label="09:25:00",
                        time_seconds=9 * 3600 + 25 * 60,
                        price=12.06,
                        matched_volume_shares=180_000.0,
                        unmatched_volume_shares=6_000.0,
                        unmatched_direction=1,
                    ),
                ),
                scale_normalized=1.0,
                frozen=True,
                fetched_at=_p3_now,
            ),
            "688001.SH": LiveAuctionData(
                symbol="688001.SH",
                trade_date=D_END,
                pre_close=32.50,
                open_price=33.80,
                open_volume_shares=260_000.0,
                open_amount_cny=8_788_000.0,
                open_change_rate=0.04,
                series=(
                    LiveAuctionPoint(
                        time_label="09:20:00",
                        time_seconds=9 * 3600 + 20 * 60,
                        price=33.20,
                        matched_volume_shares=110_000.0,
                        unmatched_volume_shares=15_000.0,
                        unmatched_direction=1,
                    ),
                    LiveAuctionPoint(
                        time_label="09:25:00",
                        time_seconds=9 * 3600 + 25 * 60,
                        price=33.80,
                        matched_volume_shares=260_000.0,
                        unmatched_volume_shares=32_000.0,
                        unmatched_direction=1,
                    ),
                ),
                scale_normalized=1.0,
                frozen=True,
                fetched_at=_p3_now,
            ),
        },
    ),
    now_cst=_p3_now,
    cache_dir=_root / "cache",
)
