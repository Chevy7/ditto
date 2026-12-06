"""Tests for MarketQueryFacade — encapsulates MarketService behind a clean API."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.index_weights import visible_index_weight_basket
from ditto_application.queries.market import MarketQueryFacade
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    PublicationInputs,
)


class TestMarketQueryFacadeFindBars:
    """MarketQueryFacade.find_bars — 构建内部 MarketBarsQuery 并委托。"""

    def test_passes_primitives_to_service(self) -> None:
        service = MagicMock(spec=["find_bars"])
        service.find_bars.return_value = pl.DataFrame({"trade_date": ["2024-01-02"]})
        facade = MarketQueryFacade(market_service=service)

        result = facade.find_bars(
            instrument_ids=[1, 2],
            start="2024-01-01",
            end="2024-01-31",
            adj="qfq",
        )

        assert len(result) == 1
        # Verify service received a MarketBarsQuery with correct fields
        query_arg = service.find_bars.call_args[0][0]
        assert query_arg.instrument_ids == [1, 2]
        assert query_arg.start == "2024-01-01"
        assert query_arg.end == "2024-01-31"
        assert query_arg.adj.value == "qfq"

    def test_none_dates_uses_none(self) -> None:
        service = MagicMock(spec=["find_bars"])
        service.find_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.find_bars(instrument_ids=[1], start=None, end=None, adj="none")

        query_arg = service.find_bars.call_args[0][0]
        assert query_arg.start is None
        assert query_arg.end is None

    def test_invalid_adj_raises_value_error(self) -> None:
        service = MagicMock(spec=["find_bars"])
        facade = MarketQueryFacade(market_service=service)

        with pytest.raises(AppQueryError, match="adj"):
            facade.find_bars(instrument_ids=[1], start=None, end=None, adj="invalid")

    def test_stock_bars_available_without_opt_in(self) -> None:
        service = MagicMock(spec=["find_bars"])
        service.find_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.find_bars(
            instrument_ids=[1],
            start="2026-06-01",
            end="2026-06-01",
            asset_class="stock",
        )

        query_arg = service.find_bars.call_args[0][0]
        assert query_arg.asset_class == "stock"

    def test_stock_bars_allow_explicit_research_opt_in(self) -> None:
        service = MagicMock(spec=["find_bars"])
        service.find_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.find_bars(
            instrument_ids=[1],
            start="2026-06-01",
            end="2026-06-01",
            asset_class="stock",
            allow_experimental_data=True,
        )

        query_arg = service.find_bars.call_args[0][0]
        assert query_arg.asset_class == "stock"

    def test_stock_bars_inferred_from_instrument_id_available(self) -> None:
        service = MagicMock(spec=["find_bars"])
        service.find_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.find_bars(
            instrument_ids=[1_000_001],
            start="2026-06-01",
            end="2026-06-01",
        )

        service.find_bars.assert_called_once()

    def test_stock_bars_inferred_from_instrument_id_allow_research_opt_in(
        self,
    ) -> None:
        service = MagicMock(spec=["find_bars"])
        service.find_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.find_bars(
            instrument_ids=[1_000_001],
            start="2026-06-01",
            end="2026-06-01",
            allow_experimental_data=True,
        )

        query_arg = service.find_bars.call_args[0][0]
        assert query_arg.instrument_ids == [1_000_001]
        assert query_arg.asset_class is None

    def test_inferred_etf_bars_do_not_require_research_opt_in(self) -> None:
        service = MagicMock(spec=["find_bars"])
        service.find_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.find_bars(
            instrument_ids=[2_000_001],
            start="2026-06-01",
            end="2026-06-01",
        )

        query_arg = service.find_bars.call_args[0][0]
        assert query_arg.instrument_ids == [2_000_001]
        assert query_arg.asset_class is None


class TestMarketQueryFacadeListBars:
    """MarketQueryFacade.list_bars — 带资产类别和 limit 的查询。"""

    def test_delegates_with_asset_class_and_limit(self) -> None:
        service = MagicMock(spec=["list_bars"])
        service.list_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.list_bars(
            instrument_ids=[100, 200],
            start="2024-01-01",
            end="2024-01-31",
            asset_class="etf",
            limit=500,
        )

        service.list_bars.assert_called_once_with(
            instrument_ids=[100, 200],
            start="2024-01-01",
            end="2024-01-31",
            asset_class="etf",
            limit=500,
        )

    def test_list_stock_bars_available_without_opt_in(self) -> None:
        service = MagicMock(spec=["list_bars"])
        service.list_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.list_bars(
            instrument_ids=[100],
            start="2026-06-01",
            end="2026-06-01",
            asset_class="stock",
        )

        service.list_bars.assert_called_once()

    def test_list_stock_bars_inferred_from_instrument_id_available(self) -> None:
        service = MagicMock(spec=["list_bars"])
        service.list_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.list_bars(
            instrument_ids=[1_000_001],
            start="2026-06-01",
            end="2026-06-01",
        )

        service.list_bars.assert_called_once()

    def test_list_mixed_bars_available_across_lanes(self) -> None:
        service = MagicMock(spec=["list_bars"])
        service.list_bars.return_value = pl.DataFrame()
        facade = MarketQueryFacade(market_service=service)

        facade.list_bars(
            instrument_ids=[1_000_001, 2_000_001],
            start="2026-06-01",
            end="2026-06-01",
        )

        service.list_bars.assert_called_once()


class TestMarketQueryFacadeGetConstituents:
    """MarketQueryFacade.get_constituents — 查询指数成分。"""

    def test_delegates_to_service(self) -> None:
        service = MagicMock(spec=["get_constituents"])
        service.get_constituents.return_value = pl.DataFrame(
            {"instrument_id": [1, 2], "weight": [0.5, 0.5]}
        )
        facade = MarketQueryFacade(market_service=service)

        result = facade.get_constituents(index_id=5, as_of_date="2024-06-30")

        service.get_constituents.assert_called_once_with(5, "2024-06-30")
        assert len(result) == 2


class TestMarketQueryFacadeGetIndexWeights:
    """MarketQueryFacade.get_index_weights — explicit PIT and maturity gate."""

    def test_sse_composite_preserves_b_share_weights_with_no_a_share_identity(self):
        day = date(2026, 11, 30)
        stamp = datetime(2026, 12, 2, 18, tzinfo=UTC)
        basket = pl.DataFrame(
            {
                "instrument_id": [1, None],
                "source_ticker": ["600001.SH", "900901.SH"],
                "trade_date": [day, day],
                "source_snapshot_id": ["complete", "complete"],
                "weight": [99.99, 0.01],
                "available_at": [stamp, stamp],
                "observed_at": [stamp, stamp],
            }
        )
        before = datetime(2026, 12, 3, tzinfo=UTC)
        with pytest.raises(AppQueryError, match="unverified constituent"):
            visible_index_weight_basket(basket, day, before=before)
        observed = visible_index_weight_basket(
            basket, day, before=before, allow_external_sse_members=True
        )
        assert observed["weight"].sum() == 100
        assert observed["instrument_id"].null_count() == 1

    def test_index_weight_selects_whole_baskets_by_receipt(
        self, tmp_path: Path
    ) -> None:
        service = CanonicalDataService(tmp_path)
        facade = MarketQueryFacade(market_service=MagicMock(), canonical=service)
        days = [date(2026, 10, 30)] * 2 + [date(2026, 11, 30)] * 2
        receipts = [
            datetime(2026, 11, 2, 16, tzinfo=UTC),
            datetime(2026, 12, 2, 18, tzinfo=UTC),
        ]
        frame = pl.DataFrame(
            {
                "index_id": ["000300.SH"] * 4,
                "trade_date": days,
                "instrument_id": [1, 2, 1, 3],
                "weight": [65.0, 35.0, 25.0, 75.0],
                "available_at": [receipts[0]] * 2 + [receipts[1]] * 2,
                "observed_at": [receipts[0]] * 2 + [receipts[1]] * 2,
                "knowledge_date": [date(2026, 11, 3)] * 2 + [date(2026, 12, 3)] * 2,
                "source_snapshot_id": ["first", "first", "late", "late"],
            }
        )
        first_publication = None
        for expected_sources in (("first",), ("first", "late")):
            version = service.publish(
                {
                    "index_weight": CanonicalDataset(
                        frame.filter(
                            pl.col("source_snapshot_id").is_in(expected_sources)
                        ),
                        "trade_date",
                        (
                            "index_id",
                            "trade_date",
                            "source_snapshot_id",
                            "instrument_id",
                        ),
                    )
                },
                PublicationInputs(
                    scope_key="index_weight",
                    source_observations=expected_sources,
                    source_cutoff=receipts[1],
                    mapping_hash="1" * 64,
                    rules_hash="2" * 64,
                    code_hash="3" * 64,
                    environment_hash="4" * 64,
                    limitations=(),
                ),
            )
            earlier = facade.get_index_weights(
                index_id="000300.SH", as_of_date="2026-11-30"
            )
            assert earlier.select("instrument_id", "weight").rows() == [
                (1, 65.0),
                (2, 35.0),
            ]
            first_publication = first_publication or version
        later = facade.get_index_weights(
            index_id="000300.SH", as_of_date="2026-12-03", allow_experimental_data=True
        )
        assert later.select("instrument_id", "weight").rows() == [(1, 25.0), (3, 75.0)]
        assert first_publication != version

    def test_rejects_invalid_as_of_date(self) -> None:
        facade = MarketQueryFacade(
            market_service=MagicMock(),
            canonical=MagicMock(),
        )

        with pytest.raises(AppQueryError, match="as_of_date"):
            facade.get_index_weights(
                index_id="000300.SH",
                as_of_date="not-a-date",
                allow_experimental_data=True,
            )
