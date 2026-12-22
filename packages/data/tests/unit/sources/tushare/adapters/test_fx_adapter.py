"""Tushare FX adapter tests backed by ``ReferenceStore`` alias resolution."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.base import SourceConfigurationError
from ditto_data.sources.tushare.adapters.fx import FxTushareAdapter


def _seeded_ref_store(tmp_path: Path) -> tuple[ReferenceStore, dict[str, int]]:
    store = ReferenceStore(tmp_path)
    result = seed_cross_market_instruments(store)
    return store, result.instrument_ids


@pytest.mark.unit
class TestFxTushareAdapter:
    """Tushare 汇率适配器测试."""

    def test_requires_reference_store_fail_closed(self) -> None:
        mock_client = MagicMock()
        adapter = FxTushareAdapter(_client=mock_client)
        with pytest.raises(SourceConfigurationError, match="reference_store"):
            adapter.fetch_fx_daily(
                ts_codes=["USDCNH.FXCM"],
                start_date="2024-01-15",
                end_date="2024-01-15",
            )

    def test_fetch_fx_daily_basic(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref_store(tmp_path)
        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "ts_code": ["USDCNH.FXCM"],
                "trade_date": ["20240115"],
                "bid_open": [7.1800],
                "bid_high": [7.1900],
                "bid_low": [7.1750],
                "bid_close": [7.1850],
            }
        )

        adapter = FxTushareAdapter(_client=mock_client, reference_store=ref_store)
        df = adapter.fetch_fx_daily(
            ts_codes=["USDCNH.FXCM"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert df.height == 1
        assert df["instrument_id"][0] == ids["USDCNH"]
        assert set(df.columns) == {
            "instrument_id",
            "trade_date",
            "trade_date_utc",
            "open",
            "high",
            "low",
            "close",
        }

    def test_fetch_fx_daily_trade_date_utc_conversion(self, tmp_path: Path) -> None:
        ref_store, _ = _seeded_ref_store(tmp_path)
        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame(
            {
                "ts_code": ["USDCNH.FXCM"],
                "trade_date": ["20240115"],
                "bid_open": [7.1800],
                "bid_high": [7.1900],
                "bid_low": [7.1750],
                "bid_close": [7.1850],
            }
        )

        adapter = FxTushareAdapter(_client=mock_client, reference_store=ref_store)
        df = adapter.fetch_fx_daily(
            ts_codes=["USDCNH.FXCM"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert df.height == 1
        assert df.schema["trade_date_utc"] == pl.Datetime("ms")
        assert df["trade_date_utc"][0] == datetime(2024, 1, 15, 0, 0, 0)

    def test_fetch_fx_daily_empty_response(self, tmp_path: Path) -> None:
        ref_store, _ = _seeded_ref_store(tmp_path)
        mock_client = MagicMock()
        mock_client.query.return_value = pl.DataFrame()

        adapter = FxTushareAdapter(_client=mock_client, reference_store=ref_store)
        df = adapter.fetch_fx_daily(
            ts_codes=["USDCNH.FXCM"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert df.height == 0
        assert "instrument_id" in df.columns

    def test_fetch_fx_daily_unknown_code_skips_with_zero_upstream_calls(
        self, tmp_path: Path
    ) -> None:
        ref_store, _ = _seeded_ref_store(tmp_path)
        mock_client = MagicMock()

        adapter = FxTushareAdapter(_client=mock_client, reference_store=ref_store)
        df = adapter.fetch_fx_daily(
            ts_codes=["UNKNOWN.FXCM"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert df.height == 0
        mock_client.query.assert_not_called()

    def test_fetch_fx_daily_skips_non_fx_asset_class(self, tmp_path: Path) -> None:
        """F8 regression: commodity code XAUUSD.FXCM must not pass FX adapter."""
        ref_store, _ = _seeded_ref_store(tmp_path)
        mock_client = MagicMock()
        adapter = FxTushareAdapter(_client=mock_client, reference_store=ref_store)

        df = adapter.fetch_fx_daily(
            ts_codes=["XAUUSD.FXCM"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert df.height == 0
        mock_client.query.assert_not_called()
