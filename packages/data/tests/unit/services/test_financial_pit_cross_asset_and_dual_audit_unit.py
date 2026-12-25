"""Data-layer PIT, cross-asset, dual-source audit & lake read/write perf tests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import PaginationCorruptionError
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _query_range_with_bisection,
)
from ditto_data.ingestion.fetchers.cn_macro import (
    CN_MACRO_INDICATOR_METADATA,
    fetch_cn_macro_series_range,
)
from ditto_data.ingestion.fetchers.corporate_events import (
    fetch_corp_equity_pledge_weekly_dates,
)
from ditto_data.ingestion.fetchers.equities import fetch_equity_daily_dates
from ditto_data.ingestion.fetchers.equities_smart import fetch_eq_margin_daily_dates
from ditto_data.ingestion.fetchers.etfs import build_etf_adj_refetcher
from ditto_data.ingestion.fetchers.financials import fetch_equity_earnings_events_range
from ditto_data.ingestion.fetchers.financials_incremental import (
    fetch_equity_financial_raw_recent_periods,
    fetch_equity_financial_raw_window,
)
from ditto_data.ingestion.fetchers.indices_futures import (
    CORE_GLOBAL_INDICES,
    fetch_index_daily_range,
    fetch_index_valuation_range,
    fetch_index_weights_range,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.financial_ttm import build_financial_ttm
from ditto_data.lake.layout import get_lake_dataset_spec
from ditto_data.lake.price_limits import DelistingContext, resolve_stock_limit_rule
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter, LakeWriteOptions
from ditto_data.quality.dual_source_audit import (
    audit_adj_factor_residuals_with_eltdx,
)
from ditto_data.quality.eltdx_market_sample_audit import (
    audit_market_sample_with_eltdx,
)
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_runtime import (
    CANONICAL_BOOTSTRAP_DATASETS,
    _borrow_tushare_client,
    build_etf_adj_refetcher_for_settings,
    build_lake_monthly_handlers,
    build_lake_runtime,
    build_lake_wave4_handlers,
    build_lake_weekly_handlers,
    build_weekly_dual_source_auditor,
    refresh_trading_calendar,
    shared_tushare_wave_client,
)
from ditto_data.sources.eltdx.adapter import (
    EldtxDailyBar,
    EldtxIntradayAdapter,
    EldtxXdxrRecord,
)
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.transport.pagination import (
    NO_OFFSET_ENDPOINTS,
    supports_offset_pagination,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow
from eltdx.models import KlineBar


class _StubClient:
    """Deterministic in-memory stub mimicking TushareClient.query."""

    def __init__(self, handler: Callable[[str, dict[str, Any]], pl.DataFrame]) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def query(
        self,
        api_name: str,
        fields: str | None = None,
        **params: Any,
    ) -> pl.DataFrame:
        rec = dict(params)
        if fields is not None:
            rec["fields"] = fields
        self.calls.append((api_name, rec))
        return self._handler(api_name, rec)


def _seed_stores_and_calendar(
    tmp_path: Path,
) -> tuple[ReferenceStore, LakeCatalogStore, Path]:
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="MAIN",
                list_date=date(1991, 4, 3),
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="MAIN",
                list_date=date(2001, 8, 27),
            ),
            InstrumentMasterRow(
                instrument_id=101,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                list_date=date(2012, 5, 28),
            ),
        ]
    )
    cal = [
        (date(2025, 1, 2), True),
        (date(2025, 1, 3), True),
        (date(2025, 1, 6), True),
        (date(2025, 4, 28), True),
        (date(2025, 4, 29), True),
        (date(2025, 4, 30), True),
        (date(2025, 5, 6), True),
        (date(2026, 4, 20), True),
        (date(2026, 4, 21), True),
        (date(2026, 4, 22), True),
        (date(2026, 4, 23), True),
        (date(2026, 4, 24), True),
        (date(2026, 4, 27), True),
    ]
    ref_store.upsert_trading_calendar("SSE", cal)
    return ref_store, cat_store, bundle.lake_root


# ---------------------------------------------------------------------------
# T3.1: Financial PIT, 5-col PK, Coalesce, Causal TTM Math & Audit/Disclosure
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.pit
def test_financial_raw_preserves_report_types_coalesces_nulls_and_monthly_rescan(
    tmp_path: Path,
) -> None:
    """5-col PK keeps report_type 1/4/5, coalesces NULL restatements, keeps uf=0."""
    ref_store, cat_store, lake_root = _seed_stores_and_calendar(tmp_path)
    writer, reader = (
        LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store),
        LakePartitionReader(lake_root=lake_root),
    )

    # Initial Wave 2 disclosure with update_flag=0 (100% retained).
    initial_df = pl.DataFrame(
        {
            "instrument_id": [1],
            "statement_type": ["income"],
            "period_end_date": [date(2025, 3, 31)],
            "ann_date": [date(2025, 4, 25)],
            "first_ann_date": [date(2025, 4, 25)],
            "available_date": [date(2025, 4, 28)],
            "report_type": [1],
            "update_flag": [0],
            "total_revenue": [1_000.0],
            "operating_profit": [300.0],
            "net_profit_parent": [200.0],
            "basic_eps": [0.20],
            "total_assets": [None],
            "total_liabilities": [None],
            "parent_equity": [None],
            "operating_cash_flow": [None],
        }
    )
    writer.write_partition("fin_statement_vintages", initial_df, partition_key="2025")

    # Late restatement (update_flag=1, ann_date > f_ann_date) with single-column
    # edit (n_income=210, total_revenue=None) + report_type=4 adjustment row.
    def _window_handler(api: str, params: dict[str, Any]) -> pl.DataFrame:
        rt = params.get("report_type")
        if api == "income_vip" and rt == "1":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20250428"],
                    "f_ann_date": ["20250425"],
                    "end_date": ["20250331"],
                    "report_type": [1],
                    "update_flag": [1],
                    "total_revenue": [None],
                    "operate_profit": [None],
                    "n_income_attr_p": [210.0],
                    "basic_eps": [0.21],
                }
            )
        if api == "income_vip" and rt == "4":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20250428"],
                    "f_ann_date": ["20250428"],
                    "end_date": ["20250331"],
                    "report_type": [4],
                    "update_flag": [0],
                    "total_revenue": [980.0],
                    "operate_profit": [290.0],
                    "n_income_attr_p": [195.0],
                    "basic_eps": [0.195],
                }
            )
        return pl.DataFrame()

    out = fetch_equity_financial_raw_window(
        client=cast(TushareClient, _StubClient(_window_handler)),
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2025, 4, 25),
        end_date=date(2025, 4, 30),
        lake_reader=reader,
    )
    by_rt = {int(r["report_type"]): r for r in out.to_dicts()}
    assert set(by_rt) == {1, 4}
    # Restatement kept net_profit_parent=210 AND backfilled NULL total_revenue=1000!
    assert by_rt[1]["first_ann_date"] == date(2025, 4, 28)
    assert by_rt[1]["net_profit_parent"] == pytest.approx(210.0)
    assert by_rt[1]["total_revenue"] == pytest.approx(1_000.0)
    assert by_rt[1]["operating_profit"] == pytest.approx(300.0)
    # update_flag=0 on report_type=4 preserved 100%.
    assert by_rt[4]["update_flag"] == 0
    assert by_rt[4]["total_revenue"] == pytest.approx(980.0)

    anomalies = cat_store.list_dq_anomalies(
        dataset_key="fin_statement_vintages", limit=20
    )
    assert any(a.rule_code == "FINANCIAL_NULL_ERASE_BACKFILLED" for a in anomalies)

    # Monthly 8-period rescan queries 8 periods * 3 report types * 3 statements.
    monthly_stub = _StubClient(lambda _api, _p: pl.DataFrame())
    fetch_equity_financial_raw_recent_periods(
        client=cast(TushareClient, monthly_stub),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2025, 5, 6),
        lake_reader=reader,
    )
    seen_periods = {
        p["period"]
        for api, p in monthly_stub.calls
        if api == "income_vip" and "period" in p
    }
    assert len(seen_periods) == 8


@pytest.mark.unit
@pytest.mark.pit
def test_ttm_math_q_dtprofit_yoy_split_eps_strict_4q_and_fina_clamping() -> None:
    """Verify causal q_dtprofit YoY, split-safe eps_ttm, strict 4Q ROE/ROA, clamping."""
    # 5 consecutive quarters (2024Q1..2025Q1) with a 10-for-10 share split in 2025Q1.
    q_ends = [
        date(2024, 3, 31),
        date(2024, 6, 30),
        date(2024, 9, 30),
        date(2024, 12, 31),
        date(2025, 3, 31),
    ]
    q_anns = [
        date(2024, 4, 25),
        date(2024, 8, 25),
        date(2024, 10, 25),
        date(2025, 3, 25),
        date(2025, 4, 25),
    ]
    # Cumulative YTD net profit: Q1=100, Q2=200, Q3=300, Q4=400, next Q1=120 -> TTM=420
    ytd_rev = [500.0, 1000.0, 1500.0, 2000.0, 600.0]
    ytd_np = [100.0, 200.0, 300.0, 400.0, 120.0]
    # Unadjusted basic_eps would falsely sum across a 10-for-10 split;
    # total_share doubles 100 -> 200 in 2025Q1 -> eps_ttm = 420/200 = 2.1!
    shares = [100.0, 100.0, 100.0, 100.0, 200.0]
    equities = [1000.0, 1000.0, 1000.0, 1000.0, 1200.0]
    assets = [2000.0, 2000.0, 2000.0, 2000.0, 2400.0]

    raw_rows: list[dict[str, Any]] = []
    for end_d, ann_d, rev, np_val, sh, eq_v, as_v in zip(
        q_ends, q_anns, ytd_rev, ytd_np, shares, equities, assets, strict=True
    ):
        raw_rows.append(
            {
                "instrument_id": 1,
                "ticker": "000001.SZ",
                "statement_type": "income",
                "period_end_date": end_d,
                "ann_date": ann_d,
                "first_ann_date": ann_d,
                "report_type": 1,
                "update_flag": 0,
                "total_revenue": rev,
                "net_profit_parent": np_val,
                "basic_eps": np_val / sh,
            }
        )
        raw_rows.append(
            {
                "instrument_id": 1,
                "ticker": "000001.SZ",
                "statement_type": "balance",
                "period_end_date": end_d,
                "ann_date": ann_d,
                "first_ann_date": ann_d,
                "report_type": 1,
                "update_flag": 0,
                "total_assets": as_v,
                "parent_equity": eq_v,
                "total_shares": sh,
            }
        )
        raw_rows.append(
            {
                "instrument_id": 1,
                "ticker": "000001.SZ",
                "statement_type": "cashflow",
                "period_end_date": end_d,
                "ann_date": ann_d,
                "first_ann_date": ann_d,
                "report_type": 1,
                "update_flag": 0,
                "operating_cash_flow": np_val * 0.9,
            }
        )
    raw_df = pl.DataFrame(raw_rows)

    # fina_indicator has q_dtprofit (2024Q1=80, 2025Q1=100 -> YoY=+25%) AND an
    # anomalously EARLY ann_date (2025-04-20 < statement ann_date 2025-04-25) which
    # MUST be clamped to >= 2025-04-25!
    fina_df = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "ts_code": ["000001.SZ", "000001.SZ"],
            "end_date": [date(2024, 3, 31), date(2025, 3, 31)],
            "ann_date": [date(2024, 4, 25), date(2025, 4, 20)],
            "update_flag": [0, 0],
            "q_dtprofit": [80.0, 100.0],
            "roe": [0.99, 0.99],  # YTD fallback must NOT leak into roe_ttm!
            "roa": [0.88, 0.88],
        }
    )

    ttm = build_financial_ttm(raw_df, fina_indicator=fina_df).frame
    by_end = {row["period_end_date"]: row for row in ttm.to_dicts()}

    # Before 4Q exist (2024Q1..Q3): roe_ttm & roa_ttm are None (no YTD fallback).
    assert by_end[date(2024, 3, 31)]["roe_ttm"] is None
    assert by_end[date(2024, 3, 31)]["roa_ttm"] is None
    assert by_end[date(2024, 9, 30)]["roe_ttm"] is None

    # 2025Q1: split-safe eps_ttm = 420/200 = 2.1, mean_eq_4q = 1050.
    q1_25 = by_end[date(2025, 3, 31)]
    assert q1_25["net_profit_ttm"] == pytest.approx(420.0)
    assert q1_25["eps_ttm"] == pytest.approx(420.0 / 200.0)
    assert q1_25["roe_ttm"] == pytest.approx(420.0 / 1050.0)
    assert q1_25["roa_ttm"] == pytest.approx(420.0 / 2100.0)
    assert q1_25["deducted_net_profit_yoy_q"] == pytest.approx((100.0 - 80.0) / 80.0)
    # fina_indicator early ann_date (2025-04-20) clamped to 2025-04-25.
    assert q1_25["first_ann_date"] == date(2025, 4, 25)
    assert all(r["first_ann_date"] != date(2025, 4, 20) for r in ttm.to_dicts())


@pytest.mark.unit
def test_earnings_events_hidden_cols_audit_and_disclosure_date_5col_pk(
    tmp_path: Path,
) -> None:
    """forecast/express/fina_audit/disclosure_date map cleanly onto 5-col PK."""
    ref_store, cat_store, _ = _seed_stores_and_calendar(tmp_path)

    def _handler(api: str, _params: dict[str, Any]) -> pl.DataFrame:
        if api == "forecast_vip":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ", "000001.SZ"],
                    "ann_date": ["20250410", "20250410"],
                    "end_date": ["20250331", "20250331"],
                    "type": ["预增", "预增"],
                    "p_change_min": [20.0, 25.0],
                    "p_change_max": [30.0, 35.0],
                    "net_profit_min": [100.0, 105.0],
                    "net_profit_max": [120.0, 125.0],
                    "last_parent_net": [80.0, 80.0],
                    "first_ann_date": ["20250410", "20250410"],
                    "summary": ["首版", "修正版"],
                    "update_flag": [0, 1],
                }
            )
        if api == "express_vip":
            return pl.DataFrame(
                {
                    "ts_code": ["600519.SH"],
                    "ann_date": ["20250412"],
                    "end_date": ["20250331"],
                    "revenue": [5000.0],
                    "n_income": [2000.0],
                    "n_income_attr_p": [1950.0],
                    "is_audit": [0],
                }
            )
        if api == "fina_audit_vip":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20250425"],
                    "end_date": ["20241231"],
                    "audit_result": ["保留意见"],
                    "audit_fees": [1200000.0],
                    "audit_agency": ["某会计师事务所"],
                }
            )
        if api == "disclosure_date":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20250401"],
                    "end_date": ["20241231"],
                    "pre_date": ["20250415"],
                    "actual_date": [None],
                    "modify_date": ["20250428"],
                }
            )
        return pl.DataFrame()

    df = fetch_equity_earnings_events_range(
        client=cast(TushareClient, _StubClient(_handler)),
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2025, 4, 1),
        end_date=date(2025, 4, 30),
    )
    events = set(df["event_type"].to_list())
    assert events == {"forecast", "express", "audit", "disclosure"}
    # Both forecast update_flag=0 and update_flag=1 preserved by 5-col PK!
    fc = df.filter(pl.col("event_type") == "forecast")
    assert sorted(fc["update_flag"].to_list()) == [0, 1]
    assert fc["forecast_type"].to_list() == ["预增", "预增"]
    # Audit & disclosure fields preserved.
    audit_row = df.filter(pl.col("event_type") == "audit").to_dicts()[0]
    assert audit_row["audit_result"] == "保留意见"
    disc_row = df.filter(pl.col("event_type") == "disclosure").to_dicts()[0]
    assert disc_row["pre_date"] == date(2025, 4, 15)
    assert disc_row["modify_date"] == "20250428"


# ---------------------------------------------------------------------------
# T3.2 & T3.3: Global 20, SW2021 Single-Fetch, Macro Schedule, Pagination & DQ
# ---------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.pit
def test_global_20_no_hscei_and_sw_single_fetch_yearly_valuation(
    tmp_path: Path,
) -> None:
    """20 global indices (no HSCEI), single sw_daily fetch, yearly index_valuation."""
    assert len(CORE_GLOBAL_INDICES) == 20
    assert "HSCEI" not in CORE_GLOBAL_INDICES
    assert get_lake_dataset_spec("idx_valuation_daily").partitioned_by_year is True

    ref_store, cat_store, lake_root = _seed_stores_and_calendar(tmp_path)
    writer, reader = (
        LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store),
        LakePartitionReader(lake_root=lake_root),
    )
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )

    sw_calls = 0

    classify_map = {
        "L1": pl.DataFrame({"index_code": ["801010.SI"], "level": ["L1"]}),
        "L2": pl.DataFrame({"index_code": ["801012.SI"], "level": ["L2"]}),
    }
    sw_frame = pl.DataFrame(
        {
            "ts_code": ["801010.SI", "801012.SI"],
            "trade_date": ["20260420", "20260420"],
            "open": [3000.0, 1500.0],
            "high": [3050.0, 1520.0],
            "low": [2980.0, 1490.0],
            "close": [3020.0, 1510.0],
            "vol": [10000.0, 5000.0],
            "amount": [50000.0, 20000.0],
            "pct_change": [0.67, 0.50],
            "pe": [15.0, 18.0],
            "pb": [2.1, 2.5],
            "float_mv": [10000.0, 4000.0],
            "total_mv": [15000.0, 6000.0],
        }
    )
    spx_frame = pl.DataFrame(
        {
            "ts_code": ["SPX"],
            "trade_date": ["20260420"],
            "open": [5500.0],
            "high": [5550.0],
            "low": [5480.0],
            "close": [5540.0],
            "pre_close": [5500.0],
            "pct_chg": [0.73],
            "vol": [1e6],
            "amount": [1e9],
        }
    )
    kcb_frame = pl.DataFrame(
        {
            "ts_code": ["000688.SH"],
            "trade_date": ["20260420"],
            "total_mv": [5e12],
            "float_mv": [3e12],
            "pe": [35.0],
            "pe_ttm": [36.0],
            "pb": [3.2],
            "turnover_rate": [1.5],
            "turnover_rate_f": [2.2],
        }
    )

    def _handler(api: str, params: dict[str, Any]) -> pl.DataFrame:
        nonlocal sw_calls
        out = pl.DataFrame()
        if api == "index_classify":
            out = classify_map.get(str(params.get("level")), pl.DataFrame())
        elif api == "sw_daily":
            sw_calls += 1
            out = sw_frame
        elif api == "index_global" and params.get("ts_code") == "SPX":
            out = spx_frame
        elif api == "index_dailybasic" and params.get("ts_code") == "000688.SH":
            out = kcb_frame
        return out

    # Use a real TushareClient subclass so WeakKeyDictionary cache activates.
    class _CacheableClient(TushareClient):
        def __init__(self) -> None:
            pass

        def query(
            self,
            api_name: str,
            fields: str | None = None,
            **params: Any,
        ) -> pl.DataFrame:
            return _handler(api_name, dict(params))

        def query_each(
            self,
            items: Any,
            query_one: Callable[[Any, Any], pl.DataFrame],
        ) -> list[pl.DataFrame]:
            return [query_one(self, item) for item in items]

    from ditto_data.ingestion.fetchers.indices_futures import fetch_index_global_range

    client = _CacheableClient()
    idx_df = fetch_index_daily_range(
        client=client,
        start_date=date(2026, 4, 20),
        end_date=date(2026, 4, 20),
        include_sw_daily=True,
        reference_store=ref_store,
    )
    global_df = fetch_index_global_range(
        client=client,
        start_date=date(2026, 4, 20),
        end_date=date(2026, 4, 20),
        reference_store=ref_store,
    )
    val_df = fetch_index_valuation_range(
        client=client,
        start_date=date(2026, 4, 20),
        end_date=date(2026, 4, 20),
        include_sw_daily=True,
        reference_store=ref_store,
    )
    # sw_daily was fetched ONCE and reused for BOTH idx_bar_daily & idx_valuation_daily!
    assert sw_calls == 1
    sw_l1_id = ref_store.resolve_instrument_id("801010.SI")
    kcb_id = ref_store.resolve_instrument_id("000688.SH")
    spx_id = ref_store.resolve_instrument_id("SPX")
    assert sw_l1_id in idx_df["instrument_id"].to_list()
    assert spx_id in global_df["instrument_id"].to_list()
    assert kcb_id in val_df["instrument_id"].to_list()
    assert sw_l1_id in val_df["instrument_id"].to_list()
    kcb_row = val_df.filter(pl.col("instrument_id") == kcb_id).to_dicts()[0]
    assert kcb_row["free_float_turnover_rate"] == pytest.approx(0.022)

    writer.write_dataset_frame("idx_bar_daily", idx_df)
    writer.write_dataset_frame("idx_global_bar_daily", global_df)
    writer.write_dataset_frame("idx_valuation_daily", val_df)
    assert (lake_root / "idx" / "valuation_daily" / "2026.parquet").is_file()

    # PIT: CN/SW idx_bar_daily at POST_CLOSE(4/20); GLOBAL SPX at PRE_OPEN(4/21).
    pc_20 = query.query("idx_bar_daily", clock=QueryClock.post_close(date(2026, 4, 20)))
    assert sw_l1_id in pc_20["instrument_id"].to_list()
    assert query.query(
        "idx_global_bar_daily", clock=QueryClock.post_close(date(2026, 4, 20))
    ).is_empty()
    po_21 = query.query(
        "idx_global_bar_daily", clock=QueryClock.pre_open(date(2026, 4, 21))
    )
    assert spx_id in po_21["instrument_id"].to_list()


@pytest.mark.unit
@pytest.mark.pit
def test_cn_macro_unit_cn_schedule_m1_sf_gdp_and_margin(tmp_path: Path) -> None:
    """Verify unit column, cn_schedule Spring-Festival date, CN_M1/M2/TSF/GDP/margin."""
    assert CN_MACRO_INDICATOR_METADATA["CN_M1"].regime_break_date == date(2025, 1, 1)

    cn_m_calls = 0

    def _handler(api: str, _params: dict[str, Any]) -> pl.DataFrame:
        nonlocal cn_m_calls
        if api == "cn_schedule":
            return pl.DataFrame(
                {
                    "indicator": ["M2", "CPI"],
                    "period_end": ["20250131", "20250131"],
                    "publish_date": ["20250214", "20250209"],
                }
            )
        if api == "cn_m":
            cn_m_calls += 1
            return pl.DataFrame({"month": ["202501"], "m1_yoy": [0.4], "m2_yoy": [7.0]})
        if api == "sf_month":
            return pl.DataFrame(
                {
                    "month": ["202501"],
                    "inc_month": [70600.0],
                    "stk_endval": [415.2],
                    "stk_yoy": [8.0],
                }
            )
        if api == "cn_gdp":
            return pl.DataFrame({"quarter": ["2024Q4"], "gdp_yoy": [5.4]})
        if api == "margin":
            return pl.DataFrame(
                {
                    "trade_date": ["20250103", "20250103"],
                    "exchange_id": ["SSE", "SZSE"],
                    "rzrqye": [9.0e11, 8.5e11],
                }
            )
        return pl.DataFrame()

    df = fetch_cn_macro_series_range(
        client=cast(TushareClient, _StubClient(_handler)),
        start_date=date(2025, 1, 1),
        end_date=date(2025, 1, 31),
    )
    assert cn_m_calls == 1
    by_code = {r["indicator_code"]: r for r in df.to_dicts()}
    assert {
        "CN_M1",
        "CN_M2",
        "CN_TSF_INC",
        "CN_TSF_STK",
        "CN_TSF_YOY",
        "CN_GDP_YOY",
        "CN_MARGIN_BALANCE",
    }.issubset(by_code)
    assert by_code["CN_M2"]["ann_date"] == date(2025, 2, 14)
    assert by_code["CN_M2"]["available_date"] == date(2025, 2, 17)
    assert by_code["CN_M1"]["unit"] == "decimal_rate"
    assert by_code["CN_TSF_INC"]["unit"] == "currency_cny"
    assert by_code["CN_MARGIN_BALANCE"]["value"] == pytest.approx(1.75e12)
    assert by_code["CN_MARGIN_BALANCE"]["ann_date"] == date(2025, 1, 3)
    assert by_code["CN_MARGIN_BALANCE"]["available_date"] == date(2025, 1, 6)


@pytest.mark.unit
def test_pagination_decoupling_probe_and_weight_sum_dq(
    tmp_path: Path,
) -> None:
    """Verify decoupled pagination, probe_offset_echo, and weight-sum DQ."""
    ref_store, cat_store, _ = _seed_stores_and_calendar(tmp_path)

    # 1. share_float stays in NO_OFFSET_ENDPOINTS; index_weight uses offset pagination.
    assert "share_float" in NO_OFFSET_ENDPOINTS
    assert supports_offset_pagination("share_float") is False
    assert supports_offset_pagination("index_weight") is True
    from ditto_data.ingestion.descriptors import DEFAULT_DESCRIPTOR_REGISTRY

    assert len(CANONICAL_BOOTSTRAP_DATASETS) == 39
    assert len(DEFAULT_DESCRIPTOR_REGISTRY.bootstrap_dataset_keys()) == 37

    # 2. Real TushareClient skips outer bisection for offset-paginated index_weight
    #    (1 call per index over 365-day span instead of 10+ bisected calls).
    calls_made = 0

    class _OffsetClient(TushareClient):
        def __init__(self) -> None:
            pass

        def query(
            self,
            api_name: str,
            fields: str | None = None,
            **params: Any,
        ) -> pl.DataFrame:
            nonlocal calls_made
            calls_made += 1
            if api_name == "index_weight" and params.get("index_code") == "000300.SH":
                return pl.DataFrame(
                    {
                        "index_code": ["000300.SH", "000300.SH"],
                        "con_code": ["000001.SZ", "600519.SH"],
                        "trade_date": ["20250428", "20250428"],
                        "weight": [40.0, 60.0],
                    }
                )
            return pl.DataFrame()

    wt_df = fetch_index_weights_range(
        client=_OffsetClient(),
        reference_store=ref_store,
        catalog_store=cat_store,
        start_date=date(2025, 1, 1),
        end_date=date(2025, 12, 31),
        index_codes=("000300.SH",),
    )
    assert calls_made == 1
    assert wt_df.height == 2

    # 3. probe_offset_echo detects silent offset-echo vs healthy offset pagination.
    class _EchoProbeClient(TushareClient):
        def __init__(self, echo: bool) -> None:
            self._echo = echo

        def _query(
            self,
            api_name: str,
            fields: str | None = None,
            **params: Any,
        ) -> dict[str, Any]:
            if self._echo or params.get("offset", 0) == 0:
                return {"fields": ["ts_code", "val"], "items": [["000001.SZ", 1]]}
            return {"fields": ["ts_code", "val"], "items": [["600519.SH", 2]]}

    assert (
        _EchoProbeClient(echo=False).probe_offset_echo("index_weight", "ts_code,val")
        is False
    )
    assert (
        _EchoProbeClient(echo=True).probe_offset_echo("index_weight", "ts_code,val")
        is True
    )

    # 4. idx_constituent_weight_monthly weight-sum DQ flags out-of-[0.95, 1.05] sums.
    gate = LakeDQGateService(catalog_store=cat_store)
    bad_wt = wt_df.with_columns(pl.lit(0.10).alias("weight"))
    bad_outcome = gate.evaluate(
        "idx_constituent_weight_monthly", bad_wt, target_date=date(2025, 4, 28)
    )
    assert bad_outcome.status == "degraded"
    assert any(
        a.rule_code == "INDEX_WEIGHT_SUM_OUT_OF_RANGE"
        for a in cat_store.list_dq_anomalies(
            dataset_key="idx_constituent_weight_monthly", limit=10
        )
    )


@pytest.mark.unit
def test_delisting_consolidation_english_cols_calendar_and_suspend_timing(
    tmp_path: Path,
) -> None:
    """Verify 15d delisting rule, English pledge cols, calendar refresh, suspend."""
    ref_store, cat_store, _ = _seed_stores_and_calendar(tmp_path)

    # 5. 15-trading-day delisting consolidation period detection.
    #    Day 1 of consolidation is "unrestricted"; days 2..15 are "delisting_period".
    delist_d = date(2026, 4, 27)
    trading_15 = [
        date(2026, 4, d)
        for d in (1, 2, 3, 7, 8, 9, 10, 13, 14, 15, 16, 17, 20, 21, 22, 23, 24, 27)
    ]
    ref_store.upsert_trading_calendar("SSE", [(d, True) for d in trading_15])
    # delist_date = 2026-04-27 -> consolidation window covers 15 sessions ending 4/24
    # (starting at index -16 = 2026-04-03 as day 1, 2026-04-07..4/24 as days 2..15).
    delist_ctx = DelistingContext(delist_date=delist_d, open_dates_sorted=trading_15)
    day1_rule, _day1_pct = resolve_stock_limit_rule(
        board="main",
        trade_date=date(2026, 4, 3),
        list_date=date(2000, 1, 1),
        is_st=True,
        trading_days_since_list=5000,
        delisting=delist_ctx,
    )
    day2_rule, _day2_pct = resolve_stock_limit_rule(
        board="main",
        trade_date=date(2026, 4, 7),
        list_date=date(2000, 1, 1),
        is_st=True,
        trading_days_since_list=5001,
        delisting=delist_ctx,
    )
    assert day1_rule == "unrestricted"
    assert day2_rule == "delisting_period"

    # 6. smart_pledge_margin standard English columns & suspend_timing preservation.
    def _pm_handler(api: str, _p: dict[str, Any]) -> pl.DataFrame:
        if api == "margin_detail":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20260424"],
                    "rzye": [1e8],
                    "rqye": [2e7],
                    "rzmre": [1e7],
                    "rzche": [9e6],
                    "rqmcl": [1000.0],
                    "rqyl": [5000.0],
                    "rzrqye": [1.2e8],
                }
            )
        if api == "pledge_stat":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "end_date": ["20260424"],
                    "pledge_count": [12],
                    "unrest_pledge": [500.0],
                    "rest_pledge": [200.0],
                    "pledge_ratio": [15.5],
                }
            )
        return pl.DataFrame()

    margin_df = fetch_eq_margin_daily_dates(
        client=cast(TushareClient, _StubClient(_pm_handler)),
        reference_store=ref_store,
        trade_dates=(date(2026, 4, 24),),
    )
    margin_row = margin_df.to_dicts()[0]
    assert margin_row["margin_repay_amount"] == pytest.approx(9e6)
    assert margin_row["short_sell_balance_shares"] == pytest.approx(5000.0)
    assert margin_row["total_margin_short_balance"] == pytest.approx(1.2e8)
    pledge_df = fetch_corp_equity_pledge_weekly_dates(
        client=cast(TushareClient, _StubClient(_pm_handler)),
        reference_store=ref_store,
        trade_dates=(date(2026, 4, 24),),
    )
    pledge_row = pledge_df.to_dicts()[0]
    assert pledge_row["pledge_count"] == 12
    assert pledge_row["unrestricted_pledged_shares"] == pytest.approx(5_000_000.0)
    assert pledge_row["restricted_pledged_shares"] == pytest.approx(2_000_000.0)

    # 7. Monthly trading calendar refresh helper.
    def _cal_handler(api: str, _p: dict[str, Any]) -> pl.DataFrame:
        if api == "trade_cal":
            return pl.DataFrame({"cal_date": ["20270104"], "is_open": [1]})
        return pl.DataFrame()

    class _CtxStubClient(_StubClient):
        def __enter__(self) -> _CtxStubClient:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "ditto_data.services.lake_runtime._make_tushare_client",
            lambda _s: _CtxStubClient(_cal_handler),
        )
        inserted = refresh_trading_calendar(
            reference_store=ref_store,
            source_settings=DataSourceSettings(tushare_token="tok"),
            target_date=date(2026, 4, 20),
        )
    assert inserted >= 1
    assert ref_store.is_trading_day(date(2027, 1, 4)) is True

    # 8. suspend_timing preserved on equity_daily.
    def _eq_handler(api: str, _p: dict[str, Any]) -> pl.DataFrame:
        if api == "daily":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20250428"],
                    "open": [10.0],
                    "high": [10.5],
                    "low": [9.9],
                    "close": [10.2],
                    "pre_close": [10.0],
                    "vol": [1000.0],
                    "amount": [10200.0],
                }
            )
        if api == "adj_factor":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20250428"],
                    "adj_factor": [1.0],
                }
            )
        if api == "suspend_d":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20250428"],
                    "suspend_type": ["S"],
                    "suspend_timing": ["09:30-10:30"],
                }
            )
        return pl.DataFrame()

    eq_df = fetch_equity_daily_dates(
        client=cast(TushareClient, _StubClient(_eq_handler)),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=(date(2025, 4, 28),),
    )
    assert eq_df["is_suspended"].to_list() == [True]
    assert eq_df["suspend_timing"].to_list() == ["09:30-10:30"]


# ---------------------------------------------------------------------------
# T3.4: Dual-Source Audit, Writer Short-Circuit & 16-Year Dual-Tier Read Engine
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_eltdx_xdxr_residual_audit_and_market_sample_audit(tmp_path: Path) -> None:
    """Classify rights/ETF-split via eltdx xdxr, refetch unexplained, audit quotes."""
    ref_store, cat_store, lake_root = _seed_stores_and_calendar(tmp_path)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    reader = LakePartitionReader(lake_root=lake_root)

    # Stock 1: rights issue jump (1.0 -> 1.15); Stock 2: unexplained jump (1.0 -> 1.50).
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1, 1, 2, 2],
                "trade_date": [
                    date(2026, 4, 20),
                    date(2026, 4, 21),
                    date(2026, 4, 20),
                    date(2026, 4, 21),
                ],
                "open": [10.0, 10.0, 100.0, 100.0],
                "high": [10.2, 10.2, 102.0, 102.0],
                "low": [9.8, 9.8, 99.0, 99.0],
                "close": [10.0, 10.1, 100.0, 101.0],
                "pre_close": [9.9, 10.0, 99.0, 100.0],
                "volume": [100_000.0, 120_000.0, 50_000.0, 60_000.0],
                "amount": [1e6, 1.2e6, 5e6, 6e6],
                "adj_factor": [1.0, 1.15, 1.0, 1.50],
                "adj_status": ["OK"] * 4,
                "up_limit": [11.0, 11.0, 110.0, 110.0],
                "down_limit": [9.0, 9.0, 90.0, 90.0],
                "limit_rule": ["main_10pct"] * 4,
                "is_suspended": [False] * 4,
            }
        ),
        partition_key="2026",
    )
    # ETF 101: ETF split jump (1.0 -> 2.0) classified via xdxr cat 11.
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [101, 101],
                "trade_date": [date(2026, 4, 20), date(2026, 4, 21)],
                "open": [4.0, 2.0],
                "high": [4.1, 2.1],
                "low": [3.9, 1.9],
                "close": [4.0, 2.0],
                "pre_close": [4.0, 2.0],
                "volume": [500_000.0, 800_000.0],
                "amount": [2e6, 1.6e6],
                "adj_factor": [1.0, 2.0],
                "adj_status": ["OK", "OK"],
                "up_limit": [4.4, 2.2],
                "down_limit": [3.6, 1.8],
                "limit_rule": ["etf_10pct", "etf_10pct"],
            }
        ),
        partition_key="2026",
    )

    class _FakeEldtx:
        def fetch_all_xdxr_records(
            self, symbols: Sequence[str]
        ) -> tuple[EldtxXdxrRecord, ...]:
            out: list[EldtxXdxrRecord] = []
            if "000001.SZ" in symbols:
                out.append(
                    EldtxXdxrRecord(
                        ticker="000001.SZ",
                        ex_date=date(2026, 4, 21),
                        category=1,
                        category_label="dividend_split",
                        c2_value=8.0,
                        c4_value=3.0,  # Rights issue!
                    )
                )
            if "510300.SH" in symbols:
                out.append(
                    EldtxXdxrRecord(
                        ticker="510300.SH",
                        ex_date=date(2026, 4, 21),
                        category=11,
                        category_label="share_split_or_consolidation",
                    )
                )
            return tuple(out)

        def fetch_daily_bars(
            self, symbol: str, *, count: int = 10
        ) -> tuple[EldtxDailyBar, ...]:
            if symbol == "000001.SZ":
                return (
                    EldtxDailyBar(
                        "000001.SZ",
                        date(2026, 4, 20),
                        10.0,
                        10.2,
                        9.8,
                        10.0,
                        100_000.0,
                        1e6,
                    ),
                    EldtxDailyBar(
                        "000001.SZ",
                        date(2026, 4, 21),
                        10.0,
                        10.2,
                        9.8,
                        10.1,
                        120_000.0,
                        1.2e6,
                    ),
                )
            # 600519.SH has a close discrepancy vs Lake (101.0 vs 110.0).
            return (
                EldtxDailyBar(
                    "600519.SH",
                    date(2026, 4, 20),
                    100.0,
                    102.0,
                    99.0,
                    100.0,
                    50_000.0,
                    5e6,
                ),
                EldtxDailyBar(
                    "600519.SH",
                    date(2026, 4, 21),
                    100.0,
                    112.0,
                    99.0,
                    110.0,
                    60_000.0,
                    6e6,
                ),
            )

        def fetch_market_stat(self) -> object:
            class _Stat:
                total_count = 5000

            return _Stat()

    refetched_codes: list[str] = []

    def _refetch(ts_code: str) -> pl.DataFrame:
        refetched_codes.append(ts_code)
        return pl.DataFrame()

    report = audit_adj_factor_residuals_with_eltdx(
        lake_reader=reader,
        catalog_store=cat_store,
        xdxr_fetcher=_FakeEldtx(),
        target_date=date(2026, 4, 21),
        refetchers={"eq_bar_daily": _refetch},
        reference_store=ref_store,
    )
    assert report.suspect_count == 3
    cls_map = {f.ticker: f.classification for f in report.classified_events}
    assert cls_map == {
        "000001.SZ": "RIGHTS_ISSUE",
        "510300.SH": "ETF_SHARE_CONVERSION",
    }
    assert [f.ticker for f in report.unexplained_events] == ["600519.SH"]
    assert refetched_codes == ["600519.SH"]

    sample_report = audit_market_sample_with_eltdx(
        lake_reader=reader,
        catalog_store=cat_store,
        eltdx_adapter=_FakeEldtx(),
        target_date=date(2026, 4, 21),
        priority_ts_codes=("000001.SZ",),
        reference_store=ref_store,
    )
    assert sample_report.bars_checked == 4
    assert any(
        mm.ticker == "600519.SH" and mm.field == "close"
        for mm in sample_report.quote_mismatches
    )
    assert sample_report.active_count_mismatch is True


@pytest.mark.unit
def test_writer_zero_change_short_circuit_preserves_generation_and_mtime(
    tmp_path: Path,
) -> None:
    """Identical repeat partition write short-circuits without bumping generation."""
    _, cat_store, lake_root = _seed_stores_and_calendar(tmp_path)
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    frame = pl.DataFrame(
        {
            "instrument_id": [3_000_001],
            "trade_date": [date(2026, 4, 20)],
            "available_date": [date(2026, 4, 21)],
            "total_market_cap": [5e13],
            "float_market_cap": [3e13],
            "pe": [12.0],
            "pe_ttm": [12.5],
            "pb": [1.4],
            "turnover_rate": [0.01],
        }
    )
    first = writer.write_partition("idx_valuation_daily", frame, partition_key="2026")
    mtime_after_first = first.path.stat().st_mtime_ns

    second = writer.write_partition(
        "idx_valuation_daily", frame, partition_key="2026", merge_existing=True
    )
    assert second.lake_generation_id == first.lake_generation_id
    assert second.checksum_sha256 == first.checksum_sha256
    assert second.rows_added == 0
    assert second.rows_removed == 0
    assert second.rows_modified == 0
    assert first.path.stat().st_mtime_ns == mtime_after_first


@pytest.mark.unit
@pytest.mark.pit
def test_16_year_scan_parquet_projection_does_not_evict_2yr_hot_cache(
    tmp_path: Path,
) -> None:
    """16-year projected scan reads via scan_parquet without polluting 2yr hot LRU."""
    ref_store, cat_store, lake_root = _seed_stores_and_calendar(tmp_path)
    writer, reader = (
        LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store),
        LakePartitionReader(lake_root=lake_root),
    )
    cache = LakeHotCache(reader=reader, catalog_store=cat_store, hot_tail_years=2)
    query = LakeQueryService(cache=cache, reference_store=ref_store)

    for year in range(2010, 2026):
        writer.write_partition(
            "eq_valuation_daily",
            pl.DataFrame(
                {
                    "instrument_id": [1],
                    "ticker": ["000001.SZ"],
                    "trade_date": [date(year, 6, 15)],
                    "turnover_rate": [0.01],
                    "free_float_turnover_rate": [0.02],
                    "volume_ratio": [1.0],
                    "pe": [10.0 + (year - 2010)],
                    "pe_ttm": [10.5 + (year - 2010)],
                    "pb": [1.2],
                    "ps": [1.5],
                    "ps_ttm": [1.5],
                    "dividend_yield": [0.02],
                    "dividend_yield_ttm": [0.02],
                    "total_shares": [1e9],
                    "float_shares": [1e9],
                    "free_float_shares": [5e8],
                    "total_market_cap": [1e11],
                    "float_market_cap": [float(year) * 1e7],
                }
            ),
            partition_key=str(year),
        )

    assert cache.hot_partition_keys("eq_valuation_daily") == ("2024", "2025")

    # Warm the 2-year hot tail (2024..2025).
    hot = query.query(
        "eq_valuation_daily",
        clock=QueryClock.post_close(date(2025, 12, 31)),
        start_date=date(2024, 1, 1),
        end_date=date(2025, 12, 31),
    )
    assert hot.height == 2
    assert cache.cached_partition_count() == 2

    # 16-year cold projected scan (2010..2025) must read ONLY projected columns
    # AND must NOT evict or add cold partitions to LakeHotCache!
    projected = query.query(
        "eq_valuation_daily",
        clock=QueryClock.post_close(date(2025, 6, 15)),
        start_date=date(2010, 1, 1),
        end_date=date(2025, 12, 31),
        columns=("instrument_id", "trade_date", "float_market_cap"),
    )
    assert projected.height == 16
    assert projected.columns == ["instrument_id", "trade_date", "float_market_cap"]
    assert cache.cached_partition_count() == 2

    # PIT sentinel on cold scan: pre_open(2020-06-15) excludes >= 2020-06-15.
    pit_2020 = query.query(
        "eq_valuation_daily",
        clock=QueryClock.pre_open(date(2020, 6, 15)),
        start_date=date(2010, 1, 1),
        end_date=date(2025, 12, 31),
        columns=("instrument_id", "trade_date", "float_market_cap"),
    )
    assert pit_2020.height == 10  # 2010..2019 only
    assert max(pit_2020["trade_date"].to_list()) == date(2019, 6, 15)


@pytest.mark.unit
@pytest.mark.pit
def test_monthly_ttm_coalesce_eltdx_kline_and_delist_pit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify monthly TTM coalesce, real KlineBar parsing & delist PIT isolation."""
    # 1. Monthly TTM wave preserves >3yr persisted fina_indicator columns via coalesce.
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="退市海润",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2005, 1, 1),
                delist_date=date(2020, 6, 30),
                is_active=False,
            )
        ]
    )
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2018, 5, 10), True),
            (date(2019, 4, 22), True),
            (date(2026, 4, 20), True),
        ],
    )
    old_end = date(2018, 12, 31)
    old_ann = date(2019, 4, 20)
    writer.write_partition(
        "fin_statement_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "period_end_date": [old_end],
                "first_ann_date": [old_ann],
                "ann_date": [old_ann],
                "available_date": [date(2019, 4, 22)],
                "statement_type": ["income"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [1e9],
                "net_profit_parent": [1e8],
                "total_shares": [1e8],
                "total_assets": [2e9],
                "total_liabilities": [1e9],
                "parent_equity": [1e9],
                "operating_cash_flow": [1.2e8],
            }
        ),
        partition_key="2019",
    )
    writer.write_partition(
        "fin_metric_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "period_end_date": [old_end],
                "first_ann_date": [old_ann],
                "ann_date": [old_ann],
                "available_date": [date(2019, 4, 22)],
                "revenue_q": [2.5e8],
                "net_profit_q": [2.5e7],
                "revenue_ttm": [1e9],
                "net_profit_ttm": [1e8],
                "deducted_net_profit_ttm": [9.5e7],
                "roe_q": [0.025],
                "fcff_ttm": [8.0e7],
                "gross_margin": [0.35],
                "bps": [12.5],
            }
        ),
        partition_key="all",
    )
    monthly = build_lake_monthly_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=DataSourceSettings(tushare_token="tok"),
        lake_reader=reader,
    )
    monkeypatch.setattr(
        "ditto_data.services.lake_runtime._borrow_tushare_client",
        lambda _s: _NullClientCtx(_StubClient(lambda _a, _p: pl.DataFrame())),
    )
    ttm_batch = monthly["fin_metric_vintages"](date(2026, 4, 20))
    assert ttm_batch.coalesce_columns is not None
    assert "deducted_net_profit_ttm" in ttm_batch.coalesce_columns
    writer.write_partition(
        "fin_metric_vintages",
        ttm_batch.frame,
        partition_key=ttm_batch.partition_key,
        options=LakeWriteOptions(
            merge_existing=ttm_batch.merge_existing,
            coalesce_columns=ttm_batch.coalesce_columns,
        ),
    )
    persisted_ttm = reader.read_partition("fin_metric_vintages", "all")
    assert persisted_ttm["deducted_net_profit_ttm"].item() == pytest.approx(9.5e7)
    assert persisted_ttm["gross_margin"].item() == pytest.approx(0.35)
    assert persisted_ttm["bps"].item() == pytest.approx(12.5)

    # 2. EldtxIntradayAdapter.fetch_daily_bars parses real eltdx.models.KlineBar!
    real_bar = KlineBar(
        time=datetime(2026, 4, 20, 15, 0),
        open=10.0,
        close=10.5,
        high=10.8,
        low=9.9,
        open_price_milli=10000,
        close_price_milli=10500,
        high_price_milli=10800,
        low_price_milli=9900,
        last_close_price_milli=10000,
        volume_raw=12345,
        amount_raw=1000000,
        volume_wire_value=1234500.0,
        volume_lots=12345.0,
        amount=12_962_250.0,
        open_delta_raw=0,
        close_delta_raw=0,
        high_delta_raw=0,
        low_delta_raw=0,
    )

    class _FakeSeries:
        bars = (real_bar,)

    class _FakeBarsApi:
        def get(self, *_args: object, **_kwargs: object) -> _FakeSeries:
            return _FakeSeries()

    class _FakeClient:
        bars = _FakeBarsApi()

    class _FakePool:
        def execute(self, fn: Callable[[Any], Any]) -> Any:
            return fn(_FakeClient())

    adapter = EldtxIntradayAdapter(pool=cast(Any, _FakePool()))
    parsed_bars = adapter.fetch_daily_bars("000001.SZ", count=5)
    assert len(parsed_bars) == 1
    assert parsed_bars[0].trade_date == date(2026, 4, 20)
    assert parsed_bars[0].close == pytest.approx(10.5)
    assert parsed_bars[0].volume_shares == pytest.approx(1_234_500.0)

    # 3. Delisted final name ("退市海润") must NOT corrupt historical 2018 limit_rule!
    def _hist_daily_handler(api: str, _params: dict[str, Any]) -> pl.DataFrame:
        if api == "daily":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20180510"],
                    "open": [2.0],
                    "high": [2.05],
                    "low": [1.95],
                    "close": [2.0],
                    "pre_close": [2.0],
                    "vol": [1000.0],
                    "amount": [200.0],
                }
            )
        if api == "adj_factor":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20180510"],
                    "adj_factor": [1.0],
                }
            )
        if api == "stk_limit":
            return pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "trade_date": ["20180510"],
                    "up_limit": [2.20],
                    "down_limit": [1.80],
                }
            )
        return pl.DataFrame()

    hist_eq = fetch_equity_daily_dates(
        client=cast(TushareClient, _StubClient(_hist_daily_handler)),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=(date(2018, 5, 10),),
    )
    assert hist_eq["limit_rule"].item() == "main_10pct"


@pytest.mark.unit
@pytest.mark.pit
def test_cn_schedule_pmi_pre_open_offset_echo_and_priority_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify cn_schedule PMI/margin PRE_OPEN, offset echo bisection & priority."""
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader
    query = bundle.query_service
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
                list_date=date(2005, 1, 1),
                delist_date=None,
                is_active=True,
            )
        ]
    )
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2025, 1, 3), True),
            (date(2025, 1, 6), True),
            (date(2025, 2, 14), True),
            (date(2025, 2, 17), True),
            (date(2025, 3, 31), True),
            (date(2025, 4, 1), True),
            (date(2026, 4, 20), True),
        ],
    )

    def _cn_sched_handler(api: str, _params: dict[str, Any]) -> pl.DataFrame:
        if api == "cn_schedule":
            return pl.DataFrame(
                {
                    "indicator": ["官方制造业PMI", "M2"],
                    "publish_date": ["20250331", "20250214"],
                }
            )
        if api == "cn_pmi":
            return pl.DataFrame({"month": ["202503"], "pmi010000": [50.5]})
        if api == "cn_m":
            return pl.DataFrame({"month": ["202501"], "m2_yoy": [7.0]})
        if api == "margin":
            return pl.DataFrame(
                {"trade_date": ["20250103"], "exchange_id": ["SSE"], "rzrqye": [9e11]}
            )
        return pl.DataFrame()

    macro_df = fetch_cn_macro_series_range(
        client=cast(TushareClient, _StubClient(_cn_sched_handler)),
        start_date=date(2025, 1, 1),
        end_date=date(2025, 3, 31),
        reference_store=ref_store,
    )
    writer.write_partition("macro_cn_indicator_vintages", macro_df, partition_key="all")
    pmi_row = macro_df.filter(pl.col("indicator_code") == "CN_PMI").to_dicts()[0]
    assert pmi_row["obs_date"] == date(2025, 3, 1)
    assert pmi_row["ann_date"] == date(2025, 3, 31)
    assert pmi_row["available_date"] == date(2025, 4, 1)
    assert (
        query.query(
            "macro_cn_indicator_vintages",
            clock=QueryClock.post_close(date(2025, 3, 31)),
        )
        .filter(pl.col("indicator_code") == "CN_PMI")
        .is_empty()
    )
    assert (
        query.query(
            "macro_cn_indicator_vintages", clock=QueryClock.pre_open(date(2025, 4, 1))
        )
        .filter(pl.col("indicator_code") == "CN_PMI")
        .height
        == 1
    )
    # CN_MARGIN_BALANCE Fri 2025-01-03: hidden POST_CLOSE(Fri), visible PRE_OPEN(Mon).
    assert (
        query.query(
            "macro_cn_indicator_vintages", clock=QueryClock.post_close(date(2025, 1, 3))
        )
        .filter(pl.col("indicator_code") == "CN_MARGIN_BALANCE")
        .is_empty()
    )
    assert (
        query.query(
            "macro_cn_indicator_vintages", clock=QueryClock.pre_open(date(2025, 1, 6))
        )
        .filter(pl.col("indicator_code") == "CN_MARGIN_BALANCE")
        .height
        == 1
    )

    # _query_range_with_bisection triggers probe_offset_echo on corruption
    # and degrades cleanly to date-range bisection.
    echo_client = TushareClient(settings=DataSourceSettings(tushare_token="tok"))
    bisect_calls: list[tuple[str, str]] = []

    def _fake_query(api_name: str, fields: str = "", **params: Any) -> pl.DataFrame:
        sd = str(params.get("start_date", ""))
        ed = str(params.get("end_date", ""))
        bisect_calls.append((sd, ed))
        if sd != ed:
            raise PaginationCorruptionError(message="echoed", source="tushare")
        return pl.DataFrame({"ts_code": ["000001.SZ"], "trade_date": [sd]})

    monkeypatch.setattr(echo_client, "query", _fake_query)
    monkeypatch.setattr(echo_client, "probe_offset_echo", lambda *_a, **_k: True)
    bisected = _query_range_with_bisection(
        echo_client,
        "forecast_vip",
        "ts_code,trade_date",
        start_date=date(2026, 4, 1),
        end_date=date(2026, 4, 2),
    )
    assert bisected.height == 2
    assert ("20260401", "20260401") in bisect_calls
    assert ("20260402", "20260402") in bisect_calls

    # build_weekly_dual_source_auditor forwards priority_ts_codes_provider!
    seen_bar_syms: list[str] = []

    class _ProtoAdapter:
        def fetch_all_xdxr_records(self, _symbols: Sequence[str]) -> Sequence[Any]:
            return ()

        def fetch_daily_bars(
            self, symbol: str, *, count: int = 10
        ) -> Sequence[EldtxDailyBar]:
            _ = count
            seen_bar_syms.append(symbol)
            return ()

    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "trade_date": [date(2026, 4, 20)],
                "open": [10.0],
                "high": [10.2],
                "low": [9.8],
                "close": [10.0],
                "pre_close": [10.0],
                "volume": [1e6],
                "amount": [1e7],
                "adj_factor": [1.0],
                "adj_status": ["OK"],
                "up_limit": [11.0],
                "down_limit": [9.0],
                "limit_rule": ["main_10pct"],
                "is_suspended": [False],
            }
        ),
        partition_key="2026",
    )
    auditor = build_weekly_dual_source_auditor(
        lake_reader=reader,
        catalog_store=cat_store,
        eltdx_adapter=_ProtoAdapter(),
        priority_ts_codes_provider=lambda: ("000001.SZ",),
        reference_store=ref_store,
    )
    assert auditor is not None
    _, sample_rep = auditor(date(2026, 4, 20))
    assert sample_rep is not None
    assert "000001.SZ" in sample_rep.sampled_symbols
    assert "000001.SZ" in seen_bar_syms


class _NullClientCtx:
    def __init__(self, client: Any) -> None:
        self._client = client

    def __enter__(self) -> Any:
        return self._client

    def __exit__(self, *_args: object) -> None:
        return None


@pytest.mark.unit
def test_dual_source_audit_etf_xdxr_refetch_verification_and_adapter_edges(
    tmp_path: Path,
) -> None:
    """Cover ETF xdxr classification, refetch verification, and eltdx xdxr parsing."""
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    writer = bundle.partition_writer
    reader = bundle.partition_reader
    d1, d2 = date(2026, 5, 11), date(2026, 5, 12)
    ref_store.upsert_trading_calendar("SSE", [(d1, True), (d2, True)])

    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=10,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=11,
                vendor_code="510500.SH",
                ticker="510500",
                name="中证500ETF",
                asset_class="etf",
                exchange="SSE",
                is_active=True,
            ),
        ]
    )
    # Seed etf_bar_daily: 510300.SH (split cat 11) & 510500.SH (unexplained).
    writer.write_partition(
        "etf_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [10, 10, 11, 11],
                "trade_date": [d1, d2, d1, d2],
                "open": [4.0, 2.0, 5.0, 5.0],
                "high": [4.1, 2.1, 5.1, 5.1],
                "low": [3.9, 1.9, 4.9, 4.9],
                "close": [4.0, 2.0, 5.0, 5.0],
                "pre_close": [4.0, 4.0, 5.0, 5.0],
                "volume": [1e6] * 4,
                "amount": [4e6] * 4,
                "adj_factor": [1.0, 2.0, 1.0, 1.5],
                "adj_status": ["OK"] * 4,
                "up_limit": [4.4, 2.2, 5.5, 5.5],
                "down_limit": [3.6, 1.8, 4.5, 4.5],
                "limit_rule": ["etf_10pct"] * 4,
            }
        ),
        partition_key="2026",
    )
    writer.write_partition(
        "etf_dividend_events",
        pl.DataFrame(
            {
                "instrument_id": [10],
                "event_key": ["10:2026-05-12"],
                "ann_date": [d1],
                "available_date": [d2],
                "ex_date": [d2],
                "record_date": [d1],
                "pay_date": [d2],
                "cash_div_per_unit": [0.0],
                "stage": ["实施"],
                "is_cancelled": [False],
                "superseded_date": [date(9999, 12, 31)],
            }
        ),
        partition_key="all",
    )

    class _EtfXdxrStub:
        def fetch_all_xdxr_records(
            self, symbols: Sequence[str]
        ) -> Sequence[EldtxXdxrRecord]:
            _ = symbols
            return (
                EldtxXdxrRecord(
                    ticker="510300.SH",
                    ex_date=d2,
                    category=11,
                    category_label="扩股/缩股",
                ),
            )

    # Fresh refetch returns flat adj=1.0 -> resolves 510500.SH jump!
    resolved_df = pl.DataFrame({"trade_date": [d1, d2], "adj_factor": [1.0, 1.0]})
    rep = audit_adj_factor_residuals_with_eltdx(
        lake_reader=reader,
        catalog_store=cat_store,
        xdxr_fetcher=_EtfXdxrStub(),
        target_date=None,
        refetchers={"etf_bar_daily": lambda _code: resolved_df},
        reference_store=ref_store,
    )
    assert len(rep.classified_events) == 1
    assert rep.classified_events[0].classification == "ETF_SHARE_CONVERSION"
    assert len(rep.unexplained_events) == 1
    assert rep.unexplained_events[0].refetch_triggered is True
    assert rep.unexplained_events[0].refetch_resolved is True

    # Refetch returning persisted jump & RuntimeError are both logged cleanly.
    persisted_df = pl.DataFrame({"trade_date": [d1, d2], "adj_factor": [1.0, 1.5]})
    rep2 = audit_adj_factor_residuals_with_eltdx(
        lake_reader=reader,
        catalog_store=cat_store,
        xdxr_fetcher=_EtfXdxrStub(),
        target_date=d2,
        refetchers={"etf_bar_daily": lambda _code: persisted_df},
        reference_store=ref_store,
    )
    assert rep2.unexplained_events[0].refetch_resolved is False

    def _boom(_code: str) -> pl.DataFrame:
        raise RuntimeError("transient refetch error")

    rep3 = audit_adj_factor_residuals_with_eltdx(
        lake_reader=reader,
        catalog_store=cat_store,
        xdxr_fetcher=_EtfXdxrStub(),
        target_date=d2,
        refetchers={"etf_bar_daily": _boom},
        reference_store=ref_store,
    )
    assert rep3.unexplained_events[0].refetch_triggered is False

    # Cover EldtxIntradayAdapter.fetch_all_xdxr_records + build_etf_adj_refetcher.
    class _RawRec:
        category = 2
        date = d2
        c1_value = 0.0
        c2_value = 0.0
        c3_value = 0.0
        c4_value = 0.0

    class _FakeBlock:
        full_code = "SH600519"
        records = (_RawRec(),)

    class _FakeResult:
        blocks = (_FakeBlock(),)

    class _FakeCorp:
        def capital_changes(self, *_a: object, **_k: object) -> _FakeResult:
            return _FakeResult()

    class _FakePool:
        def execute(self, fn: Callable[[Any], Any]) -> Any:
            return fn(type("_C", (), {"corporate": _FakeCorp()})())

    adapter = EldtxIntradayAdapter(pool=cast(Any, _FakePool()))
    recs = adapter.fetch_all_xdxr_records(["600519.SH"])
    assert len(recs) == 1
    assert recs[0].category == 2
    assert adapter.fetch_all_xdxr_records([]) == ()
    assert adapter.fetch_daily_bars(" ", count=5) == ()

    refetcher = build_etf_adj_refetcher(
        cast(
            TushareClient,
            _StubClient(
                lambda _a, _p: pl.DataFrame(
                    {
                        "ts_code": ["510300.SH"],
                        "trade_date": ["20260512"],
                        "adj_factor": [1.25],
                    }
                )
            ),
        )
    )
    assert refetcher("510300.SH")["adj_factor"].item() == pytest.approx(1.25)
    empty_refetcher = build_etf_adj_refetcher(
        cast(TushareClient, _StubClient(lambda _a, _p: pl.DataFrame()))
    )
    assert empty_refetcher("510300.SH").is_empty()


@pytest.mark.unit
def test_runtime_shared_client_weekly_wave4_and_refetcher_factories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover shared_tushare_wave_client, weekly/wave4 handlers & error guards."""
    bundle = build_lake_runtime(
        data_root=tmp_path / "data",
        state_root=tmp_path / "state",
    )
    ref_store = bundle.reference_store
    cat_store = bundle.catalog_store
    reader = bundle.partition_reader
    mon = date(2026, 5, 11)
    sat = date(2026, 5, 16)
    ref_store.upsert_trading_calendar("SSE", [(mon, True), (sat, False)])

    # shared_tushare_wave_client: None/empty yields None; nested reuses same client.
    with shared_tushare_wave_client(None) as c_none:
        assert c_none is None

    created: list[object] = []

    def _fake_make(_s: DataSourceSettings) -> Any:
        obj = _NullClientCtx(_StubClient(lambda _a, _p: pl.DataFrame()))
        created.append(obj)
        return obj

    monkeypatch.setattr(
        "ditto_data.services.lake_runtime._make_tushare_client", _fake_make
    )
    settings = DataSourceSettings(tushare_token="tok")
    with shared_tushare_wave_client(settings) as outer:
        with shared_tushare_wave_client(settings) as inner:
            assert inner is outer
        with _borrow_tushare_client(settings) as borrowed:
            assert borrowed is outer
    assert len(created) == 1

    # build_etf_adj_refetcher_for_settings returns None when unconfigured.
    assert build_etf_adj_refetcher_for_settings(None) is None
    etf_rf = build_etf_adj_refetcher_for_settings(settings)
    assert etf_rf is not None
    assert etf_rf("510300.SH").is_empty()

    from ditto_data.sources.protocols import YahooChartClientPort
    from ditto_data.sources.registry import SourceRegistry

    class _NoopYahoo:
        def fetch_daily_bars(self, *_a: Any, **_kw: Any) -> pl.DataFrame:
            return pl.DataFrame()

        def close(self) -> None:
            return None

    registry = SourceRegistry()
    registry.register("yahoo", YahooChartClientPort, _NoopYahoo())

    # Weekly & Wave 4 handler empty / non-empty paths.
    assert (
        build_lake_weekly_handlers(
            reference_store=ref_store,
            catalog_store=cat_store,
            source_settings=None,
            source_registry=registry,
        )
        == {}
    )
    weekly_h = build_lake_weekly_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=settings,
        source_registry=registry,
    )
    assert weekly_h["idx_global_bar_daily"](sat).optional_skip is True

    wave4_h = build_lake_wave4_handlers(
        reference_store=ref_store,
        catalog_store=cat_store,
        source_settings=settings,
        source_registry=registry,
        lake_reader=reader,
    )
    assert wave4_h["idx_global_bar_daily"](mon).optional_skip is True

    # build_weekly_dual_source_auditor handles None / non-protocol / raising provider.
    assert (
        build_weekly_dual_source_auditor(
            lake_reader=reader, catalog_store=cat_store, eltdx_adapter=None
        )
        is None
    )
    assert (
        build_weekly_dual_source_auditor(
            lake_reader=reader, catalog_store=cat_store, eltdx_adapter=object()
        )
        is None
    )

    class _BarsOnly:
        def fetch_daily_bars(
            self, _sym: str, *, count: int = 10
        ) -> Sequence[EldtxDailyBar]:
            _ = count
            return ()

        def fetch_market_stat(self) -> object:
            raise RuntimeError("stat timeout")

    def _bad_priority() -> Sequence[str]:
        raise RuntimeError("priority store busy")

    auditor = build_weekly_dual_source_auditor(
        lake_reader=reader,
        catalog_store=cat_store,
        eltdx_adapter=_BarsOnly(),
        priority_ts_codes_provider=_bad_priority,
    )
    assert auditor is not None
    res_rep, smp_rep = auditor(mon)
    assert res_rep is None
    assert smp_rep is not None
    assert smp_rep.bars_checked == 0


@pytest.mark.unit
def test_t35_index_ohlc_envelope_and_causal_tsf_yoy(tmp_path: Path) -> None:
    """Drop null-close sw_daily ghosts, clamp OHLC, and derive CN_TSF_YOY causally."""
    from ditto_data.ingestion.fetchers.indices_futures import (
        fetch_index_global_range,
        fetch_sw_daily_and_valuation_range,
    )

    ref_store = ReferenceStore(tmp_path / "state")

    global_frames: dict[str, pl.DataFrame] = {
        "IBOVESPA": pl.DataFrame(
            {
                "ts_code": ["IBOVESPA"],
                "trade_date": ["20260907"],
                "open": [0.0],
                "high": [0.0],
                "low": [0.0],
                "close": [185147.16],
                "pre_close": [185147.16],
                "vol": [0.0],
                "amount": [0.0],
                "pct_chg": [0.0],
            }
        ),
        "SPX": pl.DataFrame(
            {
                "ts_code": ["SPX"],
                "trade_date": ["20261120"],
                "open": [7150.39],
                "high": [7198.67],
                "low": [6942.43],
                "close": [6910.393],  # close < low vendor quirk
                "pre_close": [7100.0],
                "vol": [100.0],
                "amount": [1000.0],
                "pct_chg": [-2.67],
            }
        ),
    }

    class _IndexAndMacroClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, dict[str, object]]] = []

        def query(
            self, api_name: str, fields: str = "", **params: object
        ) -> pl.DataFrame:
            self.calls.append((api_name, fields, params))
            if api_name == "index_classify":
                return pl.DataFrame(
                    {
                        "index_code": ["801144.SI", "802611.SI"],
                        "level": ["L1", "L1"],
                    }
                )
            if api_name == "sw_daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["801144.SI", "802611.SI"],
                        "trade_date": ["20150504", "20150504"],
                        "open": [None, 4198.10],
                        "high": [None, 4332.33],
                        "low": [None, 4198.11],  # open < low vendor quirk
                        "close": [None, 4321.65],  # 801144.SI ghost row
                        "change": [None, 120.0],
                        "pct_change": [None, 2.85],
                        "vol": [None, 1000.0],
                        "amount": [None, 5000.0],
                        "pe": [None, 20.0],
                        "pb": [None, 2.5],
                        "float_mv": [None, 100.0],
                        "total_mv": [None, 200.0],
                    }
                )
            if api_name == "index_global":
                code = str(params.get("ts_code") or "")
                return global_frames.get(code, pl.DataFrame())
            if api_name == "sf_month":
                assert "stk_yoy" not in fields
                return pl.DataFrame(
                    {
                        "month": ["202501", "202601"],
                        "inc_month": [50000.0, 55000.0],
                        "stk_endval": [400.0, 440.0],
                    }
                )
            return pl.DataFrame()

        def query_each(
            self,
            items: Sequence[object],
            fn: Callable[[Any, Any], pl.DataFrame],
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

    client = _IndexAndMacroClient()
    sw_daily, _ = fetch_sw_daily_and_valuation_range(
        client=cast("Any", client),
        start_date=date(2015, 5, 4),
        end_date=date(2015, 5, 4),
        reference_store=ref_store,
    )
    sw_codes = ref_store.get_tickers_by_ids(sw_daily["instrument_id"].to_list())
    assert [sw_codes[int(i)] for i in sw_daily["instrument_id"].to_list()] == [
        "802611.SI"
    ]
    assert sw_daily["low"].item() == pytest.approx(4198.10)
    assert sw_daily["close"].item() == pytest.approx(4321.65)

    gl_daily = fetch_index_global_range(
        client=cast("Any", client),
        start_date=date(2026, 9, 1),
        end_date=date(2026, 11, 30),
        index_codes=("IBOVESPA", "SPX"),
        reference_store=ref_store,
    )
    ibov_id = ref_store.resolve_instrument_id("IBOVESPA")
    spx_id = ref_store.resolve_instrument_id("SPX")
    ibov = gl_daily.filter(pl.col("instrument_id") == ibov_id).to_dicts()[0]
    assert ibov["open"] == pytest.approx(185147.16)
    assert ibov["low"] == pytest.approx(185147.16)
    assert ibov["high"] == pytest.approx(185147.16)
    spx = gl_daily.filter(pl.col("instrument_id") == spx_id).to_dicts()[0]
    assert spx["low"] == pytest.approx(6910.393)
    assert spx["close"] == pytest.approx(6910.393)

    macro = fetch_cn_macro_series_range(
        client=cast("Any", client),
        start_date=date(2026, 1, 1),
        end_date=date(2026, 1, 31),
    )
    tsf_yoy = macro.filter(pl.col("indicator_code") == "CN_TSF_YOY")
    assert tsf_yoy.height == 1
    assert tsf_yoy["obs_date"].item() == date(2026, 1, 1)
    assert tsf_yoy["value"].item() == pytest.approx(0.10)
    assert tsf_yoy["unit"].item() == "decimal_rate"


@pytest.mark.unit
def test_t35_exchange_coverage_undated_etf_suspension_wave_prelisting_bse_and_ipo44(
    tmp_path: Path,
) -> None:
    """Verify undated ETFs, 2015 suspension wave, pre-BSE OTC, and ipo_44pct fixes."""
    from ditto_data.ingestion.fetchers._fetcher_primitives import (
        assert_exchange_coverage,
    )
    from ditto_data.ingestion.fetchers.equities import (
        fetch_equity_daily_basic_dates,
        fetch_equity_daily_dates,
    )
    from ditto_data.ingestion.guards import EmptySuspectError
    from ditto_data.quality.checkers.business import BusinessChecker

    ref_store, cat_store, lake_root = _seed_stores_and_calendar(tmp_path)
    writer, reader = (
        LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store),
        LakePartitionReader(lake_root=lake_root),
    )

    # 1. Undated (list_date=None) pending-IPO ETFs must NOT inflate 2014 denominator.
    day_2014 = date(2014, 1, 2)
    dated_etfs = [
        InstrumentMasterRow(
            instrument_id=1000 + i,
            vendor_code=f"510{i:03d}.SH",
            ticker=f"510{i:03d}",
            name=f"ETF-{i}",
            asset_class="etf",
            exchange="SSE",
            board="etf",
            list_date=date(2012, 1, 1),
        )
        for i in range(35)
    ]
    undated_pending = [
        InstrumentMasterRow(
            instrument_id=2000 + i,
            vendor_code=f"589{i:03d}.SH",
            ticker=f"589{i:03d}",
            name=f"Pending-ETF-{i}",
            asset_class="etf",
            exchange="SSE",
            board="etf",
            list_date=None,
            is_active=False,
        )
        for i in range(45)
    ]
    ref_store.upsert_instruments([*dated_etfs, *undated_pending])
    etf_frame = pl.DataFrame(
        {
            "trade_date": [day_2014] * 33,
            "ticker": [r.vendor_code for r in dated_etfs[:33]],
        }
    )
    assert_exchange_coverage(
        etf_frame,
        dataset_key="etf_bar_daily",
        reference_store=ref_store,
        asset_class="etf",
        min_coverage=0.50,
    )
    # Historical illiquid ETF day (~65%) passes at 0.50; outage (~20%) fails.
    etf_illiquid = pl.DataFrame(
        {
            "trade_date": [day_2014] * 23,
            "ticker": [r.vendor_code for r in dated_etfs[:23]],
        }
    )
    assert_exchange_coverage(
        etf_illiquid,
        dataset_key="etf_bar_daily",
        reference_store=ref_store,
        asset_class="etf",
        min_coverage=0.50,
    )
    with pytest.raises(EmptySuspectError, match="Half-market sync detected on SSE"):
        assert_exchange_coverage(
            pl.DataFrame(
                {
                    "trade_date": [day_2014] * 7,
                    "ticker": [r.vendor_code for r in dated_etfs[:7]],
                }
            ),
            dataset_key="etf_bar_daily",
            reference_store=ref_store,
            asset_class="etf",
            min_coverage=0.50,
        )

    # 2. 2015 suspension wave: 40% SZSE suspended -> daily_basic passes,
    #    while true half-market sync (0% SZSE) STILL fails closed.
    day_2015 = date(2015, 7, 8)
    sz_stocks = [
        InstrumentMasterRow(
            instrument_id=3000 + i,
            vendor_code=f"002{i:03d}.SZ",
            ticker=f"002{i:03d}",
            name=f"SZ-{i}",
            asset_class="stock",
            exchange="SZSE",
            board="main",
            list_date=date(2010, 1, 1),
        )
        for i in range(50)
    ]
    bse_stock = InstrumentMasterRow(
        instrument_id=4001,
        vendor_code="920476.BJ",
        ticker="920476",
        name="海能技术",
        asset_class="stock",
        exchange="BSE",
        board="bse",
        list_date=date(2022, 10, 14),
    )
    ref_store.upsert_instruments([*sz_stocks, bse_stock])
    writer.write_partition(
        "eq_bar_daily",
        pl.DataFrame(
            {
                "instrument_id": [r.instrument_id for r in sz_stocks],
                "trade_date": [day_2015] * 50,
                "open": [10.0] * 30 + [None] * 20,
                "high": [10.5] * 30 + [None] * 20,
                "low": [9.5] * 30 + [None] * 20,
                "close": [10.0] * 30 + [None] * 20,
                "pre_close": [10.0] * 50,
                "volume": [1000.0] * 30 + [0.0] * 20,
                "amount": [10000.0] * 30 + [0.0] * 20,
                "adj_factor": [1.0] * 50,
                "up_limit": [11.0] * 50,
                "down_limit": [9.0] * 50,
                "limit_rule": ["main_10pct"] * 50,
                "limit_source": ["exchange"] * 50,
                "is_suspended": [False] * 30 + [True] * 20,
                "suspend_timing": [None] * 30 + ["full_day"] * 20,
                "adj_status": ["OK"] * 50,
            }
        ),
        partition_key="2015",
    )

    class _BasicAndPreBseClient:
        def query(
            self, api_name: str, fields: str = "", **params: object
        ) -> pl.DataFrame:
            _ = (fields, params)
            if api_name == "daily_basic":
                return pl.DataFrame(
                    {
                        "ts_code": [r.vendor_code for r in sz_stocks[:30]],
                        "trade_date": ["20150708"] * 30,
                        "pe": [15.0] * 30,
                        "total_mv": [1000.0] * 30,
                    }
                )
            if api_name == "daily":
                return pl.DataFrame(
                    {
                        "ts_code": ["002000.SZ", "920476.BJ"],
                        "trade_date": ["20140418", "20140418"],
                        "open": [10.0, 18.0],
                        "high": [10.5, 18.0],
                        "low": [9.8, 18.0],
                        "close": [10.2, 18.0],
                        "pre_close": [10.0, 1.05],
                        "vol": [100.0, 10.0],
                        "amount": [102.0, 18.0],
                    }
                )
            if api_name == "adj_factor":
                return pl.DataFrame(
                    {
                        "ts_code": ["002000.SZ"],
                        "trade_date": ["20140418"],
                        "adj_factor": [1.0],
                    }
                )
            if api_name == "stk_limit":
                return pl.DataFrame(
                    {
                        "ts_code": ["002000.SZ"],
                        "trade_date": ["20140418"],
                        "up_limit": [11.0],
                        "down_limit": [9.0],
                    }
                )
            return pl.DataFrame()

        def query_each(
            self,
            items: Sequence[object],
            fn: Callable[[Any, Any], pl.DataFrame],
        ) -> list[pl.DataFrame]:
            return [fn(self, item) for item in items]

    basic_df = fetch_equity_daily_basic_dates(
        client=cast("Any", _BasicAndPreBseClient()),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[day_2015],
        lake_reader=reader,
    )
    assert basic_df.height == 30

    with pytest.raises(EmptySuspectError, match="Half-market sync detected on SZSE"):
        assert_exchange_coverage(
            pl.DataFrame({"trade_date": [day_2015], "ticker": ["600000.SH"]}),
            dataset_key="eq_valuation_daily",
            reference_store=ref_store,
            asset_class="stock",
            excluded_codes_by_date={day_2015: {r.vendor_code for r in sz_stocks[30:]}},
        )

    # 3. Pre-listing BSE/NEEQ OTC row (trade_date < list_date) is excluded.
    bse_ref, bse_cat, _ = _seed_stores_and_calendar(tmp_path / "bse_only")
    bse_ref.upsert_instruments([sz_stocks[0], bse_stock])
    eq_2014 = fetch_equity_daily_dates(
        client=cast("Any", _BasicAndPreBseClient()),
        reference_store=bse_ref,
        catalog_store=bse_cat,
        trade_dates=[date(2014, 4, 18)],
        namechange=pl.DataFrame(),
    )
    assert eq_2014["instrument_id"].to_list() == [sz_stocks[0].instrument_id]

    # 4. BusinessChecker range_check allows legal +44% IPO first-day cap (<= 1.46)
    #    while still catching truly corrupt ratios (e.g. 3.0x).
    checker = BusinessChecker()
    range_rules = [
        {
            "rule": "range_check",
            "column": "close",
            "min_ratio": 0.01,
            "max_ratio": 1.31,
        }
    ]
    ipo_ok = pl.DataFrame(
        {"close": [14.40], "pre_close": [10.0], "limit_rule": ["ipo_44pct"]}
    )
    assert checker.check(ipo_ok, range_rules) == []
    ipo_corrupt = pl.DataFrame(
        {"close": [30.0], "pre_close": [10.0], "limit_rule": ["ipo_44pct"]}
    )
    issues = checker.check(ipo_corrupt, range_rules)
    assert len(issues) == 1
    assert issues[0].affected_rows == 1

    # 5. _post_warmup_ttm_rows excludes warmup boundary years per contiguous block
    #    (e.g. 2012 and 2024 in a disjoint 2012-2015 + 2024-2026 trial lake)
    #    while still failing closed on a single-year frame lacking warmup.
    from ditto_data.quality.lake_dq_gate import evaluate_non_null_slas

    disjoint_ttm = pl.DataFrame(
        {
            "period_end_date": (
                [date(2012, 3, 31)] * 10
                + [date(2013, 3, 31)] * 10
                + [date(2024, 3, 31)] * 10
                + [date(2025, 3, 31)] * 10
            ),
            "revenue_ttm": [None] * 10 + [100.0] * 10 + [None] * 10 + [120.0] * 10,
            "net_profit_ttm": [None] * 10 + [10.0] * 10 + [None] * 10 + [12.0] * 10,
        }
    )
    assert evaluate_non_null_slas("fin_metric_vintages", disjoint_ttm) == []

    single_yr_missing_warmup = pl.DataFrame(
        {
            "period_end_date": [date(2026, 3, 31)] * 10,
            "revenue_ttm": [None] * 10,
            "net_profit_ttm": [None] * 10,
        }
    )
    ttm_breaches = evaluate_non_null_slas(
        "fin_metric_vintages", single_yr_missing_warmup
    )
    assert len(ttm_breaches) == 2

    # 6. etf_daily.yml amount_volume_consistency exempts <=100-share rounding fills
    #    while still flagging large-volume VWAP corruption.
    etf_rules = [
        {
            "rule": "expression",
            "name": "amount_volume_consistency",
            "expr": (
                "volume <= 100 OR "
                "(amount >= low * volume * 0.99 AND amount <= high * volume * 1.01)"
            ),
        }
    ]
    tiny_fill = pl.DataFrame(
        {"low": [0.756], "high": [0.756], "volume": [1.0], "amount": [1.0]}
    )
    assert checker.check(tiny_fill, etf_rules) == []
    bad_large_fill = pl.DataFrame(
        {"low": [1.0], "high": [1.0], "volume": [10_000.0], "amount": [20_000.0]}
    )
    assert len(checker.check(bad_large_fill, etf_rules)) == 1


@pytest.mark.unit
def test_bse_prelaunch_select_tier_companion_and_exchange_coverage_gates(
    tmp_path: Path,
) -> None:
    """
    Pre-BSE NEEQ Select Tier (< 2021-11-15) uses rule_fallback for stk_limit
    and skips BSE exchange-level coverage, while >= 2021-11-15 enforces strict
    exchange limits and BSE exchange coverage fail-closed.
    """
    from ditto_data.errors.integrity import CompanionCoverageError
    from ditto_data.ingestion.fetchers._fetcher_primitives import (
        assert_exchange_coverage,
    )
    from ditto_data.ingestion.fetchers.equities_pit import (
        _assert_equity_companion_coverage,
    )
    from ditto_data.ingestion.guards import EmptySuspectError
    from ditto_data.lake.price_limits import BSE_LAUNCH_DATE

    assert date(2021, 11, 15) == BSE_LAUNCH_DATE

    def _make_companion_frame(
        trade_day: date,
        *,
        main_exchange_count: int = 98,
        main_fallback_count: int = 0,
        bse_fallback_count: int = 2,
        bse_null_limit_count: int = 0,
    ) -> pl.DataFrame:
        n_total = (
            main_exchange_count
            + main_fallback_count
            + bse_fallback_count
            + bse_null_limit_count
        )
        boards = ["main"] * (main_exchange_count + main_fallback_count) + ["bse"] * (
            bse_fallback_count + bse_null_limit_count
        )
        sources = (
            ["exchange"] * main_exchange_count
            + ["rule_fallback"] * (main_fallback_count + bse_fallback_count)
            + ["rule_fallback"] * bse_null_limit_count
        )
        up_limits: list[float | None] = [11.0] * (
            main_exchange_count + main_fallback_count + bse_fallback_count
        ) + [None] * bse_null_limit_count
        return pl.DataFrame(
            {
                "trade_date": [trade_day] * n_total,
                "board": boards,
                "volume": [1000.0] * n_total,
                "is_suspended": [False] * n_total,
                "adj_factor": [1.0] * n_total,
                "limit_rule": ["main_10pct"]
                * (main_exchange_count + main_fallback_count)
                + ["bse_30pct"] * (bse_fallback_count + bse_null_limit_count),
                "limit_source": sources,
                "up_limit": up_limits,
            }
        )

    pre_bse_day = date(2021, 10, 18)
    launch_day = date(2021, 11, 15)

    # 1. Pre-BSE (< 2021-11-15): 2% BSE rows on rule_fallback passes (100% covered).
    _assert_equity_companion_coverage(_make_companion_frame(pre_bse_day))

    # 2. Pre-BSE: non-BSE board falling back (>1%) STILL fails closed.
    with pytest.raises(CompanionCoverageError, match="2021-10-18"):
        _assert_equity_companion_coverage(
            _make_companion_frame(
                pre_bse_day,
                main_exchange_count=96,
                main_fallback_count=2,
                bse_fallback_count=2,
            )
        )

    # 3. Pre-BSE: BSE rows with NULL up_limit (>1%) STILL fail closed.
    with pytest.raises(CompanionCoverageError, match="2021-10-18"):
        _assert_equity_companion_coverage(
            _make_companion_frame(
                pre_bse_day,
                main_exchange_count=98,
                bse_fallback_count=0,
                bse_null_limit_count=2,
            )
        )

    # 4. On/after BSE launch (2021-11-15): BSE lacking exchange stk_limit fails closed.
    with pytest.raises(CompanionCoverageError, match="2021-11-15"):
        _assert_equity_companion_coverage(_make_companion_frame(launch_day))

    # 5. Exchange coverage gate: pre-BSE skips BSE (daily_basic had 1/66 BJ pre-launch),
    #    while SSE/SZSE outages still fail and BSE on >= 2021-11-15 fails closed.
    ref_store = ReferenceStore(tmp_path / "bse_ex_cov")
    sse_rows = [
        InstrumentMasterRow(
            instrument_id=1000 + i,
            vendor_code=f"600{i:03d}.SH",
            ticker=f"600{i:03d}",
            name=f"SH{i}",
            asset_class="stock",
            exchange="SSE",
            board="main",
            list_date=date(2020, 1, 1),
        )
        for i in range(35)
    ]
    bse_rows = [
        InstrumentMasterRow(
            instrument_id=2000 + i,
            vendor_code=f"920{i:03d}.BJ",
            ticker=f"920{i:03d}",
            name=f"BJ{i}",
            asset_class="stock",
            exchange="BSE",
            board="bse",
            list_date=date(2020, 7, 27),
        )
        for i in range(40)
    ]
    ref_store.upsert_instruments([*sse_rows, *bse_rows])

    pre_bse_daily_basic = pl.DataFrame(
        {
            "trade_date": [pre_bse_day] * 36,
            "ticker": [*(r.vendor_code for r in sse_rows), bse_rows[0].vendor_code],
        }
    )
    assert_exchange_coverage(
        pre_bse_daily_basic,
        dataset_key="eq_valuation_daily",
        reference_store=ref_store,
        asset_class="stock",
    )

    launch_day_missing_bse = pl.DataFrame(
        {
            "trade_date": [launch_day] * 36,
            "ticker": [*(r.vendor_code for r in sse_rows), bse_rows[0].vendor_code],
        }
    )
    with pytest.raises(EmptySuspectError, match="Half-market sync detected on BSE"):
        assert_exchange_coverage(
            launch_day_missing_bse,
            dataset_key="eq_valuation_daily",
            reference_store=ref_store,
            asset_class="stock",
        )
