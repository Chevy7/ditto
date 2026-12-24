"""FRED (Federal Reserve Economic Data) data source."""

from __future__ import annotations

from ditto_data.catalog.macro_indicators import (
    FRED_INDICATORS,
    FredIndicator,
    get_fred_indicator,
    list_fred_indicators,
)
from ditto_data.sources.fred.adapters.macro import MacroFredAdapter
from ditto_data.sources.fred.client import FredClient
from ditto_data.sources.fred.fred_source import ALL_FRED_CODES, FredSource

__all__ = [
    "ALL_FRED_CODES",
    "FRED_INDICATORS",
    "FredClient",
    "FredIndicator",
    "FredSource",
    "MacroFredAdapter",
    "get_fred_indicator",
    "list_fred_indicators",
]
