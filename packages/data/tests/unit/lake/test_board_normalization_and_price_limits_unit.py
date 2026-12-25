"""TDD tests for local-213 T1.3: board normalization and stock/ETF price limits."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers.equities import fetch_equity_daily_dates
from ditto_data.ingestion.fetchers.etfs import fetch_etf_bar_daily_dates
from ditto_data.lake.price_limits import (
    _is_unrestricted_sentinel,
    _opt_finite_float,
    apply_etf_price_limits,
    apply_stock_price_limits,
    derive_etf_limit_flags,
    derive_stock_limit_flags,
    normalize_cn_equity_board,
    resolve_etf_limit_rule,
    resolve_stock_limit_rule,
)
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.adapters.etf import ETFTushareAdapter
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.transport.pagination import resolve_page_size
from ditto_kernel.reference import InstrumentMasterRow


class _DispatchTushareClient:
    def __init__(self, responses: dict[str, pl.DataFrame]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, str | None, dict[str, Any]]] = []

    def query(
        self,
        api_name: str,
        fields: str | None = None,
        **params: Any,
    ) -> pl.DataFrame:
        self.calls.append((api_name, fields, params))
        df = self._responses.get(api_name, pl.DataFrame())
        if not df.is_empty() and "trade_date" in params and "trade_date" in df.columns:
            return df.filter(pl.col("trade_date") == params["trade_date"])
        return df

    def query_each(
        self,
        items: list[Any],
        fn: Any,
    ) -> list[pl.DataFrame]:
        return [fn(self, item) for item in items]


def _seed_stores(tmp_path: Path) -> tuple[ReferenceStore, LakeCatalogStore]:
    state_root = tmp_path / "state"
    store = ReferenceStore(state_root)
    cat_store = LakeCatalogStore(state_root)
    store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1,
                vendor_code="600001.SH",
                ticker="600001",
                name="ST测试",
                asset_class="stock",
                exchange="SSE",
                board="主板",  # Chinese label to verify normalization at ingestion
                list_date=date(2000, 1, 4),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                vendor_code="302001.SZ",
                ticker="302001",
                name="创业302",
                asset_class="stock",
                exchange="SZSE",
                board=None,
                list_date=date(2025, 1, 10),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=3,
                vendor_code="689009.SH",
                ticker="689009",
                name="九号公司",
                asset_class="stock",
                exchange="SSE",
                board="CDR",
                list_date=date(2020, 10, 29),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=4,
                vendor_code="600999.SH",
                ticker="600999",
                name="新股测试",
                asset_class="stock",
                exchange="SSE",
                board="主板",
                list_date=date(2026, 7, 9),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=10,
                vendor_code="510300.SH",
                ticker="510300",
                name="沪深300ETF",
                asset_class="etf",
                exchange="SSE",
                board=None,
                list_date=date(2012, 5, 28),
                delist_date=None,
                is_active=True,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.10,
                nav_lag_days=0,
            ),
            InstrumentMasterRow(
                instrument_id=11,
                vendor_code="588000.SH",
                ticker="588000",
                name="科创50ETF",
                asset_class="etf",
                exchange="SSE",
                board=None,
                list_date=date(2020, 11, 16),
                delist_date=None,
                is_active=True,
                etf_category="broad_equity",
                settlement_cycle=1,
                price_limit_rate=0.20,
                nav_lag_days=0,
            ),
        ]
    )
    days = []
    cur = date(2006, 1, 1)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    return store, cat_store


def test_normalize_cn_equity_board_chinese_and_prefix_rules() -> None:
    assert normalize_cn_equity_board("主板", "600519.SH") == "main"
    assert normalize_cn_equity_board("中小板", "002594.SZ") == "main"
    assert normalize_cn_equity_board("创业板", "300750.SZ") == "chinext"
    assert normalize_cn_equity_board("科创板", "688981.SH") == "star"
    assert normalize_cn_equity_board("CDR", "689009.SH") == "star"
    assert normalize_cn_equity_board("北交所", "920001.BJ") == "bse"
    assert normalize_cn_equity_board(None, "302001.SZ") == "chinext"
    assert normalize_cn_equity_board(None, "689009.SH") == "star"
    assert normalize_cn_equity_board(None, "830001.BJ") == "bse"
    assert normalize_cn_equity_board(None, "000001.SZ") == "main"


def test_stock_price_limits_2026_07_06_regime_sentinel_and_divergence(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    d_before = date(2026, 7, 1)
    d_after = date(2026, 7, 9)

    daily = pl.DataFrame(
        {
            "ts_code": [
                "600001.SH",
                "600001.SH",
                "302001.SZ",
                "689009.SH",
                "600999.SH",
            ],
            "trade_date": [
                "20260701",
                "20260709",
                "20260709",
                "20260709",
                "20260709",
            ],
            "open": [10.0, 10.0, 20.0, 50.0, 12.0],
            "high": [10.5, 11.0, 24.0, 60.0, 18.0],
            "low": [9.8, 9.8, 19.5, 48.0, 11.5],
            "close": [10.5, 11.0, 22.0, 55.0, 16.0],
            "pre_close": [10.0, 10.0, 20.0, 50.0, 10.0],
            "vol": [1000.0, 1000.0, 2000.0, 1500.0, 5000.0],
            "amount": [10000.0, 10500.0, 44000.0, 82500.0, 80000.0],
        }
    )
    adj = pl.DataFrame(
        {
            "ts_code": [
                "600001.SH",
                "600001.SH",
                "302001.SZ",
                "689009.SH",
                "600999.SH",
            ],
            "trade_date": [
                "20260701",
                "20260709",
                "20260709",
                "20260709",
                "20260709",
            ],
            "adj_factor": [1.0, 1.0, 1.0, 1.0, 1.0],
        }
    )
    stk_limit = pl.DataFrame(
        {
            "ts_code": [
                "600001.SH",
                "600001.SH",
                "302001.SZ",
                "689009.SH",
                "600999.SH",
            ],
            "trade_date": [
                "20260701",
                "20260709",
                "20260709",
                "20260709",
                "20260709",
            ],
            # 600001.SH: 5% before 2026-07-06, 10% on 2026-07-09
            # 302001.SZ: diverge by 0.50 from rule (24.00) to trigger L3 check
            # 600999.SH: unrestricted sentinel 99999.99
            "up_limit": [10.50, 11.00, 24.50, 60.00, 99999.99],
            "down_limit": [9.50, 9.00, 16.00, 40.00, 0.01],
        }
    )
    stock_st = pl.DataFrame(
        {
            "ts_code": ["600001.SH", "600001.SH"],
            "trade_date": ["20260701", "20260709"],
            "name": ["ST测试", "ST测试"],
        }
    )
    client = _DispatchTushareClient(
        {
            "daily": daily,
            "adj_factor": adj,
            "stk_limit": stk_limit,
            "stock_st": stock_st,
        }
    )
    frame = fetch_equity_daily_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[d_before, d_after],
    )
    assert "ticker" not in frame.columns
    assert "board" not in frame.columns
    assert "is_limit_up" not in frame.columns
    assert "is_limit_down" not in frame.columns
    assert "is_one_word_limit" not in frame.columns

    derived = derive_stock_limit_flags(frame)
    by_key = {(r["instrument_id"], r["trade_date"]): r for r in derived.to_dicts()}

    assert by_key[(1, d_before)]["limit_rule"] == "st_5pct"
    assert by_key[(1, d_before)]["limit_source"] == "exchange"
    assert by_key[(1, d_after)]["limit_rule"] == "main_st_10pct"
    assert by_key[(1, d_after)]["is_limit_up"] is True

    assert by_key[(2, d_after)]["limit_rule"] == "chinext_20pct"
    assert by_key[(3, d_after)]["limit_rule"] == "star_20pct"

    ipo_row = by_key[(4, d_after)]
    assert ipo_row["up_limit"] is None
    assert ipo_row["down_limit"] is None
    assert ipo_row["is_limit_up"] is False
    assert ipo_row["is_limit_down"] is False
    assert ipo_row["limit_rule"] == "unrestricted"
    assert ipo_row["limit_source"] == "exchange"

    anomalies = cat_store.list_dq_anomalies(dataset_key="eq_bar_daily")
    assert any(a.rule_code == "PRICE_LIMIT_RULE_DIVERGENCE" for a in anomalies)


def test_stock_price_limits_pre_2007_rule_fallback(tmp_path: Path) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    d_old = date(2006, 5, 10)
    client = _DispatchTushareClient(
        {
            "daily": pl.DataFrame(
                {
                    "ts_code": ["600001.SH"],
                    "trade_date": ["20060510"],
                    "open": [10.0],
                    "high": [11.0],
                    "low": [9.9],
                    "close": [11.0],
                    "pre_close": [10.0],
                    "vol": [1000.0],
                    "amount": [10500.0],
                }
            ),
            "adj_factor": pl.DataFrame(
                {
                    "ts_code": ["600001.SH"],
                    "trade_date": ["20060510"],
                    "adj_factor": [1.0],
                }
            ),
            "stk_limit": pl.DataFrame(),
            "namechange": pl.DataFrame(
                {
                    "ts_code": ["600001.SH"],
                    "name": ["正常测试"],
                    "start_date": ["20000104"],
                    "end_date": ["20200101"],
                }
            ),
        }
    )
    frame = fetch_equity_daily_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[d_old],
        namechange=client._responses["namechange"],
    )
    row = derive_stock_limit_flags(frame).to_dicts()[0]
    assert row["limit_source"] == "rule_fallback"
    assert row["limit_rule"] == "main_10pct"
    assert row["up_limit"] == 11.00
    assert row["down_limit"] == 9.00
    assert row["is_limit_up"] is True


def test_etf_price_limits_exchange_2026_vs_fallback_2018_and_adapter(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)

    # Direct adapter test for fetch_etf_limit
    etf_lim_raw = pl.DataFrame(
        {
            "ts_code": ["510300.SH", "588000.SH"],
            "trade_date": ["20260709", "20260709"],
            "pre_close": [4.000, 1.000],
            "up_limit": [4.400, 1.250],  # 588000 diverges from 1.200 rule -> L3 alert
            "down_limit": [3.600, 0.800],
        }
    )
    adapter_client = _DispatchTushareClient({"etf_limit": etf_lim_raw})
    adapter = ETFTushareAdapter(
        settings=DataSourceSettings(tushare_token="test"),
        _client=cast("TushareClient", adapter_client),
    )
    lim_df = adapter.fetch_etf_limit(trade_date="2026-07-09")
    assert lim_df.height == 2
    assert adapter_client.calls[0][0] == "etf_limit"

    # End-to-end fetch_etf_daily_dates: 2018 (rule_fallback) + 2026 (exchange)
    d_2018 = date(2018, 6, 1)
    d_2026 = date(2026, 7, 9)
    client = _DispatchTushareClient(
        {
            "fund_daily": pl.DataFrame(
                {
                    "ts_code": ["510300.SH", "510300.SH", "588000.SH"],
                    "trade_date": ["20180601", "20260709", "20260709"],
                    "open": [3.500, 4.000, 1.000],
                    "high": [3.850, 4.400, 1.250],
                    "low": [3.450, 3.950, 0.990],
                    "close": [3.850, 4.400, 1.100],
                    "pre_close": [3.500, 4.000, 1.000],
                    "vol": [10000.0, 20000.0, 15000.0],
                    "amount": [36000.0, 84000.0, 16500.0],
                }
            ),
            "fund_adj": pl.DataFrame(
                {
                    "ts_code": ["510300.SH", "510300.SH", "588000.SH"],
                    "trade_date": ["20180601", "20260709", "20260709"],
                    "adj_factor": [1.0, 1.0, 1.0],
                }
            ),
            "etf_limit": etf_lim_raw,
        }
    )
    frame = fetch_etf_bar_daily_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[d_2018, d_2026],
    )
    assert "ticker" not in frame.columns
    assert "is_limit_up" not in frame.columns
    assert "unit_nav" not in frame.columns
    assert "fund_shares" not in frame.columns

    derived = derive_etf_limit_flags(frame)
    by_key = {(r["instrument_id"], r["trade_date"]): r for r in derived.to_dicts()}

    row_2018 = by_key[(10, d_2018)]
    assert row_2018["limit_source"] == "rule_fallback"
    assert row_2018["limit_rule"] == "etf_10pct"
    assert row_2018["up_limit"] == 3.850
    assert row_2018["down_limit"] == 3.150
    assert row_2018["is_limit_up"] is True

    row_2026 = by_key[(10, d_2026)]
    assert row_2026["limit_source"] == "exchange"
    assert row_2026["up_limit"] == 4.400
    assert row_2026["down_limit"] == 3.600
    assert row_2026["is_limit_up"] is True

    anomalies = cat_store.list_dq_anomalies(dataset_key="etf_bar_daily")
    assert any(a.rule_code == "PRICE_LIMIT_RULE_DIVERGENCE" for a in anomalies)


def test_ipo_open_dates_across_holiday_etf_sentinel_and_etf_limit_page_size() -> None:
    assert resolve_page_size("etf_limit") == 5000

    # IPO listed Thu 2026-04-30; May 1-5 holiday; trading day 5 is Thu 2026-05-11
    # (11 calendar days > 7, yet only 5th trading day -> must stay unrestricted!)
    open_dates = [
        date(2026, 4, 30),
        date(2026, 5, 6),
        date(2026, 5, 7),
        date(2026, 5, 8),
        date(2026, 5, 11),
        date(2026, 5, 12),
    ]
    stock_df = pl.DataFrame(
        {
            "instrument_id": [1, 1],
            "ts_code": ["600999.SH", "600999.SH"],
            "trade_date": [date(2026, 5, 11), date(2026, 5, 12)],
            "board": ["main", "main"],
            "list_date": [date(2026, 4, 30), date(2026, 4, 30)],
            "is_st": [False, False],
            "open": [12.0, 12.0],
            "high": [16.0, 13.2],
            "low": [11.0, 11.8],
            "close": [15.0, 13.2],
            "pre_close": [10.0, 12.0],
            "up_limit": [None, None],
            "down_limit": [None, None],
        }
    )
    out_stock, _ = apply_stock_price_limits(stock_df, open_dates=open_dates)
    rows = {r["trade_date"]: r for r in out_stock.to_dicts()}
    assert rows[date(2026, 5, 11)]["limit_rule"] == "unrestricted"
    assert rows[date(2026, 5, 11)]["up_limit"] is None
    assert rows[date(2026, 5, 12)]["limit_rule"] == "main_10pct"
    assert rows[date(2026, 5, 12)]["up_limit"] == 13.20

    # ETF unrestricted sentinel 99999.99 -> cleaned to None / unrestricted / exchange
    etf_df = pl.DataFrame(
        {
            "instrument_id": [10],
            "ts_code": ["510300.SH"],
            "trade_date": [date(2026, 7, 9)],
            "close": [4.500],
            "pre_close": [4.000],
            "limit_pct": [0.10],
            "up_limit": [99999.99],
            "down_limit": [0.001],
        }
    )
    out_etf, _ = apply_etf_price_limits(etf_df)
    etf_row = out_etf.to_dicts()[0]
    assert etf_row["up_limit"] is None
    assert etf_row["down_limit"] is None
    assert etf_row["limit_rule"] == "unrestricted"
    assert etf_row["limit_source"] == "exchange"
    assert etf_row["is_limit_up"] is False
    assert etf_row["is_limit_down"] is False

    # Pre-2020 ChiNext, BSE, ETF 30%, sentinel w/o pre_close, NaN float, ex-date filter
    assert resolve_stock_limit_rule(
        board="chinext",
        is_st=False,
        trade_date=date(2019, 6, 1),
        list_date=date(2019, 6, 1),
    ) == ("ipo_44pct", 0.44)
    assert resolve_stock_limit_rule(
        board="chinext",
        is_st=True,
        trade_date=date(2019, 6, 10),
        list_date=date(2018, 1, 1),
    ) == ("st_5pct", 0.05)
    assert resolve_stock_limit_rule(
        board="chinext",
        is_st=False,
        trade_date=date(2019, 6, 10),
        list_date=date(2018, 1, 1),
    ) == ("chinext_10pct", 0.10)
    assert resolve_stock_limit_rule(
        board="bse",
        is_st=False,
        trade_date=date(2026, 5, 11),
        list_date=date(2026, 5, 11),
    ) == ("unrestricted", None)
    assert resolve_stock_limit_rule(
        board="bse",
        is_st=False,
        trade_date=date(2026, 5, 12),
        list_date=date(2025, 1, 1),
    ) == ("bse_30pct", 0.30)
    assert resolve_etf_limit_rule(
        ticker="510300.SH",
        trade_date=date(2026, 5, 12),
        master_limit_pct=0.30,
    ) == ("etf_30pct", 0.30)
    assert _is_unrestricted_sentinel(99999.99, None) is True
    assert _opt_finite_float(float("nan")) is None

    # Ex-date suppresses false PRICE_LIMIT_RULE_DIVERGENCE on dividend day
    div_stock = pl.DataFrame(
        {
            "instrument_id": [1],
            "ts_code": ["600001.SH"],
            "trade_date": [date(2026, 7, 9)],
            "board": ["main"],
            "list_date": [date(2020, 1, 1)],
            "is_st": [False],
            "open": [9.5],
            "high": [10.0],
            "low": [9.4],
            "close": [9.8],
            "pre_close": [10.0],
            "up_limit": [10.45],
            "down_limit": [8.55],
        }
    )
    ex_df = pl.DataFrame({"instrument_id": [1], "ex_date": [date(2026, 7, 9)]})
    _, divs_suppressed = apply_stock_price_limits(div_stock, dividend_ex_dates=ex_df)
    assert divs_suppressed == []
    # Malformed ex-date frame missing expected columns degrades safely to empty set
    _, divs_missing_col = apply_stock_price_limits(
        div_stock, dividend_ex_dates=pl.DataFrame({"foo": [1]})
    )
    assert len(divs_missing_col) == 1
