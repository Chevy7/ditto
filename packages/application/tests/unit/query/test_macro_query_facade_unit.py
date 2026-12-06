"""Tests for MacroQueryFacade — 封装 MacroService，隐藏 MacroQuery 和枚举."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import polars as pl
from ditto_application.queries.macro import (
    H10_DISPLAY_SCOPE,
    MacroQueryFacade,
    read_h10_display,
)
from ditto_data.services.canonical_data import (
    CanonicalDataService,
    CanonicalDataset,
    CanonicalRead,
    PublicationInputs,
)
from ditto_data.services.macro_service import MacroQuery


class TestMacroQueryFacadeFindIndicators:
    """MacroQueryFacade.find_indicators — 内部构造 MacroQuery 并转换枚举."""

    def test_constructs_macro_query_with_category_and_frequency(self) -> None:
        service = MagicMock(spec=["find_indicators"])
        service.find_indicators.return_value = pl.DataFrame({"value": [3.5]})
        facade = MacroQueryFacade(macro_service=service)

        result = facade.find_indicators(
            indicators=["GDP"],
            start="2024-01-01",
            end="2024-12-31",
            category="economic",
            frequency="quarterly",
            allow_experimental_data=True,
        )

        assert len(result) == 1
        query_arg = service.find_indicators.call_args[0][0]
        assert isinstance(query_arg, MacroQuery)
        assert query_arg.indicators == ["GDP"]
        assert query_arg.start == "2024-01-01"
        assert query_arg.end == "2024-12-31"
        assert query_arg.category is not None
        assert query_arg.category.value == "economic"
        assert query_arg.frequency is not None
        assert query_arg.frequency.value == "quarterly"

    def test_passes_none_when_no_enum_strings(self) -> None:
        service = MagicMock(spec=["find_indicators"])
        service.find_indicators.return_value = pl.DataFrame()
        facade = MacroQueryFacade(macro_service=service)

        facade.find_indicators(
            start="2024-01-01",
            end="2024-12-31",
            allow_experimental_data=True,
        )

        query_arg = service.find_indicators.call_args[0][0]
        assert query_arg.indicators is None
        assert query_arg.category is None
        assert query_arg.frequency is None

    def test_passes_indicator_ids(self) -> None:
        service = MagicMock(spec=["find_indicators"])
        service.find_indicators.return_value = pl.DataFrame()
        facade = MacroQueryFacade(macro_service=service)

        facade.find_indicators(
            indicators=[1, 2, 3],
            allow_experimental_data=True,
        )

        query_arg = service.find_indicators.call_args[0][0]
        assert query_arg.indicators == [1, 2, 3]


def test_h10_display_uses_actual_receipt_time_and_fills_only_missing_keys(
    tmp_path: Path,
) -> None:
    cutoff = datetime.now(UTC)
    first, second = date(2026, 11, 24), date(2026, 11, 25)
    source = "federal_reserve:h10:board_tables"
    rows = pl.DataFrame(
        {
            "indicator_id": [42, 42],
            "date": [first, second],
            "value": [6.6640, 6.6752],
            "code": ["FX_USDCNY_H10", "FX_USDCNY_H10"],
            "available_at": [cutoff, cutoff],
            "knowledge_date": [cutoff.date(), cutoff.date()],
            "source_snapshot_id": [source, source],
        }
    )
    canonical = CanonicalDataService(tmp_path)
    canonical.publish(
        {H10_DISPLAY_SCOPE: CanonicalDataset(rows, "date", ("indicator_id", "date"))},
        PublicationInputs(
            scope_key=H10_DISPLAY_SCOPE,
            source_observations=(source,),
            source_cutoff=cutoff,
            mapping_hash="a" * 64,
            rules_hash="b" * 64,
            code_hash="c" * 64,
            environment_hash="d" * 64,
            limitations=(),
        ),
    )
    assert read_h10_display(
        canonical, window=CanonicalRead(), cutoff=cutoff - timedelta(microseconds=1)
    ).is_empty()
    assert (
        read_h10_display(canonical, window=CanonicalRead(), cutoff=cutoff).height == 2
    )
    assert read_h10_display(
        canonical, window=CanonicalRead(end=date(2025, 12, 31)), cutoff=cutoff
    ).is_empty()

    service = MagicMock(spec=["find_indicators", "list_indicators"])
    service.find_indicators.return_value = pl.DataFrame(
        {
            "indicator_id": [42],
            "date": [first],
            "value": [6.7],
            "code": ["FX_USDCNY_H10"],
        }
    )
    facade = MacroQueryFacade(macro_service=service, canonical=canonical)
    result = facade.find_indicators(
        indicators=["FX_USDCNY_H10"], allow_experimental_data=True
    )
    assert result.select("date", "value").rows() == [(first, 6.7), (second, 6.6752)]
    assert result["source_snapshot_id"].to_list() == [None, source]
    assert facade.find_indicators(indicators=[42], allow_experimental_data=True).equals(
        result
    )

    service.list_indicators.return_value = pl.DataFrame()
    assert facade.list_indicators(
        start="2026-11-25",
        end="2026-11-25",
        category="exchange_rate",
        allow_experimental_data=True,
    ).get_column("value").to_list() == [6.6752]
    assert facade.list_indicators(
        start="2026-11-25",
        end="2026-11-25",
        category="prices",
        allow_experimental_data=True,
    ).is_empty()


class TestMacroQueryFacadeListIndicators:
    """MacroQueryFacade.list_indicators — 内部转换 category 字符串."""

    def test_delegates_with_category_conversion(self) -> None:
        service = MagicMock(spec=["list_indicators"])
        service.list_indicators.return_value = pl.DataFrame({"value": [100]})
        facade = MacroQueryFacade(macro_service=service)

        result = facade.list_indicators(
            start="2024-01-01",
            end="2024-12-31",
            category="prices",
            allow_experimental_data=True,
        )

        assert len(result) == 1
        service.list_indicators.assert_called_once_with(
            start="2024-01-01",
            end="2024-12-31",
            category=service.list_indicators.call_args[1]["category"],
        )
        # Verify category was converted from string
        cat_arg = service.list_indicators.call_args[1]["category"]
        assert cat_arg.value == "prices"

    def test_delegates_without_category(self) -> None:
        service = MagicMock(spec=["list_indicators"])
        service.list_indicators.return_value = pl.DataFrame()
        facade = MacroQueryFacade(macro_service=service)

        facade.list_indicators(
            start="2024-01-01",
            end="2024-12-31",
            allow_experimental_data=True,
        )

        service.list_indicators.assert_called_once_with(
            start="2024-01-01",
            end="2024-12-31",
            category=None,
        )


class TestMacroQueryFacadeMaturityGate:
    """MacroQueryFacade — 显式数据集 maturity read gate."""

    def test_find_indicators_available_without_opt_in(self) -> None:
        service = MagicMock(spec=["find_indicators"])
        service.find_indicators.return_value = pl.DataFrame({"value": [3.5]})
        facade = MacroQueryFacade(macro_service=service)

        facade.find_indicators(start="2026-01-01", end="2026-06-01")

        service.find_indicators.assert_called_once()

    def test_list_indicators_available_without_opt_in(self) -> None:
        service = MagicMock(spec=["list_indicators"])
        service.list_indicators.return_value = pl.DataFrame({"name": ["cpi_yoy"]})
        facade = MacroQueryFacade(macro_service=service)

        facade.list_indicators(start="2026-01-01", end="2026-06-01")

        service.list_indicators.assert_called_once()

    def test_allow_experimental_data_delegates_to_service(self) -> None:
        service = MagicMock(spec=["find_indicators"])
        service.find_indicators.return_value = pl.DataFrame({"value": [3.5]})
        facade = MacroQueryFacade(macro_service=service)

        result = facade.find_indicators(
            start="2026-01-01",
            end="2026-06-01",
            allow_experimental_data=True,
        )

        assert len(result) == 1
        service.find_indicators.assert_called_once()
