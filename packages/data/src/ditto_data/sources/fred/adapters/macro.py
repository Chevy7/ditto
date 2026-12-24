"""FRED macro data adapter."""

from __future__ import annotations

import datetime
import math
from dataclasses import dataclass
from typing import Final

import polars as pl

from ditto_data.catalog.macro_indicators import get_fred_indicator
from ditto_data.sources.fred.adapters.base import BaseFredAdapter
from ditto_data.sources.fred.client import FredVintageLimitExceededError
from ditto_data.sources.schemas.macro_schemas import MACRO_INDICATOR_SOURCE_SCHEMA

__all__ = ["ALFRED_FULL_HISTORY_REALTIME_START", "MacroFredAdapter"]

ALFRED_FULL_HISTORY_REALTIME_START: Final[str] = "1776-07-04"
_ALFRED_OPEN_REALTIME_END: Final[str] = "9999-12-31"
# FRED enforces a hard server-side cap of 2,000 vintage dates per observations call.
_ALFRED_VINTAGE_CHUNK_SIZE: Final[int] = 1800

_ALFRED_OBSERVATIONS_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "date": pl.Date,
    "value": pl.Float64,
    "realtime_start": pl.Date,
    "realtime_end": pl.Date,
}


@dataclass(slots=True)
class _AlfredObsRecord:
    obs_date: datetime.date
    value: float | None
    realtime_start: datetime.date
    realtime_end: datetime.date | None


def _alfred_values_equal(left: float | None, right: float | None) -> bool:
    if left is None or right is None:
        return left is right
    return left == right or (math.isnan(left) and math.isnan(right))


_MACRO_US_FRED_LAKE_SCHEMA: Final[dict[str, pl.DataType | type[pl.DataType]]] = {
    "indicator_code": pl.String,
    "series_id": pl.String,
    "obs_date": pl.Date,
    "realtime_start": pl.Date,
    "realtime_end": pl.Date,
    "value": pl.Float64,
    "is_pit_revised": pl.Boolean,
    "frequency": pl.String,
    "unit": pl.String,
}


def _normalize_existing_alfred_frame(
    existing_frame: pl.DataFrame | None,
) -> pl.DataFrame:
    if existing_frame is None or existing_frame.is_empty():
        return pl.DataFrame(schema=_MACRO_US_FRED_LAKE_SCHEMA)
    open_end_date = datetime.date.fromisoformat(_ALFRED_OPEN_REALTIME_END)
    return existing_frame.select(
        [
            pl.col(col).cast(dtype, strict=False).alias(col)
            if col in existing_frame.columns
            else (
                pl.lit(open_end_date, dtype=pl.Date).alias(col)
                if col == "realtime_end"
                else pl.lit(None, dtype=dtype).alias(col)
            )
            for col, dtype in _MACRO_US_FRED_LAKE_SCHEMA.items()
        ]
    )


def _take_latest_vintage_as_of(
    observations: pl.DataFrame,
    as_of: datetime.date,
) -> pl.DataFrame:
    """
    Collapse ALFRED revisions to the latest vintage known by ``as_of``.

    FRED ALFRED returns one row per published revision; each row's
    ``realtime_start`` is the date that vintage became public. For a
    point-in-time query anchored at ``as_of``, the value actually known is
    the vintage with the greatest ``realtime_start`` on or before ``as_of``.

    """
    if observations.height == 0 or "realtime_start" not in observations.columns:
        return observations
    return (
        observations.filter(pl.col("realtime_start") <= as_of)
        .sort("realtime_start")
        .unique(subset=["date"], keep="last")
    )


def _coalesce_chunk_boundary_carryovers(
    chunks: list[tuple[datetime.date, pl.DataFrame]],
) -> pl.DataFrame:
    """
    Merge chunked ALFRED ``output_type=1`` slices without introducing pseudo-vintages.

    When splitting ``[realtime_start, realtime_end]`` across contiguous vintage windows
    ``[win_start, next_win_start - 1d]``, FRED emits a carry-over row at
    ``realtime_start == chunk_start`` for every observation whose value did not change
    across the boundary. Merging ONLY strictly contiguous rows
    (``prev.realtime_end == chunk_start - 1d``) with equal ``(date, value)`` preserves
    exact ALFRED vintage history without erasing retractions or re-publications.
    """
    non_empty = [(cs, df) for cs, df in chunks if df.height > 0]
    if not non_empty:
        return pl.DataFrame(schema=_ALFRED_OBSERVATIONS_SCHEMA)
    if len(non_empty) == 1:
        return non_empty[0][1]

    by_obs: dict[datetime.date, list[_AlfredObsRecord]] = {}
    for idx, (chunk_start, df) in enumerate(non_empty):
        expected_prev_end = chunk_start - datetime.timedelta(days=1)
        ordered = df.sort(["date", "realtime_start"])
        for row in ordered.iter_rows(named=True):
            obs_d = row["date"]
            rt_s = row["realtime_start"]
            rt_e = row["realtime_end"]
            val = row["value"]
            if obs_d is None or rt_s is None:
                continue
            bucket = by_obs.setdefault(obs_d, [])
            if (
                idx > 0
                and rt_s == chunk_start
                and bucket
                and bucket[-1].realtime_end == expected_prev_end
                and _alfred_values_equal(bucket[-1].value, val)
            ):
                # Contiguous carry-over with unchanged value: extend prior interval.
                bucket[-1].realtime_end = rt_e
            else:
                bucket.append(_AlfredObsRecord(obs_d, val, rt_s, rt_e))

    merged_rows = [
        (rec.obs_date, rec.value, rec.realtime_start, rec.realtime_end)
        for rows in by_obs.values()
        for rec in rows
    ]
    if not merged_rows:
        return pl.DataFrame(schema=_ALFRED_OBSERVATIONS_SCHEMA)
    return pl.DataFrame(
        merged_rows,
        schema=_ALFRED_OBSERVATIONS_SCHEMA,
        orient="row",
    ).sort(["date", "realtime_start"])


class MacroFredAdapter(BaseFredAdapter):
    """
    Adapter for fetching macro indicators from FRED API.

    Normalizes FRED data to MACRO_INDICATOR_SOURCE_SCHEMA format.

    PIT semantics:
        FRED/ALFRED ``realtime_start`` is the date on which a specific vintage
        became public. When ``realtime_end`` is supplied, every series uses the
        ALFRED window (uncapped at the start unless the caller narrows it) and
        revisions collapse to the latest vintage actually known by that date.

        knowledge_date 语义（#432）：
        - ALFRED 模式（realtime_end 给定）：所选 vintage 的 ``realtime_start``
          是该修订的公开日，作为 knowledge_date 是事实；
        - 默认模式（无 realtime 参数）：FRED 默认 realtime 窗口为请求当天，
          返回行的 ``realtime_start`` 等于请求日，即**采集时间**而非该值
          首次发布的精确时刻；未知首次发布时刻保持未知，不以观察日或
          裁剪后的 realtime_start 伪装发布时刻（保守 PIT：值不早于采集日
          可见，真实发布可能更早）。

    """

    def fetch_indicators(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
        *,
        realtime_start: str | None = None,
        realtime_end: str | None = None,
    ) -> pl.DataFrame:
        """
        Fetch multiple macro indicators from FRED.

        Args:
            codes: List of unified indicator codes (e.g., ["US_UNRATE", "US_GDP_QOQ"]).
            start_date: Start date (YYYY-MM-DD).
            end_date: End date (YYYY-MM-DD).
            realtime_start: Optional ALFRED realtime window start (YYYY-MM-DD).
                未提供时不裁剪 realtime 起点（完整 vintage 历史），避免排除
                公开日早于观察窗口起点的修订。
            realtime_end: Optional ALFRED realtime PIT anchor (YYYY-MM-DD).
                When set, the FRED API receives the realtime window, revisions
                collapse to the latest vintage known by this date, and
                ``knowledge_date`` remains the selected vintage's exact
                ``realtime_start``.

        Returns:
            DataFrame with MACRO_INDICATOR_SOURCE_SCHEMA columns.
            Unknown codes are skipped.

        """
        results: list[pl.DataFrame] = []

        for code in codes:
            indicator = get_fred_indicator(code)
            if indicator is None:
                # Skip unknown codes
                continue

            # Bind to a local so the None-check narrows ``realtime_end`` to
            # ``str`` within the branch (a captured bool would not propagate).
            realtime_end_str = realtime_end
            if realtime_end_str is not None:
                as_of = datetime.date.fromisoformat(realtime_end_str)
                # Fetch ALFRED vintage observations known by realtime_end.
                # 未显式给 realtime_start 时不以观察起点裁剪 realtime 窗口：
                # 公开日早于观察窗口起点的修订行同样参与 as-of 折叠，
                # 否则这些行会被整行排除（修订丢失）。
                df = self._client.get_series_observations(
                    series_id=indicator.series_id,
                    observation_start=start_date,
                    observation_end=end_date,
                    realtime_start=realtime_start,
                    realtime_end=realtime_end_str,
                )
                # Collapse revisions to the latest vintage known at as_of
                df = _take_latest_vintage_as_of(df, as_of)
            else:
                # The current response still carries the start date of the
                # selected provider vintage. Do not substitute observation date.
                df = self._client.get_series_observations(
                    series_id=indicator.series_id,
                    observation_start=start_date,
                    observation_end=end_date,
                )

            if df.height == 0:
                continue

            # Transform to MACRO_INDICATOR_SOURCE_SCHEMA
            # null 观测值（FRED "." 形态）＝当日无观测，不是 0——整行
            # 丢弃（#658 批次4：DQ not_null(value) 阻断 null 值行写入）。
            transformed = (
                df.with_columns(
                    pl.lit(code).alias("indicator_code"),
                    pl.lit(indicator.name).alias("indicator_name"),
                    pl.lit(indicator.category).alias("category"),
                    pl.lit(indicator.frequency).alias("frequency"),
                    pl.lit(indicator.need_pit).alias("need_pit"),
                    pl.col("realtime_start").alias("knowledge_date"),
                    pl.lit("fred").alias("source"),
                    pl.lit(indicator.unit).alias("unit"),
                    pl.lit(indicator.description).alias("description"),
                )
                .filter(
                    pl.col("knowledge_date").is_not_null()
                    & pl.col("value").is_not_null()
                )
                .select(
                    "indicator_code",
                    "indicator_name",
                    "category",
                    "frequency",
                    "need_pit",
                    "date",
                    "value",
                    "knowledge_date",
                    "source",
                    "unit",
                    "description",
                )
            )

            results.append(transformed)

        if not results:
            # Return empty DataFrame with correct schema
            return pl.DataFrame(schema=MACRO_INDICATOR_SOURCE_SCHEMA.schema)

        return pl.concat(results)

    def _query_observations(
        self,
        *,
        series_id: str,
        start_date: str,
        end_date: str,
        realtime_start: str,
        realtime_end: str,
        output_type: int,
    ) -> pl.DataFrame:
        try:
            return self._client.get_series_observations(
                series_id=series_id,
                observation_start=start_date,
                observation_end=end_date,
                realtime_start=realtime_start,
                realtime_end=realtime_end,
                output_type=output_type,
            )
        except TypeError:
            # Fallback for test stubs lacking the output_type kwarg.
            return self._client.get_series_observations(
                series_id=series_id,
                observation_start=start_date,
                observation_end=end_date,
                realtime_start=realtime_start,
                realtime_end=realtime_end,
            )

    def _fetch_observations_with_vintage_fallback(
        self,
        *,
        series_id: str,
        start_date: str,
        end_date: str,
        realtime_start: str,
        realtime_end: str,
        output_type: int,
    ) -> pl.DataFrame:
        """Fetch ALFRED observations, handling FRED's 2,000-vintage-date cap."""
        try:
            return self._query_observations(
                series_id=series_id,
                start_date=start_date,
                end_date=end_date,
                realtime_start=realtime_start,
                realtime_end=realtime_end,
                output_type=output_type,
            )
        except FredVintageLimitExceededError:
            pass

        # Step 1: No obs with obs_date >= start_date can publish before start_date.
        clamped_rt_start = max(realtime_start, start_date)
        if clamped_rt_start > realtime_end:
            return pl.DataFrame(schema=_ALFRED_OBSERVATIONS_SCHEMA)
        if clamped_rt_start > realtime_start:
            try:
                return self._query_observations(
                    series_id=series_id,
                    start_date=start_date,
                    end_date=end_date,
                    realtime_start=clamped_rt_start,
                    realtime_end=realtime_end,
                    output_type=output_type,
                )
            except FredVintageLimitExceededError:
                pass

        # Step 2: Still > 2,000 vintages -> chunk via /series/vintagedates.
        vintage_dates = sorted(
            set(
                self._client.get_series_vintage_dates(
                    series_id,
                    realtime_start=clamped_rt_start,
                    realtime_end=realtime_end,
                )
            )
        )
        if not vintage_dates:
            return pl.DataFrame(schema=_ALFRED_OBSERVATIONS_SCHEMA)
        chunks: list[tuple[datetime.date, pl.DataFrame]] = []
        total = len(vintage_dates)
        for offset in range(0, total, _ALFRED_VINTAGE_CHUNK_SIZE):
            win = vintage_dates[offset : offset + _ALFRED_VINTAGE_CHUNK_SIZE]
            win_start = win[0]
            next_offset = offset + _ALFRED_VINTAGE_CHUNK_SIZE
            if next_offset >= total:
                win_end = realtime_end
            else:
                next_start = datetime.date.fromisoformat(vintage_dates[next_offset])
                win_end = (next_start - datetime.timedelta(days=1)).isoformat()
            part = self._query_observations(
                series_id=series_id,
                start_date=start_date,
                end_date=end_date,
                realtime_start=win_start,
                realtime_end=win_end,
                output_type=output_type,
            )
            chunks.append((datetime.date.fromisoformat(win_start), part))
        return _coalesce_chunk_boundary_carryovers(chunks)

    def fetch_alfred_vintages(
        self,
        codes: list[str],
        start_date: str,
        end_date: str,
        *,
        realtime_start: str = ALFRED_FULL_HISTORY_REALTIME_START,
        realtime_end: str = _ALFRED_OPEN_REALTIME_END,
        output_type: int = 1,
    ) -> pl.DataFrame:
        """
        Fetch full ALFRED vintage history for ``macro_us_fred`` Parquet storage.

        Per ``local-213`` D5 / T1.10:
        - ALL series (including daily H.15 Treasury yields, weekly H.4.1 Fed
          balance sheet, and weekly H.10 FX) request true ALFRED ``realtime_start``
          with ``output_type=1`` and ``realtime_start="1776-07-04"`` (falling back
          to causal ``observation_start`` clamp and 1,800-vintage chunking with
          boundary coalescing only when FRED's 2,000-vintage limit is hit).
        - ALL percentage-denominated series (``indicator.unit == "%"``) scale
          ``value * 0.01`` at ingestion and store canonical ``unit = "decimal_rate"``.
        """
        results: list[pl.DataFrame] = []
        for code in codes:
            indicator = get_fred_indicator(code)
            if indicator is None:
                continue

            df = self._fetch_observations_with_vintage_fallback(
                series_id=indicator.series_id,
                start_date=start_date,
                end_date=end_date,
                realtime_start=realtime_start,
                realtime_end=realtime_end,
                output_type=output_type,
            )

            if df.height == 0:
                continue

            has_rt_start = "realtime_start" in df.columns
            has_rt_end = "realtime_end" in df.columns
            rt_start_expr = (
                pl.col("realtime_start").cast(pl.Date)
                if has_rt_start
                else pl.col("date").cast(pl.Date)
            )
            rt_end_expr = (
                pl.col("realtime_end").cast(pl.Date)
                if has_rt_end
                else pl.lit(datetime.date(9999, 12, 31), dtype=pl.Date)
            )
            is_pct_unit = indicator.unit.strip() == "%"
            val_expr = pl.col("value").cast(pl.Float64, strict=False)
            if is_pct_unit:
                val_expr = val_expr * 0.01
            stored_unit = "decimal_rate" if is_pct_unit else indicator.unit

            # Keep null value rows for need_pit=True series so ALFRED retractions
            # supersede prior non-null vintages instead of resurrecting them.
            filtered_df = (
                df if indicator.need_pit else df.filter(pl.col("value").is_not_null())
            )
            transformed = filtered_df.select(
                pl.lit(code, dtype=pl.String).alias("indicator_code"),
                pl.lit(indicator.series_id, dtype=pl.String).alias("series_id"),
                pl.col("date").cast(pl.Date).alias("obs_date"),
                rt_start_expr.alias("realtime_start"),
                rt_end_expr.alias("realtime_end"),
                val_expr.alias("value"),
                pl.lit(indicator.need_pit, dtype=pl.Boolean).alias("is_pit_revised"),
                pl.lit(indicator.frequency, dtype=pl.String).alias("frequency"),
                pl.lit(stored_unit, dtype=pl.String).alias("unit"),
            ).filter(
                pl.col("obs_date").is_not_null()
                & pl.col("realtime_start").is_not_null()
            )
            if transformed.height > 0:
                results.append(transformed)

        if not results:
            return pl.DataFrame(schema=_MACRO_US_FRED_LAKE_SCHEMA)
        return (
            pl.concat(results, how="vertical")
            .unique(
                subset=["indicator_code", "obs_date", "realtime_start"],
                keep="last",
            )
            .sort(["indicator_code", "obs_date", "realtime_start"])
        )

    def sync_alfred_incremental(
        self,
        codes: list[str],
        *,
        target_date: datetime.date,
        existing_frame: pl.DataFrame | None = None,
        last_sync_date: datetime.date | None = None,
        non_pit_lookback_days: int = 60,
        pit_history_start: str = "1990-01-01",
    ) -> pl.DataFrame:
        """
        Incremental ALFRED state machine (``local-213`` D5):

        - ``need_pit=True``: probe ``/series/vintagedates(last_sync_date)``.
          If any new vintage exists (or indicator is absent from ``existing_frame``),
          fetch untruncated history (``output_type=1``, ``realtime_start="1776-07-04"``,
          ``observation_start="1990-01-01"``) and atomically replace that indicator's
          rows in the table (zero narrow-window pseudo-vintages).
        - ``need_pit=False``: fetch recent ``non_pit_lookback_days`` with
          ``output_type=1``, ``realtime_start="1776-07-04"`` and upsert by PK.
        """
        current = _normalize_existing_alfred_frame(existing_frame)
        existing_codes: set[str] = (
            set(current.get_column("indicator_code").unique().to_list())
            if not current.is_empty() and "indicator_code" in current.columns
            else set()
        )
        probe_start = (
            last_sync_date.isoformat()
            if last_sync_date is not None
            else (target_date - datetime.timedelta(days=30)).isoformat()
        )
        recent_start = (
            target_date - datetime.timedelta(days=non_pit_lookback_days)
        ).isoformat()
        target_iso = target_date.isoformat()

        pk_cols = ["indicator_code", "obs_date", "realtime_start"]
        for code in codes:
            indicator = get_fred_indicator(code)
            if indicator is None:
                continue

            if indicator.need_pit:
                must_sync = code not in existing_codes
                if not must_sync:
                    # FRED /series/vintagedates returns HTTP 500 Internal Server Error
                    # on quarterly/monthly series when ``realtime_start`` matches zero
                    # vintages. Fetch the compact full vintage list (~100-800 dates)
                    # and filter ``>= probe_start`` locally instead.
                    all_vintages = self._client.get_series_vintage_dates(
                        indicator.series_id,
                    )
                    must_sync = any(v >= probe_start for v in all_vintages)
                if not must_sync:
                    continue
                full_df = self.fetch_alfred_vintages(
                    [code],
                    start_date=pit_history_start,
                    end_date=target_iso,
                    realtime_start=ALFRED_FULL_HISTORY_REALTIME_START,
                    realtime_end=_ALFRED_OPEN_REALTIME_END,
                    output_type=1,
                )
                if full_df.is_empty():
                    continue
                kept = current.filter(pl.col("indicator_code") != code)
                current = (
                    pl.concat([kept, full_df], how="vertical")
                    if not kept.is_empty()
                    else full_df
                )
            else:
                recent_df = self.fetch_alfred_vintages(
                    [code],
                    start_date=recent_start,
                    end_date=target_iso,
                    realtime_start=ALFRED_FULL_HISTORY_REALTIME_START,
                    realtime_end=_ALFRED_OPEN_REALTIME_END,
                    output_type=1,
                )
                if recent_df.is_empty():
                    continue
                if current.is_empty():
                    current = recent_df
                else:
                    kept = current.join(
                        recent_df.select(pk_cols),
                        on=pk_cols,
                        how="anti",
                        nulls_equal=True,
                    )
                    current = pl.concat([kept, recent_df], how="vertical")

        if current.is_empty():
            return pl.DataFrame(schema=_MACRO_US_FRED_LAKE_SCHEMA)
        return current.unique(subset=pk_cols, keep="last").sort(pk_cols)
