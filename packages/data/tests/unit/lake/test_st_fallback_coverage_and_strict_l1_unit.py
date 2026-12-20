"""TDD tests for local-213 T1.4: ST fallback, 99% coverage, strict L1 & enum guards."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.errors.integrity import CompanionCoverageError
from ditto_data.ingestion.fetchers.equities import fetch_equity_daily_dates
from ditto_data.lake.schemas import validate_and_align_frame
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_kernel.reference import InstrumentMasterRow


class _StubClient:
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
                ts_code="600001.SH",
                ticker="600001",
                name="正常名",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2000, 1, 4),
                delist_date=None,
                is_active=True,
            ),
            InstrumentMasterRow(
                instrument_id=2,
                ts_code="600002.SH",
                ticker="600002",
                name="正常名二",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=date(2000, 1, 4),
                delist_date=None,
                is_active=True,
            ),
        ]
    )
    days = []
    cur = date(2015, 1, 1)
    while cur <= date(2026, 12, 31):
        days.append((cur, cur.weekday() < 5))
        cur += timedelta(days=1)
    store.upsert_trading_calendar("SSE", days)
    return store, cat_store


def test_st_fallback_tier2_bak_basic_when_stock_st_empty(tmp_path: Path) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    day = date(2026, 7, 9)
    client = _StubClient(
        {
            "daily": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600002.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "open": [10.0, 20.0],
                    "high": [10.5, 21.0],
                    "low": [9.8, 19.5],
                    "close": [10.2, 20.5],
                    "pre_close": [10.0, 20.0],
                    "vol": [1000.0, 1000.0],
                    "amount": [10200.0, 20500.0],
                }
            ),
            "adj_factor": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600002.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "adj_factor": [1.0, 1.0],
                }
            ),
            "stk_limit": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600002.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "up_limit": [11.00, 22.00],
                    "down_limit": [9.00, 18.00],
                }
            ),
            "stock_st": pl.DataFrame(),
            "bak_basic": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600002.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "name": ["*ST测试", "正常股"],
                }
            ),
        }
    )
    frame = fetch_equity_daily_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[day],
    )
    by_code = {r["ticker"]: r for r in frame.to_dicts()}
    assert by_code["600001.SH"]["is_st"] is True
    assert by_code["600002.SH"]["is_st"] is False
    anomalies = cat_store.list_dq_anomalies(dataset_key="eq_bars_daily")
    assert any(a.rule_code == "STOCK_ST_FALLBACK_ACTIVATED" for a in anomalies)


def test_st_fallback_tier3_namechange_half_open_pre_2016(tmp_path: Path) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    d_in = date(2015, 6, 1)
    d_end = date(2015, 6, 2)  # right-open end_date -> no longer ST
    client = _StubClient(
        {
            "daily": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600001.SH"],
                    "trade_date": ["20150601", "20150602"],
                    "open": [10.0, 10.0],
                    "high": [10.5, 11.0],
                    "low": [9.5, 9.5],
                    "close": [10.2, 10.5],
                    "pre_close": [10.0, 10.0],
                    "vol": [1000.0, 1000.0],
                    "amount": [10200.0, 10500.0],
                }
            ),
            "adj_factor": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600001.SH"],
                    "trade_date": ["20150601", "20150602"],
                    "adj_factor": [1.0, 1.0],
                }
            ),
            "stk_limit": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600001.SH"],
                    "trade_date": ["20150601", "20150602"],
                    "up_limit": [10.50, 11.00],
                    "down_limit": [9.50, 9.00],
                }
            ),
            "stock_st": pl.DataFrame(),
            "bak_basic": pl.DataFrame(),
            "namechange": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600001.SH"],
                    "name": ["*ST旧名", "摘帽新名"],
                    "start_date": ["20150501", "20150602"],
                    "end_date": ["20150602", None],
                }
            ),
        }
    )
    frame = fetch_equity_daily_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[d_in, d_end],
    )
    by_day = {r["trade_date"]: r for r in frame.to_dicts()}
    assert by_day[d_in]["is_st"] is True
    assert by_day[d_in]["limit_rule"] == "st_5pct"
    assert by_day[d_end]["is_st"] is False
    assert by_day[d_end]["limit_rule"] == "main_10pct"


def test_companion_coverage_gate_rejects_partial_adj_factor_and_stk_limit(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    day = date(2026, 7, 9)
    daily = pl.DataFrame(
        {
            "ts_code": ["600001.SH", "600002.SH"],
            "trade_date": ["20260709", "20260709"],
            "open": [10.0, 20.0],
            "high": [10.5, 21.0],
            "low": [9.8, 19.5],
            "close": [10.2, 20.5],
            "pre_close": [10.0, 20.0],
            "vol": [1000.0, 1000.0],
            "amount": [10200.0, 20500.0],
        }
    )
    # Only 1 of 2 stocks has adj_factor (50% < 99%)
    client_missing_adj = _StubClient(
        {
            "daily": daily,
            "adj_factor": pl.DataFrame(
                {
                    "ts_code": ["600001.SH"],
                    "trade_date": ["20260709"],
                    "adj_factor": [1.0],
                }
            ),
            "stk_limit": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600002.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "up_limit": [11.0, 22.0],
                    "down_limit": [9.0, 18.0],
                }
            ),
            "stock_st": pl.DataFrame(
                {"ts_code": ["600001.SH"], "trade_date": ["20260709"], "name": ["ST1"]}
            ),
        }
    )
    with pytest.raises(CompanionCoverageError, match="adj_factor"):
        fetch_equity_daily_dates(
            client=cast("TushareClient", client_missing_adj),
            reference_store=ref_store,
            catalog_store=cat_store,
            trade_dates=[day],
        )

    # Only 1 of 2 stocks has stk_limit (50% < 99%)
    client_missing_lim = _StubClient(
        {
            "daily": daily,
            "adj_factor": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600002.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "adj_factor": [1.0, 1.0],
                }
            ),
            "stk_limit": pl.DataFrame(
                {
                    "ts_code": ["600001.SH"],
                    "trade_date": ["20260709"],
                    "up_limit": [11.0],
                    "down_limit": [9.0],
                }
            ),
            "stock_st": pl.DataFrame(
                {"ts_code": ["600001.SH"], "trade_date": ["20260709"], "name": ["ST1"]}
            ),
        }
    )
    with pytest.raises(CompanionCoverageError, match="up_limit"):
        fetch_equity_daily_dates(
            client=cast("TushareClient", client_missing_lim),
            reference_store=ref_store,
            catalog_store=cat_store,
            trade_dates=[day],
        )


def test_l1_strict_cast_and_enum_domain_guards() -> None:
    dirty_numeric = pl.DataFrame(
        {
            "instrument_id": [1],
            "trade_date": [date(2026, 7, 9)],
            "ticker": ["600001.SH"],
            "board": ["main"],
            "open": [10.0],
            "high": [11.0],
            "low": [9.5],
            "close": ["not_a_number"],
            "pre_close": [10.0],
            "volume": [1000.0],
            "amount": [10000.0],
            "adj_factor": [1.0],
            "up_limit": [11.0],
            "down_limit": [9.0],
            "limit_rule": ["main_10pct"],
            "limit_source": ["exchange"],
            "is_suspended": [False],
            "is_st": [False],
            "is_limit_up": [False],
            "is_limit_down": [False],
            "is_one_word_limit": [False],
            "adj_status": ["OK"],
            "source": ["tushare"],
        }
    )
    with pytest.raises(ValueError, match="strict cast"):
        validate_and_align_frame("eq_bars_daily", dirty_numeric)

    chinese_board = dirty_numeric.with_columns(
        pl.lit(10.5).alias("close"),
        pl.lit("主板").alias("board"),
    )
    with pytest.raises(ValueError, match="board"):
        validate_and_align_frame("eq_bars_daily", chinese_board)

    bad_stmt = pl.DataFrame(
        {
            "instrument_id": [1],
            "ticker": ["600001.SH"],
            "period_end_date": [date(2026, 3, 31)],
            "first_ann_date": [date(2026, 4, 28)],
            "ann_date": [date(2026, 4, 28)],
            "statement_type": ["balancesheet"],
            "report_type": [1],
            "update_flag": [0],
            "total_revenue": [1e9],
            "operating_profit": [1e8],
            "net_profit_parent": [1e8],
            "basic_eps": [1.0],
            "total_assets": [1e10],
            "total_liabilities": [5e9],
            "parent_equity": [5e9],
            "operating_cash_flow": [2e8],
        }
    )
    with pytest.raises(ValueError, match="statement_type"):
        validate_and_align_frame("fin_statements_pit", bad_stmt)


def test_unrestricted_ipo_excluded_from_limit_coverage_and_st_uncovered_records_l3(
    tmp_path: Path,
) -> None:
    ref_store, cat_store = _seed_stores(tmp_path)
    day = date(2026, 7, 9)
    # Add an unrestricted IPO stock (listed on 2026-07-09)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=3,
                ts_code="600999.SH",
                ticker="600999",
                name="新股测试",
                asset_class="stock",
                exchange="SSE",
                board="main",
                list_date=day,
                delist_date=None,
                is_active=True,
            )
        ]
    )
    # 600001.SH has normal stk_limit; 600999.SH has 99999.99 unrestricted sentinel
    # (which cleans up_limit -> None). All 3 ST tiers empty -> ST_SOURCE_UNCOVERED L3!
    client = _StubClient(
        {
            "daily": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600999.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "open": [10.0, 12.0],
                    "high": [10.5, 18.0],
                    "low": [9.8, 11.5],
                    "close": [10.2, 16.0],
                    "pre_close": [10.0, 10.0],
                    "vol": [1000.0, 5000.0],
                    "amount": [10200.0, 80000.0],
                }
            ),
            "adj_factor": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600999.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "adj_factor": [1.0, 1.0],
                }
            ),
            "stk_limit": pl.DataFrame(
                {
                    "ts_code": ["600001.SH", "600999.SH"],
                    "trade_date": ["20260709", "20260709"],
                    "up_limit": [11.0, 99999.99],
                    "down_limit": [9.0, 0.01],
                }
            ),
            "stock_st": pl.DataFrame(),
            "bak_basic": pl.DataFrame(),
            "namechange": pl.DataFrame(),
        }
    )
    frame = fetch_equity_daily_dates(
        client=cast("TushareClient", client),
        reference_store=ref_store,
        catalog_store=cat_store,
        trade_dates=[day],
    )
    by_code = {r["ticker"]: r for r in frame.to_dicts()}
    assert by_code["600999.SH"]["limit_rule"] == "unrestricted"
    assert by_code["600999.SH"]["up_limit"] is None
    anomalies = cat_store.list_dq_anomalies(dataset_key="eq_bars_daily")
    assert any(a.rule_code == "ST_SOURCE_UNCOVERED" for a in anomalies)
