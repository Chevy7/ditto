"""Tests for explicit maturity opt-in on experimental query route helpers."""

from __future__ import annotations

from datetime import date
from unittest.mock import MagicMock

import polars as pl
from ditto_apps.api.routes.macro import _find_indicators, _list_indicators
from ditto_apps.models.macro import IndicatorRequest


def test_macro_post_indicators_passes_maturity_opt_in_to_facade() -> None:
    facade = MagicMock(spec=["find_indicators"])
    expected = pl.DataFrame()
    facade.find_indicators.return_value = expected
    query = IndicatorRequest(
        start_date=date(2026, 1, 1),
        end_date=date(2026, 6, 1),
        allow_experimental_data=True,
    )

    result = _find_indicators(facade, query)

    assert result is expected
    facade.find_indicators.assert_called_once_with(
        indicators=None,
        start="2026-01-01",
        end="2026-06-01",
        category=None,
        frequency=None,
        allow_experimental_data=True,
    )


def test_macro_metadata_passes_maturity_opt_in_to_facade() -> None:
    facade = MagicMock(spec=["list_indicators"])
    expected = pl.DataFrame()
    facade.list_indicators.return_value = expected

    result = _list_indicators(
        facade,
        start="2026-01-01",
        end="2026-06-01",
        category=None,
        allow_experimental_data=True,
    )

    assert result is expected
    facade.list_indicators.assert_called_once_with(
        start="2026-01-01",
        end="2026-06-01",
        category=None,
        allow_experimental_data=True,
    )
