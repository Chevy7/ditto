"""Tushare metal adapter tests backed by ``ReferenceStore`` alias resolution."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.base import SourceConfigurationError
from ditto_data.sources.tushare.adapters.metal import MetalTushareAdapter


@pytest.mark.unit
class TestMetalTushareAdapter:
    """Tushare 贵金属适配器测试."""

    def test_requires_reference_store_fail_closed(self) -> None:
        adapter = MetalTushareAdapter(_client=MagicMock())
        with pytest.raises(SourceConfigurationError, match="reference_store"):
            adapter.fetch_metal_daily(
                codes=["XAUUSD"],
                start_date="2024-01-15",
                end_date="2024-01-15",
            )

    def test_fetch_metal_daily_trade_date_utc_contract_dtype(
        self, tmp_path: Path
    ) -> None:
        """金属腿 trade_date_utc 为 ms 无时区且 instrument_id 来自 ReferenceStore."""
        ref_store = ReferenceStore(tmp_path)
        seeded = seed_cross_market_instruments(ref_store)
        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "ts_code": ["XAUUSD.FXCM"],
                "trade_date": ["20240115"],
                "bid_open": [2040.0],
                "bid_high": [2050.0],
                "bid_low": [2035.0],
                "bid_close": [2045.0],
            }
        )

        adapter = MetalTushareAdapter(_client=mock_client, reference_store=ref_store)
        df = adapter.fetch_metal_daily(
            codes=["XAUUSD"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert df.height == 1
        assert df["instrument_id"][0] == seeded.instrument_ids["XAUUSD"]
        assert df.schema["trade_date_utc"] == pl.Datetime("ms")
