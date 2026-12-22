"""Tests for CommodityFredAdapter backed by ``ReferenceStore`` aliases."""

from __future__ import annotations

from pathlib import Path

import httpx
import polars as pl
import pytest
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.base import SourceConfigurationError
from ditto_data.sources.fred.adapters.commodity import CommodityFredAdapter
from ditto_data.sources.schemas.commodity_schemas import COMMODITY_SOURCE_SCHEMA


def _seeded_ref(tmp_path: Path) -> tuple[ReferenceStore, dict[str, int]]:
    store = ReferenceStore(tmp_path)
    seeded = seed_cross_market_instruments(store)
    return store, seeded.instrument_ids


class TestCommodityFredAdapter:
    """Tests for CommodityFredAdapter."""

    def test_requires_reference_store_fail_closed(self) -> None:
        adapter = CommodityFredAdapter(api_key="test_key")
        with pytest.raises(SourceConfigurationError, match="reference_store"):
            adapter.fetch_commodities(
                codes=["COMMOD_WTI"],
                start_date="2024-01-15",
                end_date="2024-01-15",
            )

    def test_fetch_wti(self, respx_mock, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "DCOILWTICO",
                    "observations": [
                        {
                            "realtime_start": "2024-01-15",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-15",
                            "value": "72.50",
                        },
                    ],
                },
            )
        )

        adapter = CommodityFredAdapter(api_key="test_key", reference_store=ref_store)
        result = adapter.fetch_commodities(
            codes=["COMMOD_WTI"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert result.height == 1
        assert result["instrument_id"][0] == ids["CL"]
        assert result["close"][0] == 72.50

    def test_fetch_commodities_returns_correct_schema(
        self, respx_mock, tmp_path: Path
    ) -> None:
        ref_store, _ = _seeded_ref(tmp_path)
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "DCOILWTICO",
                    "observations": [
                        {
                            "realtime_start": "2024-01-15",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-15",
                            "value": "72.50",
                        },
                    ],
                },
            )
        )

        adapter = CommodityFredAdapter(api_key="test_key", reference_store=ref_store)
        result = adapter.fetch_commodities(
            codes=["COMMOD_WTI"],
            start_date="2024-01-01",
            end_date="2024-12-31",
        )

        assert set(result.columns) == set(COMMODITY_SOURCE_SCHEMA.schema.keys())

    def test_fetch_commodities_ohlc_from_single_value(
        self, respx_mock, tmp_path: Path
    ) -> None:
        ref_store, _ = _seeded_ref(tmp_path)
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "DCOILWTICO",
                    "observations": [
                        {
                            "realtime_start": "2024-01-15",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-15",
                            "value": "72.50",
                        },
                    ],
                },
            )
        )

        adapter = CommodityFredAdapter(api_key="test_key", reference_store=ref_store)
        result = adapter.fetch_commodities(
            codes=["COMMOD_WTI"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert result["open"][0] is None
        assert result["high"][0] is None
        assert result["low"][0] is None
        assert result["close"][0] == 72.50

    def test_fetch_multiple_commodities(self, respx_mock, tmp_path: Path) -> None:
        ref_store, _ = _seeded_ref(tmp_path)
        call_count = 0

        def side_effect(request: httpx.Request) -> httpx.Response:
            nonlocal call_count
            call_count += 1
            series_id = dict(request.url.params).get("series_id", "UNKNOWN")
            return httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": series_id,
                    "observations": [
                        {
                            "realtime_start": "2024-01-15",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-15",
                            "value": "100.0",
                        },
                    ],
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )

        adapter = CommodityFredAdapter(api_key="test_key", reference_store=ref_store)
        result = adapter.fetch_commodities(
            codes=["COMMOD_WTI", "COMMOD_BRENT"],
            start_date="2024-01-01",
            end_date="2024-12-31",
        )

        assert call_count == 2
        assert result.height == 2

    def test_fetch_commodities_unknown_and_non_commodity_skipped(
        self, tmp_path: Path
    ) -> None:
        ref_store, _ = _seeded_ref(tmp_path)
        adapter = CommodityFredAdapter(api_key="test_key", reference_store=ref_store)
        result = adapter.fetch_commodities(
            codes=["UNKNOWN_COMMODITY", "US_UNRATE"],
            start_date="2024-01-01",
            end_date="2024-12-31",
        )
        assert result.height == 0
        assert set(result.columns) == set(COMMODITY_SOURCE_SCHEMA.schema.keys())

    def test_context_manager(self, respx_mock, tmp_path: Path) -> None:
        ref_store, _ = _seeded_ref(tmp_path)
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "DCOILWTICO",
                    "observations": [],
                },
            )
        )

        adapter = CommodityFredAdapter(api_key="test_key", reference_store=ref_store)
        with adapter:
            result = adapter.fetch_commodities(
                codes=["COMMOD_WTI"],
                start_date="2024-01-01",
                end_date="2024-12-31",
            )
            assert result.height == 0

    def test_fetch_commodities_includes_vix(self, respx_mock, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "VIXCLS",
                    "observations": [
                        {
                            "realtime_start": "2024-01-15",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-15",
                            "value": "15.5",
                        },
                    ],
                },
            )
        )

        adapter = CommodityFredAdapter(api_key="test_key", reference_store=ref_store)
        result = adapter.fetch_commodities(
            codes=["VIX_30D"],
            start_date="2024-01-15",
            end_date="2024-01-15",
        )

        assert result.height == 1
        assert result["instrument_id"][0] == ids["VIX"]

    def test_fetch_commodities_converts_beijing_to_fred_date_and_utc_ms(
        self, respx_mock, tmp_path: Path
    ) -> None:
        ref_store, _ = _seeded_ref(tmp_path)
        captured_params: dict[str, str] = {}

        def side_effect(request: httpx.Request) -> httpx.Response:
            params = dict(request.url.params)
            captured_params["observation_start"] = params.get("observation_start", "")
            captured_params["observation_end"] = params.get("observation_end", "")
            return httpx.Response(
                200,
                json={
                    "realtime_start": "2024-01-01",
                    "realtime_end": "2024-12-31",
                    "series_id": "DCOILWTICO",
                    "observations": [
                        {
                            "realtime_start": "2024-01-14",
                            "realtime_end": "2024-12-31",
                            "date": "2024-01-15",
                            "value": "72.50",
                        },
                    ],
                },
            )

        respx_mock.get("https://api.stlouisfed.org/fred/series/observations").mock(
            side_effect=side_effect
        )

        adapter = CommodityFredAdapter(api_key="test_key", reference_store=ref_store)
        result = adapter.fetch_commodities(
            codes=["COMMOD_WTI"],
            start_date="2024-01-15",
            end_date="2024-01-16",
        )

        assert captured_params["observation_start"] == "2024-01-14"
        assert captured_params["observation_end"] == "2024-01-15"
        assert result.schema["trade_date_utc"] == pl.Datetime("ms")
        assert str(result["trade_date_utc"][0]) == "2024-01-15 05:00:00"
