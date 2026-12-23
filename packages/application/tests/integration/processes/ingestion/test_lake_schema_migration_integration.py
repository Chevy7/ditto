"""Integration tests for offline ``ditto ops migrate-lake-schema`` (local-217)."""

from __future__ import annotations

import fcntl
import hashlib
import json
import sqlite3
import time
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    IngestionRunInput,
    LakeCatalogStore,
    LakeCommitRecord,
)
from ditto_data.ingestion.schema_migration import (
    LEGACY_TO_CANONICAL_DATASET,
    LakeSchemaMigrationError,
    LakeSchemaMigrationLockError,
    dry_run_lake_schema_migration,
    execute_lake_schema_migration,
)
from ditto_data.lake.contracts import (
    LAKE_FIELD_CONTRACTS,
    parse_parquet_lineage_metadata,
    validate_parquet_lineage_metadata,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.reference.store import ReferenceStore
from ditto_kernel.reference import InstrumentMasterRow


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _seed_legacy_lake(state_root: Path) -> tuple[dict[str, str], dict[str, int]]:
    """Populate a realistic 26-table legacy Lake v2 dir + SQLite + checkpoint."""
    lake_root = state_root / "lake"
    catalog_dir = state_root / "catalog"
    lake_root.mkdir(parents=True, exist_ok=True)
    store = LakeCatalogStore(state_root)
    ref_store = ReferenceStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                ts_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(1991, 4, 3),
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=101,
                ts_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2012, 5, 28),
                is_active=True,
            ),
        ]
    )

    d1 = date(2026, 3, 2)
    d2 = date(2026, 3, 3)
    d_prev_yr = date(2015, 6, 15)

    legacy_frames: dict[tuple[str, str, str], pl.DataFrame] = {
        ("equity_daily", "2026", "equity/daily/2026.parquet"): pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "trade_date": [d1, d1],
                "ts_code": ["600519.SH", "000001.SZ"],
                "board": ["main", "main"],
                "open": [1500.0, 12.0],
                "high": [1520.0, 12.3],
                "low": [1490.0, 11.9],
                "close": [1510.0, 12.1],
                "pre_close": [1495.0, 12.0],
                "volume": [100_000.0, 500_000.0],
                "amount": [150_000_000.0, 6_000_000.0],
                "adj_factor": [1.0, 1.0],
                "up_limit": [1644.5, 13.2],
                "down_limit": [1345.5, 10.8],
                "limit_rule": ["main_10", "main_10"],
                "limit_source": ["tushare_stk_limit", "tushare_stk_limit"],
                "is_suspended": [False, False],
                "suspend_timing": [None, None],
                "is_st": [False, False],
                "is_limit_up": [False, False],
                "is_limit_down": [False, False],
                "is_one_word_limit": [False, False],
                "adj_status": ["OK", "OK"],
                "source": ["tushare", "tushare"],
            },
            schema_overrides={"suspend_timing": pl.String},
        ),
        ("equity_daily_basic", "2026", "equity/daily_basic/2026.parquet"): pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [d1],
                "ts_code": ["600519.SH"],
                "pe": [22.5],
                "pe_ttm": [21.8],
                "pb": [7.2],
                "ps": [10.1],
                "ps_ttm": [9.8],
                "dv_ratio": [0.031],
                "dv_ttm": [0.032],
                "total_mv": [1.9e12],
                "circ_mv": [1.9e12],
                "free_share": [1.25e9],
                "turnover_rate_f": [0.0042],
                "volume_ratio": [1.1],
            }
        ),
        ("equity_moneyflow", "2026", "equity/moneyflow/2026.parquet"): pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [d1],
                "ts_code": ["600519.SH"],
                "source_caliber": ["tushare"],
                "net_amount": [1.2e7],
                "buy_elg_amount": [5.0e7],
                "sell_elg_amount": [4.0e7],
                "buy_lg_amount": [3.0e7],
                "sell_lg_amount": [2.8e7],
                "buy_md_amount": [1.0e7],
                "sell_md_amount": [1.0e7],
                "buy_sm_amount": [5.0e6],
                "sell_sm_amount": [5.0e6],
                "net_amount_rate": [0.08],
            }
        ),
        ("equity_cyq_perf", "2026", "equity/cyq_perf/2026.parquet"): pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [d1],
                "ts_code": ["600519.SH"],
                "his_low": [1200.0],
                "his_high": [1800.0],
                "cost_5pct": [1350.0],
                "cost_15pct": [1420.0],
                "cost_50pct": [1500.0],
                "cost_85pct": [1610.0],
                "cost_95pct": [1700.0],
                "weight_avg": [1505.5],
                "winner_rate": [0.64],
            }
        ),
        (
            "equity_financial_raw",
            "2026",
            "equity/financial_raw/2026.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "end_date": [date(2025, 12, 31)],
                "f_ann_date": [d1],
                "ann_date": [d1],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "comp_type": ["1"],
                "end_type": ["4"],
                "total_revenue": [1.5e11],
                "oper_cost": [1.2e10],
                "operate_profit": [1.0e11],
                "n_income": [7.5e10],
                "basic_eps": [60.0],
                "rd_exp": [1.5e8],
                "total_shares": [1.25e9],
                "total_assets": [2.8e11],
                "total_liab": [5.0e10],
                "total_hldr_eqy_exc_min_int": [2.2e11],
                "n_cashflow_act": [8.0e10],
                "capex": [4.0e9],
                "free_cashflow": [7.6e10],
            }
        ),
        ("equity_financial_ttm", "all", "equity/financial_ttm.parquet"): pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "end_date": [date(2025, 12, 31)],
                "f_ann_date": [d1],
                "ann_date": [d1],
                "available_date": [d2],
                "revenue_q": [4.0e10],
                "net_profit_q": [2.0e10],
                "revenue_ttm": [1.5e11],
                "net_profit_ttm": [7.5e10],
                "profit_dedt_ttm": [7.4e10],
                "roe_q": [0.09],
                "fcff_ttm": [7.0e10],
                "op_profit_q": [2.5e10],
                "op_profit_ttm": [1.0e11],
                "ocf_q": [2.1e10],
                "ocf_ttm": [8.0e10],
                "profit_dedt_q": [1.95e10],
                "fcff_q": [1.8e10],
                "eps_q": [16.0],
                "eps_ttm": [60.0],
                "total_assets": [2.8e11],
                "total_liab": [5.0e10],
                "total_equity": [2.2e11],
                "roe_ttm": [0.34],
                "roa_ttm": [0.27],
                "gross_margin": [0.92],
                "net_margin": [0.50],
                "debt_to_assets": [0.18],
                "current_ratio": [4.5],
                "bps": [175.0],
                "ocfps": [64.0],
                "revenue_yoy_q": [0.15],
                "net_profit_yoy_q": [0.16],
                "op_profit_yoy_q": [0.15],
                "profit_dedt_yoy_q": [0.15],
                "eps_yoy_q": [0.16],
                "roe_delta_yoy": [0.01],
                "roe_stability_8q": [12.0],
                "operating_leverage_yoy": [1.02],
                "earnings_smoothness_8q": [0.05],
                "growth_stability_8q": [8.0],
            }
        ),
        (
            "equity_earnings_events",
            "all",
            "equity/earnings_events.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "event_type": ["forecast"],
                "end_date": [date(2025, 12, 31)],
                "ann_date": [d1],
                "update_flag": [0],
                "forecast_type": ["预增"],
                "first_ann_date": [d1],
                "p_change_min": [0.12],
                "p_change_max": [0.18],
                "net_profit_min": [7.2e10],
                "net_profit_max": [7.8e10],
                "last_parent_net": [6.5e10],
                "revenue": [1.5e11],
                "n_income": [7.5e10],
                "is_audit": [False],
                "audit_result": [None],
                "audit_agency": [None],
                "audit_fees": [None],
                "pre_date": [None],
                "actual_date": [None],
                "modify_date": [None],
                "summary": ["稳健增长"],
            },
            schema_overrides={
                "audit_result": pl.String,
                "audit_agency": pl.String,
                "audit_fees": pl.Float64,
                "pre_date": pl.Date,
                "actual_date": pl.Date,
                "modify_date": pl.String,
            },
        ),
        (
            "smart_limit_list",
            "2026",
            "smart_money_events/limit_list/2026.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [2],
                "trade_date": [d1],
                "ts_code": ["000001.SZ"],
                "limit_type": ["U"],
                "close": [13.2],
                "pct_change": [0.10],
                "amount": [5.0e8],
                "limit_amount": [1.2e8],
                "fd_amount": [8.0e7],
                "first_time": ["09:45:00"],
                "last_time": ["10:15:00"],
                "open_times": [1],
                "up_stat": ["2/2"],
                "limit_times": [2],
                "turnover_ratio": [0.05],
            }
        ),
        (
            "smart_top_list_inst",
            "2026",
            "smart_money_events/top_list_inst/2026.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [2],
                "trade_date": [d1],
                "ts_code": ["000001.SZ"],
                "side": ["0"],
                "exalter": ["机构专用"],
                "reason": ["涨幅偏离值达7%"],
                "buy_amount": [5.0e7],
                "sell_amount": [None],
                "net_buy_amount": [5.0e7],
            },
            schema_overrides={"sell_amount": pl.Float64},
        ),
        (
            "smart_industry_flow",
            "2026",
            "smart_money_events/industry_flow/2026.parquet",
        ): pl.DataFrame(
            {
                "trade_date": [d1],
                "ts_code": ["881155.TI"],
                "industry": ["白酒"],
                "lead_stock": ["贵州茅台"],
                "pct_change": [0.025],
                "company_num": [20],
                "net_buy_amount": [2.0e9],
                "net_sell_amount": [1.2e9],
                "net_amount": [8.0e8],
            }
        ),
        # Mixed legacy smart_pledge_margin: margin + margin_eligible + pledge.
        (
            "smart_pledge_margin",
            "2026",
            "smart_money_events/pledge_margin/2026.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 1],
                "trade_date": [d1, d1, d1, d1],
                "ts_code": ["600519.SH", "600519.SH", "000001.SZ", "600519.SH"],
                "record_type": [
                    "margin",
                    "margin_eligible",
                    "margin_eligible",
                    "pledge",
                ],
                "margin_buy_balance": [2.0e10, None, None, None],
                "short_sell_balance": [1.0e8, None, None, None],
                "margin_buy_amount": [5.0e8, None, None, None],
                "margin_repay_amount": [4.5e8, None, None, None],
                "short_sell_volume": [10_000.0, None, None, None],
                "short_sell_balance_shares": [50_000.0, None, None, None],
                "total_margin_short_balance": [2.01e10, None, None, None],
                "pledge_ratio": [None, None, None, 0.012],
                "pledge_count": [None, None, None, 3],
                "unrestricted_pledged_shares": [None, None, None, 1.0e7],
                "restricted_pledged_shares": [None, None, None, 5.0e6],
                "total_shares": [None, None, None, 1.25e9],
            }
        ),
        (
            "smart_share_float",
            "all",
            "smart_money_events/share_float.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [2],
                "ts_code": ["000001.SZ"],
                "ann_date": [d1],
                "float_date": [date(2026, 4, 1)],
                "float_share": [1.0e7],
                "float_ratio": [0.02],
                "holder_name": ["某股东"],
                "share_type": ["首发原股东限售股份"],
            }
        ),
        (
            "smart_repurchase",
            "all",
            "smart_money_events/repurchase.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "ann_date": [d1],
                "end_date": [d1],
                "exp_date": [date(2026, 9, 1)],
                "proc": ["实施"],
                "vol": [100_000.0],
                "amount": [1.5e8],
                "high_limit": [1600.0],
                "low_limit": [1400.0],
            }
        ),
        (
            "smart_holder_number",
            "all",
            "smart_money_events/holder_number.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "ann_date": [d1],
                "end_date": [date(2026, 2, 28)],
                "holder_num": [165432.0],
            }
        ),
        (
            "smart_holder_trade",
            "all",
            "smart_money_events/holder_trade.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [1, 2],
                "ts_code": ["600519.SH", "000001.SZ"],
                "ann_date": [d1, d1],
                "holder_name": ["股东A", "股东B"],
                "holder_type": ["C", "G"],
                "in_de": ["IN", "DE"],
                "change_vol": [50_000.0, 200_000.0],
                "change_ratio": [0.001, 0.002],
                "after_share": [5.0e6, 8.0e6],
                "after_ratio": [0.05, 0.04],
                "avg_price": [1500.0, 12.1],
                "total_share": [1.25e9, 1.94e10],
                "begin_date": [d1, d1],
                "close_date": [d2, d2],
                "cur_stage": ["实施", "计划"],
            }
        ),
        ("etf_daily", "2026", "etf/daily/2026.parquet"): pl.DataFrame(
            {
                "instrument_id": [101],
                "trade_date": [d1],
                "ts_code": ["510300.SH"],
                "etf_category": ["broad_equity"],
                "open": [3.80],
                "high": [3.85],
                "low": [3.78],
                "close": [3.84],
                "pre_close": [3.80],
                "volume": [1.0e8],
                "amount": [3.84e8],
                "fund_adj": [1.25],
                "adj_status": ["OK"],
                "unit_nav": [3.835],
                "accum_nav": [4.50],
                "nav_as_of_date": [d1],
                "nav_available_date": [d1],
                "nav_premium_rate": [0.0013],
                "lagged_premium_rate": [0.0013],
                "fund_share": [5.0e10],
                "share_as_of_date": [d1],
                "share_change_1d": [1.0e7],
                "est_net_flow_cny": [3.84e7],
                "settlement_cycle": [1],
                "limit_pct": [0.10],
                "up_limit": [4.18],
                "down_limit": [3.42],
                "limit_rule": ["etf_10"],
                "limit_source": ["derived"],
                "is_limit_up": [False],
                "is_limit_down": [False],
                "source": ["tushare"],
            }
        ),
        ("etf_dividend", "all", "etf/dividend.parquet"): pl.DataFrame(
            {
                "instrument_id": [101],
                "ts_code": ["510300.SH"],
                "ann_date": [d1],
                "imp_ann_date": [d1],
                "base_date": [d1],
                "div_proc": ["实施"],
                "ex_date": [d2],
                "record_date": [d1],
                "pay_date": [d2],
                "earpay_date": [d2],
                "net_ex_date": [d2],
                "div_cash": [0.05],
                "base_unit": [1.0],
                "ear_distr": [1.0e8],
                "ear_amount": [5.0e7],
                "account_date": [d1],
                "base_year": ["2025"],
            }
        ),
        ("index_daily", "2026", "index/daily/2026.parquet"): pl.DataFrame(
            {
                "index_code": ["000300.SH", "SPX"],
                "trade_date": [d1, d1],
                "market": ["CN", "US"],
                "open": [3800.0, 5800.0],
                "high": [3850.0, 5850.0],
                "low": [3790.0, 5790.0],
                "close": [3840.0, 5840.0],
                "pre_close": [3800.0, 5800.0],
                "volume": [1.5e10, 2.0e9],
                "amount": [2.5e11, 1.0e11],
                "pct_change": [0.0105, 0.0069],
            }
        ),
        ("index_weights", "2026", "index/weights/2026.parquet"): pl.DataFrame(
            {
                "index_code": ["000300.SH"],
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "obs_date": [date(2026, 2, 27)],
                "weight": [0.055],
            }
        ),
        ("index_valuation", "2026", "index/valuation/2026.parquet"): pl.DataFrame(
            {
                "index_code": ["000300.SH"],
                "trade_date": [d1],
                "total_mv": [5.0e13],
                "float_mv": [2.2e13],
                "pe": [12.5],
                "pe_ttm": [12.3],
                "pb": [1.35],
                "turnover_rate": [0.006],
                "turnover_rate_f": [0.012],
            }
        ),
        ("index_futures_basis", "all", "index/futures_basis.parquet"): pl.DataFrame(
            {
                "trade_date": [d1],
                "product": ["IF"],
                "ts_code": ["IF2603.CFX"],
                "dominant_contract": ["IF2603.CFX"],
                "spot_index_code": ["000300.SH"],
                "futures_close": [3835.0],
                "futures_settle": [3836.0],
                "pre_settle": [3798.0],
                "spot_close": [3840.0],
                "basis": [-5.0],
                "basis_rate": [-0.0013],
                "annualized_basis_rate": [-0.026],
                "days_to_expiry": pl.Series([18], dtype=pl.Int32),
                "is_roll_day": [False],
                "volume": [80_000.0],
                "open_interest": [120_000.0],
            }
        ),
        ("macro_us_fred", "all", "macro/us_fred.parquet"): pl.DataFrame(
            {
                "indicator_code": ["US_BOND_YIELD_10Y", "UNRATE"],
                "series_id": ["DGS10", "UNRATE"],
                "obs_date": [d1, d1],
                "realtime_start": [d1, d1],
                "realtime_end": [date(9999, 12, 31), date(9999, 12, 31)],
                "value": [0.042, 0.041],
                "need_pit": [False, True],
                "frequency": ["daily", "monthly"],
                "unit": ["decimal", "decimal"],
            }
        ),
        ("macro_cn_macro", "all", "macro/cn_macro.parquet"): pl.DataFrame(
            {
                "indicator_code": ["CN_BOND_YIELD_10Y", "CN_CPI_YOY"],
                "obs_date": [d1, d1],
                "period_end": [d1, d1],
                "available_date": [d1, d1],
                "value": [0.019, 0.005],
                "frequency": ["daily", "monthly"],
                "unit": ["decimal", "decimal"],
                "source": ["tushare", "tushare"],
            }
        ),
        # Multi-year single-file macro_fx_commodity splits into 2015 & 2026.
        ("macro_fx_commodity", "all", "macro/fx_commodity.parquet"): pl.DataFrame(
            {
                "symbol": ["USDCNY", "USDCNY", "XAUUSD"],
                "trade_date": [d_prev_yr, d1, d1],
                "category": ["fx", "fx", "commodity"],
                "close": [6.2085, 7.2100, 2910.5],
                "pct_change": [0.0005, -0.0012, 0.0085],
                "source": ["tushare", "tushare", "tushare"],
            }
        ),
        ("ref_dividend", "all", "reference/dividend.parquet"): pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "ann_date": [d1],
                "imp_ann_date": [d1],
                "ex_date": [d2],
                "end_date": [date(2025, 12, 31)],
                "base_date": [d1],
                "record_date": [d1],
                "pay_date": [d2],
                "cash_div_tax": [30.876],
                "stk_div": [0.0],
                "stk_bo_rate": [0.0],
                "stk_co_rate": [0.0],
                "base_share": [1.25e9],
                "share_listing_date": [None],
                "div_proc": ["实施"],
                "update_flag": ["0"],
                "terms_hash": ["abcdef1234567890"],
            },
            schema_overrides={"share_listing_date": pl.Date},
        ),
        (
            "ref_industry_member",
            "all",
            "reference/industry_member.parquet",
        ): pl.DataFrame(
            {
                "instrument_id": [1],
                "ts_code": ["600519.SH"],
                "industry_code": ["801120.SI"],
                "industry_name": ["食品饮料"],
                "l1_code": ["801120.SI"],
                "l1_name": ["食品饮料"],
                "l2_code": ["801125.SI"],
                "l2_name": ["白酒Ⅱ"],
                "l3_code": ["851231.SI"],
                "l3_name": ["白酒Ⅲ"],
                "is_new": [True],
                "effective_from": [date(2014, 1, 1)],
                "effective_to": [None],
            },
            schema_overrides={"effective_to": pl.Date},
        ),
    }

    assert len(legacy_frames) == 26
    checksums: dict[str, str] = {}
    row_counts: dict[str, int] = {}

    for (old_key, part_key, rel_path), df in legacy_frames.items():
        dst = lake_root / rel_path
        dst.parent.mkdir(parents=True, exist_ok=True)
        df.write_parquet(dst)
        digest = _sha256(dst)
        checksums[rel_path] = digest
        row_counts[old_key] = df.height
        store.commit_lake_write(
            LakeCommitRecord(
                dataset_key=old_key,
                wave="wave1",
                partition_key=part_key,
                row_count=df.height,
                checksum_sha256=digest,
                latest_business_date=d1,
                status="ready",
                source="tushare",
            )
        )

    store.record_ingestion_run(
        IngestionRunInput(
            run_id="run-legacy-1",
            wave="wave1",
            dataset_key="equity_daily",
            target_date=d1,
            status="success",
            source="tushare",
            rows_fetched=2,
            rows_written=2,
            duration_ms=10.0,
        )
    )
    store.record_dq_anomaly(
        DQAnomalyInput(
            dataset_key="equity_daily",
            trade_date=d1,
            instrument_id=1,
            severity="L3_DEGRADE_WITH_BADGE",
            rule_code="TEST_RULE",
            reason="legacy test anomaly",
        )
    )
    conn = sqlite3.connect(catalog_dir / "lake_catalog.sqlite")
    try:
        conn.execute(
            """
            INSERT INTO historical_drift_log (
                dataset_key, partition_key, business_date_min, business_date_max,
                rows_added, rows_removed, rows_modified, sample_keys_json, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "smart_pledge_margin",
                "2026",
                d1.isoformat(),
                d1.isoformat(),
                4,
                0,
                0,
                '["1|2026-03-02"]',
                datetime.now(UTC).isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    ckpt_path = catalog_dir / "bootstrap_v2_checkpoint.json"
    ckpt_path.write_bytes(
        json.dumps(
            {
                "version": 1,
                "completed_partitions": [
                    "equity_daily:2026",
                    "smart_pledge_margin:2026",
                    "macro_fx_commodity:all:2015-2026",
                ],
                "updated_at": datetime.now(UTC).isoformat(),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
    )
    return checksums, row_counts


_G8B_NEW_DATASETS: frozenset[str] = frozenset(
    {
        "crypto_bar_daily",
        "fut_global_bar_daily",
        "fut_cn_bar_daily",
        "cb_bar_daily",
        "rate_exchange_repo_daily",
    }
)


def _assert_all_27_tables_have_lineage(
    reader: LakePartitionReader, lake_dir: Path
) -> None:
    for ds_key in LAKE_DATASET_SPECS:
        if ds_key in _G8B_NEW_DATASETS:
            continue
        parts = reader.list_partitions(ds_key)
        assert parts, f"Expected migrated partition(s) for {ds_key}"
        for part_key in parts:
            pq_path = LAKE_DATASET_SPECS[ds_key].partition_path(lake_dir, part_key)
            raw_meta = pl.read_parquet_metadata(pq_path)
            assert validate_parquet_lineage_metadata(ds_key, raw_meta) == []
            parsed = parse_parquet_lineage_metadata(raw_meta)
            assert len(parsed) == len(LAKE_FIELD_CONTRACTS[ds_key])


def _assert_split_and_casts(reader: LakePartitionReader) -> None:
    margin_df = reader.read_dataset("eq_margin_daily").sort("instrument_id")
    elig_df = reader.read_dataset("ref_margin_eligibility_intervals").sort(
        "instrument_id"
    )
    pledge_df = reader.read_dataset("corp_equity_pledge_weekly")
    assert margin_df.height == 1
    assert margin_df.filter(pl.col("instrument_id") == 1)[
        "margin_buy_balance"
    ].item() == pytest.approx(2.0e10)
    assert elig_df.height == 2
    assert elig_df["is_margin_buy_eligible"].to_list() == [True, True]
    assert pledge_df.height == 1
    assert pledge_df["pledge_ratio"].item() == pytest.approx(0.012)

    assert reader.list_partitions("fx_bar_daily") == ("2015", "2026")
    assert reader.list_partitions("commodity_spot_bar_daily") == ("2026",)
    fx_df = reader.read_dataset("fx_bar_daily")
    cmd_df = reader.read_dataset("commodity_spot_bar_daily")
    assert fx_df.height == 2
    assert cmd_df.height == 1
    assert cmd_df["change_rate"].item() == pytest.approx(0.0085)

    holder_df = reader.read_dataset("corp_holder_count_events")
    assert holder_df.schema["holder_count"] == pl.Int64
    assert holder_df["holder_count"].item() == 165432

    insider_df = reader.read_dataset("corp_insider_trade_events").sort("instrument_id")
    assert insider_df["trade_direction"].to_list() == ["increase", "decrease"]


def test_full_26_to_27_migration_conserves_data_and_passes_doctor(
    tmp_path: Path,
) -> None:
    """Scenario 1: Full 26->34 migration, splits, casts, metadata, <5s, Doctor OK."""
    _seed_legacy_lake(tmp_path)

    dry = dry_run_lake_schema_migration(tmp_path, min_free_bytes=1024)
    assert dry.status == "DRY_RUN"
    assert dry.legacy_files_found == 26

    t0 = time.perf_counter()
    report = execute_lake_schema_migration(tmp_path, min_free_bytes=1024)
    elapsed = time.perf_counter() - t0

    assert report.status == "MIGRATED"
    assert report.doctor_ok is True
    assert report.doctor_errors == ()
    assert elapsed < 5.0
    assert report.legacy_files_found == 26
    # 34 canonical tables across 35 partitions (fx_bar_daily spans 2015 & 2026)
    assert report.canonical_files_written == 35
    assert report.checkpoint_updated is True

    lake_dir = tmp_path / "lake"
    catalog_dir = tmp_path / "catalog"
    catalog_db = catalog_dir / "lake_catalog.sqlite"
    reader = LakePartitionReader(lake_dir)

    _assert_all_27_tables_have_lineage(reader, lake_dir)
    _assert_split_and_casts(reader)

    # Verify SQLite catalog has zero legacy dataset keys and all 27 canonical watermarks
    conn = sqlite3.connect(catalog_db)
    try:
        wm_keys = {
            row[0]
            for row in conn.execute(
                "SELECT dataset_key FROM dataset_watermark"
            ).fetchall()
        }
        assert wm_keys == set(LAKE_DATASET_SPECS) - _G8B_NEW_DATASETS
        for tbl in (
            "lake_generation",
            "dataset_watermark",
            "ingestion_run",
            "dq_anomaly",
            "historical_drift_log",
        ):
            keys = {
                row[0]
                for row in conn.execute(
                    f"SELECT DISTINCT dataset_key FROM {tbl}"
                ).fetchall()
            }
            assert not (keys & set(LEGACY_TO_CANONICAL_DATASET)), (
                f"Legacy key left in {tbl}: {keys}"
            )
    finally:
        conn.close()

    # Verify checkpoint translated cleanly (incl. yearly FX/commodity split)
    ckpt = json.loads((catalog_dir / "bootstrap_v2_checkpoint.json").read_bytes())
    assert "eq_bar_daily:2026" in ckpt["completed_partitions"]
    assert "eq_margin_daily:2026" in ckpt["completed_partitions"]
    assert "corp_equity_pledge_weekly:2026" in ckpt["completed_partitions"]
    assert "fx_bar_daily:2015" in ckpt["completed_partitions"]
    assert "fx_bar_daily:2026" in ckpt["completed_partitions"]
    assert "commodity_spot_bar_daily:2026" in ckpt["completed_partitions"]
    assert "fx_bar_daily:all:2015-2026" not in ckpt["completed_partitions"]

    # Verify no staging/backup leftovers remain
    assert not (lake_dir / ".migration_staging").exists()
    assert not (lake_dir / ".migration_backup").exists()


@pytest.mark.parametrize(
    "inject_at", ["after_backup", "after_swap", "before_sqlite_commit", "before_doctor"]
)
def test_stage3_io_failure_rolls_back_100_percent(
    tmp_path: Path, inject_at: str
) -> None:
    """Scenario 2: Stage 3 I/O error restores 100% of files, checksums, and SQLite."""
    original_checksums, _ = _seed_legacy_lake(tmp_path)
    lake_dir = tmp_path / "lake"
    catalog_dir = tmp_path / "catalog"
    catalog_db = catalog_dir / "lake_catalog.sqlite"
    runtime_dir = tmp_path / "runtime"
    orig_ckpt_bytes = (catalog_dir / "bootstrap_v2_checkpoint.json").read_bytes()

    def _boom(point: str) -> None:
        if point == inject_at:
            raise OSError(f"Simulated disk I/O error at {point}")

    with pytest.raises(LakeSchemaMigrationError, match="Simulated disk I/O error"):
        execute_lake_schema_migration(
            tmp_path,
            min_free_bytes=1024,
            fault_injector=_boom,
        )

    # Every single legacy file must be back in place with byte-identical SHA-256
    for rel_path, expected_sha in original_checksums.items():
        restored = lake_dir / rel_path
        assert restored.is_file(), f"Missing restored legacy file: {rel_path}"
        assert _sha256(restored) == expected_sha

    # No canonical target files left behind
    assert not (lake_dir / "eq" / "bar_daily" / "2026.parquet").exists()
    assert not (lake_dir / "eq" / "margin_daily" / "2026.parquet").exists()
    assert not (lake_dir / "corp" / "equity_pledge_weekly" / "2026.parquet").exists()
    assert not (lake_dir / "fx" / "bar_daily" / "2026.parquet").exists()

    # SQLite catalog & checkpoint restored to original legacy keys
    conn = sqlite3.connect(catalog_db)
    try:
        wm_keys = {
            row[0]
            for row in conn.execute(
                "SELECT dataset_key FROM dataset_watermark"
            ).fetchall()
        }
        assert "equity_daily" in wm_keys
        assert "smart_pledge_margin" in wm_keys
        assert "eq_bar_daily" not in wm_keys
    finally:
        conn.close()
    assert (
        catalog_dir / "bootstrap_v2_checkpoint.json"
    ).read_bytes() == orig_ckpt_bytes

    journal = json.loads(
        (runtime_dir / "migrate_lake_schema_journal.json").read_bytes()
    )
    assert journal["status"] == "rolled_back"


def test_repeat_execution_is_idempotent_noop(tmp_path: Path) -> None:
    """Scenario 3: Repeat run returns NOOP_ALREADY_MIGRATED without touching files."""
    _seed_legacy_lake(tmp_path)
    first = execute_lake_schema_migration(tmp_path, min_free_bytes=1024)
    assert first.status == "MIGRATED"

    sample_file = tmp_path / "lake" / "eq" / "bar_daily" / "2026.parquet"
    mtime_before = sample_file.stat().st_mtime_ns
    sha_before = _sha256(sample_file)

    second = execute_lake_schema_migration(tmp_path, min_free_bytes=1024)
    assert second.status == "NOOP_ALREADY_MIGRATED"
    assert second.legacy_files_found == 0
    assert second.canonical_files_written == 0
    assert sample_file.stat().st_mtime_ns == mtime_before
    assert _sha256(sample_file) == sha_before


def test_active_server_lock_refuses_migration_fail_closed(tmp_path: Path) -> None:
    """Scenario 4: Active .server.lock fails closed with LockError."""
    _seed_legacy_lake(tmp_path)
    lock_file = tmp_path / "runtime" / ".server.lock"
    lock_file.parent.mkdir(parents=True, exist_ok=True)

    with lock_file.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(LakeSchemaMigrationLockError, match="Active lock held"):
                execute_lake_schema_migration(tmp_path, min_free_bytes=1024)
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def test_crash_mid_stage3_fails_closed_without_deleting_backup(tmp_path: Path) -> None:
    """In-progress journal or leftover backup fails closed and preserves backups."""
    _seed_legacy_lake(tmp_path)
    backup_file = (
        tmp_path / "lake" / ".migration_backup" / "parquet" / "equity" / "daily.parquet"
    )
    backup_file.parent.mkdir(parents=True, exist_ok=True)
    backup_file.write_bytes(b"preserved-backup-bytes")
    journal = tmp_path / "runtime" / "migrate_lake_schema_journal.json"
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_bytes(
        json.dumps(
            {"status": "in_progress"}, ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")
    )

    with pytest.raises(LakeSchemaMigrationError, match="Incomplete prior"):
        execute_lake_schema_migration(tmp_path, min_free_bytes=1024)

    assert backup_file.read_bytes() == b"preserved-backup-bytes"


def test_single_side_pledge_margin_does_not_fabricate_empty_target_watermark(
    tmp_path: Path,
) -> None:
    """Margin-only smart_pledge_margin never fabricates pledge watermark/checkpoint."""
    _seed_legacy_lake(tmp_path)
    # Replace smart_pledge_margin with margin-only rows (0 pledge rows)
    spm_path = (
        tmp_path / "lake" / "smart_money_events" / "pledge_margin" / "2026.parquet"
    )
    raw = pl.read_parquet(spm_path).filter(pl.col("record_type") != "pledge")
    raw.write_parquet(spm_path)

    report = execute_lake_schema_migration(tmp_path, min_free_bytes=1024)
    assert report.status == "MIGRATED"
    assert report.doctor_ok is True

    conn = sqlite3.connect(tmp_path / "catalog" / "lake_catalog.sqlite")
    try:
        wm_keys = {
            row[0]
            for row in conn.execute(
                "SELECT dataset_key FROM dataset_watermark"
            ).fetchall()
        }
        assert "eq_margin_daily" in wm_keys
        assert "corp_equity_pledge_weekly" not in wm_keys
    finally:
        conn.close()

    ckpt = json.loads(
        (tmp_path / "catalog" / "bootstrap_v2_checkpoint.json").read_bytes()
    )
    assert "eq_margin_daily:2026" in ckpt["completed_partitions"]
    assert "corp_equity_pledge_weekly:2026" not in ckpt["completed_partitions"]


def test_wal_rollback_preserves_uncheckpointed_writes_with_open_reader(
    tmp_path: Path,
) -> None:
    """SQLite Connection.backup preserves WAL rows even under a live reader."""
    _seed_legacy_lake(tmp_path)
    catalog_db = tmp_path / "catalog" / "lake_catalog.sqlite"
    reader_conn = sqlite3.connect(catalog_db, timeout=30.0)
    try:
        reader_conn.execute("PRAGMA journal_mode=WAL")
        reader_conn.execute("BEGIN")
        reader_conn.execute("SELECT COUNT(*) FROM dataset_watermark").fetchall()

        LakeCatalogStore(tmp_path).record_ingestion_run(
            IngestionRunInput(
                run_id="run-wal-probe",
                wave="wave2",
                dataset_key="equity_daily",
                target_date=date(2026, 3, 11),
                status="success",
                source="wal_probe",
                rows_fetched=999,
                rows_written=999,
                duration_ms=5.0,
            )
        )

        def _fail_doctor(stage: str) -> None:
            if stage == "before_doctor":
                raise OSError("Simulated failure after sqlite commit")

        with pytest.raises(LakeSchemaMigrationError, match="Simulated failure"):
            execute_lake_schema_migration(
                tmp_path, min_free_bytes=1024, fault_injector=_fail_doctor
            )
    finally:
        reader_conn.close()

    verify = sqlite3.connect(catalog_db)
    try:
        probe = verify.execute(
            "SELECT COUNT(*) FROM ingestion_run WHERE source = 'wal_probe'"
        ).fetchone()
        assert probe is not None
        assert probe[0] == 1
    finally:
        verify.close()


def test_preexisting_canonical_target_fails_closed_without_overwrite(
    tmp_path: Path,
) -> None:
    """Mixed legacy + existing canonical target fails closed without deleting it."""
    _seed_legacy_lake(tmp_path)
    existing_target = tmp_path / "lake" / "eq" / "bar_daily" / "2026.parquet"
    existing_target.parent.mkdir(parents=True, exist_ok=True)
    existing_target.write_bytes(b"preexisting-canonical")

    with pytest.raises(LakeSchemaMigrationError, match="pre-existing canonical"):
        execute_lake_schema_migration(tmp_path, min_free_bytes=1024)

    assert existing_target.read_bytes() == b"preexisting-canonical"


def test_empty_initialized_catalog_is_idempotent_noop(tmp_path: Path) -> None:
    """Initialized empty catalog with zero legacy files returns NOOP."""
    LakeCatalogStore(tmp_path)
    report = execute_lake_schema_migration(tmp_path, min_free_bytes=1024)
    assert report.status == "NOOP_ALREADY_MIGRATED"
    serialized = report.to_dict()
    assert serialized["status"] == "NOOP_ALREADY_MIGRATED"

    # Low free disk space preflight fails closed with LakeSchemaMigrationSpaceError
    from ditto_data.ingestion.schema_migration import (
        LakeSchemaMigrationSpaceError,
    )

    with pytest.raises(LakeSchemaMigrationSpaceError, match="Insufficient free disk"):
        dry_run_lake_schema_migration(tmp_path, min_free_bytes=10**18)


def test_pre_g5a_v1_catalog_detected_and_migrated_cleanly(tmp_path: Path) -> None:
    """Pre-G5A v1 lake_catalog.sqlite is detected in dry-run and upgraded on execute."""
    from ditto_data.catalog.lake_catalog_store import lake_catalog_migrations
    from ditto_platform.foundation.db.sqlite_migrator import run_sqlite_migrations

    _seed_legacy_lake(tmp_path)
    catalog_db = tmp_path / "catalog" / "lake_catalog.sqlite"
    catalog_db.unlink()
    for sidecar in ("-wal", "-shm"):
        catalog_db.with_name(f"{catalog_db.name}{sidecar}").unlink(missing_ok=True)

    # Rebuild catalog DB strictly at v1 (plural table names) with legacy keys.
    conn = sqlite3.connect(catalog_db)
    try:
        run_sqlite_migrations(conn, lake_catalog_migrations()[:1])
        conn.execute(
            """
            INSERT INTO lake_generations (
                dataset_key, partition_key, row_count, checksum_sha256,
                source, committed_at
            ) VALUES (
                'equity_daily', '2026', 2, 'legacy_sha',
                'tushare', '2026-03-11T00:00:00Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO dataset_watermarks (
                dataset_key, wave, latest_business_date, row_count,
                lake_generation_id, status, source, degraded_reason,
                optional_skip, updated_at
            ) VALUES (
                'equity_daily', 'wave1', '2026-03-11', 2, 1,
                'ready', 'tushare', NULL, 0, '2026-03-11T00:00:00Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO ingestion_runs (
                run_id, wave, dataset_key, target_date, status, source,
                rows_fetched, rows_written, duration_ms, error_message,
                started_at, finished_at
            ) VALUES (
                'run-v1', 'wave1', 'equity_daily', '2026-03-11', 'success',
                'tushare', 2, 2, 10.0, NULL,
                '2026-03-11T00:00:00Z', '2026-03-11T00:00:01Z'
            )
            """
        )
        conn.execute(
            """
            INSERT INTO dq_anomalies (
                dataset_key, trade_date, instrument_id, ts_code,
                severity, rule_code, reason, disposition, detected_at
            ) VALUES (
                'equity_daily', '2026-03-11', 1, '600519.SH',
                'L3_DEGRADE_WITH_BADGE', 'V1_RULE', 'legacy', 'open',
                '2026-03-11T00:00:00Z'
            )
            """
        )
        conn.commit()
    finally:
        conn.close()

    # Dry-run detects v1 catalog legacy keys even without rewriting the DB.
    dry = dry_run_lake_schema_migration(tmp_path, min_free_bytes=1024)
    assert dry.status == "DRY_RUN"

    # Full execution upgrades v1 -> v2 catalog and rewrites all dataset keys cleanly.
    res = execute_lake_schema_migration(tmp_path, min_free_bytes=1024)
    assert res.status == "MIGRATED"
    assert res.doctor_ok is True

    store = LakeCatalogStore(tmp_path)
    assert store.user_version() == 2
    assert store.get_watermark("eq_bar_daily") is not None
    assert store.get_watermark("equity_daily") is None
    anomalies = store.list_dq_anomalies(dataset_key="eq_bar_daily")
    assert len(anomalies) == 1
    assert anomalies[0].rule_code == "V1_RULE"
