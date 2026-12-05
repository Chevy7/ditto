"""Regression checks for the official Tushare cash-flow fields."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import polars as pl
from ditto_data.sources.tushare.adapters.fundamental import _CASH_FLOW_FIELDS
from ditto_data.sources.tushare.processors.mappings.capital import CASH_FLOW_MAPPING
from ditto_data.sources.tushare.processors.transformer import TushareDataTransformer


def test_request_fields_use_official_cashflow_names() -> None:
    assert "n_cashflow_inv_act" in _CASH_FLOW_FIELDS
    assert "n_cash_flows_fnc_act" in _CASH_FLOW_FIELDS
    assert "n_incr_cash_cash_equ" in _CASH_FLOW_FIELDS
    assert "n_cash_flows_inv_act" not in _CASH_FLOW_FIELDS
    assert "n_cashflow_fnc_act" not in _CASH_FLOW_FIELDS


def test_official_field_names_survive_transform() -> None:
    """The reported net change includes effects beyond the three activity totals."""
    frame = pl.DataFrame(
        {
            "ts_code": ["600000.SH"],
            "end_date": ["20251231"],
            "f_ann_date": ["20260331"],
            "n_cashflow_act": [100.0],
            "n_cashflow_inv_act": [-20.0],
            "n_cash_flows_fnc_act": [-10.0],
            "n_incr_cash_cash_equ": [72.0],
        }
    )
    metrics = SimpleNamespace(data_records=SimpleNamespace(add=lambda *a, **k: None))
    with patch("ditto_data.sources.tushare.processors.transformer.Metrics", metrics):
        result = TushareDataTransformer.transform(frame, "cash_flow", CASH_FLOW_MAPPING)

    row = result.to_dicts()[0]
    assert row["operating_cash_flow"] == 100.0
    assert row["investing_cash_flow"] == -20.0
    assert row["financing_cash_flow"] == -10.0
    assert row["net_cash_flow"] == 72.0


def test_decorative_dead_fields_dropped_from_output() -> None:
    """官方端点已无同名字段且无消费者的三个装饰字段不再出现在输出。"""
    output_columns = CASH_FLOW_MAPPING.output_columns
    assert output_columns is not None  # 显式输出清单契约的前提
    for column in ("depreciation", "interest_paid", "tax_paid"):
        assert column not in output_columns
        assert column not in CASH_FLOW_MAPPING.float_columns


def test_empty_cash_flow_period_keeps_numeric_net_cash_flow() -> None:
    empty = TushareDataTransformer.transform(
        pl.DataFrame(), "cash_flow", CASH_FLOW_MAPPING
    )
    assert empty.height == 0
    assert empty.schema["net_cash_flow"] == pl.Float64
