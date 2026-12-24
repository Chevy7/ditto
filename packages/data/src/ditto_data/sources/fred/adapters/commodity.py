"""FRED commodity and VIX data adapter backed by ``ReferenceReaderPort``."""

from __future__ import annotations

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.macro_indicators import get_fred_indicator
from ditto_data.sources.base import SourceConfigurationError
from ditto_data.sources.fred.adapters.base import BaseFredAdapter
from ditto_data.sources.schemas.commodity_schemas import COMMODITY_SOURCE_SCHEMA
from ditto_data.utils.timezone_utils import get_fred_query_date


class CommodityFredAdapter(BaseFredAdapter):
    """
    Adapter for fetching commodity prices and VIX from FRED API.

    Normalizes FRED data to ``COMMODITY_SOURCE_SCHEMA`` format and resolves
    ``instrument_id`` strictly from ``ReferenceReaderPort`` aliases.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        reference_store: ReferenceReaderPort | None = None,
    ) -> None:
        super().__init__(api_key=api_key)
        self._reference_store = reference_store

    def _resolve_instrument_id(self, code: str, series_id: str) -> int | None:
        if self._reference_store is None:
            raise SourceConfigurationError(
                message=(
                    "CommodityFredAdapter requires reference_store for "
                    "instrument_id alias resolution"
                ),
                config_key="reference_store",
            )
        resolved = self._reference_store.resolve_instrument_id(code, source="fred")
        if resolved is not None:
            return resolved
        return self._reference_store.resolve_instrument_id(series_id, source="fred")

    def fetch_commodities(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """Fetch commodity prices and VIX from FRED."""
        fred_start = get_fred_query_date(start_date)
        fred_end = get_fred_query_date(end_date)

        results: list[pl.DataFrame] = []

        for code in codes:
            indicator = get_fred_indicator(code)
            if indicator is None or indicator.category not in ("commodity", "vix"):
                continue

            instrument_id = self._resolve_instrument_id(code, indicator.series_id)
            if instrument_id is None:
                continue

            df = self._client.get_series_observations(
                series_id=indicator.series_id,
                observation_start=fred_start,
                observation_end=fred_end,
            )

            df = df.filter(pl.col("value").is_not_null())
            if df.height == 0:
                continue

            transformed = df.with_columns(
                pl.lit(instrument_id).alias("instrument_id"),
                pl.col("date").alias("trade_date"),
                pl.col("date")
                .dt.combine(time=pl.time(0, 0, 0))
                .dt.replace_time_zone("America/New_York", ambiguous="earliest")
                .dt.convert_time_zone("UTC")
                .cast(pl.Datetime("ms"))
                .alias("trade_date_utc"),
                pl.lit(None, dtype=pl.Float64).alias("open"),
                pl.lit(None, dtype=pl.Float64).alias("high"),
                pl.lit(None, dtype=pl.Float64).alias("low"),
                pl.col("value").alias("close"),
            ).select(
                "instrument_id",
                "trade_date",
                "trade_date_utc",
                "open",
                "high",
                "low",
                "close",
            )

            results.append(transformed)

        if not results:
            return pl.DataFrame(schema=COMMODITY_SOURCE_SCHEMA.schema)

        return pl.concat(results)


__all__ = ["CommodityFredAdapter"]
