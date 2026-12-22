"""
Tushare Metal (Precious Metals) data adapter.

Uses fx_daily API with METAL classify to fetch XAUUSD and XAGUSD data,
resolving first-class ``instrument_id`` via ``ReferenceReaderPort``.
"""

from __future__ import annotations

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.config import DataSourceSettings
from ditto_data.models.source_codes import METAL_CODE_ALIASES
from ditto_data.sources.base import SourceConfigurationError
from ditto_data.sources.schemas.commodity_schemas import COMMODITY_SOURCE_SCHEMA
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.processors.error_handler import (
    tushare_fetch_error_handler,
)


class MetalTushareAdapter:
    """Tushare adapter for precious metals daily data (XAUUSD / XAGUSD)."""

    def __init__(
        self,
        token: str | None = None,
        *,
        _client: TushareClient | None = None,
        reference_store: ReferenceReaderPort | None = None,
    ) -> None:
        if _client is not None:
            self._client: TushareClient = _client
        else:
            settings = DataSourceSettings()
            self._client = TushareClient(settings=settings, token=token)
        self._reference_store = reference_store

    def _resolve_instrument_id(self, ts_code: str, raw_code: str) -> int | None:
        if self._reference_store is None:
            raise SourceConfigurationError(
                message=(
                    "MetalTushareAdapter requires reference_store for "
                    "instrument_id alias resolution"
                ),
                config_key="reference_store",
            )
        for candidate in (ts_code, raw_code, ts_code.split(".", maxsplit=1)[0]):
            if not candidate:
                continue
            iid = self._reference_store.resolve_instrument_id(
                candidate, source="tushare"
            )
            if iid is None:
                continue
            summary = self._reference_store.get_instrument_summary(iid)
            if summary is not None and summary.asset_class != "commodity":
                return None
            return iid
        return None

    def fetch_metal_daily(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """Fetch precious metals daily data from Tushare fx_daily API."""
        compact_start = start_date.replace("-", "")
        compact_end = end_date.replace("-", "")

        results: list[pl.DataFrame] = []

        for code in codes:
            ts_code = METAL_CODE_ALIASES.get(code, code)
            instrument_id = self._resolve_instrument_id(ts_code, code)
            if instrument_id is None:
                continue

            with tushare_fetch_error_handler("fx_daily", ts_code):
                response = self._client.query(
                    api_name="fx_daily",
                    fields="ts_code,trade_date,bid_open,bid_high,bid_low,bid_close",
                    ts_code=ts_code,
                    start_date=compact_start,
                    end_date=compact_end,
                )

                if response.is_empty():
                    continue

                df = response.with_columns(
                    pl.lit(instrument_id).alias("instrument_id"),
                    pl.col("trade_date")
                    .cast(pl.String)
                    .str.to_date(format="%Y%m%d", strict=False)
                    .alias("trade_date"),
                    pl.col("trade_date")
                    .cast(pl.String)
                    .str.to_date(format="%Y%m%d", strict=False)
                    .dt.combine(time=pl.time(0, 0, 0))
                    .dt.replace_time_zone("UTC", ambiguous="earliest")
                    .cast(pl.Datetime("ms"))
                    .alias("trade_date_utc"),
                    pl.col("bid_open").cast(pl.Float64).alias("open"),
                    pl.col("bid_high").cast(pl.Float64).alias("high"),
                    pl.col("bid_low").cast(pl.Float64).alias("low"),
                    pl.col("bid_close").cast(pl.Float64).alias("close"),
                ).select(
                    "instrument_id",
                    "trade_date",
                    "trade_date_utc",
                    "open",
                    "high",
                    "low",
                    "close",
                )

                results.append(df)

        if not results:
            return pl.DataFrame(schema=COMMODITY_SOURCE_SCHEMA.schema)

        return pl.concat(results)


__all__ = ["METAL_CODE_ALIASES", "MetalTushareAdapter"]
