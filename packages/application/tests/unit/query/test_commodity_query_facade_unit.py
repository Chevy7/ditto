"""Tests for CommodityQueryFacade backed by ``ReferenceStore`` aliases."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.commodity import CommodityQueryFacade
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import ReferenceStore


def _seeded_ref(tmp_path: Path) -> tuple[ReferenceStore, dict[str, int]]:
    store = ReferenceStore(tmp_path)
    seeded = seed_cross_market_instruments(store)
    return store, seeded.instrument_ids


class TestCommodityQueryFacadeMappings:
    """CommodityQueryFacade — ReferenceStore 代码与别名映射方法."""

    def test_get_valid_codes_and_ids(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        facade = CommodityQueryFacade(
            market_service=MagicMock(), reference_store=ref_store
        )

        codes = facade.get_valid_codes()
        all_ids = facade.get_all_instrument_ids()

        assert {"XAUUSD", "XAGUSD", "AU9999", "AUTD", "AGTD"} <= codes
        assert ids["XAUUSD"] in all_ids
        assert ids["AU9999"] in all_ids

    def test_code_to_instrument_id_resolves_spot_futures_and_vix_aliases(
        self, tmp_path: Path
    ) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        facade = CommodityQueryFacade(
            market_service=MagicMock(), reference_store=ref_store
        )

        assert facade.code_to_instrument_id("XAUUSD") == ids["XAUUSD"]
        assert facade.code_to_instrument_id("XAU/USD") == ids["XAUUSD"]
        assert facade.code_to_instrument_id("COMMOD_GOLD") == ids["XAUUSD"]
        assert facade.code_to_instrument_id("COMMOD_WTI") == ids["CL"]
        assert facade.code_to_instrument_id("VIX_30D") == ids["VIX"]

    def test_code_to_instrument_id_raises_app_query_error_for_unknown(
        self, tmp_path: Path
    ) -> None:
        ref_store, _ = _seeded_ref(tmp_path)
        facade = CommodityQueryFacade(
            market_service=MagicMock(), reference_store=ref_store
        )

        with pytest.raises(AppQueryError, match="UNKNOWN") as exc_info:
            facade.code_to_instrument_id("UNKNOWN")

        assert exc_info.value.details == {
            "asset_class": "commodity",
            "code": "UNKNOWN",
        }

    def test_rejects_out_of_domain_equity_indices(self, tmp_path: Path) -> None:
        """F8 regression: equity indices like 000300.SH / SPX must be rejected."""
        ref_store, _ = _seeded_ref(tmp_path)
        facade = CommodityQueryFacade(
            market_service=MagicMock(), reference_store=ref_store
        )
        for non_commodity in ("000300.SH", "SPX", "USDCNH"):
            with pytest.raises(AppQueryError):
                facade.code_to_instrument_id(non_commodity)

    def test_instrument_id_to_code(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        facade = CommodityQueryFacade(
            market_service=MagicMock(), reference_store=ref_store
        )

        assert facade.instrument_id_to_code(ids["XAUUSD"]) == "XAUUSD"
        assert facade.instrument_id_to_code(ids["VIX"]) == "VIX"
        assert facade.instrument_id_to_code(999_999) is None


class TestCommodityQueryFacadeListBars:
    """CommodityQueryFacade.list_bars — 委托 MarketService.get_fx_commodity_bars."""

    def test_delegates_with_commodity_asset_class(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        service = MagicMock(spec=["get_fx_commodity_bars"])
        service.get_fx_commodity_bars.return_value = pl.DataFrame(
            {"symbol": ["XAUUSD"], "trade_date": ["2024-01-02"], "close": [2650.0]}
        )
        facade = CommodityQueryFacade(market_service=service, reference_store=ref_store)

        result = facade.list_bars(
            instrument_ids=[ids["XAUUSD"]],
            start="2024-01-01",
            end="2024-01-31",
            limit=200,
        )

        assert len(result) == 1
        assert result["instrument_id"][0] == ids["XAUUSD"]
        service.get_fx_commodity_bars.assert_called_once_with(
            symbols=["XAUUSD"],
            start="2024-01-01",
            end="2024-01-31",
        )

    def test_delegates_with_none_optional_params(self, tmp_path: Path) -> None:
        ref_store, ids = _seeded_ref(tmp_path)
        service = MagicMock(spec=["get_fx_commodity_bars"])
        service.get_fx_commodity_bars.return_value = pl.DataFrame()
        facade = CommodityQueryFacade(market_service=service, reference_store=ref_store)

        facade.list_bars(instrument_ids=[ids["XAUUSD"]])

        service.get_fx_commodity_bars.assert_called_once_with(
            symbols=["XAUUSD"],
            start=None,
            end=None,
        )
