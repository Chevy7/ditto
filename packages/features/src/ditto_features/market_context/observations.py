"""Market observations from PIT-filtered inputs. No storage or source selection."""

from __future__ import annotations

import math
from datetime import date
from typing import NamedTuple

import polars as pl


class IndexWindow(NamedTuple):
    change: float
    volatility: float | None
    observed_on: date


class Breadth(NamedTuple):
    advancing: int
    declining: int
    universe: int
    observed_on: date


class MacroTrend(NamedTuple):
    score: float
    observed_on: date
    count: int


_GLOBAL_BENCHMARK_PREFERENCE = ("SPX", "NDX", "DJI", "IXIC", "HSI")
RETURN_WINDOW_OBSERVATIONS = 21
_PAIR_SIZE = 2


def market_breadth(frame: pl.DataFrame) -> Breadth | None:
    """Count each eligible security once at the latest observed date."""
    if frame.is_empty() or not {"trade_date", "close", "pre_close"}.issubset(
        frame.columns
    ):
        return None
    latest = frame.get_column("trade_date").max()
    if not isinstance(latest, date):
        return None
    cross_section = frame.filter(pl.col("trade_date") == latest).filter(
        pl.col("close").is_finite()
        & pl.col("pre_close").is_finite()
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
    return Breadth(
        int((returns > 0).sum()),
        int((returns < 0).sum()),
        len(returns),
        latest,
    )


def _close_series(frame: pl.DataFrame, index_code: str) -> pl.DataFrame:
    return (
        frame.filter(pl.col("index_code") == index_code)
        .sort("trade_date")
        .unique(subset=["trade_date"], keep="last", maintain_order=True)
        .select("trade_date", pl.col("close").cast(pl.Float64))
        .filter(
            pl.col("trade_date").is_not_null()
            & pl.col("close").is_finite()
            & (pl.col("close") > 0)
        )
    )


def index_window(
    frame: pl.DataFrame,
    preference: tuple[str, ...],
) -> IndexWindow | None:
    """Use one date-bound observation for return and annualized volatility."""
    if frame.is_empty() or not {"index_code", "trade_date", "close"}.issubset(
        frame.columns
    ):
        return None
    available = set(frame["index_code"].drop_nulls().unique().to_list())
    chosen = next((code for code in preference if code in available), None)
    if chosen is None:
        return None
    closes = _close_series(frame, chosen)
    if len(closes) < RETURN_WINDOW_OBSERVATIONS:
        return None
    window = closes.get_column("close").tail(RETURN_WINDOW_OBSERVATIONS)
    start = float(window[0])
    end = float(window[-1])
    if start == 0.0:
        return None
    returns = window.pct_change().drop_nulls()
    volatility = returns.std(ddof=1)
    volatility_value = (
        float(volatility) * math.sqrt(252.0)
        if isinstance(volatility, (int, float))
        else None
    )
    return IndexWindow(
        end / start - 1.0, volatility_value, closes.get_column("trade_date")[-1]
    )


def domestic_macro_trend(
    frame: pl.DataFrame, *, exclude_codes: frozenset[str]
) -> MacroTrend | None:
    """Compute domestic CN macro trend score (filtering out US FRED indicator codes)."""
    if frame.is_empty() or not {"indicator_code", "obs_date", "value"}.issubset(
        frame.columns
    ):
        return None
    domestic = frame.filter(~pl.col("indicator_code").is_in(exclude_codes))
    if domestic.is_empty():
        return None
    sample = (
        domestic.select(
            "indicator_code", "obs_date", pl.col("value").cast(pl.Float64, strict=False)
        )
        .filter(pl.col("obs_date").is_not_null() & pl.col("value").is_finite())
        .sort("obs_date")
        .group_by("indicator_code")
        .tail(_PAIR_SIZE)
        .filter(pl.len().over("indicator_code") == _PAIR_SIZE)
    )
    if sample.is_empty():
        return None
    trend_values: list[float] = []
    for group in sample.partition_by("indicator_code"):
        values = group.get_column("value")
        scale = max(abs(float(values[0])), 1.0)
        trend_values.append(
            max(-1.0, min(1.0, (float(values[1]) - float(values[0])) / scale))
        )
    latest = sample.get_column("obs_date").max()
    if not isinstance(latest, date):
        return None
    return MacroTrend(sum(trend_values) / len(trend_values), latest, sample.height)


def global_return_1d(frame: pl.DataFrame) -> float | None:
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
