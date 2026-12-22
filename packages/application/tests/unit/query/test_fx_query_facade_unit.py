"""Tests for FXQueryFacade backed by ``ReferenceStore`` alias resolution."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.fx import FXQueryFacade
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import ReferenceStore


def _seeded_ref(tmp_path: Path) -> tuple[ReferenceStore, dict[str, int]]:
    store = ReferenceStore(tmp_path)
    seeded = seed_cross_market_instruments(store)
    return store, seeded.instrument_ids


class TestFXQueryFacadeMappings:
    """FXQueryFacade — ReferenceStore 代码与别名映射方法."""

    def test_get_valid_pairs_and_ids(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        facade = FXQueryFacade(market_service=MagicMock(), reference_store=ref_store)

        pairs = facade.get_valid_pairs()
        all_ids = facade.get_all_instrument_ids()

        assert {"DXY", "USDCNH", "USDCNY", "EURUSD", "USDJPY"} <= pairs
        assert ids["USDCNH"] in all_ids
        assert ids["DXY"] in all_ids

    def test_pair_to_instrument_id_resolves_canonical_and_vendor_aliases(
        self, tmp_path: Path
    ) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        facade = FXQueryFacade(market_service=MagicMock(), reference_store=ref_store)

        assert facade.pair_to_instrument_id("USDCNH") == ids["USDCNH"]
        assert facade.pair_to_instrument_id("USDCNH.FXCM") == ids["USDCNH"]
        assert facade.pair_to_instrument_id("USD/CNH") == ids["USDCNH"]
        assert facade.pair_to_instrument_id(".DXY") == ids["DXY"]

    def test_pair_to_instrument_id_raises_app_query_error_for_unknown(
        self, tmp_path: Path
    ) -> None:
        ref_store, _ = _seeded_ref(tmp_path)
        facade = FXQueryFacade(market_service=MagicMock(), reference_store=ref_store)

        with pytest.raises(AppQueryError, match="UNKNOWN") as exc_info:
            facade.pair_to_instrument_id("UNKNOWN")

        assert exc_info.value.details == {
            "asset_class": "fx",
            "pair": "UNKNOWN",
        }

    def test_instrument_id_to_pair(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        facade = FXQueryFacade(market_service=MagicMock(), reference_store=ref_store)

        assert facade.instrument_id_to_pair(ids["USDCNH"]) == "USDCNH"
        assert facade.instrument_id_to_pair(999_999) is None


class TestFXQueryFacadeListBars:
    """FXQueryFacade.list_bars — 委托到 MarketService.get_fx_commodity_bars."""

    def test_delegates_with_fx_asset_class(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        service = MagicMock(spec=["get_fx_commodity_bars"])
        service.get_fx_commodity_bars.return_value = pl.DataFrame(
            {"symbol": ["USDCNH"], "trade_date": ["2024-01-02"], "close": [7.2]}
        )
        facade = FXQueryFacade(market_service=service, reference_store=ref_store)

        result = facade.list_bars(
            instrument_ids=[ids["USDCNH"]],
            start="2024-01-01",
            end="2024-01-31",
            limit=100,
        )

        assert len(result) == 1
        assert result["instrument_id"][0] == ids["USDCNH"]
        service.get_fx_commodity_bars.assert_called_once_with(
            symbols=["USDCNH"],
            start="2024-01-01",
            end="2024-01-31",
        )

    def test_delegates_with_none_optional_params(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        service = MagicMock(spec=["get_fx_commodity_bars"])
        service.get_fx_commodity_bars.return_value = pl.DataFrame()
        facade = FXQueryFacade(market_service=service, reference_store=ref_store)

        facade.list_bars(instrument_ids=[ids["USDCNH"]])

        service.get_fx_commodity_bars.assert_called_once_with(
            symbols=["USDCNH"],
            start=None,
            end=None,
        )

    def test_empty_instrument_ids_returns_empty_with_zero_queries(
        self, tmp_path: Path
    ) -> None:
        """F8 regression: empty instrument_ids must not widen to all FX/commodities."""
        ref_store, _ = _seeded_ref(tmp_path)
        service = MagicMock(spec=["get_fx_commodity_bars"])
        facade = FXQueryFacade(market_service=service, reference_store=ref_store)

        result = facade.list_bars(instrument_ids=[])

        assert result.is_empty()
        service.get_fx_commodity_bars.assert_not_called()

    def test_missing_reference_store_fails_closed(self) -> None:
        facade = FXQueryFacade(
            market_service=MagicMock(spec=["get_fx_commodity_bars"]),
            reference_store=None,
        )

        with pytest.raises(AppQueryError, match="reference_store is required"):
            facade.get_valid_pairs()
