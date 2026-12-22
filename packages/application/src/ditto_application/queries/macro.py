"""Macro query facade — Data Layer v2 + QueryClock macro indicator reads."""

from __future__ import annotations

import re
from datetime import date, datetime

import polars as pl
from ditto_data.services.lake_market import LakeMarketReader
from ditto_data.services.macro_service import MacroService
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._maturity_gate import assert_query_datasets_allowed

__all__ = ["MacroQueryFacade"]

_MACRO_INDICATORS_DATASET = "macro_indicators"
_EMPTY_MACRO_SCHEMA: dict[str, pl.DataType | type[pl.DataType]] = {
    "code": pl.String,
    "date": pl.Date,
    "value": pl.Float64,
    "region": pl.String,
    "name": pl.String,
    "category": pl.String,
    "frequency": pl.String,
    "source": pl.String,
}


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_optional_date(raw: str | date | None) -> date | None:
    if raw is None:
        return None
    if isinstance(raw, datetime):
        raise AppQueryError(
            f"Expected calendar date (YYYY-MM-DD), not datetime: {raw!r}"
        )
    if isinstance(raw, date):
        return raw
    if _ISO_DATE_RE.fullmatch(raw) is None:
        raise AppQueryError(f"Invalid ISO date: {raw!r}")
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise AppQueryError(f"Invalid ISO date: {raw!r}") from exc


class MacroQueryFacade:
    """
    Macro 域查询 facade (Data Layer v2 + QueryClock).

    封装 ``MacroService`` 与 ``LakeMarketReader``，读取 CN 宏观与 US FRED/ALFRED。
    """

    def __init__(
        self,
        macro_service: MacroService,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        self._service = macro_service
        self._lake_market = lake_market

    def find_indicators(
        self,
        *,
        indicators: list[int] | list[str] | None = None,
        start: str | None = None,
        end: str | None = None,
        category: str | None = None,
        frequency: str | None = None,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """查询 PIT 截断的宏观指标时间序列。"""
        self._assert_macro_indicators_allowed(
            allow_experimental_data=allow_experimental_data,
        )
        parsed_start = _parse_optional_date(start)
        parsed_end = _parse_optional_date(end)
        codes: list[str] | None = (
            [str(item) for item in indicators] if indicators is not None else None
        )
        catalog = self._service.list_indicators(category=category)
        if frequency is not None and not catalog.is_empty():
            catalog = catalog.filter(pl.col("frequency") == frequency)
        if codes is not None and not catalog.is_empty():
            catalog = catalog.filter(pl.col("code").is_in(codes))

        if (category is not None or frequency is not None) and catalog.is_empty():
            return pl.DataFrame(schema=_EMPTY_MACRO_SCHEMA)

        allowed_codes: list[str] | None = (
            catalog["code"].to_list()
            if (category is not None or frequency is not None)
            else codes
        )

        series = self._read_series(
            codes=allowed_codes,
            start=parsed_start,
            end=parsed_end,
            clock=clock,
        )
        if series.is_empty():
            return pl.DataFrame(schema=_EMPTY_MACRO_SCHEMA)

        if not catalog.is_empty():
            meta_cols = [
                c
                for c in ("code", "name", "category", "frequency", "source")
                if c in catalog.columns
            ]
            series = series.join(catalog.select(meta_cols), on="code", how="left")
        return series.sort(["code", "date"])

    def list_indicators(
        self,
        start: str,
        end: str,
        category: str | None = None,
        *,
        allow_experimental_data: bool = False,
        clock: QueryClock | None = None,
    ) -> pl.DataFrame:
        """按日期范围列出宏观指标及元数据。"""
        return self.find_indicators(
            start=start,
            end=end,
            category=category,
            allow_experimental_data=allow_experimental_data,
            clock=clock,
        )

    def _resolve_macro_clock(
        self,
        *,
        end: date | None,
        clock: QueryClock | None,
    ) -> QueryClock | None:
        if clock is not None:
            return clock
        if end is not None:
            return QueryClock.post_close(end)
        if self._lake_market is None:
            return None
        for dataset_key in (
            "macro_cn_indicator_vintages",
            "macro_us_indicator_vintages",
            "rate_cn_yield_daily",
            "rate_us_yield_daily",
        ):
            resolved = self._lake_market.resolve_clock(dataset_key)
            if resolved is not None:
                return resolved
        return None

    def _read_lake_macro_frames(
        self,
        *,
        resolved_clock: QueryClock,
        start: date | None,
        end: date | None,
    ) -> list[pl.DataFrame]:
        lake_market = self._lake_market
        if lake_market is None:
            return []
        frames: list[pl.DataFrame] = []
        for macro_ds, region_tag in (
            ("macro_cn_indicator_vintages", "cn"),
            ("macro_us_indicator_vintages", "us"),
        ):
            df = lake_market.query_dataset(
                macro_ds, clock=resolved_clock, start=start, end=end
            )
            if df.is_empty():
                continue
            code_col = (
                "indicator_code" if "indicator_code" in df.columns else "series_id"
            )
            frames.append(
                df.select(
                    pl.col(code_col).cast(pl.String).alias("code"),
                    pl.col("obs_date").cast(pl.Date).alias("date"),
                    pl.col("value").cast(pl.Float64),
                    pl.lit(region_tag).alias("region"),
                )
            )
        for rate_ds, region_tag in (
            ("rate_cn_yield_daily", "cn"),
            ("rate_us_yield_daily", "us"),
        ):
            rate_df = lake_market.query_dataset(
                rate_ds, clock=resolved_clock, start=start, end=end
            )
            if rate_df.is_empty() or "instrument_id" not in rate_df.columns:
                continue
            iids = rate_df.get_column("instrument_id").unique().to_list()
            code_map = lake_market.reference_store.get_ts_codes_by_ids(iids)
            if not code_map:
                continue
            val_col = "yield_rate" if "yield_rate" in rate_df.columns else "value"
            frames.append(
                rate_df.with_columns(
                    pl.col("instrument_id")
                    .replace_strict(code_map, default=None, return_dtype=pl.String)
                    .alias("code")
                )
                .filter(pl.col("code").is_not_null())
                .select(
                    pl.col("code"),
                    pl.col("trade_date").cast(pl.Date).alias("date"),
                    pl.col(val_col).cast(pl.Float64).alias("value"),
                    pl.lit(region_tag).alias("region"),
                )
            )
        return frames

    def _read_series(
        self,
        *,
        codes: list[str] | None,
        start: date | None,
        end: date | None,
        clock: QueryClock | None,
    ) -> pl.DataFrame:
        if self._lake_market is not None:
            resolved_clock = self._resolve_macro_clock(end=end, clock=clock)
            if resolved_clock is None:
                return pl.DataFrame(schema=_EMPTY_MACRO_SCHEMA)
            frames = self._read_lake_macro_frames(
                resolved_clock=resolved_clock, start=start, end=end
            )
            if not frames:
                return pl.DataFrame(schema=_EMPTY_MACRO_SCHEMA)
            combined = pl.concat(frames, how="vertical")
            if codes is not None:
                combined = combined.filter(pl.col("code").is_in(codes))
            return combined

        try:
            return self._service.find_indicators(
                codes=codes,
                start=start,
                end=end,
                clock=clock,
            )
        except ValueError as exc:
            raise AppQueryError(str(exc)) from exc

    def _assert_macro_indicators_allowed(
        self,
        *,
        allow_experimental_data: bool,
    ) -> None:
        assert_query_datasets_allowed(
            (_MACRO_INDICATORS_DATASET,),
            allow_experimental_data=allow_experimental_data,
            context="macro query macro_indicators",
        )
