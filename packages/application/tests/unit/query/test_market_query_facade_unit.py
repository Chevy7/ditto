"""Tests for MarketQueryFacade (Data Layer v2 + QueryClock)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.index_weights import visible_index_weight_basket
from ditto_application.queries.market import MarketQueryFacade
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.market_types import AdjType
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow


def _mock_market_service() -> MagicMock:
    service = MagicMock(
        spec=[
            "get_stock_bars",
            "get_etf_bars",
            "get_index_bars",
            "get_fx_commodity_bars",
        ]
    )
    service.get_stock_bars.return_value = pl.DataFrame(
        {"trade_date": [date(2024, 1, 2)]}
    )
    service.get_etf_bars.return_value = pl.DataFrame({"trade_date": [date(2024, 1, 2)]})
    service.get_index_bars.return_value = pl.DataFrame(
        {"trade_date": [date(2024, 1, 2)]}
    )
    service.get_fx_commodity_bars.return_value = pl.DataFrame()
    return service


class TestMarketQueryFacadeFindBars:
    """MarketQueryFacade.find_bars routes by asset class onto Lake v2 MarketService."""

    def test_routes_stock_and_adj_type(self) -> None:
        service = _mock_market_service()
        facade = MarketQueryFacade(market_service=service)

        result = facade.find_bars(
            instrument_ids=[1_000_001, 1_000_002],
            start="2024-01-01",
            end="2024-01-31",
            adj="qfq",
            asset_class="stock",
        )

        assert len(result) == 1
        service.get_stock_bars.assert_called_once_with(
            clock=None,
            instrument_ids=[1_000_001, 1_000_002],
            start="2024-01-01",
            end="2024-01-31",
            adj=AdjType.QFQ,
        )

    def test_routes_etf_bars_with_limit(self) -> None:
        service = _mock_market_service()
        service.get_etf_bars.return_value = pl.DataFrame(
            {"trade_date": [date(2024, 1, 2), date(2024, 1, 3)]}
        )
        facade = MarketQueryFacade(market_service=service)

        result = facade.list_bars(
            instrument_ids=[2_000_001],
            start="2024-01-01",
            end="2024-01-31",
            asset_class="etf",
            limit=1,
        )

        assert len(result) == 1
        service.get_etf_bars.assert_called_once_with(
            clock=None,
            instrument_ids=[2_000_001],
            start="2024-01-01",
            end="2024-01-31",
            adj=AdjType.NONE,
        )

    def test_invalid_adj_raises_app_query_error(self) -> None:
        facade = MarketQueryFacade(market_service=_mock_market_service())

        with pytest.raises(AppQueryError, match="adj"):
            facade.find_bars(instrument_ids=[1], start=None, end=None, adj="invalid")


class TestMarketQueryFacadeGetIndexWeights:
    """MarketQueryFacade.get_index_weights explicit PIT and B-share handling."""

    def test_sse_composite_preserves_b_share_weights_with_no_a_share_identity(
        self,
    ) -> None:
        day = date(2026, 11, 30)
        basket = pl.DataFrame(
            {
                "instrument_id": [1, None],
                "source_ticker": ["600001.SH", "900901.SH"],
                "trade_date": [day, day],
                "weight": [99.99, 0.01],
            }
        )
        clock = QueryClock.post_close(date(2026, 12, 3))
        with pytest.raises(AppQueryError, match="unverified constituent"):
            visible_index_weight_basket(basket, clock)
        observed = visible_index_weight_basket(
            basket, clock, allow_external_sse_members=True
        )
        assert observed["weight"].sum() == 100
        assert observed["instrument_id"].null_count() == 1

    def test_null_ticker_is_not_exempted_as_sse_b_share(self) -> None:
        day = date(2026, 11, 30)
        basket = pl.DataFrame(
            {
                "instrument_id": [1, None],
                "ts_code": ["600001.SH", None],
                "obs_date": [day, day],
                "weight": [99.0, 1.0],
            }
        )
        clock = QueryClock.post_close(date(2026, 12, 3))
        with pytest.raises(AppQueryError, match="unverified constituent"):
            visible_index_weight_basket(basket, clock, allow_external_sse_members=True)

    @pytest.mark.pit
    def test_index_weight_selects_latest_pit_visible_basket(
        self, tmp_path: Path
    ) -> None:
        ref_store = ReferenceStore(tmp_path / "state")
        cat_store = LakeCatalogStore(tmp_path / "state")
        ref_store.upsert_trading_calendar(
            "SSE",
            [
                (date(2026, 10, 30), True),
                (date(2026, 11, 2), True),
                (date(2026, 11, 30), True),
                (date(2026, 12, 1), True),
            ],
        )
        ref_store.upsert_instruments(
            [
                InstrumentMasterRow(
                    instrument_id=300001,
                    ts_code="000300.SH",
                    ticker="000300",
                    name="沪深300",
                    asset_class="index",
                    exchange="SSE",
                )
            ]
        )
        writer = LakePartitionWriter(
            lake_root=tmp_path / "lake", catalog_store=cat_store
        )
        writer.write_partition(
            "idx_constituent_weight_monthly",
            pl.DataFrame(
                {
                    "index_instrument_id": [300001] * 4,
                    "obs_date": [
                        date(2026, 10, 30),
                        date(2026, 10, 30),
                        date(2026, 11, 30),
                        date(2026, 11, 30),
                    ],
                    "available_date": [
                        date(2026, 11, 2),
                        date(2026, 11, 2),
                        date(2026, 12, 1),
                        date(2026, 12, 1),
                    ],
                    "instrument_id": [1, 2, 1, 3],
                    "weight": [65.0, 35.0, 25.0, 75.0],
                }
            ),
            partition_key="2026",
        )
        cache = LakeHotCache(
            reader=LakePartitionReader(tmp_path / "lake"), catalog_store=cat_store
        )
        lake_market = LakeMarketReader(
            lake_query=LakeQueryService(cache=cache, reference_store=ref_store),
            reference_store=ref_store,
            catalog_store=cat_store,
        )
        facade = MarketQueryFacade(
            market_service=_mock_market_service(), lake_market=lake_market
        )
        earlier = facade.get_index_weights(
            index_id="000300.SH",
            clock=QueryClock.post_close(date(2026, 11, 30)),
            allow_experimental_data=True,
        )
        assert earlier.select("instrument_id", "weight").rows() == [
            (1, 65.0),
            (2, 35.0),
        ]
        later = facade.get_index_weights(
            index_id="000300.SH",
            clock=QueryClock.pre_open(date(2026, 12, 1)),
            allow_experimental_data=True,
        )
        assert later.select("instrument_id", "weight").rows() == [
            (1, 25.0),
            (3, 75.0),
        ]

    def test_rejects_invalid_as_of_date(self) -> None:
        facade = MarketQueryFacade(
            market_service=_mock_market_service(),
            lake_market=MagicMock(spec=LakeMarketReader),
        )

        with pytest.raises(AppQueryError, match="as_of_date"):
            facade.get_index_weights(
                index_id="000300.SH",
                as_of_date="not-a-date",
                allow_experimental_data=True,
            )
