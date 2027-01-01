"""Stage N3 V15 Decision Workbench real-backend fixture (zero mocks).

Seeds isolated Data Lake v2 Parquet partitions, Tier-2 SQLite control store,
SQLite trading.sqlite v3 (multi-fill plans, calendar, watchlist, study drafts,
blind replay bars), Screener v2 crossing snapshots, Strategy v3 & Backtest runs
for all 17 authoritative production routes and Stage N3 E2E journeys.
"""

from __future__ import annotations

import importlib
import json
import math
import os
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType

import polars as pl
from apps.backend.tests.fixtures.fresh_runtime import create_fresh_runtime
from ditto_analysis.storage.sqlite.research import SqliteResearchWorkspaceStore
from ditto_analysis.workspace import ResearchStudyDraftRecord
from ditto_apps.models.backtest import FeeBillResponse
from ditto_apps.registry.infra.workstation_storage import (
    initialize_workstation_storage,
)
from ditto_backtest.audit.collector import ExecutionAuditCollector
from ditto_backtest.statistics.alpha import compute_alpha_statistics
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.corporate_events import enrich_event_lifecycle_columns
from ditto_data.lake.intervals import OPEN_ENDED_SENTINEL
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_execution.contracts import (
    SignalExecutionPlanRecord,
)
from ditto_execution.paper.session import (
    PaperAutoFollowBinding,
    PaperSession,
    PaperSessionMutation,
    PaperSessionStatus,
)
from ditto_execution.paper.sqlite_store import SqlitePaperSessionStore
from ditto_execution.signal_vetoes import SignalVetoInput
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_execution.storage.sqlite.signal_plans import SqliteSignalExecutionPlanStore
from ditto_execution.storage.sqlite.signal_vetoes import SQLiteSignalVetoStore
from ditto_kernel.identity import InstrumentId
from ditto_kernel.order import OrderSide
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
from ditto_portfolio.accounting.account import AccountView
from ditto_portfolio.accounting.cash import CashBook
from ditto_portfolio.accounting.fills import FillEvent
from ditto_strategy.models import ArtifactKind, StrategyArtifactRecord
from ditto_strategy.runs.models import StrategyRunRecord
from ditto_strategy.specs.models import (
    AllocationRebalanceBlock,
    AlphaFactorTerm,
    AlphaRankingBlock,
    ExecutionAssumptionsBlock,
    RegimeExitBlock,
    StrategySpec,
    UniverseMaskBlock,
)
from ditto_strategy.specs.screener import (
    ScreenerCandidate,
    ScreenerRunSnapshot,
    ScreenerSpec,
)
from ditto_strategy.specs.store import (
    EodDataLineageSummary,
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteScreenerStore,
    SQLiteStrategySpecStore,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactWriter,
)
from ditto_strategy.storage.sqlite.strategy_run_store import SQLiteStrategyRunWriter

from tests.system.fixtures.intraday_stub_provider import (
    SHANGHAI_TZ,
    StubIntradaySource,
    install_fixture_intraday_provider,
)

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("n3_v15_workbench fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("n3_v15_workbench fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "DITTO_WORKSTATION_SQLITE_PATH": str(_state / "workstation/workstation.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

D_PREV = date(2026, 6, 4)
D_END = date(2026, 6, 5)
D_START = date(2026, 6, 1)
D_DAY2 = date(2026, 6, 2)
D_DAY3 = date(2026, 6, 3)
D_PRIOR = date(2026, 5, 29)

MAOTAI_ID = 100001
SMIC_ID = 100002
CATL_ID = 100003
HALT_ID = 100004
QDII_ETF_ID = 200001
CSI_300_ETF_ID = 200002

_STOCKS: tuple[tuple[int, str, str, str, str, str, str, float, float], ...] = (
    (
        100001,
        "600519.SH",
        "600519",
        "贵州茅台",
        "SSE",
        "main",
        "食品饮料",
        2.0e12,
        60.0,
    ),
    (100002, "688981.SH", "688981", "中芯国际", "SSE", "star", "电子", 6.5e11, 95.64),
    (
        100003,
        "300750.SZ",
        "300750",
        "宁德时代",
        "SZSE",
        "chinext",
        "电子",
        9.5e11,
        210.0,
    ),
    (100004, "000001.SZ", "000001", "平安银行", "SZSE", "main", "银行", 4.0e11, 12.0),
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
    (100006, "603501.SH", "603501", "韦尔股份", "SSE", "main", "电子", 2.6e11, 38.0),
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
    (100012, "600036.SH", "600036", "招商银行", "SSE", "main", "银行", 9.0e11, 35.0),
)
_IND_CODE = {"银行": "801780.SI", "食品饮料": "801120.SI", "电子": "801080.SI"}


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


def _write_yearly(
    writer: LakePartitionWriter, dataset: str, rows: Sequence[Mapping[str, object]]
) -> None:
    for yr in (2025, 2026):
        subset = [
            r
            for r in rows
            if isinstance(r["trade_date"], date) and r["trade_date"].year == yr
        ]
        if subset:
            writer.write_partition(dataset, pl.DataFrame(subset), partition_key=str(yr))


def _seed_lake(
    store: ReferenceStore,
    writer: LakePartitionWriter,
    open_days: list[date],
) -> list[date]:
    active_days = [d for d in open_days if d <= D_END]
    masters = [
        InstrumentMasterRow(
            instrument_id=iid,
            vendor_code=ts,
            ticker=ticker,
            name=name,
            asset_class="stock",
            exchange=exch,
            board=board,
            list_date=date(2020, 1, 1),
            is_active=True,
        )
        for iid, ts, ticker, name, exch, board, _, _, _ in _STOCKS
    ]
    masters.extend(
        [
            InstrumentMasterRow(
                instrument_id=CSI_300_ETF_ID,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board="etf",
                list_date=date(2020, 1, 1),
                is_active=True,
                etf_category="broad_equity",
            ),
            InstrumentMasterRow(
                instrument_id=QDII_ETF_ID,
                vendor_code="513100.SH",
                ticker="513100",
                name="纳指ETF",
                asset_class="etf",
                exchange="SSE",
                board="etf",
                list_date=date(2020, 1, 1),
                is_active=True,
                etf_category="cross_border_qdii",
                settlement_cycle=0,
                price_limit_rate=0.10,
            ),
            InstrumentMasterRow(
                instrument_id=3000001,
                vendor_code="000300.SH",
                ticker="000300",
                name="沪深300",
                asset_class="index",
                exchange="SSE",
                list_date=date(2005, 4, 8),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=8000001,
                vendor_code="CN10Y",
                ticker="CN10Y",
                name="China Sovereign Bond Yield 10Y",
                asset_class="rate",
                exchange="CHINABOND",
                is_active=True,
            ),
        ]
    )
    store.upsert_instruments(masters)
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

    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    fin_rows: list[dict[str, object]] = []

    for idx_s, (iid, ts, _t, _n, _e, board, ind_name, mcap, target_px) in enumerate(
        _STOCKS
    ):
        limit_rule = (
            "star_20pct"
            if board == "star"
            else ("chinext_20pct" if board == "chinext" else "main_10pct")
        )
        limit_pct = 0.20 if board in ("star", "chinext") else 0.10
        n_days = len(active_days)
        for t_idx, d in enumerate(active_days):
            # Deterministic cross-sectional variation across 2025-11..2026-06
            # so monthly IC, Q4/Q5 & Top-2 ablation stay non-degenerate.
            phase_shift = 0.008 * math.sin((t_idx / 9.0) + idx_s * 0.65)
            # Invert ranks in 2026-03 & 2026-05 for negative IC months.
            month_flip = -1.0 if d.month in (3, 5) else 1.0
            trend = month_flip * 0.0008 * (idx_s - 5.5)
            # Anchor final D_END price precisely to target_px.
            if d == D_END:
                close = target_px
                pre = round(target_px * 0.99, 4)
            else:
                frac = (t_idx + 1) / max(n_days, 1)
                close = round(
                    max(
                        2.0,
                        target_px * (0.88 + 0.12 * frac + phase_shift + trend * 8.0),
                    ),
                    4,
                )
                pre = round(
                    max(2.0, close * (1.0 - 0.004 * math.cos(t_idx + idx_s))), 4
                )
            is_susp = iid == HALT_ID and d >= D_PREV
            vol = 0.0 if is_susp else 1_500_000.0 + idx_s * 100_000.0
            eq_rows.append(
                {
                    "instrument_id": iid,
                    "trade_date": d,
                    "ticker": ts,
                    "board": board,
                    "open": round(pre, 4),
                    "high": round(max(pre, close) * 1.012, 4),
                    "low": round(min(pre, close) * 0.988, 4),
                    "close": close,
                    "pre_close": pre,
                    "volume": vol,
                    "amount": round(vol * close, 2),
                    "adj_factor": 1.0,
                    "up_limit": round(pre * (1.0 + limit_pct), 2),
                    "down_limit": round(pre * (1.0 - limit_pct), 2),
                    "limit_rule": limit_rule,
                    "is_suspended": is_susp,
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
                    "trade_date": d,
                    "ticker": ts,
                    "pe": 14.0 + idx_s * 1.5,
                    "pe_ttm": 13.5 + idx_s * 1.5,
                    "pb": 1.6 + idx_s * 0.2,
                    "ps": 2.2,
                    "ps_ttm": 2.2,
                    "dividend_yield": 0.025,
                    "dividend_yield_ttm": 0.025,
                    "total_market_cap": mcap * 1.15,
                    "float_market_cap": mcap,
                    "free_float_shares": mcap / max(close, 1.0),
                    "free_float_turnover_rate": 0.015 + idx_s * 0.002,
                    "volume_ratio": 1.0,
                }
            )
        ind_rows.append(
            {
                "taxonomy": "sw_pit",
                "instrument_id": iid,
                "l1_code": _IND_CODE[ind_name],
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": OPEN_ENDED_SENTINEL,
                "available_date": date(2020, 1, 1),
            }
        )
        fin_rows.append(
            {
                "instrument_id": iid,
                "ticker": ts,
                "period_end_date": date(2025, 9, 30),
                "first_ann_date": active_days[0],
                "ann_date": active_days[0],
                "available_date": active_days[0],
                "revenue_q": 2.5e9 + idx_s * 1.5e8,
                "net_profit_q": 3.2e8 + idx_s * 2.5e7,
                "revenue_ttm": 1.0e10 + idx_s * 6.0e8,
                "net_profit_ttm": 1.3e9 + idx_s * 1.0e8,
                "deducted_net_profit_ttm": 1.2e9 + idx_s * 9.0e7,
                "roe_q": 0.02 + ((idx_s * 5) % 11) * 0.004,
                "fcff_ttm": 9.0e8 + idx_s * 8.0e7,
                "roe_ttm": 0.08 + ((idx_s * 5) % 11) * 0.015,
                "roa_ttm": 0.04 + ((idx_s * 3) % 9) * 0.006,
                "gross_margin": 0.25 + ((idx_s * 7) % 11) * 0.02,
                "revenue_yoy_q": 0.12,
                "net_profit_yoy_q": 0.15,
            }
        )

    _write_yearly(writer, "eq_bar_daily", eq_rows)
    _write_yearly(writer, "eq_valuation_daily", basic_rows)
    writer.write_partition("ref_industry_intervals", pl.DataFrame(ind_rows))
    writer.write_partition("fin_metric_vintages", pl.DataFrame(fin_rows))

    # Seed ETF bar + NAV daily for QDII 513100.SH (T-1 lag)
    etf_bar_rows = [
        {
            "instrument_id": QDII_ETF_ID,
            "trade_date": d,
            "open": round(1.50 + idx * 0.001, 4),
            "high": round(1.52 + idx * 0.001, 4),
            "low": round(1.49 + idx * 0.001, 4),
            "close": round(1.51 + idx * 0.001, 4),
            "pre_close": round(1.50 + idx * 0.001, 4),
            "volume": 2_000_000.0,
            "amount": 3_020_000.0,
            "adj_factor": 1.0,
            "adj_status": "OK",
        }
        for idx, d in enumerate(active_days[:-1])
    ]
    etf_nav_rows = [
        {
            "instrument_id": QDII_ETF_ID,
            "trade_date": d,
            "available_date": active_days[min(len(active_days) - 1, idx + 1)],
            "unit_nav": round(1.505 + idx * 0.001, 4),
            "accum_nav": round(1.505 + idx * 0.001, 4),
            "fund_shares": 1.2e9,
            "share_available_date": d,
        }
        for idx, d in enumerate(active_days[:-1])
    ]
    _write_yearly(writer, "etf_bar_daily", etf_bar_rows)
    _write_yearly(writer, "etf_nav_daily", etf_nav_rows)

    # Seed idx_bar_daily (000300.SH), idx_valuation_daily & rate_cn_yield_daily.
    idx_rows: list[dict[str, object]] = []
    idx_px = 3800.0
    for t_idx, d in enumerate(active_days):
        prev_px = idx_px
        ret = -0.008 if d.month in (3, 5) else 0.003 * math.sin(t_idx / 6.0) + 0.001
        idx_px = round(max(2500.0, prev_px * (1.0 + ret)), 2)
        idx_rows.append(
            {
                "instrument_id": 3000001,
                "trade_date": d,
                "open": prev_px,
                "high": round(max(prev_px, idx_px) * 1.005, 2),
                "low": round(min(prev_px, idx_px) * 0.995, 2),
                "close": idx_px,
                "pre_close": prev_px,
                "change_rate": ret,
                "volume": 2.0e9,
                "amount": 2.5e11,
            }
        )
    _write_yearly(writer, "idx_bar_daily", idx_rows)
    writer.write_partition(
        "idx_constituent_weight_monthly",
        pl.DataFrame(
            [
                {
                    "index_instrument_id": 3000001,
                    "instrument_id": iid,
                    "obs_date": active_days[0],
                    "available_date": active_days[0],
                    "weight": 1.0 / len(_STOCKS),
                }
                for iid, _ts, *_ in _STOCKS
            ]
        ),
        partition_key="2025",
    )
    writer.write_dataset_frame(
        "idx_valuation_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 3000001,
                    "trade_date": d,
                    "available_date": d,
                    "total_market_cap": 5.0e13,
                    "float_market_cap": 3.0e13,
                    "pe": 12.0 if t_idx < len(active_days) // 2 else 18.5,
                    "pe_ttm": 12.0 if t_idx < len(active_days) // 2 else 18.5,
                    "pb": 1.35,
                    "turnover_rate": 0.009,
                }
                for t_idx, d in enumerate(active_days)
            ]
        ),
    )
    writer.write_partition(
        "rate_cn_yield_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 8000001,
                    "trade_date": d,
                    "yield_rate": 0.0215,
                }
                for d in active_days
            ]
        ),
    )

    # Calendar corporate events in 2026-06:
    # 1) Active holding 600519.SH (700 shares) cash dividend on 2026-06-18.
    writer.write_partition(
        "corp_dividend_events",
        enrich_event_lifecycle_columns(
            "corp_dividend_events",
            pl.DataFrame(
                {
                    "instrument_id": [MAOTAI_ID],
                    "period_end_date": [date(2025, 12, 31)],
                    "ann_date": [date(2026, 6, 1)],
                    "imp_ann_date": [date(2026, 6, 1)],
                    "ex_date": [date(2026, 6, 18)],
                    "record_date": [date(2026, 6, 17)],
                    "pay_date": [date(2026, 6, 18)],
                    "cash_div_per_share_pretax": [23.88],
                    "stock_div_per_share": [0.0],
                    "stage": ["实施"],
                }
            ),
            reference_store=store,
        ),
        partition_key="all",
        source="tushare",
    )
    # 2) Exited holding 300750.SZ unlock on 2026-06-22 (alert cleared).
    writer.write_partition(
        "corp_share_unlock_events",
        enrich_event_lifecycle_columns(
            "corp_share_unlock_events",
            pl.DataFrame(
                {
                    "instrument_id": [CATL_ID],
                    "ann_date": [date(2026, 6, 2)],
                    "unlock_date": [date(2026, 6, 22)],
                    "unlock_shares": [3_200_000.0],
                    "unlock_share_ratio": [0.028],
                    "holder_name": ["首发战略投资者"],
                    "share_type": ["首发原股东限售股份"],
                }
            ),
            reference_store=store,
        ),
        partition_key="all",
        source="tushare",
    )
    return active_days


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
            idempotency_key=f"n3-{account.account_id}-{event_id}",
            actor="n3-fixture",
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


def _seed_backtest_runs(
    state_root: Path, active_days: list[date], artifacts_root: Path
) -> None:
    meta_pool = SQLitePool(str(state_root / "workstation/workstation.sqlite"))
    try:
        run_writer = SQLiteStrategyRunWriter(meta_pool)
        run_writer.init_schema()
        art_writer = SQLiteStrategyArtifactWriter(meta_pool)
        art_writer.init_schema()

        # Use last 40 trading days with deliberate first divergence on index 20
        div_idx = 20

        for run_id in (
            "n3-bt-base",
            "n3-bt-var",
            "n3-bt-matched",
            "n3-bt-units",
            "n3-bt-gap",
            "n3-bt-history",
        ):
            window_days = (
                [d for d in active_days if date(2026, 2, 16) <= d <= date(2026, 5, 6)]
                if run_id == "n3-bt-history"
                else active_days[-40:]
            )
            div_date = window_days[div_idx].isoformat()
            is_variant = run_id == "n3-bt-var"
            run_dir = artifacts_root / "backtest-reports" / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            nav_rows: list[dict[str, object]] = []
            principal = 1_000_000.0
            audit = ExecutionAuditCollector()
            unit_nav = 1.0
            for i, d in enumerate(window_days):
                daily_ret = 0.0022 if i % 2 == 0 else -0.0008
                if is_variant and i == div_idx:
                    daily_ret += 0.0065  # +0.65pp clear first-divergence day
                elif is_variant and div_idx < i <= div_idx + 5:
                    daily_ret += 0.0025  # distinct post-5d impact
                unit_nav = round(unit_nav * (1.0 + daily_ret), 6)
                # Preserve the original per-unit path. The report and NAV file
                # both use CNY, matching the execution engine's account NAV.
                nav = round(unit_nav * principal, 2)
                audit.record_account_view(
                    d.isoformat(),
                    AccountView(
                        positions=MappingProxyType({}),
                        cash=CashBook(available=nav, settled=nav, frozen=0.0),
                        total_value=nav,
                        nav=nav,
                        exposure=0.0,
                    ),
                )
                # One old per-unit export, one frozen index path, and an explicit
                # missing index close. Keep the report on the same account basis.
                row_nav: dict[str, object] = {
                    "trade_date": d.isoformat(),
                    "nav": unit_nav if run_id == "n3-bt-units" else nav,
                }
                if run_id == "n3-bt-matched":
                    row_nav["benchmark_nav"] = 3000.0 + 2 * i
                nav_rows.append(row_nav)
            pl.DataFrame(nav_rows).write_parquet(run_dir / "nav.parquet")

            fills = [
                {
                    "fill_id": f"{run_id}-fill-1",
                    "order_id": f"{run_id}-ord-1",
                    "trade_date": div_date,
                    "instrument_id": MAOTAI_ID,
                    "symbol": "600519.SH",
                    "direction": "buy",
                    "quantity": 500,
                    "price": 60.0 if not is_variant else 59.4,
                    "commission": 7.50 if not is_variant else 7.425,
                    "stamp_duty": 0.0,
                    "transfer_fee": 0.30 if not is_variant else 0.297,
                    "total_fee": 7.80 if not is_variant else 7.722,
                    "slippage": 0.0,
                    "schedule": {
                        "instrument_id": MAOTAI_ID,
                        "as_of_date": div_date,
                        "commission_rate": 0.00025,
                        "min_commission": 5.0,
                        "stamp_duty_rate": 0.0005,
                        "transfer_fee_rate": 0.00001,
                        "transfer_fee_per_share": 0.0,
                    },
                },
                {
                    "fill_id": f"{run_id}-fill-2",
                    "order_id": f"{run_id}-ord-2",
                    "trade_date": window_days[div_idx + 2].isoformat(),
                    "instrument_id": SMIC_ID,
                    "symbol": "688981.SH",
                    "direction": "sell",
                    "quantity": 300,
                    "price": 95.0,
                    "commission": 7.125,
                    "stamp_duty": 14.25,
                    "transfer_fee": 0.285,
                    "total_fee": 21.66,
                    "slippage": 0.0,
                    "schedule": {
                        "instrument_id": SMIC_ID,
                        "as_of_date": window_days[div_idx + 2].isoformat(),
                        "commission_rate": 0.00025,
                        "min_commission": 5.0,
                        "stamp_duty_rate": 0.0005,
                        "transfer_fee_rate": 0.00001,
                        "transfer_fee_per_share": 0.0,
                    },
                },
            ]
            for row in fills:
                fill = FeeBillResponse.model_validate(row, strict=True)
                audit.record_fill(
                    FillEvent(
                        fill_id=fill.fill_id,
                        order_id=fill.order_id,
                        instrument_id=InstrumentId(fill.instrument_id),
                        direction=OrderSide(fill.direction),
                        filled_quantity=fill.quantity,
                        fill_price=fill.price,
                        fee=fill.total_fee,
                        slippage=0.0,
                        event_time=datetime.fromisoformat(
                            f"{fill.trade_date}T10:15:00+08:00"
                        ),
                        cumulative_quantity=fill.quantity,
                        leaves_quantity=0,
                    )
                )
            report = {
                "run_id": run_id,
                "period": {
                    "start": window_days[0].isoformat(),
                    "end": window_days[-1].isoformat(),
                },
                "engine_version": "n3-audit-fixture",
                "initial_cash": principal,
                "final_nav": nav,
                "rebalance_freq": "weekly",
                "alpha_stats": asdict(
                    compute_alpha_statistics(audit, initial_cash=principal)
                ),
                "fee_statement": {
                    "currency": "CNY",
                    "policy": "cn_a_share_2024_standard",
                    "rules_observed_at": D_END.isoformat(),
                    "source_ref": "n3-fixture-fee-schedule",
                    "final_cash": nav,
                    "fills": fills,
                },
            }
            if run_id == "n3-bt-gap":
                report["benchmark_gap"] = {
                    "benchmark_id": 3000001,
                    "benchmark_ticker": "000300.SH",
                    "reason": "missing_benchmark_close",
                    "missing_dates": [window_days[13].isoformat()],
                }
            (run_dir / "backtest_report.json").write_bytes(
                json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode(
                    "utf-8"
                )
            )

            # User-facing strategy names can carry dotted release labels. The
            # workstation's strategy revision is a separate integer.
            revision, title = {
                "n3-bt-base": (33, "动量质量 v3.3"),
                "n3-bt-var": (34, "动量质量 v3.4"),
            }.get(run_id, (21, "动量质量 v2.1"))
            run_writer.save(
                StrategyRunRecord(
                    run_id=run_id,
                    strategy_id="strat-n3-alpha",
                    strategy_version=str(revision),
                    mode="backtest",
                    status="completed",
                    started_at="2026-06-05T09:00:00+00:00",
                    completed_at="2026-06-05T09:02:00+00:00",
                    config_json=json.dumps(
                        {
                            "strategy_id": "strat-n3-alpha",
                            "strategy_name": title,
                            "currency": "CNY",
                            **(
                                {"benchmark_id": 3000001}
                                if run_id
                                in {"n3-bt-matched", "n3-bt-gap", "n3-bt-units"}
                                else {}
                            ),
                            "planned_sessions": [d.isoformat() for d in window_days],
                            "planned_trading_days": len(window_days),
                            "start_date": window_days[0].isoformat(),
                            "end_date": window_days[-1].isoformat(),
                            "rebalance_freq": "weekly",
                        },
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                )
            )
            art_writer.save(
                StrategyArtifactRecord(
                    artifact_id=f"{run_id}:backtest_report",
                    run_id=run_id,
                    strategy_id="strat-n3-alpha",
                    artifact_type=ArtifactKind.BACKTEST_REPORT,
                    file_path=str(run_dir),
                    metadata={},
                    created_at="2026-06-05T09:02:00+00:00",
                )
            )
    finally:
        meta_pool.close_all()


# Each account starts with the same ledger. The browser performs confirmation
# and booking so every pending/recorded amount has a real UI receipt.
_CASH_ACCOUNTS = ("none", "pending300", "pending700", "booked300", "booked700")
_CASH_ITEMS = (
    ("sell", 100006, "603501.SH", "韦尔股份", 700, "106.90", "电子"),
    ("smic", SMIC_ID, "688981.SH", "中芯国际", 1600, "96.45", "电子"),
    ("catl", CATL_ID, "300750.SZ", "宁德时代", 300, "150.40", "电力设备"),
    ("fund", CSI_300_ETF_ID, "510300.SH", "沪深300ETF", 9000, "6.212", "ETF"),
)


def _seed_strategies_screeners_and_signals(state_root: Path) -> None:
    meta_pool = SQLitePool(str(state_root / "workstation/workstation.sqlite"))
    try:
        now = datetime(2026, 6, 5, 8, 0, tzinfo=UTC)
        strat_store = SQLiteStrategySpecStore(meta_pool)
        strat_store.init_schema()
        strat_store.save(
            StrategySpec(
                strategy_id="strat-n3-alpha",
                version=1,
                name="核心质量动量策略",
                description="Stage N3 端到端闭环策略",
                universe=UniverseMaskBlock(
                    asset_class="stock",
                    exclude_st=True,
                    exclude_suspended=True,
                    min_listing_days=60,
                    exclude_one_word_limit=True,
                    min_adv_20d=0.0,
                ),
                alpha=AlphaRankingBlock(
                    factors=(
                        AlphaFactorTerm(
                            name="roe_mom",
                            expression="ts_pct_change(eq.close, 5)",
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
                    enter_rank=10,
                    exit_rank=30,
                ),
                execution=ExecutionAssumptionsBlock(),
                state="active",
                auto_follow_paper=True,
                created_at=now,
                updated_at=now,
            )
        )

        # Screener v2 with K1=10 / K2=30 crossings (600519 & 300750).
        scr_store = SQLiteScreenerStore(meta_pool)
        scr_store.init_schema()
        scr_spec = ScreenerSpec(
            screener_id="scr-n3-mom",
            name="动量穿越主池",
            universe=UniverseMaskBlock(asset_class="stock", min_adv_20d=0.0),
            alpha=AlphaRankingBlock(
                factors=(
                    AlphaFactorTerm(
                        name="mom_5d",
                        expression="ts_pct_change(eq.close, 5)",
                        weight=1.0,
                        direction="desc",
                    ),
                ),
                top_k=10,
            ),
        )
        scr_store.upsert_watched_filter(scr_spec, updated_at=now, enabled=True)
        scr_store.save_run(
            ScreenerRunSnapshot(
                run_id="scr-run-prev",
                screener_id=scr_spec.screener_id,
                screener_name=scr_spec.name,
                spec_hash=scr_spec.spec_hash,
                trade_date=D_PREV,
                as_of_phase="POST_CLOSE",
                entry_rank_threshold=10,
                exit_rank_threshold=30,
                candidates=(
                    ScreenerCandidate(
                        instrument_id=CATL_ID,
                        ticker="300750.SZ",
                        name="宁德时代",
                        rank=26,
                        score=0.62,
                        close=208.0,
                        sparkline_10d=(205.0, 207.0, 208.0),
                        hit_value=0.62,
                        threshold=0.5,
                        metric_label="mom_5d",
                        prev_rank=24,
                        stay_days=4,
                    ),
                    ScreenerCandidate(
                        instrument_id=SMIC_ID,
                        ticker="688981.SH",
                        name="中芯国际",
                        rank=6,
                        score=0.91,
                        close=94.5,
                        sparkline_10d=(92.0, 93.5, 94.5),
                        hit_value=0.91,
                        threshold=0.5,
                        metric_label="mom_5d",
                        prev_rank=7,
                        stay_days=5,
                    ),
                ),
                created_at=now,
            )
        )
        scr_store.save_run(
            ScreenerRunSnapshot(
                run_id="scr-run-end",
                screener_id=scr_spec.screener_id,
                screener_name=scr_spec.name,
                spec_hash=scr_spec.spec_hash,
                trade_date=D_END,
                as_of_phase="POST_CLOSE",
                entry_rank_threshold=10,
                exit_rank_threshold=30,
                candidates=(
                    ScreenerCandidate(
                        instrument_id=MAOTAI_ID,
                        ticker="600519.SH",
                        name="贵州茅台",
                        rank=4,
                        score=0.96,
                        close=60.0,
                        sparkline_10d=(58.5, 59.2, 60.0),
                        hit_value=0.96,
                        threshold=0.5,
                        metric_label="mom_5d",
                        # Maotai was absent from the previous snapshot.
                        prev_rank=None,
                        stay_days=1,
                    ),
                    ScreenerCandidate(
                        instrument_id=SMIC_ID,
                        ticker="688981.SH",
                        name="中芯国际",
                        rank=5,
                        score=0.92,
                        close=95.64,
                        sparkline_10d=(93.0, 94.5, 95.64),
                        hit_value=0.92,
                        threshold=0.5,
                        metric_label="mom_5d",
                        prev_rank=6,
                        stay_days=6,
                    ),
                ),
                created_at=now,
            )
        )

        # EOD signals:
        # 1) Pre-window package (2026-05-29 -> 2026-06-01) so Review 3-track
        #    ExecutionAlphaWaterfall has a valid Model comparator over 2026-06-01..05.
        # 2) D_END package: SELL 600519 (700sh) + BUY 688981 (200sh 1R).
        sig_store = SQLiteEodSignalStore(meta_pool)
        sig_store.init_schema()
        sig_store.save_package(
            EodSignalPackage(
                package_id="pkg-n3-d-start",
                strategy_id="strat-n3-alpha",
                strategy_version=1,
                strategy_name="核心质量动量策略",
                signal_date=date(2026, 5, 29),
                intended_trade_date=D_START,
                spec_hash="n3-alpha-v1-hash",
                created_at=now,
                items=(
                    EodSignalItem(
                        signal_id="sig-n3-start-maotai",
                        instrument_id=MAOTAI_ID,
                        ticker="600519.SH",
                        name="贵州茅台",
                        direction="buy",
                        target_weight=0.50,
                        score=0.95,
                        rank=2,
                        reference_price=59.5,
                        is_one_word_limit=False,
                        is_suspended=False,
                        has_recent_unlock_30d=False,
                        industry="食品饮料",
                    ),
                    EodSignalItem(
                        signal_id="sig-n3-start-catl",
                        instrument_id=CATL_ID,
                        ticker="300750.SZ",
                        name="宁德时代",
                        direction="buy",
                        target_weight=0.50,
                        score=0.88,
                        rank=5,
                        reference_price=208.0,
                        is_one_word_limit=False,
                        is_suspended=False,
                        has_recent_unlock_30d=False,
                        industry="电力设备",
                    ),
                ),
            )
        )
        sig_store.save_package(
            EodSignalPackage(
                package_id="pkg-n3-cash",
                strategy_id="strat-n3-alpha",
                strategy_version=1,
                strategy_name="核心质量动量策略",
                signal_date=D_DAY2,
                intended_trade_date=D_DAY2,
                data_lineage_summary=EodDataLineageSummary(
                    aligned_business_date=D_START,
                    max_lake_generation_id=0,
                    referenced_dataset_count=1,
                ),
                spec_hash="n3-alpha-v1-hash",
                created_at=now,
                items=tuple(
                    EodSignalItem(
                        signal_id=f"cash-{sid}",
                        instrument_id=iid,
                        ticker=ticker,
                        name=name,
                        direction="sell" if sid == "sell" else "buy",
                        target_weight=0.2,
                        score=0.9,
                        rank=rank,
                        reference_price=float(price),
                        is_one_word_limit=False,
                        is_suspended=False,
                        has_recent_unlock_30d=False,
                        industry=industry,
                    )
                    for rank, (
                        sid,
                        iid,
                        ticker,
                        name,
                        _shares,
                        price,
                        industry,
                    ) in enumerate(_CASH_ITEMS, start=1)
                ),
            )
        )
        sig_store.save_package(
            EodSignalPackage(
                package_id="pkg-n3-orders",
                strategy_id="strat-n3-alpha",
                strategy_version=1,
                strategy_name="核心质量动量策略",
                signal_date=D_DAY3,
                intended_trade_date=D_DAY3,
                data_lineage_summary=EodDataLineageSummary(
                    aligned_business_date=D_DAY2,
                    max_lake_generation_id=0,
                    referenced_dataset_count=1,
                ),
                spec_hash="n3-alpha-v1-hash",
                created_at=now,
                items=tuple(
                    EodSignalItem(
                        signal_id=sid,
                        instrument_id=iid,
                        ticker=ticker,
                        name=name,
                        direction="buy",
                        target_weight=0.2,
                        score=0.9,
                        rank=rank,
                        reference_price=price,
                        is_one_word_limit=False,
                        is_suspended=False,
                        has_recent_unlock_30d=False,
                        industry=industry,
                    )
                    for rank, (sid, iid, ticker, name, price, industry) in enumerate(
                        (
                            (
                                "sig-n3-etf",
                                CSI_300_ETF_ID,
                                "510300.SH",
                                "沪深300ETF",
                                6.212,
                                "ETF",
                            ),
                            (
                                "sig-n3-over",
                                SMIC_ID,
                                "688981.SH",
                                "中芯国际",
                                95.64,
                                "电子",
                            ),
                        ),
                        start=1,
                    )
                ),
            )
        )
        sig_store.save_package(
            EodSignalPackage(
                package_id="pkg-n3-d-end",
                strategy_id="strat-n3-alpha",
                strategy_version=1,
                strategy_name="核心质量动量策略",
                signal_date=D_END,
                intended_trade_date=D_END,
                data_lineage_summary=EodDataLineageSummary(
                    aligned_business_date=D_PREV,
                    max_lake_generation_id=0,
                    referenced_dataset_count=1,
                ),
                spec_hash="n3-alpha-v1-hash",
                created_at=now,
                items=(
                    EodSignalItem(
                        signal_id="sig-n3-exit-700",
                        instrument_id=MAOTAI_ID,
                        ticker="600519.SH",
                        name="贵州茅台",
                        direction="sell",
                        target_weight=0.0,
                        score=0.21,
                        rank=35,
                        reference_price=60.0,
                        is_one_word_limit=False,
                        is_suspended=False,
                        has_recent_unlock_30d=False,
                        industry="食品饮料",
                    ),
                    EodSignalItem(
                        signal_id="sig-n3-buy-smic",
                        instrument_id=SMIC_ID,
                        ticker="688981.SH",
                        name="中芯国际",
                        direction="buy",
                        target_weight=0.20,
                        score=0.94,
                        rank=4,
                        reference_price=95.64,
                        is_one_word_limit=False,
                        is_suspended=False,
                        has_recent_unlock_30d=False,
                        industry="电子",
                    ),
                ),
            )
        )
    finally:
        meta_pool.close_all()


def _seed_trading_and_research_sqlite(state_root: Path) -> None:
    trading_db = state_root / "workstation/workstation.sqlite"
    trading_db.parent.mkdir(parents=True, exist_ok=True)
    pool = SQLitePool(str(trading_db))
    initialize_workstation_storage(pool)
    pool.close_all()

    now = datetime(2026, 6, 5, 9, 0, tzinfo=UTC)

    # An archived veto without an execution plan, outside the current signal package.
    # D_PREV 35.9719 -> D_END 35.00, 39.3% weight and the strategy's Paper costs.
    SQLiteSignalVetoStore(trading_db).record_signal_veto(
        SignalVetoInput(
            veto_id="n3-veto-cmb",
            signal_id="sig-n3-archived-cmb",
            account_id="manual-n3-primary",
            strategy_id="strat-n3-alpha",
            signal_date=D_PREV,
            instrument_id=100012,
            ticker="600036.SH",
            direction="buy",
            signal_weight=0.393,
            reference_price=35.9719,
            veto_reason_code="PA_Resistance_Rejection",
            note="前高受阻 · 取消追价",
        )
    )

    # 1. manual-n3-primary: exact 250,000 equity on D_END (700*60 + 208,000 cash)
    #    plus round-trip closed CATL trade for exited holding & review.
    with SqliteAccountEventJournal(str(trading_db)) as journal:
        primary = AccountDefinition(
            account_id="manual-n3-primary",
            kind=AccountKind.MANUAL,
            name="主实盘账户",
            currency="CNY",
            opened_at=datetime(2026, 5, 29, tzinfo=UTC),
        )
        journal.create_account(primary)
        for ev in (
            _make_event(
                primary,
                "n3-open",
                AccountEventType.OPENING_CASH,
                D_PRIOR,
                gross_amount=Decimal("250000.00"),
                net_cash=Decimal("250000.00"),
                note="期初资金 250,000",
            ),
            _make_event(
                primary,
                "n3-buy-maotai",
                AccountEventType.BUY,
                D_START,
                instrument_id=InstrumentId(MAOTAI_ID),
                quantity=Decimal("700"),
                price=Decimal("60.00"),
                gross_amount=Decimal("42000.00"),
                net_cash=Decimal("-42000.00"),
                planned_entry=Decimal("60.00"),
                planned_stop=Decimal("55.00"),
                planned_target=Decimal("70.00"),
                risk_1r=Decimal("3500.00"),
                tags=("ICT_FVG",),
                executed_at="09:45:00",
                note="建仓贵州茅台 700 股",
            ),
            _make_event(
                primary,
                "n3-buy-catl",
                AccountEventType.BUY,
                D_DAY2,
                instrument_id=InstrumentId(CATL_ID),
                quantity=Decimal("100"),
                price=Decimal("200.00"),
                gross_amount=Decimal("20000.00"),
                net_cash=Decimal("-20000.00"),
                planned_entry=Decimal("200.00"),
                planned_stop=Decimal("190.00"),
                planned_target=Decimal("220.00"),
                risk_1r=Decimal("1000.00"),
                tags=("ICT_FVG",),
                executed_at="10:05:00",
                note="波段买入宁德时代",
            ),
            _make_event(
                primary,
                "n3-sell-catl",
                AccountEventType.SELL,
                D_DAY3,
                instrument_id=InstrumentId(CATL_ID),
                quantity=Decimal("100"),
                price=Decimal("200.00"),
                gross_amount=Decimal("20000.00"),
                net_cash=Decimal("20000.00"),
                tags=("ICT_FVG",),
                executed_at="14:15:00",
                note="平仓退出宁德时代 - 日历保留但解除持仓警示",
            ),
        ):
            journal.append(ev)

        # The live clock may lie beyond this fixture's finite June quote history.
        # Hold only cash here. A cost-marked stock cannot certify a risk budget.
        orders = AccountDefinition(
            account_id="manual-n3-z-orders",
            kind=AccountKind.MANUAL,
            name="离线核对账户",
            currency="CNY",
            opened_at=datetime(2026, 5, 30, tzinfo=UTC),
        )
        journal.create_account(orders)
        journal.append(
            _make_event(
                orders,
                "orders-open",
                AccountEventType.OPENING_CASH,
                D_PRIOR,
                gross_amount=Decimal("250000.00"),
                net_cash=Decimal("250000.00"),
                note="离线核对期初资金",
            )
        )

        for state, letter in zip(_CASH_ACCOUNTS, "甲乙丙丁戊", strict=True):
            cash_account = AccountDefinition(
                account_id=f"manual-n3-zz-{state}",
                kind=AccountKind.MANUAL,
                name=f"手工账户{letter}",
                currency="CNY",
                opened_at=datetime(2026, 5, 28, tzinfo=UTC),
            )
            journal.create_account(cash_account)
            journal.append(
                _make_event(
                    cash_account,
                    f"cash-{state}-start",
                    AccountEventType.OPENING_CASH,
                    D_PRIOR,
                    gross_amount=Decimal("327868.00"),
                    net_cash=Decimal("327868.00"),
                    note="期初资金",
                )
            )
            journal.append(
                _make_event(
                    cash_account,
                    f"cash-{state}-position",
                    AccountEventType.BUY,
                    D_START,
                    instrument_id=InstrumentId(100006),
                    quantity=Decimal("700"),
                    price=Decimal("106.90"),
                    gross_amount=Decimal("74830"),
                    net_cash=Decimal("-74830"),
                    executed_at="10:00:00",
                    note="建仓韦尔",
                )
            )
        paper = AccountDefinition(
            account_id="paper-n3-review",
            kind=AccountKind.PAPER,
            name="模拟对照账户",
            currency="CNY",
            opened_at=datetime(2026, 5, 29, tzinfo=UTC),
        )
        journal.create_account(paper)
        for ev in (
            _make_event(
                paper,
                "n3-pap-open",
                AccountEventType.OPENING_CASH,
                D_PRIOR,
                gross_amount=Decimal("250000.00"),
                net_cash=Decimal("250000.00"),
                note="Paper 初始资金",
            ),
            _make_event(
                paper,
                "n3-pap-buy",
                AccountEventType.BUY,
                D_START,
                instrument_id=InstrumentId(MAOTAI_ID),
                quantity=Decimal("700"),
                price=Decimal("60.00"),
                gross_amount=Decimal("42000.00"),
                net_cash=Decimal("-42000.00"),
                note="Paper 同步买入",
            ),
        ):
            journal.append(ev)

    with SqlitePaperSessionStore(str(trading_db)) as paper_store:
        sess = PaperSession(
            session_id="paper-n3-session",
            account_id="paper-n3-review",
            strategy_id="strat-n3-alpha",
            trade_date=D_PRIOR.isoformat(),
            status=PaperSessionStatus.RUNNING,
            revision=1,
            created_at=now,
            updated_at=now,
        )
        paper_store.create_session(
            sess,
            PaperSessionMutation(
                session_id="paper-n3-session",
                action="create",
                idempotency_key="n3-paper-sess-create",
                request_hash="n3-paper-review",
                resulting_session=sess,
            ),
        )
        paper_store.upsert_auto_follow_binding(
            PaperAutoFollowBinding(
                account_id="paper-n3-review",
                strategy_id="strat-n3-alpha",
                auto_follow=True,
                price_mode="next_open",
                slippage_bps=2.0,
                updated_at=now,
            )
        )

    # 2. Seed Signal Execution Plans + 3/3 Study Draft in trading.sqlite
    t_pool = SQLitePool(str(trading_db))
    try:
        t_client = SQLiteClient(t_pool)
        plan_store = SqliteSignalExecutionPlanStore(t_client, ensure_schema=False)
        for state in _CASH_ACCOUNTS:
            for sid, iid, _ticker, _name, shares, px, _industry in _CASH_ITEMS:
                plan_store.save_plan(
                    SignalExecutionPlanRecord(
                        plan_id=f"cash-{state}-{sid}",
                        account_id=f"manual-n3-zz-{state}",
                        strategy_id="strat-n3-alpha",
                        signal_id=f"cash-{sid}",
                        signal_date=D_DAY2.isoformat(),
                        basis_close_date=D_START.isoformat(),
                        earliest_executable_date=D_DAY2.isoformat(),
                        instrument_id=iid,
                        side="sell" if sid == "sell" else "buy",
                        planned_shares=shares,
                        plan_price=Decimal(px),
                        stop_price=Decimal(px) - Decimal("0.01"),
                        target_price=None,
                        risk_1r=Decimal("0.01") * shares,
                        plan_version=1,
                        status="pending",
                        confirmed_pending=None,
                        legs=(),
                        created_at=now,
                        updated_at=now,
                    )
                )
        for sid, iid, shares, price, stop in (
            ("sig-n3-etf", CSI_300_ETF_ID, 9000, "6.212", "6.100"),
            ("sig-n3-over", SMIC_ID, 200, "95.64", "70"),
        ):
            plan_store.save_plan(
                SignalExecutionPlanRecord(
                    plan_id=f"plan-{sid}",
                    account_id="manual-n3-z-orders",
                    strategy_id="strat-n3-alpha",
                    signal_id=sid,
                    signal_date=D_DAY3.isoformat(),
                    basis_close_date=D_DAY2.isoformat(),
                    earliest_executable_date=D_DAY3.isoformat(),
                    instrument_id=iid,
                    side="buy",
                    planned_shares=shares,
                    plan_price=Decimal(price),
                    stop_price=Decimal(stop),
                    target_price=None,
                    risk_1r=shares * (Decimal(price) - Decimal(stop)),
                    plan_version=1,
                    status="pending",
                    confirmed_pending=None,
                    legs=(),
                    created_at=now,
                    updated_at=now,
                )
            )
        # The PRE_OPEN comparison requires these two plans to exist by 09:00 Shanghai.
        # The browser test separately replays the late 17:00 revision.
        pre_open = now.replace(hour=0, minute=45)  # 08:45 Asia/Shanghai
        plan_store.save_plan(
            SignalExecutionPlanRecord(
                plan_id="plan-n3-exit-700",
                account_id="manual-n3-primary",
                signal_date=D_END.isoformat(),
                basis_close_date=D_PREV.isoformat(),
                earliest_executable_date=D_END.isoformat(),
                instrument_id=MAOTAI_ID,
                side="sell",
                planned_shares=700,
                plan_price=Decimal("60.00"),
                stop_price=Decimal("55.00"),
                target_price=Decimal("70.00"),
                risk_1r=Decimal("3500.00"),
                plan_version=1,
                status="pending",
                confirmed_pending=None,
                legs=(),
                created_at=pre_open,
                updated_at=pre_open,
            )
        )
        plan_store.save_plan(
            SignalExecutionPlanRecord(
                plan_id="plan-n3-buy-smic",
                account_id="manual-n3-primary",
                signal_date=D_END.isoformat(),
                basis_close_date=D_PREV.isoformat(),
                earliest_executable_date=D_END.isoformat(),
                instrument_id=SMIC_ID,
                side="buy",
                planned_shares=200,
                plan_price=Decimal("95.64"),
                stop_price=Decimal("83.125"),
                target_price=Decimal("115.00"),
                risk_1r=Decimal("2503.00"),
                plan_version=1,
                status="pending",
                confirmed_pending=None,
                legs=(),
                created_at=pre_open,
                updated_at=pre_open,
            )
        )

        # Study draft: 3 crash months (2026-03, 2026-05 post=None, 2026-06 +0.100).
        research_store = SqliteResearchWorkspaceStore(t_client, ensure_schema=False)
        research_store.upsert_study_draft(
            ResearchStudyDraftRecord(
                study_id="study-n3-crash-3of3",
                preset_key="small-cap-quality-rev",
                formula="ts_pct_change(eq.close, 5)",
                universe_scope="csi800",
                date_start="2025-11-03",
                date_end=D_END.isoformat(),
                cost_bps=15.0,
                question_type="crash_breadth",
                regime_highlight="急跌",
                validation_scope="all_target_regime",
                ablated_months_json="[]",
                observation_months_json='["2026-03","2026-05","2026-06"]',
                active_month="2026-06",
                trial_max_weight=0.10,
                checked_at=D_END.isoformat(),
                origin_snapshot_json=json.dumps(
                    {
                        "rule_version": "regime_rule_v1",
                        "target_regime": "crash",
                        "monthly_observations": [
                            {
                                "month": "2026-03",
                                "raw_ic": -0.062,
                                "post_filter_ic": 0.018,
                                "regime": "急跌",
                            },
                            {
                                "month": "2026-05",
                                "raw_ic": -0.048,
                                "post_filter_ic": None,
                                "regime": "急跌",
                            },
                            {
                                "month": "2026-06",
                                "raw_ic": 0.100,
                                "post_filter_ic": None,
                                "regime": "急跌",
                            },
                        ],
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
                updated_at=now,
            )
        )
    finally:
        t_pool.close_all()


def _seed(root: Path) -> None:
    state = root / "state"
    create_fresh_runtime(state)
    ref_store = ReferenceStore(state)
    catalog_store = LakeCatalogStore(state)
    writer = LakePartitionWriter(lake_root=state / "lake", catalog_store=catalog_store)
    open_days = _seed_calendar(ref_store)
    active_days = _seed_lake(ref_store, writer, open_days)
    _seed_strategies_screeners_and_signals(state)
    _seed_backtest_runs(state, active_days, root / "artifacts")
    _seed_trading_and_research_sqlite(state)


_seed(_root)

app = importlib.import_module("ditto_apps.main").app
# Offline intraday data at the lake's own price scale: the lake prices these stocks
# synthetically, so the real upstream's scale fails the L1 calibration guard (TCA 422).
_intraday_now = datetime(2026, 6, 5, 15, 0, 0, tzinfo=SHANGHAI_TZ)
# Start beyond the June quotes to exercise the missing-valuation case.
_late_now = datetime(2026, 12, 27, 8, 0, tzinfo=SHANGHAI_TZ)
app.state.business_now = _late_now


@app.post("/__fixture__/execution-session", include_in_schema=False)
async def _execution_session(current: bool) -> dict[str, str]:
    now = _intraday_now if current else _late_now
    app.state.business_now = now
    return {"session": now.date().isoformat()}


install_fixture_intraday_provider(
    app,
    business_clock=lambda: app.state.business_now,
    stub=StubIntradaySource(
        now_cst=_intraday_now,
        default_price_by_symbol={row[1]: row[8] for row in _STOCKS},
    ),
    now_cst=_intraday_now,
)
