"""Derive market-context facts from Tier 1 Parquet Lake under QueryClock."""

from __future__ import annotations

import math
from typing import Literal

import polars as pl
from ditto_data.models import FRED_INDICATOR_CODES
from ditto_data.query.contracts import PITQueryContext
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_data.services.market_types import AdjType
from ditto_features.market_context.contracts import MarketRegimeInput

from ditto_application.exceptions import AppQueryError
from ditto_application.queries._lake_helpers import shift_date_clamped
from ditto_application.queries.market_context import (
    MarketContextFacts,
    MarketContextMetric,
)

__all__ = ["PublishedMarketContextSource"]

_CN_INDEX_MARKETS = frozenset({"CN", "SSE", "SZSE", "BSE", "CSI", "SW"})
_BENCHMARK_PREFERENCE = ("000300.SH", "000001.SH", "000985.CSI")
_GLOBAL_BENCHMARK_PREFERENCE = ("SPX", "NDX", "DJI", "IXIC", "HSI")
_SMALL_CAP_PREFERENCE = ("000852.SH", "000905.SH", "399006.SZ")
_LARGE_CAP_PREFERENCE = ("000300.SH", "000016.SH")
_RETURN_WINDOW_OBSERVATIONS = 21
_PAIR_SIZE = 2


def _breadth(frame: pl.DataFrame) -> tuple[int, int, int] | None:
    if frame.is_empty() or not {"trade_date", "close", "pre_close"}.issubset(
        frame.columns
    ):
        return None
    latest = frame.get_column("trade_date").max()
    cross_section = frame.filter(pl.col("trade_date") == latest).filter(
        pl.col("close").is_not_null()
        & pl.col("pre_close").is_not_null()
        & (pl.col("pre_close") > 0)
    )
    if cross_section.is_empty():
        return None
    if "instrument_id" in cross_section.columns:
        cross_section = cross_section.unique(subset=["instrument_id"], keep="last")
    ret_expr = (
        pl.col("close").cast(pl.Float64) / pl.col("pre_close").cast(pl.Float64) - 1.0
    ).alias("_ret")
    returns = cross_section.select(ret_expr).get_column("_ret").drop_nulls()
    return (
        int((returns > 0).sum()),
        int((returns < 0).sum()),
        len(returns),
    )


def _close_series(frame: pl.DataFrame, index_code: str) -> pl.Series:
    return (
        frame.filter(pl.col("index_code") == index_code)
        .sort("trade_date")
        .unique(subset=["trade_date"], keep="last")
        .get_column("close")
        .cast(pl.Float64)
        .drop_nulls()
    )


def _return_and_volatility(
    frame: pl.DataFrame,
    preference: tuple[str, ...],
) -> tuple[float | None, float | None]:
    if frame.is_empty() or not {"index_code", "trade_date", "close"}.issubset(
        frame.columns
    ):
        return None, None
    available = set(frame["index_code"].drop_nulls().unique().to_list())
    chosen = next((code for code in preference if code in available), None)
    if chosen is None:
        return None, None
    closes = _close_series(frame, chosen)
    if len(closes) < _RETURN_WINDOW_OBSERVATIONS:
        return None, None
    window = closes.tail(_RETURN_WINDOW_OBSERVATIONS)
    start = float(window[0])
    end = float(window[-1])
    if start == 0.0:
        return None, None
    returns = window.pct_change().drop_nulls()
    volatility = returns.std(ddof=1)
    volatility_value = (
        float(volatility) * math.sqrt(252.0)
        if isinstance(volatility, (int, float))
        else None
    )
    return end / start - 1.0, volatility_value


def _cn_macro_trend(frame: pl.DataFrame) -> float | None:
    """Compute domestic CN macro trend score (filtering out US FRED indicator codes)."""
    if frame.is_empty() or not {"indicator_code", "obs_date", "value"}.issubset(
        frame.columns
    ):
        return None
    domestic = frame.filter(~pl.col("indicator_code").is_in(FRED_INDICATOR_CODES))
    if domestic.is_empty():
        return None
    trend_values: list[float] = []
    for group in domestic.partition_by("indicator_code"):
        values = (
            group.sort("obs_date")
            .get_column("value")
            .cast(pl.Float64, strict=False)
            .drop_nulls()
            .tail(_PAIR_SIZE)
        )
        if len(values) == _PAIR_SIZE:
            scale = max(abs(float(values[0])), 1.0)
            trend_values.append(
                max(-1.0, min(1.0, (float(values[1]) - float(values[0])) / scale))
            )
    return sum(trend_values) / len(trend_values) if trend_values else None


def _global_return_1d(frame: pl.DataFrame) -> float | None:
    """Compute PIT-visible 1d global benchmark return from ``idx_global_bar_daily``."""
    if frame.is_empty() or not {"index_code", "trade_date", "close"}.issubset(
        frame.columns
    ):
        return None
    available = set(frame["index_code"].drop_nulls().unique().to_list())
    chosen = next(
        (code for code in _GLOBAL_BENCHMARK_PREFERENCE if code in available), None
    )
    if chosen is None:
        return None
    latest = frame.filter(pl.col("index_code") == chosen).sort("trade_date").tail(1)
    if latest.is_empty():
        return None
    row = latest.to_dicts()[0]
    pct = row.get("change_rate")
    if pct is not None:
        return float(pct)
    close = row.get("close")
    pre_close = row.get("pre_close")
    if close is not None and pre_close is not None and float(pre_close) > 0.0:
        return float(close) / float(pre_close) - 1.0
    return None


def _global_index_display_metrics(
    frame: pl.DataFrame,
    evidence_ref: str,
) -> tuple[MarketContextMetric, ...]:
    """Summarize PIT-visible global index observations as context metrics."""
    if frame.is_empty() or not {"index_code", "trade_date", "close"}.issubset(
        frame.columns
    ):
        return ()
    latest = frame.sort("trade_date").group_by("index_code").last()
    metrics: list[MarketContextMetric] = []
    for row in latest.iter_rows(named=True):
        close = row.get("close")
        if close is None:
            continue
        pct = row.get("change_rate")
        trend: Literal["rising", "falling", "unknown"]
        if pct is None:
            trend = "unknown"
        elif float(pct) > 0:
            trend = "rising"
        elif float(pct) < 0:
            trend = "falling"
        else:
            trend = "unknown"
        metrics.append(
            MarketContextMetric(
                name=f"global_index_{str(row['index_code']).lower()}_close",
                category="global",
                value=float(close),
                unit="index_point",
                trend=trend,
                freshness="fresh",
                evidence_ref=evidence_ref,
            )
        )
    return tuple(sorted(metrics, key=lambda m: m.name))


def _fred_display_metrics(
    frame: pl.DataFrame,
    evidence_ref: str,
) -> tuple[MarketContextMetric, ...]:
    """Summarize PIT-visible US FRED observations as context metrics."""
    if frame.is_empty() or not {"series_id", "obs_date", "value"}.issubset(
        frame.columns
    ):
        return ()
    latest = frame.sort("obs_date").group_by("series_id").last()
    metrics: list[MarketContextMetric] = []
    for row in latest.iter_rows(named=True):
        val = row.get("value")
        if val is None:
            continue
        metrics.append(
            MarketContextMetric(
                name=f"fred_{str(row['series_id']).lower()}",
                category="macro",
                value=float(val),
                unit=str(row.get("unit") or "level"),
                trend="unknown",
                freshness="fresh",
                evidence_ref=evidence_ref,
            )
        )
    return tuple(sorted(metrics, key=lambda m: m.name))


class PublishedMarketContextSource:
    """Query equity/index daily and CN/US macro datasets via Lake v2."""

    def __init__(self, lake_market: LakeMarketReader) -> None:
        self._lake_market = lake_market

    def _attach_index_code(self, frame: pl.DataFrame) -> pl.DataFrame:
        if frame.is_empty() or "index_code" in frame.columns:
            return frame
        if "instrument_id" not in frame.columns:
            return frame
        iids = frame.get_column("instrument_id").drop_nulls().unique().to_list()
        code_map = self._lake_market.reference_store.get_ts_codes_by_ids(iids)
        return frame.with_columns(
            pl.col("instrument_id")
            .replace_strict(code_map, default=None, return_dtype=pl.String)
            .alias("index_code")
        )

    def load(self, context: PITQueryContext) -> MarketContextFacts:
        """Load PIT-visible market & macro facts bounded by ``QueryClock``."""
        try:
            clock = clock_from_cutoff(min(context.as_of, context.publication_cutoff))
            day = clock.as_of_date
            equity_df = self._lake_market.bars(
                asset_class="stock",
                clock=clock,
                start=shift_date_clamped(day, -14),
                end=day,
                adj=AdjType.NONE,
            )
            index_df = self._attach_index_code(
                self._lake_market.query_dataset(
                    "idx_bar_daily",
                    clock=clock,
                    start=shift_date_clamped(day, -60),
                    end=day,
                )
            )
            global_index_df = self._attach_index_code(
                self._lake_market.query_dataset(
                    "idx_global_bar_daily",
                    clock=clock,
                    start=shift_date_clamped(day, -60),
                    end=day,
                )
            )
            cn_macro_df = self._lake_market.query_dataset(
                "macro_cn_indicator_vintages",
                clock=clock,
                end=day,
            )
            fred_df = self._lake_market.query_dataset(
                "macro_us_indicator_vintages",
                clock=clock,
                end=day,
            )
        except (OSError, ValueError, LookupError, pl.exceptions.PolarsError) as exc:
            raise AppQueryError(
                f"market context lake query failed closed: {exc}"
            ) from exc

        equity_ref = self._lake_market.version_id("eq_bar_daily")
        index_ref = self._lake_market.version_id("idx_bar_daily")
        global_index_ref = self._lake_market.version_id("idx_global_bar_daily")
        fred_ref = self._lake_market.version_id("macro_us_indicator_vintages")

        breadth = _breadth(equity_df)
        advancing: int | None = None
        declining: int | None = None
        universe: int | None = None
        metrics: list[MarketContextMetric] = []
        if breadth is not None and breadth[2] > 0:
            advancing, declining, universe = breadth
            metrics.append(
                MarketContextMetric(
                    name="a_share_breadth",
                    category="a_share",
                    value=(advancing - declining) / universe,
                    unit="ratio",
                    trend=(
                        "rising"
                        if advancing > declining
                        else "falling"
                        if declining > advancing
                        else "flat"
                    ),
                    freshness="fresh",
                    evidence_ref=equity_ref,
                )
            )

        cn_index_df = (
            index_df.filter(
                pl.col("market")
                .cast(pl.String)
                .str.to_uppercase()
                .is_in(list(_CN_INDEX_MARKETS))
            )
            if not index_df.is_empty() and "market" in index_df.columns
            else index_df
        )
        benchmark, volatility = _return_and_volatility(
            cn_index_df, _BENCHMARK_PREFERENCE
        )
        small_cap, _ = _return_and_volatility(cn_index_df, _SMALL_CAP_PREFERENCE)
        large_cap, _ = _return_and_volatility(cn_index_df, _LARGE_CAP_PREFERENCE)
        if benchmark is not None:
            metrics.append(
                MarketContextMetric(
                    name="benchmark_return_20d",
                    category="a_share",
                    value=benchmark,
                    unit="decimal_return",
                    trend="rising" if benchmark > 0 else "falling",
                    freshness="fresh",
                    evidence_ref=index_ref,
                )
            )
        if volatility is not None:
            metrics.append(
                MarketContextMetric(
                    name="realized_volatility_20d",
                    category="a_share",
                    value=volatility,
                    unit="annualized_decimal",
                    trend="unknown",
                    freshness="fresh",
                    evidence_ref=index_ref,
                )
            )

        macro_trend = _cn_macro_trend(cn_macro_df)
        macro_surprise: float | None = None
        global_return_1d = _global_return_1d(global_index_df)
        metrics.extend(_global_index_display_metrics(global_index_df, global_index_ref))
        metrics.extend(_fred_display_metrics(fred_df, fred_ref))

        values: dict[str, object] = {
            "advancing_count": advancing,
            "declining_count": declining,
            "universe_count": universe,
            "benchmark_return_20d": benchmark,
            "small_cap_return_20d": small_cap,
            "large_cap_return_20d": large_cap,
            "realized_volatility_20d": volatility,
            "global_return_1d": global_return_1d,
            "macro_surprise_score": macro_surprise,
            "macro_trend_score": macro_trend,
        }
        missing = tuple(sorted(name for name, val in values.items() if val is None))
        uncertainties = tuple(f"{name}_not_derivable_from_lake_v2" for name in missing)
        return MarketContextFacts(
            regime_input=MarketRegimeInput(
                as_of=context.as_of,
                knowledge_cutoff=context.knowledge_cutoff,
                publication_cutoff=context.publication_cutoff,
                source_snapshot_ids=context.source_snapshot_ids,
                advancing_count=advancing,
                declining_count=declining,
                universe_count=universe,
                benchmark_return_20d=benchmark,
                small_cap_return_20d=small_cap,
                large_cap_return_20d=large_cap,
                realized_volatility_20d=volatility,
                global_return_1d=global_return_1d,
                macro_surprise_score=macro_surprise,
                macro_trend_score=macro_trend,
                declared_missing_inputs=missing,
            ),
            metrics=tuple(metrics),
            data_conflicts=(),
            uncertainties=uncertainties,
        )
