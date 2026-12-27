"""Derive market-context facts from Tier 1 Parquet Lake under QueryClock."""

from __future__ import annotations

from dataclasses import replace
from typing import Literal

import polars as pl
from ditto_data.models.source_codes import FRED_INDICATOR_CODES
from ditto_data.query.contracts import PITQueryContext
from ditto_data.services.lake_market import LakeMarketReader, clock_from_cutoff
from ditto_data.services.market_types import AdjType
from ditto_features.market_context.contracts import MarketRegimeInput
from ditto_features.market_context.observations import (
    RETURN_WINDOW_OBSERVATIONS,
    domestic_macro_trend,
    global_return_1d,
    index_window,
    market_breadth,
)
from ditto_kernel.query_clock import QueryClock

from ditto_application.exceptions import AppConflictError, AppQueryError
from ditto_application.queries.market_context import (
    MarketContextFacts,
    MarketContextMetric,
    market_observation_start,
    verified_market_sources,
)

__all__ = ["PublishedMarketContextSource"]

_CN_INDEX_MARKETS = frozenset({"CN", "SSE", "SZSE", "BSE", "CSI", "SW"})
_BENCHMARK_PREFERENCE = ("000300.SH", "000001.SH", "000985.CSI")
_SMALL_CAP_PREFERENCE = ("000852.SH", "000905.SH", "399006.SZ")
_LARGE_CAP_PREFERENCE = ("000300.SH", "000016.SH")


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
                observed_on=row.get("trade_date"),
                observation_count=1,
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
                observed_on=row.get("obs_date"),
                observation_count=1,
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
        code_map = self._lake_market.reference_store.get_tickers_by_ids(iids)
        return frame.with_columns(
            pl.col("instrument_id")
            .replace_strict(code_map, default=None, return_dtype=pl.String)
            .alias("index_code")
        )

    def _read_frame(self, key: str, clock: QueryClock) -> pl.DataFrame:
        day = clock.as_of_date
        start = market_observation_start(key, day)
        if key == "eq_bar_daily":
            return self._lake_market.bars(
                asset_class="stock", clock=clock, start=start, end=day, adj=AdjType.NONE
            )
        frame = self._lake_market.query_dataset(key, clock=clock, start=start, end=day)
        if key in {"idx_bar_daily", "idx_global_bar_daily"}:
            return self._attach_index_code(frame)
        return frame

    def load(self, context: PITQueryContext) -> MarketContextFacts:
        """Load PIT-visible market & macro facts bounded by ``QueryClock``."""
        try:
            clock = clock_from_cutoff(
                min(context.as_of, context.knowledge_cutoff, context.publication_cutoff)
            )
            sources = verified_market_sources(self._lake_market, context)
            refs = {
                s.dataset_id: s.source_snapshot_ids[0] for s in context.source_snapshots
            }
            frames = {key: self._read_frame(key, clock) for key in sources}
            if sources != verified_market_sources(self._lake_market, context):
                raise AppConflictError(
                    "市场来源状态已变化。请重新读取", code="MARKET_SNAPSHOT_CHANGED"
                )
        except (OSError, ValueError, LookupError, pl.exceptions.PolarsError) as exc:
            raise AppQueryError("market context lake query failed closed") from exc

        empty = pl.DataFrame()
        equity_df = frames.get("eq_bar_daily", empty)
        index_df = frames.get("idx_bar_daily", empty)
        global_index_df = frames.get("idx_global_bar_daily", empty)
        breadth = market_breadth(equity_df)
        advancing: int | None = None
        declining: int | None = None
        universe: int | None = None
        metrics: list[MarketContextMetric] = []
        if breadth is not None:
            advancing, declining, universe, observed_on = breadth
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
                    evidence_ref=refs["eq_bar_daily"],
                    observed_on=observed_on,
                    observation_count=universe,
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
        broad = index_window(cn_index_df, _BENCHMARK_PREFERENCE)
        small = index_window(cn_index_df, _SMALL_CAP_PREFERENCE)
        large = index_window(cn_index_df, _LARGE_CAP_PREFERENCE)
        for name, sample in (
            ("benchmark_return_20d", broad),
            ("small_cap_return_20d", small),
            ("large_cap_return_20d", large),
        ):
            if sample is not None:
                value = sample.change
                metrics.append(
                    MarketContextMetric(
                        name=name,
                        category="a_share"
                        if name == "benchmark_return_20d"
                        else "style",
                        value=value,
                        unit="decimal_return",
                        trend="rising"
                        if value > 0
                        else "falling"
                        if value < 0
                        else "flat",
                        freshness="fresh",
                        evidence_ref=refs["idx_bar_daily"],
                        observed_on=sample.observed_on,
                        observation_count=RETURN_WINDOW_OBSERVATIONS,
                    )
                )
        benchmark = broad.change if broad else None
        small_cap = small.change if small else None
        large_cap = large.change if large else None
        volatility = broad.volatility if broad else None
        if broad is not None and volatility is not None:
            metrics.append(
                MarketContextMetric(
                    name="realized_volatility_20d",
                    category="a_share",
                    value=volatility,
                    unit="annualized_decimal",
                    trend="unknown",
                    freshness="fresh",
                    evidence_ref=refs["idx_bar_daily"],
                    observed_on=broad.observed_on,
                    observation_count=RETURN_WINDOW_OBSERVATIONS,
                )
            )

        cn_key = "macro_cn_indicator_vintages"
        trend = (
            domestic_macro_trend(frames[cn_key], exclude_codes=FRED_INDICATOR_CODES)
            if cn_key in frames
            else None
        )
        macro_trend = trend.score if trend else None
        if trend:
            metrics.append(
                MarketContextMetric(
                    name="macro_trend_score",
                    category="macro",
                    value=trend.score,
                    unit="score",
                    trend="unknown",
                    freshness="fresh",
                    evidence_ref=refs[cn_key],
                    observed_on=trend.observed_on,
                    observation_count=trend.count,
                )
            )
        macro_surprise: float | None = None
        global_return = global_return_1d(global_index_df)
        if "idx_global_bar_daily" in frames:
            metrics.extend(
                _global_index_display_metrics(
                    global_index_df, refs["idx_global_bar_daily"]
                )
            )
        us_key = "macro_us_indicator_vintages"
        if us_key in frames:
            metrics.extend(_fred_display_metrics(frames[us_key], refs[us_key]))
        degraded = tuple(k for k, wm in sources.items() if wm.status == "degraded")
        stale_refs = {refs[k] for k in degraded}
        metrics = [
            replace(m, freshness="stale") if m.evidence_ref in stale_refs else m
            for m in metrics
        ]

        values: dict[str, object] = {
            "advancing_count": advancing,
            "declining_count": declining,
            "universe_count": universe,
            "benchmark_return_20d": benchmark,
            "small_cap_return_20d": small_cap,
            "large_cap_return_20d": large_cap,
            "realized_volatility_20d": volatility,
            "global_return_1d": global_return,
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
                global_return_1d=global_return,
                macro_surprise_score=macro_surprise,
                macro_trend_score=macro_trend,
                declared_missing_inputs=missing,
            ),
            metrics=tuple(metrics),
            data_conflicts=(),
            uncertainties=uncertainties
            + tuple(f"{key}_source_degraded" for key in degraded),
        )
