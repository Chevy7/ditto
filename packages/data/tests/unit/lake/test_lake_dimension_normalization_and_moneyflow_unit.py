"""TDD tests for local-213 T1.6-T1.7: pledge, base_share, MM ETF, net_amount_rate."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.fetchers.corporate_events import (
    fetch_corp_equity_pledge_weekly_dates,
    fetch_ref_dividend_range,
)
from ditto_data.ingestion.fetchers.equities import fetch_equity_moneyflow_dates
from ditto_data.ingestion.fetchers.etfs import (
    fetch_etf_bar_daily_dates,
    fetch_etf_nav_daily_dates,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.fundamental_store import FundamentalStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


class _StubClient:
    def __init__(self, responses: dict[str, pl.DataFrame]) -> None:
        self._responses = responses

    def query(
        self,
        api_name: str,
        fields: str | None = None,
        **params: Any,
    ) -> pl.DataFrame:
        df = self._responses.get(api_name, pl.DataFrame())
        if not df.is_empty() and "trade_date" in params and "trade_date" in df.columns:
            return df.filter(pl.col("trade_date") == params["trade_date"])
        if not df.is_empty() and "end_date" in params and "end_date" in df.columns:
            return df.filter(pl.col("end_date") == params["end_date"])
        return df

    def query_each(self, items: list[Any], fn: Any) -> list[pl.DataFrame]:
        return [fn(self, item) for item in items]


def _seed_stores(tmp_path: Path) -> tuple[ReferenceStore, LakeCatalogStore]:
    state_root = tmp_path / "state"
    store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2001, 8, 27),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=10,
                vendor_code="511990.SH",
                ticker="511990",
                name="华宝添益",
                asset_class="etf",
                exchange="SSE",
                board=None,
                list_date=date(2012, 12, 27),
                delist_date=None,
                is_active=True,
                etf_category="money_market",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=0,
            ),
            InstrumentMasterRow(
                instrument_id=11,
                vendor_code="511880.SH",
                ticker="511880",
                name="银华日利",
                asset_class="etf",
                exchange="SSE",
                board=None,
                list_date=date(2013, 4, 1),
                delist_date=None,
                is_active=True,
                etf_category="money_market",
                settlement_cycle=0,
                price_limit_rate=0.10,
                nav_lag_days=0,
            ),
        ]
    )
    days = []
    cur = date(2026, 1, 1)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    return store, cat_store


def test_pledge_ratio_decimal_and_passes_dq_gate(tmp_path: Path) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    fri = date(2026, 5, 15)
    client = _StubClient(
        {
            "pledge_stat": pl.DataFrame(
                {
                    "ts_code": ["600519.SH"],
                    "end_date": ["20260515"],
                    "pledge_ratio": [18.5],
                    "total_share": [125_620.0],
                }
            )
        }
    )
    df = fetch_corp_equity_pledge_weekly_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        trade_dates=[fri],
    )
    assert df.height == 1
    assert df["pledge_ratio"].item() == pytest.approx(0.185)
    gate = LakeDQGateService(catalog_store=cat_store)
    outcome = gate.evaluate("corp_equity_pledge_weekly", df)
    assert outcome.status == "ready"
    assert outcome.business_issues == ()


def test_ref_dividend_base_share_scales_wan_shares_to_shares(tmp_path: Path) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    client = _StubClient(
        {
            "dividend": pl.DataFrame(
                {
                    "ts_code": ["600519.SH"],
                    "ann_date": ["20260501"],
                    "imp_ann_date": ["20260601"],
                    "ex_date": ["20260610"],
                    "end_date": ["20251231"],
                    "base_date": ["20260609"],
                    "record_date": ["20260609"],
                    "pay_date": ["20260610"],
                    "cash_div_tax": [30.0],
                    "stk_div": [0.0],
                    "stk_bo_rate": [0.0],
                    "stk_co_rate": [0.0],
                    "base_share": [125_620.0],  # 万股
                    "div_proc": ["实施"],
                    "update_flag": ["1"],
                }
            )
        }
    )
    df = fetch_ref_dividend_range(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        target_date=date(2026, 6, 1),
    )
    assert df.height == 1
    assert df["base_shares"].item() == pytest.approx(1_256_200_000.0)


def test_money_market_etf_100_yuan_quote_premium_normalized(tmp_path: Path) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    day = date(2026, 5, 11)
    client = _StubClient(
        {
            "fund_daily": pl.DataFrame(
                {
                    "ts_code": ["511990.SH", "511880.SH"],
                    "trade_date": ["20260511", "20260511"],
                    "open": [100.01, 100.50],
                    "high": [100.02, 100.60],
                    "low": [99.99, 100.40],
                    "close": [100.01, 100.55],
                    "pre_close": [100.00, 100.50],
                    "vol": [10000.0, 10000.0],
                    "amount": [1_000_000.0, 1_005_000.0],
                }
            ),
            "fund_adj": pl.DataFrame(
                {
                    "ts_code": ["511990.SH", "511880.SH"],
                    "trade_date": ["20260511", "20260511"],
                    "adj_factor": [1.0, 1.0],
                }
            ),
            "etf_limit": pl.DataFrame(
                {
                    "ts_code": ["511990.SH", "511880.SH"],
                    "trade_date": ["20260511", "20260511"],
                    "up_limit": [110.000, 110.550],
                    "down_limit": [90.000, 90.450],
                }
            ),
            "etf_share_size": pl.DataFrame(
                {
                    "ts_code": ["511990.SH", "511880.SH"],
                    "trade_date": ["20260511", "20260511"],
                    "nav": [1.0000, 1.0052],  # 1-yuan NAV vs 100-yuan quote!
                    "total_share": [100_000.0, 200_000.0],
                }
            ),
        }
    )
    bars = fetch_etf_bar_daily_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[day],
    )
    navs = fetch_etf_nav_daily_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[day],
    )
    assert "unit_nav" not in bars.columns
    assert "fund_shares" not in bars.columns
    bars_by_id = {r["instrument_id"]: r for r in bars.to_dicts()}
    navs_by_id = {r["instrument_id"]: r for r in navs.to_dicts()}
    # 511990.SH (id=10) & 511880.SH (id=11): 100-yuan quote in etf_bar_daily,
    # raw 1-yuan unit_nav in etf_nav_daily with D+1 PRE_OPEN available_date.
    assert bars_by_id[10]["close"] == pytest.approx(100.01)
    assert navs_by_id[10]["unit_nav"] == pytest.approx(1.0000)
    assert navs_by_id[10]["fund_shares"] == pytest.approx(1_000_000_000.0)
    assert navs_by_id[10]["available_date"] == date(2026, 5, 12)
    assert navs_by_id[10]["share_available_date"] == date(2026, 5, 12)

    assert bars_by_id[11]["close"] == pytest.approx(100.55)
    assert navs_by_id[11]["unit_nav"] == pytest.approx(1.0052)
    assert navs_by_id[11]["fund_shares"] == pytest.approx(2_000_000_000.0)
    p_990 = bars_by_id[10]["close"] / (navs_by_id[10]["unit_nav"] * 100.0) - 1.0
    p_880 = bars_by_id[11]["close"] / (navs_by_id[11]["unit_nav"] * 100.0) - 1.0
    assert abs(p_990) < 0.02
    assert p_990 == pytest.approx(100.01 / 100.0 - 1.0)
    assert abs(p_880) < 0.02
    assert p_880 == pytest.approx(100.55 / 100.52 - 1.0)


def test_equity_moneyflow_computes_real_net_amount_rate(tmp_path: Path) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    day = date(2026, 5, 11)
    client = _StubClient(
        {
            "moneyflow": pl.DataFrame(
                {
                    "ts_code": ["600519.SH"],
                    "trade_date": ["20260511"],
                    "buy_sm_amount": [100.0],
                    "sell_sm_amount": [100.0],
                    "buy_md_amount": [200.0],
                    "sell_md_amount": [200.0],
                    "buy_lg_amount": [300.0],
                    "sell_lg_amount": [200.0],
                    "buy_elg_amount": [400.0],
                    "sell_elg_amount": [300.0],
                    "net_mf_amount": [
                        200.0
                    ],  # 万元; total turnover = 0.5*(1000+800)=900万元
                }
            )
        }
    )
    df = fetch_equity_moneyflow_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[day],
    )
    assert df.height == 1
    assert df["net_amount_rate"].item() == pytest.approx(200.0 / 900.0)


def test_fundamental_store_accepts_both_balance_and_balancesheet(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    lake_root = tmp_path / "lake"
    writer = LakePartitionWriter(lake_root=lake_root, catalog_store=cat_store)
    writer.write_partition(
        "fin_statement_vintages",
        pl.DataFrame(
            {
                "instrument_id": [1],
                "period_end_date": [date(2026, 3, 31)],
                "available_date": [date(2026, 4, 29)],
                "first_ann_date": [date(2026, 4, 28)],
                "ann_date": [date(2026, 4, 28)],
                "statement_type": ["balance"],
                "report_type": [1],
                "update_flag": [0],
                "total_revenue": [None],
                "operating_profit": [None],
                "net_profit_parent": [None],
                "basic_eps": [None],
                "total_assets": [2e11],
                "total_liabilities": [5e10],
                "parent_equity": [1.5e11],
                "operating_cash_flow": [None],
            }
        ),
        partition_key="2026",
    )
    reader = LakePartitionReader(lake_root=lake_root)
    query = LakeQueryService(
        cache=LakeHotCache(reader=reader, catalog_store=cat_store),
        reference_store=ref_store,
    )
    fstore = FundamentalStore(lake_query=query, catalog_store=cat_store)
    clock = QueryClock.pre_open(date(2026, 5, 5))
    assert fstore.get_financial_raw(clock=clock, statement_type="balance").height == 1
    assert (
        fstore.get_financial_raw(clock=clock, statement_type="balancesheet").height == 1
    )
