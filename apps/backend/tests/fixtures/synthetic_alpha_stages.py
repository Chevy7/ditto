"""Minimal deterministic test-only DecisionStage doubles for backtest fixtures."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

import polars as pl
from ditto_kernel.identity import InstrumentId
from ditto_strategy.alpha.context import SelectionCounts, StrategyContext
from ditto_strategy.alpha.frame import FrameCol, validate_frame

__all__ = [
    "RiskLockFilter",
    "ScoringMethod",
    "ScoringStage",
    "SelectionStage",
    "SignalStage",
    "TrailingStopStage",
    "TrendFilterStage",
    "UniverseStage",
]


@dataclass(frozen=True)
class UniverseStage:
    """Keep only rows matching the configured instrument_id allowlist."""

    instrument_ids: frozenset[InstrumentId]

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        del context
        validate_frame(frame, (FrameCol.INSTRUMENT_ID,))
        return frame.filter(pl.col("instrument_id").is_in(list(self.instrument_ids)))


@dataclass(frozen=True)
class SignalStage:
    """Attach or alias a precomputed signal column onto a DecisionFrame."""

    signal_column: str = "signal_value"
    source_column: str | None = None

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        del context
        validate_frame(frame, (FrameCol.INSTRUMENT_ID,))
        if self.source_column is not None:
            return frame.with_columns(
                pl.col(self.source_column).alias(self.signal_column),
            )
        if self.signal_column not in frame.columns:
            return frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias(self.signal_column),
            )
        return frame


@dataclass(frozen=True)
class RiskLockFilter:
    """Exclude instruments present in ``context.risk_locked_instruments``."""

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        validate_frame(frame, (FrameCol.INSTRUMENT_ID,))
        locked = context.risk_locked_instruments
        if not locked:
            return frame
        return frame.filter(
            ~pl.col(FrameCol.INSTRUMENT_ID).is_in(list(locked.keys())),
        )


@dataclass(frozen=True)
class TrendFilterStage:
    """Filter rows by directional signal threshold."""

    threshold: float = 0.0
    direction: Literal["long", "short", "both"] = "long"
    signal_column: str = "signal_value"

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        del context
        validate_frame(frame, (FrameCol.INSTRUMENT_ID,))
        col = pl.col(self.signal_column)
        if self.direction == "long":
            mask = col >= self.threshold
        elif self.direction == "short":
            mask = col <= -self.threshold
        elif self.direction == "both":
            mask = col.abs() >= self.threshold
        else:
            raise ValueError(f"unsupported trend direction: {self.direction!r}")
        return frame.filter(mask)


@dataclass(frozen=True)
class TrailingStopStage:
    """Zero weights for held positions falling below cost * (1 - rate)."""

    trailing_stop_rate: float
    price_column: str = "close"

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        if not context.positions or self.price_column not in frame.columns:
            return frame
        stop_frame = pl.DataFrame(
            {
                "instrument_id": list(context.positions.keys()),
                "stop_price": [
                    cost * (1 - self.trailing_stop_rate)
                    for cost in context.positions.values()
                ],
            },
        )
        triggered = (
            frame.select("instrument_id", self.price_column)
            .join(stop_frame, on="instrument_id", how="inner")
            .filter(pl.col(self.price_column) < pl.col("stop_price"))
        )
        if triggered.is_empty():
            return frame
        triggered_ids = triggered["instrument_id"].to_list()
        result = frame.with_columns(
            pl.when(pl.col("instrument_id").is_in(triggered_ids))
            .then(pl.lit(0.0))
            .otherwise(pl.col("weight").fill_null(0.0))
            .alias("weight"),
        )
        if "reason_codes" not in result.columns:
            result = result.with_columns(
                pl.lit(None).cast(pl.List(pl.Utf8)).alias("reason_codes"),
            )
        return result.with_columns(
            pl.when(pl.col("instrument_id").is_in(triggered_ids))
            .then(
                pl.coalesce(
                    pl.col("reason_codes"),
                    pl.lit([]).cast(pl.List(pl.Utf8)),
                ).list.concat(pl.lit(["trailing_stop"])),
            )
            .otherwise(pl.col("reason_codes"))
            .alias("reason_codes"),
        )


class ScoringMethod(StrEnum):
    """Score transformation mode for test pipelines."""

    RAW = "raw"
    RANK = "rank"
    ZSCORE = "zscore"


@dataclass(frozen=True)
class ScoringStage:
    """Convert ``signal_value`` to ``score`` using raw, rank, or z-score."""

    method: ScoringMethod = ScoringMethod.RANK
    ascending: bool = False
    output_column: str = "score"
    input_column: str = "signal_value"

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        del context
        validate_frame(frame, (FrameCol.INSTRUMENT_ID,))
        if self.input_column not in frame.columns:
            return frame.with_columns(
                pl.lit(None, dtype=pl.Float64).alias(self.output_column),
            )
        raw = pl.col(self.input_column)
        col = pl.when(raw.is_finite()).then(raw)
        if self.method == ScoringMethod.RAW:
            return frame.with_columns(col.alias(self.output_column))
        if self.method == ScoringMethod.RANK:
            rank_expr = col.rank(method="average", descending=self.ascending)
            count_expr = col.count()
            return frame.with_columns(
                (rank_expr / count_expr).alias(self.output_column),
            )
        mean = col.mean()
        std = col.std()
        direction = -1.0 if self.ascending else 1.0
        return frame.with_columns(
            pl.when(col.is_null())
            .then(None)
            .when(std == 0)
            .then(pl.lit(0.0))
            .otherwise(direction * (col - mean) / std)
            .alias(self.output_column),
        )


@dataclass(frozen=True)
class SelectionStage:
    """Select top K finite-scored rows with deterministic instrument_id tie-break."""

    top_k: int
    score_column: str = "score"
    ascending: bool = False

    def process(self, frame: pl.DataFrame, context: StrategyContext) -> pl.DataFrame:
        validate_frame(frame, (FrameCol.INSTRUMENT_ID,))
        if frame.is_empty():
            context.selection_counts = SelectionCounts(self.top_k, 0, 0)
            return frame.clear()
        if self.score_column in frame.columns:
            finite = pl.col(self.score_column).is_finite().fill_null(False)
            frame = frame.filter(finite)
        if self.top_k <= 0:
            context.selection_counts = SelectionCounts(self.top_k, frame.height, 0)
            return frame.clear()
        sorted_frame = frame.sort(
            by=(self.score_column, FrameCol.INSTRUMENT_ID),
            descending=(not self.ascending, False),
            nulls_last=True,
        )
        selected_count = min(self.top_k, sorted_frame.height)
        context.selection_counts = SelectionCounts(
            self.top_k, sorted_frame.height, selected_count
        )
        return sorted_frame.head(self.top_k)
