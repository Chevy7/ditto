"""Tushare FX (Foreign Exchange) data adapter."""

from __future__ import annotations

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.config import DataSourceSettings
from ditto_data.sources.base import SourceConfigurationError
from ditto_data.sources.schemas.fx_schemas import FX_SOURCE_SCHEMA
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.processors.error_handler import (
    tushare_fetch_error_handler,
)


class FxTushareAdapter:
    """
    Tushare adapter for FX daily data.

    外汇日线行情数据适配器，从 Tushare fx_daily 接口获取数据，
    并经 ``ReferenceReaderPort`` 解析一等公民 ``instrument_id``。
    """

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

    def _resolve_instrument_id(self, ts_code: str) -> int | None:
        if self._reference_store is None:
            raise SourceConfigurationError(
                message=(
                    "FxTushareAdapter requires reference_store for "
                    "instrument_id alias resolution"
                ),
                config_key="reference_store",
            )
        clean = ts_code.split(".", maxsplit=1)[0].strip().upper()
        candidates = (ts_code, clean) if clean and clean != ts_code else (ts_code,)
        for candidate in candidates:
            resolved = self._reference_store.resolve_instrument_id(
                candidate, source="tushare"
            )
            if resolved is None:
                continue
            summary = self._reference_store.get_instrument_summary(resolved)
            if summary is not None and summary.asset_class != "fx":
                return None
            return resolved
        return None

    def fetch_fx_daily(
        self,
        ts_codes: list[str],
        start_date: str,
        end_date: str,
    ) -> pl.DataFrame:
        """Fetch FX daily data from Tushare and map via ``ReferenceReaderPort``."""
        compact_start = start_date.replace("-", "")
        compact_end = end_date.replace("-", "")

        results: list[pl.DataFrame] = []

        for ts_code in ts_codes:
            instrument_id = self._resolve_instrument_id(ts_code)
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
            return pl.DataFrame(schema=FX_SOURCE_SCHEMA.schema)

        return pl.concat(results)


__all__ = ["FxTushareAdapter"]
