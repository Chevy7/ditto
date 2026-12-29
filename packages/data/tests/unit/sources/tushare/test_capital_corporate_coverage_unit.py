"""Coverage unit tests for CapitalCorporateTushareAdapter and Lake v2 normalizers."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_data.sources.tushare.adapters.capital_corporate import (
    REPURCHASE_LAKE_SCHEMA,
    SHARE_FLOAT_LAKE_SCHEMA,
    CapitalCorporateTushareAdapter,
    normalize_repurchase_frame,
    normalize_share_float_frame,
)


class TestNormalizeShareFloatFrame:
    """Tests for normalize_share_float_frame."""

    def test_empty_input_returns_typed_lake_schema(self) -> None:
        result = normalize_share_float_frame(pl.DataFrame())
        assert result.is_empty()
        assert result.schema == SHARE_FLOAT_LAKE_SCHEMA

    def test_share_float_requires_both_dates_and_converts_percent_once(
        self,
    ) -> None:
        raw = pl.DataFrame(
            {
                "ts_code": ["000002.SZ", "000425.SZ", "000003.SZ"],
                "ann_date": [None, "20250401", "20250402"],
                "float_date": ["20250410", "20250405", None],
                "float_share": ["150000", "2372385.0", "50000.0"],
                "float_ratio": ["2.5", "10.0", "1.0"],
                "holder_name": [None, "Holder A", "Holder B"],
                "share_type": ["IPO", None, "Placement"],
            }
        )
        misplaced = raw.slice(1, 1).with_columns(pl.lit("20-250401").alias("ann_date"))
        raw = pl.concat([raw, misplaced])
        result = normalize_share_float_frame(raw)

        assert result.height == 1
        assert result["ts_code"].to_list() == ["000425.SZ"]
        assert result["ann_date"].to_list() == [date(2025, 4, 1)]
        assert result["float_date"].to_list() == [date(2025, 4, 5)]
        assert result["float_share"].to_list() == [2_372_385.0]
        assert result["float_ratio"].to_list() == pytest.approx([0.1])
        assert result["holder_name"].to_list() == ["Holder A"]
        assert result["share_type"].to_list() == [""]

        client = MagicMock()
        client.query.return_value = raw
        legacy = CapitalCorporateTushareAdapter(_client=client).fetch_share_buyback()
        assert legacy.select("source_ticker", "float_shares", "float_ratio").rows() == [
            ("000425.SZ", 2_372_385.0, 0.1)
        ]


class TestNormalizeRepurchaseFrame:
    """Tests for normalize_repurchase_frame."""

    def test_empty_input_returns_typed_lake_schema(self) -> None:
        result = normalize_repurchase_frame(pl.DataFrame())
        assert result.is_empty()
        assert result.schema == REPURCHASE_LAKE_SCHEMA

    def test_coalesces_ann_date_defaults_proc_and_drops_dateless_rows(self) -> None:
        raw = pl.DataFrame(
            {
                "ts_code": ["000002.SZ", "000001.SZ", "000003.SZ", "000004.SZ"],
                "ann_date": [None, "20250301", None, None],
                "end_date": ["20250310", "20250305", None, None],
                "exp_date": [None, "20250901", "20250320", None],
                "proc": [None, "实施", "完成", "预案"],
                "vol": ["1000.0", "2500", None, "500.0"],
                "amount": ["12000.5", "30000.0", "5000.0", "1000.0"],
            }
        )
        result = normalize_repurchase_frame(raw)

        assert result.height == 3
        assert result["ts_code"].to_list() == ["000001.SZ", "000002.SZ", "000003.SZ"]
        assert result["ann_date"].to_list() == [
            date(2025, 3, 1),
            date(2025, 3, 10),
            date(2025, 3, 20),
        ]
        assert result["proc"].to_list() == ["实施", "unknown", "完成"]
        assert result["vol"].to_list() == [2500.0, 1000.0, None]
        assert result["amount"].to_list() == pytest.approx([30000.0, 12000.5, 5000.0])


class TestCapitalCorporateAdapterFetchMethods:
    """Tests for fetch_share_float, fetch_repurchase, and fetch_share_buyback."""

    def test_fetch_share_float_normalizes_hyphen_dates_and_omits_none_params(
        self,
    ) -> None:
        raw = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20250501"],
                "float_date": ["20250510"],
                "float_share": [50000.0],
                "float_ratio": [5.0],
                "holder_name": ["Fund X"],
                "share_type": ["定向增发"],
            }
        )
        mock_client = MagicMock()
        mock_client.query.return_value = raw
        adapter = CapitalCorporateTushareAdapter(_client=mock_client)

        result = adapter.fetch_share_float(
            ts_code="000001.SZ",
            start_date="2025-05-01",
            end_date="2025-05-31",
        )

        assert result.height == 1
        assert result["float_ratio"][0] == pytest.approx(0.05)
        call_kwargs = mock_client.query.call_args.kwargs
        assert call_kwargs["api_name"] == "share_float"
        assert call_kwargs["ts_code"] == "000001.SZ"
        assert call_kwargs["start_date"] == "20250501"
        assert call_kwargs["end_date"] == "20250531"
        assert "ann_date" not in call_kwargs

    def test_fetch_share_float_without_optional_filters_handles_empty(self) -> None:
        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame()
        adapter = CapitalCorporateTushareAdapter(_client=mock_client)

        result = adapter.fetch_share_float()

        assert result.is_empty()
        assert result.schema == SHARE_FLOAT_LAKE_SCHEMA
        call_kwargs = mock_client.query.call_args.kwargs
        assert set(call_kwargs.keys()) == {"api_name", "fields"}

    def test_fetch_repurchase_normalizes_hyphen_dates_and_omits_none_params(
        self,
    ) -> None:
        raw = pl.DataFrame(
            {
                "ts_code": ["600519.SH"],
                "ann_date": ["20250601"],
                "end_date": ["20250615"],
                "exp_date": ["20251231"],
                "proc": ["实施"],
                "vol": [10000.0],
                "amount": [15000000.0],
            }
        )
        mock_client = MagicMock()
        mock_client.query.return_value = raw
        adapter = CapitalCorporateTushareAdapter(_client=mock_client)

        result = adapter.fetch_repurchase(
            ann_date="2025-06-01",
            start_date="2025-06-01",
            end_date="2025-06-30",
        )

        assert result.height == 1
        assert result["ts_code"][0] == "600519.SH"
        assert result["ann_date"][0] == date(2025, 6, 1)
        call_kwargs = mock_client.query.call_args.kwargs
        assert call_kwargs["api_name"] == "repurchase"
        assert call_kwargs["ann_date"] == "20250601"
        assert call_kwargs["start_date"] == "20250601"
        assert call_kwargs["end_date"] == "20250630"
        assert "ts_code" not in call_kwargs

    def test_fetch_repurchase_without_optional_filters_handles_empty(self) -> None:
        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame()
        adapter = CapitalCorporateTushareAdapter(_client=mock_client)

        result = adapter.fetch_repurchase()

        assert result.is_empty()
        assert result.schema == REPURCHASE_LAKE_SCHEMA
        call_kwargs = mock_client.query.call_args.kwargs
        assert set(call_kwargs.keys()) == {"api_name", "fields"}

    def test_fetch_share_buyback_forwards_date_range_without_ts_code(self) -> None:
        raw = pl.DataFrame(
            {
                "ts_code": ["000001.SZ"],
                "ann_date": ["20250401"],
                "float_date": ["20250410"],
                "float_share": [100000.0],
                "float_ratio": [1.5],
                "holder_name": ["Holder A"],
                "share_type": ["首发原股东限售股份"],
            }
        )
        mock_client = MagicMock()
        mock_client.query.return_value = raw
        adapter = CapitalCorporateTushareAdapter(_client=mock_client)

        result = adapter.fetch_share_buyback(
            ts_code=None,
            start_date="20250401",
            end_date="20250430",
        )

        assert result.height == 1
        assert result["source_ticker"][0] == "000001.SZ"
        call_kwargs = mock_client.query.call_args.kwargs
        assert "ts_code" not in call_kwargs
        assert call_kwargs["start_date"] == "20250401"
        assert call_kwargs["end_date"] == "20250430"
