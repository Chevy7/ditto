"""Tests for MacroQueryFacade (Data Layer v2 + QueryClock)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
import pytest
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.macro import MacroQueryFacade, _parse_optional_date
from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.writer import LakePartitionWriter
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.lake_market import LakeMarketReader
from ditto_kernel.query_clock import QueryClock


def _mock_macro_service(
    *,
    catalog: pl.DataFrame | None = None,
    series: pl.DataFrame | None = None,
) -> MagicMock:
    service = MagicMock(spec=["list_indicators", "find_indicators"])
    service.list_indicators.return_value = (
        catalog
        if catalog is not None
        else pl.DataFrame(
            {
                "code": ["GDP", "FX_USDCNY"],
                "name": ["GDP YoY", "USD/CNY"],
                "category": ["economic", "exchange_rate"],
                "frequency": ["quarterly", "daily"],
                "source": ["tushare", "fred"],
            }
        )
    )
    service.find_indicators.return_value = (
        series
        if series is not None
        else pl.DataFrame(
            {
                "code": ["GDP"],
                "date": [date(2024, 3, 31)],
                "value": [5.3],
                "region": ["CN"],
            }
        )
    )
    return service


class TestMacroQueryFacadeFindIndicators:
    """MacroQueryFacade.find_indicators filters catalog & delegates with QueryClock."""

    def test_filters_by_category_and_frequency(self) -> None:
        service = _mock_macro_service()
        facade = MacroQueryFacade(macro_service=service)

        result = facade.find_indicators(
            indicators=["GDP"],
            start="2024-01-01",
            end="2024-12-31",
            category="economic",
            frequency="quarterly",
            allow_experimental_data=True,
        )

        assert result.height == 1
        assert result["code"].to_list() == ["GDP"]
        assert result["value"].to_list() == [5.3]
        service.list_indicators.assert_called_once_with(category="economic")

    def test_returns_empty_when_category_or_frequency_unmatched(self) -> None:
        service = _mock_macro_service(
            catalog=pl.DataFrame(
                schema={
                    "code": pl.String,
                    "name": pl.String,
                    "category": pl.String,
                    "frequency": pl.String,
                    "source": pl.String,
                }
            )
        )
        facade = MacroQueryFacade(macro_service=service)

        result = facade.find_indicators(
            start="2024-01-01",
            end="2024-12-31",
            category="prices",
            allow_experimental_data=True,
        )
        assert result.is_empty()

    def test_list_indicators_delegates_to_find_indicators(self) -> None:
        service = _mock_macro_service()
        facade = MacroQueryFacade(macro_service=service)

        result = facade.list_indicators(
            start="2024-01-01",
            end="2024-12-31",
            category="economic",
            allow_experimental_data=True,
        )

        assert result.height == 1
        assert result["code"].to_list() == ["GDP"]

    @pytest.mark.parametrize("bad_date", ["", "not-a-date"])
    def test_invalid_iso_date_raises_app_query_error(self, bad_date: str) -> None:
        service = _mock_macro_service()
        facade = MacroQueryFacade(macro_service=service)

        with pytest.raises(AppQueryError, match="Invalid ISO date"):
            facade.list_indicators(
                start=bad_date,
                end="2024-12-31",
                allow_experimental_data=True,
            )


@pytest.mark.pit
def test_lake_v2_macro_query_enforces_alfred_pit_visibility(tmp_path: Path) -> None:
    ref_store = ReferenceStore(tmp_path / "state")
    cat_store = LakeCatalogStore(tmp_path / "state")
    ref_store.upsert_trading_calendar(
        "SSE",
        [
            (date(2026, 11, 24), True),
            (date(2026, 11, 25), True),
            (date(2026, 11, 26), True),
            (date(2026, 11, 27), True),
        ],
    )
    writer = LakePartitionWriter(lake_root=tmp_path / "lake", catalog_store=cat_store)
    writer.write_partition(
        "macro_us_indicator_vintages",
        pl.DataFrame(
            {
                "indicator_code": ["FX_USDCNY", "FX_USDCNY"],
                "series_id": ["DEXCHUS", "DEXCHUS"],
                "obs_date": [date(2026, 11, 24), date(2026, 11, 25)],
                "available_date": [date(2026, 11, 25), date(2026, 11, 27)],
                "realtime_start": [date(2026, 11, 24), date(2026, 11, 26)],
                "value": [6.6640, 6.6752],
                "is_pit_revised": [True, True],
                "frequency": ["daily", "daily"],
                "unit": ["CNY/USD", "CNY/USD"],
            }
        ),
        partition_key="all",
    )
    cache = LakeHotCache(
        reader=LakePartitionReader(tmp_path / "lake"), catalog_store=cat_store
    )
    lake_market = LakeMarketReader(
        lake_query=LakeQueryService(cache=cache, reference_store=ref_store),
        reference_store=ref_store,
        catalog_store=cat_store,
    )
    service = _mock_macro_service(series=pl.DataFrame())
    facade = MacroQueryFacade(macro_service=service, lake_market=lake_market)

    before = facade.find_indicators(
        indicators=["FX_USDCNY"],
        start="2026-11-24",
        end="2026-11-25",
        clock=QueryClock.pre_open(date(2026, 11, 25)),
        allow_experimental_data=True,
    )
    after = facade.find_indicators(
        indicators=["FX_USDCNY"],
        start="2026-11-24",
        end="2026-11-25",
        clock=QueryClock.pre_open(date(2026, 11, 27)),
        allow_experimental_data=True,
    )
    assert before["value"].to_list() == [6.6640]
    assert after["value"].to_list() == [6.6640, 6.6752]


def test_find_indicators_validates_iso_dates_and_rejects_garbage_or_datetime() -> None:
    """Invalid start/end fail closed on empty catalog, trailing garbage, or datetime."""
    service = _mock_macro_service(
        catalog=pl.DataFrame(
            schema={
                "code": pl.String,
                "name": pl.String,
                "category": pl.String,
                "frequency": pl.String,
                "source": pl.String,
            }
        )
    )
    facade = MacroQueryFacade(service)

    for bad_date in ("not-a-date", "2024-01-15garbage", "2024-13-01"):
        with pytest.raises(AppQueryError, match="Invalid ISO date"):
            facade.find_indicators(
                start=bad_date,
                end="2024-01-15",
                category="nonexistent_cat",
                allow_experimental_data=True,
            )
        with pytest.raises(AppQueryError, match="Invalid ISO date"):
            facade.find_indicators(
                start="2024-01-01",
                end=bad_date,
                frequency="nonexistent_freq",
                allow_experimental_data=True,
            )

    with pytest.raises(AppQueryError, match="Expected calendar date"):
        _parse_optional_date(datetime(2024, 1, 15, 12, 0, tzinfo=UTC))
