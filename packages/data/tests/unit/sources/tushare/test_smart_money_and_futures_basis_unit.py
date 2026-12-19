"""Unit tests for SmartMoneyV2TushareAdapter and FuturesBasisTushareAdapter (M4)."""

from __future__ import annotations

from datetime import date
from typing import Any, cast

import polars as pl
import pytest
from ditto_data.sources.tushare.adapters.futures_basis import (
    CFFEX_BASIS_PRODUCTS,
    FuturesBasisTushareAdapter,
)
from ditto_data.sources.tushare.adapters.smart_money_v2 import (
    SmartMoneyV2TushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient


class _StubClient:
    def __init__(self, responses: dict[str, pl.DataFrame]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def query(self, api_name: str, fields: str, **params: Any) -> pl.DataFrame:
        self.calls.append((api_name, params))
        key = f"{api_name}:{params.get('ts_code', '')}"
        if key in self._responses:
            return self._responses[key]
        if api_name in {"fut_basic", "fut_mapping"} and api_name not in self._responses:
            return pl.DataFrame()
        return self._responses[api_name]


@pytest.mark.unit
def test_smart_money_v2_normalizes_units_and_respects_optional_skip() -> None:
    client = _StubClient(
        {
            "stk_holdernumber": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20260420"],
                    "end_date": ["20260331"],
                    "holder_num": [400000.0],
                }
            ),
            "stk_holdertrade": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20260605"],
                    "holder_name": ["股东甲"],
                    "holder_type": ["C"],
                    "in_de": ["DE"],
                    "change_vol": [500000.0],
                    "change_ratio": [0.5],  # % -> 0.005
                    "after_share": [10000000.0],
                    "after_ratio": [5.0],  # % -> 0.05
                    "avg_price": [12.1],
                    "total_share": [200000000.0],
                }
            ),
            "moneyflow_ind_ths": pl.DataFrame(
                {
                    "trade_date": ["20260605"],
                    "ts_code": ["881101.TI"],
                    "industry": ["银行"],
                    "lead_stock": ["平安银行"],
                    "pct_change": [1.5],  # % -> 0.015
                    "company_num": [42],
                    "net_buy_amount": [25.3],  # 亿元 -> 2.53e9
                    "net_sell_amount": [22.87],
                    "net_amount": [2.43],
                }
            ),
            "moneyflow_dc": pl.DataFrame(
                {
                    "trade_date": ["20260605"],
                    "ts_code": ["000001.SZ"],
                    "net_amount": [100.0],  # 万元 -> 1e6
                    "net_amount_rate": [3.28],  # % -> 0.0328
                    "buy_elg_amount": [50.0],
                    "buy_lg_amount": [30.0],
                    "buy_md_amount": [15.0],
                    "buy_sm_amount": [5.0],
                }
            ),
        }
    )

    adapter = SmartMoneyV2TushareAdapter(
        _client=cast(TushareClient, client),
        optional_skip={"moneyflow_dc": True},
    )

    hn = adapter.fetch_holder_number(start_date="2026-01-01", end_date="2026-06-05")
    assert hn["holder_num"][0] == pytest.approx(400000.0)
    assert hn["ann_date"][0] == date(2026, 4, 20)

    ht = adapter.fetch_holder_trade(start_date="2026-06-01", end_date="2026-06-05")
    assert ht["change_ratio"][0] == pytest.approx(0.005)
    assert ht["after_ratio"][0] == pytest.approx(0.05)

    ind = adapter.fetch_industry_flow_ths(trade_date="2026-06-05")
    assert ind["net_buy_amount"][0] == pytest.approx(2.53e9)
    assert ind["net_amount"][0] == pytest.approx(2.43e8)
    assert ind["pct_change"][0] == pytest.approx(0.015)

    # Skipped endpoint makes zero API calls and returns empty typed DataFrame
    dc = adapter.fetch_moneyflow_dc(trade_date="2026-06-05")
    assert dc.is_empty()
    assert all(api != "moneyflow_dc" for api, _ in client.calls)

    # Non-skipped adapter converts 万元 -> 元 and % -> decimal
    active_adapter = SmartMoneyV2TushareAdapter(_client=cast(TushareClient, client))
    dc_active = active_adapter.fetch_moneyflow_dc(trade_date="2026-06-05")
    assert dc_active["net_amount"][0] == pytest.approx(1_000_000.0)
    assert dc_active["net_amount_rate"][0] == pytest.approx(0.0328)


@pytest.mark.unit
def test_futures_basis_adapter_computes_cffex_four_products_basis() -> None:
    client = _StubClient(
        {
            "fut_daily:IF.CFX": pl.DataFrame(
                {
                    "ts_code": ["IF.CFX"],
                    "trade_date": ["20260605"],
                    "close": [3980.0],
                    "settle": [3982.0],
                    "vol": [70000.0],
                    "oi": [110000.0],
                }
            ),
            "fut_daily:IC.CFX": pl.DataFrame(
                {
                    "ts_code": ["IC.CFX"],
                    "trade_date": ["20260605"],
                    "close": [5940.0],
                    "settle": [5945.0],
                    "vol": [90000.0],
                    "oi": [120000.0],
                }
            ),
            "fut_daily:IM.CFX": pl.DataFrame(
                {
                    "ts_code": ["IM.CFX"],
                    "trade_date": ["20260605"],
                    "close": [5880.0],
                    "settle": [5885.0],
                    "vol": [180000.0],
                    "oi": [210000.0],
                }
            ),
            "fut_daily:IH.CFX": pl.DataFrame(
                {
                    "ts_code": ["IH.CFX"],
                    "trade_date": ["20260605"],
                    "close": [2690.0],
                    "settle": [2692.0],
                    "vol": [35000.0],
                    "oi": [50000.0],
                }
            ),
        }
    )
    spot_indices = pl.DataFrame(
        {
            "index_code": ["000300.SH", "000905.SH", "000852.SH", "000016.SH"],
            "trade_date": [date(2026, 6, 5)] * 4,
            "close": [4000.0, 6000.0, 6000.0, 2700.0],
        }
    )

    adapter = FuturesBasisTushareAdapter(_client=cast(TushareClient, client))
    basis_df = adapter.fetch_basis(
        start_date=date(2026, 6, 5),
        end_date=date(2026, 6, 5),
        spot_index_daily=spot_indices,
    )

    assert len(CFFEX_BASIS_PRODUCTS) == 4
    assert basis_df.height == 4
    by_prod = {r["product"]: r for r in basis_df.to_dicts()}
    assert by_prod["IF"]["basis"] == pytest.approx(-20.0)
    assert by_prod["IF"]["basis_rate"] == pytest.approx(-0.005)
    assert by_prod["IM"]["basis_rate"] == pytest.approx(-0.02)
    assert by_prod["IM"]["annualized_basis_rate"] == pytest.approx(
        -0.02 * (252.0 / 21.0)
    )


@pytest.mark.unit
def test_smart_money_v2_optional_skip_empty_and_missing_columns() -> None:
    empty_client = _StubClient(
        {
            "stk_holdernumber": pl.DataFrame(),
            "stk_holdertrade": pl.DataFrame(),
            "moneyflow_ind_ths": pl.DataFrame(),
            "moneyflow_dc": pl.DataFrame(),
        }
    )
    skipped = SmartMoneyV2TushareAdapter(
        _client=cast(TushareClient, empty_client),
        optional_skip={
            "stk_holdernumber": True,
            "stk_holdertrade": True,
            "moneyflow_ind_ths": True,
            "moneyflow_dc": True,
        },
    )
    assert skipped.fetch_holder_number(ts_code="000001.SZ").is_empty()
    assert skipped.fetch_holder_trade(ann_date="2026-06-05").is_empty()
    assert skipped.fetch_industry_flow_ths(trade_date="2026-06-05").is_empty()
    assert skipped.fetch_moneyflow_dc(trade_date="2026-06-05").is_empty()
    assert empty_client.calls == []

    active = SmartMoneyV2TushareAdapter(_client=cast(TushareClient, empty_client))
    assert active.fetch_holder_number(ts_code="000001.SZ").is_empty()
    assert active.fetch_holder_trade(
        ts_code="000001.SZ", ann_date="2026-06-05"
    ).is_empty()
    assert active.fetch_industry_flow_ths(
        start_date="2026-06-01", end_date="2026-06-05"
    ).is_empty()
    assert active.fetch_moneyflow_dc(
        ts_code="000001.SZ", start_date="2026-06-01", end_date="2026-06-05"
    ).is_empty()

    # Partial columns exercise _opt_* fallback literals
    sparse_client = _StubClient(
        {
            "stk_holdernumber": pl.DataFrame(
                {
                    "ts_code": ["000001.SZ"],
                    "ann_date": ["20260605"],
                    "end_date": ["20260331"],
                }
            ),
            "moneyflow_ind_ths": pl.DataFrame(
                {"trade_date": ["20260605"], "ts_code": ["881101.TI"]}
            ),
        }
    )
    sparse = SmartMoneyV2TushareAdapter(_client=cast(TushareClient, sparse_client))
    hn_sparse = sparse.fetch_holder_number(ts_code="000001.SZ")
    assert hn_sparse["holder_num"][0] is None
    ind_sparse = sparse.fetch_industry_flow_ths(trade_date="2026-06-05")
    assert ind_sparse["company_num"][0] is None
    assert ind_sparse["industry"][0] is None

    # FuturesBasisTushareAdapter empty response + inverted date range
    empty_fut_client = _StubClient({"fut_daily": pl.DataFrame()})
    fb = FuturesBasisTushareAdapter(_client=cast(TushareClient, empty_fut_client))
    assert fb.fetch_basis(
        start_date=date(2026, 6, 5),
        end_date=date(2026, 6, 5),
        spot_index_daily=pl.DataFrame(
            {"index_code": [], "trade_date": [], "close": []},
            schema={
                "index_code": pl.String,
                "trade_date": pl.Date,
                "close": pl.Float64,
            },
        ),
    ).is_empty()
