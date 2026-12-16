"""
Market price adjustment helpers (Data Layer v2).

Provides PIT-safe QFQ/HFQ price adjustment over Tier 1 Parquet Lake bars
(which carry ``adj_factor`` alongside raw OHLC) and standalone factor frames.
"""

from __future__ import annotations

from datetime import date

import polars as pl

from ditto_data.errors.integrity import AdjustmentFactorMissingError
from ditto_data.helpers.adjustment import apply_hfq_adj, apply_qfq_adj
from ditto_data.services.market_types import AdjType

__all__ = ["adjust_retained_bars", "apply_lake_adjustment"]


def _join_factors(
    df: pl.DataFrame, adj_df: pl.DataFrame, asof: date | None
) -> pl.DataFrame:
    sort_keys = ["instrument_id", "trade_date"]
    has_knowledge = "knowledge_date" in adj_df.columns
    if has_knowledge:
        sort_keys.append("knowledge_date")
    evidence_columns = [
        column
        for column in (
            "trade_date",
            "knowledge_date",
            "availability_time",
            "source",
            "source_ticker",
            "source_snapshot_id",
            "adj_factor",
        )
        if column in adj_df.columns
    ]
    adj_df = adj_df.sort(sort_keys).with_columns(
        pl.col(column).alias("adjustment_" + column) for column in evidence_columns
    )
    cols = [
        "instrument_id",
        "trade_date",
        "adj_factor",
        *["adjustment_" + column for column in evidence_columns],
    ]
    if has_knowledge:
        cols.append("knowledge_date")
    df = df.with_row_index("__ditto_input_order")
    if asof is not None and has_knowledge:
        join_adj_df = adj_df.filter(pl.col("knowledge_date") <= asof)
        return df.sort("trade_date").join_asof(
            join_adj_df.select(cols).sort(sort_keys),
            on="trade_date",
            by="instrument_id",
            strategy="backward",
        )
    return df.join(adj_df.select(cols), on=["instrument_id", "trade_date"], how="left")


def _restore_row_order(df: pl.DataFrame) -> pl.DataFrame:
    return df.sort("__ditto_input_order").drop("__ditto_input_order")


def adjust_retained_bars(
    bars: pl.DataFrame, factors: pl.DataFrame, *, adj: AdjType, asof: date | None
) -> pl.DataFrame:
    """Apply shared PIT adjustment to bar rows joined with a factor frame."""
    if adj not in (AdjType.QFQ, AdjType.HFQ):
        raise ValueError("retained adjustment requires qfq or hfq")
    if bars.is_empty():
        return bars
    if factors.is_empty():
        raise AdjustmentFactorMissingError(
            f"adjustment requested ({adj.value}) but factor frame is empty"
        )
    joined = _join_factors(
        bars.with_columns(pl.col("close").alias("raw_close")), factors, asof
    )
    adjusted = (
        apply_qfq_adj(joined, factors, asof)
        if adj == AdjType.QFQ
        else apply_hfq_adj(joined, factors)
    )
    return _restore_row_order(adjusted)


def apply_lake_adjustment(
    bars: pl.DataFrame,
    *,
    adj: AdjType,
    asof: date | None = None,
) -> pl.DataFrame:
    """Apply QFQ/HFQ adjustment on Tier 1 lake bars (``adj_factor`` or ``fund_adj``)."""
    if bars.is_empty() or adj is AdjType.NONE:
        return bars
    factor_col = (
        "adj_factor"
        if "adj_factor" in bars.columns
        else "fund_adj"
        if "fund_adj" in bars.columns
        else None
    )
    if factor_col is None:
        raise AdjustmentFactorMissingError(
            f"adjustment requested ({adj.value}) but "
            + "'adj_factor'/'fund_adj' column is missing"
        )
    is_unpriced_suspended = (
        pl.col("is_suspended").fill_null(False)
        & (pl.col("close").is_null() if "close" in bars.columns else pl.lit(True))
        if "is_suspended" in bars.columns
        else pl.lit(False)
    )
    missing_required = bars.filter(
        (~is_unpriced_suspended) & pl.col(factor_col).is_null()
    ).height
    if missing_required > 0:
        raise AdjustmentFactorMissingError(
            f"adjustment requested ({adj.value}) but "
            + f"{missing_required} row(s) lack {factor_col}"
        )

    has_unpriced_null_adj = (
        bars.filter(is_unpriced_suspended & pl.col(factor_col).is_null()).height > 0
    )
    if not has_unpriced_null_adj:
        return _adjust_factor_backed_lake_bars(
            bars, factor_col=factor_col, adj=adj, asof=asof
        )

    indexed = bars.with_row_index("_lake_adj_idx")
    skip_mask = is_unpriced_suspended & pl.col(factor_col).is_null()
    skipped = indexed.filter(skip_mask)
    active = indexed.filter(~skip_mask)
    if active.is_empty():
        return bars
    adjusted_active = _adjust_factor_backed_lake_bars(
        active, factor_col=factor_col, adj=adj, asof=asof
    )
    for col_name, dtype in adjusted_active.schema.items():
        if col_name not in skipped.columns:
            skipped = skipped.with_columns(pl.lit(None, dtype=dtype).alias(col_name))
    skipped = skipped.select(adjusted_active.columns)
    return (
        pl.concat([adjusted_active, skipped], how="vertical_relaxed")
        .sort("_lake_adj_idx")
        .drop("_lake_adj_idx")
    )


def _adjust_factor_backed_lake_bars(
    bars: pl.DataFrame,
    *,
    factor_col: str,
    adj: AdjType,
    asof: date | None,
) -> pl.DataFrame:
    # Tier 1 Lake bars are already PIT-bounded by LakeQueryService(clock); each
    # trading day's factor is known at POST_CLOSE(trade_date) unless a caller
    # provides an explicit knowledge_date column.
    knowledge_expr = (
        pl.col("knowledge_date")
        if "knowledge_date" in bars.columns
        else pl.col("trade_date").alias("knowledge_date")
    )
    factors = bars.select(
        "instrument_id",
        "trade_date",
        knowledge_expr,
        pl.col(factor_col).alias("adj_factor"),
    )
    base = bars.drop(factor_col)
    adjusted = adjust_retained_bars(base, factors, adj=adj, asof=asof)
    if factor_col == "fund_adj" and "adj_factor" in adjusted.columns:
        adjusted = adjusted.rename({"adj_factor": "fund_adj"})
    return adjusted
