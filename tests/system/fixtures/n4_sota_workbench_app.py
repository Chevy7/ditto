"""Stage N4 SOTA Quant Workbench real-backend fixture (zero mocks).

Seeds isolated Data Lake v2 Parquet partitions (85 trading days spanning 2024–2025,
12 stocks across 3 SW L1 industries + defensive ETF 511010.SH, high-correlation pair
(1, 2), low-ADV stock 1, index_daily/index_weights/index_valuation/macro_cn_macro,
and an upstream historical_drift_log commit), 2 Manual accounts for ALL_MANUAL &
Tonghuashun GBK import, 1 Paper account bound to an Active strategy for Live vs
Backtest drift, 3 Active + 1 Draft StrategySpec with offsetting EOD packages for
StrategyPortfolio netting, and a completed Backtest run for Robustness 3-Pack.
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import numpy as np
import polars as pl
from apps.backend.tests.fixtures.fresh_runtime import create_fresh_runtime
from ditto_apps.registry.infra.workstation_storage import (
    initialize_workstation_storage,
)
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore, LakeCommitRecord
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
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.identity import InstrumentId
from ditto_kernel.reference import InstrumentMasterRow, TaxonomySectorRow
from ditto_platform.foundation import SQLitePool
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    create_account_event,
)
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
from ditto_strategy.specs.store import (
    EodSignalItem,
    EodSignalPackage,
    SQLiteEodSignalStore,
    SQLiteStrategySpecStore,
)
from ditto_strategy.storage.sqlite.strategy_artifact_store import (
    SQLiteStrategyArtifactWriter,
)
from ditto_strategy.storage.sqlite.strategy_run_store import SQLiteStrategyRunWriter

if os.environ.get("DITTO_ENVIRONMENT") != "testing":
    raise RuntimeError("n4_sota_workbench fixture requires testing mode")
_root = Path(os.environ["DITTO_ACCEPTANCE_DATA_ROOT"]).resolve()
if not _root.is_relative_to(Path("/tmp").resolve()):
    raise RuntimeError("n4_sota_workbench fixture requires isolated /tmp state")
_state = _root / "state"
os.environ.update(
    {
        "DITTO_STATE_ROOT": str(_state),
        "DITTO_WORKSTATION_SQLITE_PATH": str(_state / "workstation/workstation.sqlite"),
        "ENVIRONMENT": "testing",
    }
)

N_STOCKS = 12
DEFENSIVE_ETF_ID = 511010
_INDUSTRIES = ("银行", "电子", "医药生物")
_IND_CODES = {"银行": "801780.SI", "电子": "801080.SI", "医药生物": "801150.SI"}


def _write_yearly(
    writer: LakePartitionWriter, dataset: str, rows: Sequence[Mapping[str, object]]
) -> None:
    for yr in (2024, 2025):
        subset = [
            r
            for r in rows
            if isinstance(r["trade_date"], date) and r["trade_date"].year == yr
        ]
        if subset:
            writer.write_partition(dataset, pl.DataFrame(subset), partition_key=str(yr))


def _seed_macro_and_defensive_etf(
    catalog_store: LakeCatalogStore,
    writer: LakePartitionWriter,
    days: list[date],
    eq_row_count: int,
) -> None:
    writer.write_partition(
        "idx_constituent_weight_monthly",
        pl.DataFrame(
            [
                {
                    "index_instrument_id": 3000001,
                    "instrument_id": i,
                    "obs_date": days[0],
                    "available_date": days[0],
                    "weight": 1.0 / float(N_STOCKS),
                }
                for i in range(1, N_STOCKS + 1)
            ]
        ),
        partition_key="2024",
    )
    writer.write_dataset_frame(
        "idx_valuation_daily",
        pl.DataFrame(
            [
                {
                    "instrument_id": 3000001,
                    "trade_date": d,
                    "available_date": d,
                    "total_market_cap": 5e13,
                    "float_market_cap": 3e13,
                    "pe": 11.5 if idx < len(days) // 2 else 21.0,
                    "pe_ttm": 11.5 if idx < len(days) // 2 else 21.0,
                    "pb": 1.3,
                    "turnover_rate": 0.008,
                }
                for idx, d in enumerate(days)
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
                    "yield_rate": 0.022,
                }
                for d in days
            ]
        ),
    )
    etf_bar_rows = [
        {
            "instrument_id": DEFENSIVE_ETF_ID,
            "trade_date": d,
            "open": round(100.0 + t_idx * 0.02, 4),
            "high": round(100.05 + t_idx * 0.02, 4),
            "low": round(99.98 + t_idx * 0.02, 4),
            "close": round(100.02 + t_idx * 0.02, 4),
            "pre_close": round(100.0 + t_idx * 0.02, 4),
            "volume": 5_000_000.0,
            "amount": 500_000_000.0,
            "adj_factor": 1.0,
            "adj_status": "OK",
        }
        for t_idx, d in enumerate(days)
    ]
    etf_nav_rows = [
        {
            "instrument_id": DEFENSIVE_ETF_ID,
            "trade_date": d,
            "available_date": d,
            "unit_nav": round(100.01 + t_idx * 0.02, 4),
            "accum_nav": round(100.01 + t_idx * 0.02, 4),
            "fund_shares": 8.0e8,
            "share_available_date": d,
        }
        for t_idx, d in enumerate(days)
    ]
    _write_yearly(writer, "etf_bar_daily", etf_bar_rows)
    _write_yearly(writer, "etf_nav_daily", etf_nav_rows)
    # Record upstream historical_drift_log commit for Live-vs-Backtest Drift.
    catalog_store.commit_lake_write(
        LakeCommitRecord(
            dataset_key="eq_bar_daily",
            partition_key="2025",
            wave="wave1",
            latest_business_date=days[-1],
            row_count=eq_row_count,
            checksum_sha256="n4driftchecksum001",
            drift_counts=(0, 0, 4),
            drift_date_range=(days[115], days[116]),
            drift_sample_keys=(f"600101.SH|{days[115].isoformat()}",),
        )
    )


def _seed_lake(
    store: ReferenceStore,
    catalog_store: LakeCatalogStore,
    writer: LakePartitionWriter,
) -> list[date]:
    # 145 trading days (2024-07-15..2025-01-31): 2 years + >=120d + >=3 Ridge folds.
    days: list[date] = []
    cal_rows: list[tuple[date, bool]] = []
    cur = date(2024, 7, 15)
    while len(days) < 145:
        is_open = cur.weekday() < 5
        cal_rows.append((cur, is_open))
        if is_open:
            days.append(cur)
        cur += timedelta(days=1)
    # Add 5 future calendar dates for intended_trade_date lookup
    for _ in range(7):
        cal_rows.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", cal_rows)

    masters = [
        InstrumentMasterRow(
            instrument_id=i,
            vendor_code=f"6001{i:02d}.SH",
            ticker=f"6001{i:02d}",
            name=f"N4样本股{i:02d}",
            asset_class="stock",
            exchange="SSE",
            board="MAIN",
            list_date=date(2020, 1, 1),
            is_active=True,
            price_limit_rate=0.10,
        )
        for i in range(1, N_STOCKS + 1)
    ]
    masters.extend(
        [
            InstrumentMasterRow(
                instrument_id=DEFENSIVE_ETF_ID,
                vendor_code="511010.SH",
                ticker="511010",
                name="国债ETF",
                asset_class="etf",
                exchange="SSE",
                board="etf",
                list_date=date(2015, 1, 1),
                is_active=True,
                etf_category="bond",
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
            for name, code in _IND_CODES.items()
        ]
    )

    rng = np.random.default_rng(202504)
    mkt_rets = rng.normal(0.0005, 0.012, size=len(days))
    idx_rows: list[dict[str, object]] = []
    idx_px = 3600.0
    for t_idx, d in enumerate(days):
        prev_idx = idx_px
        idx_px = max(1000.0, idx_px * (1.0 + float(mkt_rets[t_idx])))
        idx_rows.append(
            {
                "instrument_id": 3000001,
                "trade_date": d,
                "open": prev_idx,
                "high": max(prev_idx, idx_px) * 1.005,
                "low": min(prev_idx, idx_px) * 0.995,
                "close": idx_px,
                "pre_close": prev_idx,
                "volume": 2e9,
                "amount": 2e11,
                "change_rate": float(mkt_rets[t_idx]),
            }
        )

    eq_rows: list[dict[str, object]] = []
    basic_rows: list[dict[str, object]] = []
    ind_rows: list[dict[str, object]] = []
    fin_rows: list[dict[str, object]] = []
    for i in range(1, N_STOCKS + 1):
        ind_name = _INDUSTRIES[(i - 1) % len(_INDUSTRIES)]
        beta_i = 0.6 + 0.1 * i
        px = 12.0 + float(i)
        # Stock 1 & Stock 2 co-move tightly (r > 0.90) for 120d correlation Top-1 pair
        shared_shock = mkt_rets * 1.4 if i in (1, 2) else mkt_rets * beta_i
        for t_idx, d in enumerate(days):
            noise_scale = 0.0015 if i in (1, 2) else 0.014
            ret = float(shared_shock[t_idx]) + float(
                rng.normal(0.0003 * (i - 6), noise_scale)
            )
            pre = px
            px = max(1.5, px * (1.0 + ret))
            # Small ADV on stock 1 (2M) -> elevated/bottleneck DTL at 10% ADV.
            adv_base = (
                2_000_000.0 if i == 1 else (100_000_000.0 if i == 3 else 20_000_000.0)
            )
            vol = adv_base / px
            eq_rows.append(
                {
                    "instrument_id": i,
                    "ticker": f"6001{i:02d}.SH",
                    "board": "main",
                    "trade_date": d,
                    "open": round(pre, 4),
                    "high": round(max(pre, px) * 1.01, 4),
                    "low": round(min(pre, px) * 0.99, 4),
                    "close": round(px, 4),
                    "pre_close": round(pre, 4),
                    "volume": round(vol, 2),
                    "amount": round(adv_base, 2),
                    "adj_factor": 1.0,
                    "up_limit": round(pre * 1.1, 2),
                    "down_limit": round(pre * 0.9, 2),
                    "limit_rule": "10pct",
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
                    "instrument_id": i,
                    "ticker": f"6001{i:02d}.SH",
                    "trade_date": d,
                    "pe": 10.0 + 1.5 * i,
                    "pe_ttm": 10.0 + 1.5 * i,
                    "pb": 1.2 + 0.25 * i,
                    "ps": 2.0,
                    "ps_ttm": 2.0,
                    "dividend_yield": 0.02,
                    "dividend_yield_ttm": 0.02,
                    "total_market_cap": 6_000_000_000.0 * i,
                    "float_market_cap": 5_000_000_000.0 * i,
                    "free_float_shares": 400_000_000.0,
                    "free_float_turnover_rate": 0.008 + 0.002 * i,
                    "volume_ratio": 1.0,
                }
            )
        ind_rows.append(
            {
                "taxonomy": "sw_pit",
                "instrument_id": i,
                "l1_code": _IND_CODES[ind_name],
                "raw_effective_from": date(2020, 1, 1),
                "effective_from": date(2020, 1, 1),
                "effective_to": OPEN_ENDED_SENTINEL,
                "available_date": date(2020, 1, 1),
            }
        )
        fin_rows.append(
            {
                "instrument_id": i,
                "ticker": f"6001{i:02d}.SH",
                "period_end_date": date(2024, 6, 30),
                "first_ann_date": days[0],
                "ann_date": days[0],
                "available_date": days[0],
                "revenue_q": 2.0e9 + i * 1.2e8,
                "net_profit_q": 2.6e8 + i * 2.0e7,
                "revenue_ttm": 8.5e9 + i * 5.0e8,
                "net_profit_ttm": 1.1e9 + i * 8.0e7,
                "deducted_net_profit_ttm": 1.0e9 + i * 7.5e7,
                "roe_q": 0.02 + ((i * 5) % 11) * 0.003,
                "fcff_ttm": 7.5e8 + i * 6.0e7,
                "roe_ttm": 0.08 + ((i * 5) % 11) * 0.014,
                "roa_ttm": 0.04 + ((i * 3) % 9) * 0.005,
                "gross_margin": 0.24 + ((i * 7) % 11) * 0.02,
                "revenue_yoy_q": 0.10,
                "net_profit_yoy_q": 0.12,
            }
        )

    _write_yearly(writer, "eq_bar_daily", eq_rows)
    _write_yearly(writer, "eq_valuation_daily", basic_rows)
    _write_yearly(writer, "idx_bar_daily", idx_rows)
    writer.write_partition("ref_industry_intervals", pl.DataFrame(ind_rows))
    writer.write_partition("fin_metric_vintages", pl.DataFrame(fin_rows))
    _seed_macro_and_defensive_etf(catalog_store, writer, days, len(eq_rows))
    return days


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
            idempotency_key=f"n4-{account.account_id}-{event_id}",
            actor="n4-fixture",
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
            note=note,
        ),
    )


def _seed_strategies_and_backtest(
    state_root: Path, days: list[date], artifacts_root: Path
) -> None:
    meta_pool = SQLitePool(str(state_root / "workstation/workstation.sqlite"))
    try:
        now = datetime(2025, 2, 11, 8, 0, tzinfo=UTC)
        strat_store = SQLiteStrategySpecStore(meta_pool)
        strat_store.init_schema()

        def _spec(
            sid: str,
            name: str,
            expr: str,
            *,
            state: Literal["draft", "active", "archived"] = "active",
        ) -> StrategySpec:
            return StrategySpec(
                strategy_id=sid,
                version=1,
                name=name,
                description=f"Stage N4 {name}",
                universe=UniverseMaskBlock(
                    asset_class="stock",
                    exclude_st=False,
                    exclude_suspended=False,
                    min_listing_days=0,
                    exclude_one_word_limit=False,
                    min_adv_20d=0.0,
                ),
                alpha=AlphaRankingBlock(
                    factors=(
                        AlphaFactorTerm(
                            name="alpha1",
                            expression=expr,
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
                    exit_rank=8,
                    max_single_weight=0.35,
                ),
                execution=ExecutionAssumptionsBlock(),
                state=state,
                auto_follow_paper=(sid == "strat-n4-mom"),
                created_at=now,
                updated_at=now,
            )

        s_mom = strat_store.save(
            _spec("strat-n4-mom", "N4 趋势动量策略", "ts_pct_change(eq.close, 5)")
        )
        s_rev = strat_store.save(
            _spec("strat-n4-rev", "N4 短期反转策略", "-ts_pct_change(eq.close, 5)")
        )
        strat_store.save(
            _spec(
                "strat-n4-val", "N4 估值低波策略", "-eq.close / ts_mean(eq.close, 10)"
            )
        )
        strat_store.save(
            _spec(
                "strat-n4-draft",
                "N4 跨资产防御草稿策略",
                "ts_pct_change(eq.close, 5)",
                state="draft",
            )
        )

        # Offsetting EOD signal packages for StrategyPortfolio Wave 2 netting.
        sig_store = SQLiteEodSignalStore(meta_pool)
        sig_store.init_schema()
        prior_d, sig_d = days[-2], days[-1]
        next_d = sig_d + timedelta(days=1)
        if next_d.weekday() >= 5:
            next_d += timedelta(days=(7 - next_d.weekday()))

        def _sig(sid: str, iid: int, w: float, d_str: str) -> EodSignalItem:
            return EodSignalItem(
                signal_id=f"sig:{sid}:{d_str}:{iid}",
                instrument_id=iid,
                ticker=f"6001{iid:02d}.SH",
                name=f"N4样本股{iid:02d}",
                direction="buy" if w > 0 else "sell",
                target_weight=w,
                score=1.0 if w > 0 else -0.5,
                rank=1 if w > 0 else 10,
                reference_price=15.0,
                industry=_INDUSTRIES[(iid - 1) % len(_INDUSTRIES)],
            )

        for pkg in (
            EodSignalPackage(
                package_id=f"pkg:mom:{prior_d.isoformat()}",
                strategy_id="strat-n4-mom",
                strategy_version=1,
                strategy_name="N4 趋势动量策略",
                signal_date=prior_d,
                intended_trade_date=sig_d,
                spec_hash=s_mom.spec_hash,
                created_at=now,
                items=(_sig("strat-n4-mom", 1, 1.0, prior_d.isoformat()),),
            ),
            EodSignalPackage(
                package_id=f"pkg:rev:{prior_d.isoformat()}",
                strategy_id="strat-n4-rev",
                strategy_version=1,
                strategy_name="N4 短期反转策略",
                signal_date=prior_d,
                intended_trade_date=sig_d,
                spec_hash=s_rev.spec_hash,
                created_at=now,
                items=(_sig("strat-n4-rev", 2, 1.0, prior_d.isoformat()),),
            ),
            EodSignalPackage(
                package_id=f"pkg:mom:{sig_d.isoformat()}",
                strategy_id="strat-n4-mom",
                strategy_version=1,
                strategy_name="N4 趋势动量策略",
                signal_date=sig_d,
                intended_trade_date=next_d,
                spec_hash=s_mom.spec_hash,
                created_at=now,
                items=(
                    _sig("strat-n4-mom", 2, 1.0, sig_d.isoformat()),
                    _sig("strat-n4-mom", 1, 0.0, sig_d.isoformat()),
                ),
            ),
            EodSignalPackage(
                package_id=f"pkg:rev:{sig_d.isoformat()}",
                strategy_id="strat-n4-rev",
                strategy_version=1,
                strategy_name="N4 短期反转策略",
                signal_date=sig_d,
                intended_trade_date=next_d,
                spec_hash=s_rev.spec_hash,
                created_at=now,
                items=(
                    _sig("strat-n4-rev", 1, 1.0, sig_d.isoformat()),
                    _sig("strat-n4-rev", 2, 0.0, sig_d.isoformat()),
                ),
            ),
        ):
            sig_store.save_package(pkg)

        # Persisted Backtest run for Robustness 3-Pack.
        run_writer = SQLiteStrategyRunWriter(meta_pool)
        run_writer.init_schema()
        art_writer = SQLiteStrategyArtifactWriter(meta_pool)
        art_writer.init_schema()

        run_id = "bt-n4-rob-001"
        run_dir = artifacts_root / "backtest-reports" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        nav_days = days[15:]
        nav_rows: list[dict[str, object]] = []
        nav = 1.0
        for idx, d in enumerate(nav_days):
            r = 0.0045 if idx % 3 != 0 else -0.0032
            nav = round(nav * (1.0 + r), 6)
            nav_rows.append({"trade_date": d.isoformat(), "nav": nav})
        pl.DataFrame(nav_rows).write_parquet(run_dir / "nav.parquet")
        report = {
            "run_id": run_id,
            "period": {
                "start": nav_days[0].isoformat(),
                "end": nav_days[-1].isoformat(),
            },
            "initial_cash": 1_000_000.0,
            "final_nav": nav,
            "rebalance_freq": "weekly",
            "alpha_stats": {
                "annualized_return": 19.2,
                "annualized_volatility": 12.1,
                "sharpe_ratio": 1.58,
                "sortino_ratio": 2.2,
                "max_drawdown": -7.4,
                "max_drawdown_duration_days": 14,
                "calmar_ratio": 2.59,
                "information_ratio": 0.78,
                "tracking_error": 5.5,
                "beta": 0.91,
                "alpha_annualized": 9.1,
                "total_turnover": 2.4,
                "avg_turnover_per_rebalance": 0.24,
                "total_fees": 980.0,
                "net_return_after_cost": 18.6,
                "cost_drag": 0.6,
            },
            "fee_statement": {
                "currency": "CNY",
                "policy": "cn_a_share_2024_standard",
                "rules_observed_at": days[-1].isoformat(),
                "source_ref": "n4-fixture-fee-schedule",
                "final_cash": round(1_000_000.0 * nav, 2),
                "fills": [],
            },
        }
        (run_dir / "backtest_report.json").write_bytes(
            json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        )
        run_writer.save(
            StrategyRunRecord(
                run_id=run_id,
                strategy_id="strat-n4-mom",
                strategy_version="1",
                mode="backtest",
                status="completed",
                started_at="2025-02-11T09:00:00+00:00",
                completed_at="2025-02-11T09:03:00+00:00",
                config_json=json.dumps(
                    {"strategy_id": "strat-n4-mom", "rebalance_freq": "weekly"},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            )
        )
        art_writer.save(
            StrategyArtifactRecord(
                artifact_id=f"{run_id}:backtest_report",
                run_id=run_id,
                strategy_id="strat-n4-mom",
                artifact_type=ArtifactKind.BACKTEST_REPORT,
                file_path=str(run_dir),
                metadata={},
                created_at="2025-02-11T09:03:00+00:00",
            )
        )
    finally:
        meta_pool.close_all()


def _seed_accounts(state_root: Path, days: list[date]) -> None:
    trading_db = state_root / "workstation/workstation.sqlite"
    trading_db.parent.mkdir(parents=True, exist_ok=True)
    pool = SQLitePool(str(trading_db))
    initialize_workstation_storage(pool)
    pool.close_all()

    d_open = days[90]
    with SqliteAccountEventJournal(str(trading_db)) as journal:
        # 1. manual-n4-main: stock 1 (low ADV), stock 2 (high corr), stock 3.
        main = AccountDefinition(
            account_id="manual-n4-main",
            kind=AccountKind.MANUAL,
            name="N4 主实盘账户",
            currency="CNY",
            opened_at=datetime(days[0].year, days[0].month, days[0].day, tzinfo=UTC),
        )
        journal.create_account(main)
        journal.append(
            _make_event(
                main,
                "m1-open",
                AccountEventType.OPENING_CASH,
                d_open,
                gross_amount=Decimal("1500000.00"),
                net_cash=Decimal("1500000.00"),
                note="主实盘初始资金 150 万",
            )
        )
        for idx, (iid, qty, price) in enumerate(
            ((1, "30000", "13.00"), (2, "20000", "14.00"), (3, "20000", "15.00"))
        ):
            gross = Decimal(qty) * Decimal(price)
            journal.append(
                _make_event(
                    main,
                    f"m1-buy-{idx}",
                    AccountEventType.BUY,
                    d_open,
                    instrument_id=InstrumentId(iid),
                    quantity=Decimal(qty),
                    price=Decimal(price),
                    gross_amount=gross,
                    fees=Decimal("50.00"),
                    net_cash=-(gross + Decimal("50.00")),
                    note=f"主实盘买入 6001{iid:02d}",
                )
            )

        # 2. manual-n4-sub: second Manual account for ALL_MANUAL & THS import.
        sub = AccountDefinition(
            account_id="manual-n4-sub",
            kind=AccountKind.MANUAL,
            name="N4 同花顺副账户",
            currency="CNY",
            opened_at=datetime(days[0].year, days[0].month, days[0].day, tzinfo=UTC),
        )
        journal.create_account(sub)
        journal.append(
            _make_event(
                sub,
                "m2-open",
                AccountEventType.OPENING_CASH,
                d_open,
                gross_amount=Decimal("500000.00"),
                net_cash=Decimal("500000.00"),
                note="副实盘初始资金 50 万",
            )
        )
        journal.append(
            _make_event(
                sub,
                "m2-buy-4",
                AccountEventType.BUY,
                d_open,
                instrument_id=InstrumentId(4),
                quantity=Decimal("10000"),
                price=Decimal("16.00"),
                gross_amount=Decimal("160000.00"),
                fees=Decimal("20.00"),
                net_cash=Decimal("-160020.00"),
                note="副账户持仓 600104",
            )
        )

        # 3. paper-n4-live: Paper account bound to strat-n4-mom for Drift.
        paper = AccountDefinition(
            account_id="paper-n4-live",
            kind=AccountKind.PAPER,
            name="N4 跟跑模拟盘",
            currency="CNY",
            opened_at=datetime(days[0].year, days[0].month, days[0].day, tzinfo=UTC),
        )
        journal.create_account(paper)
        journal.append(
            _make_event(
                paper,
                "p1-open",
                AccountEventType.OPENING_CASH,
                days[95],
                gross_amount=Decimal("1000000.00"),
                net_cash=Decimal("1000000.00"),
                note="Paper 初始资金 100 万",
            )
        )
        journal.append(
            _make_event(
                paper,
                "p1-buy-1",
                AccountEventType.BUY,
                days[102],
                instrument_id=InstrumentId(1),
                quantity=Decimal("10000"),
                price=Decimal("13.80"),
                gross_amount=Decimal("138000.00"),
                fees=Decimal("25.00"),
                net_cash=Decimal("-138025.00"),
                note="Paper 实盘期建仓 600101",
            )
        )

    now = datetime(2025, 2, 3, 8, 0, tzinfo=UTC)
    with SqlitePaperSessionStore(str(trading_db)) as paper_store:
        sess = PaperSession(
            session_id="paper-n4-session",
            account_id="paper-n4-live",
            strategy_id="strat-n4-mom",
            trade_date=days[95].isoformat(),
            status=PaperSessionStatus.RUNNING,
            revision=1,
            created_at=now,
            updated_at=now,
        )
        paper_store.create_session(
            sess,
            PaperSessionMutation(
                session_id="paper-n4-session",
                action="create",
                idempotency_key="n4-paper-sess",
                request_hash="n4-paper-live",
                resulting_session=sess,
            ),
        )
        paper_store.upsert_auto_follow_binding(
            PaperAutoFollowBinding(
                account_id="paper-n4-live",
                strategy_id="strat-n4-mom",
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
    days = _seed_lake(ref_store, catalog_store, writer)
    _seed_strategies_and_backtest(state, days, root / "artifacts")
    _seed_accounts(state, days)


_seed(_root)

app = importlib.import_module("ditto_apps.main").app
