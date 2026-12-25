"""Intervals topology alignment: O(N) SCD2 ASOF with boundary-column stripping."""

from __future__ import annotations

from typing import Final

import polars as pl
from ditto_kernel.lake_alignment import LakeAlignmentContractError

from ditto_data.lake._align.spine_context import (
    OPEN_ENDED_SENTINEL,
    AlignmentContext,
    finalize_aligned_output,
    validate_and_apply_partition_filter,
)
from ditto_data.lake.layout import LakeDatasetSpec
from ditto_data.lake.schemas import get_lake_schema

__all__ = ["align_intervals_to_spine"]

_INTERVAL_BOUNDARY_COLUMNS: Final[frozenset[str]] = frozenset(
    {"effective_from", "effective_to", "raw_effective_from", "available_date"}
)


def align_intervals_to_spine(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    ctx: AlignmentContext,
) -> pl.DataFrame:
    """Align SCD2 ``_intervals`` via ``O(N)`` backward ASOF and strip bounds."""
    if "instrument_id" not in ctx.key_cols:
        msg = (
            f"Interval dataset {spec.dataset_key!r} requires 'instrument_id' in "
            "EvaluationSpine.frame"
        )
        raise LakeAlignmentContractError(msg)

    schema = get_lake_schema(spec.dataset_key)
    filtered = validate_and_apply_partition_filter(
        spec, source, schema, ctx.partition_filter
    )
    payload_cols = (
        [
            c
            for c in schema
            if c not in set(ctx.key_cols) and c not in _INTERVAL_BOUNDARY_COLUMNS
        ]
        if ctx.columns is None
        else [
            c for c in dict.fromkeys(ctx.columns) if c not in _INTERVAL_BOUNDARY_COLUMNS
        ]
    )
    if ctx.spine_indexed.is_empty() or filtered.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    as_of = ctx.clock.as_of_date
    # Fail closed on null available_date when present (prevent max_horizontal bypass)
    if "available_date" in filtered.columns:
        filtered = filtered.filter(pl.col("available_date").is_not_null())
        eff_from_expr = pl.max_horizontal(
            pl.col("effective_from").cast(pl.Date),
            pl.col("available_date").cast(pl.Date),
        )
    else:
        eff_from_expr = pl.col("effective_from").cast(pl.Date)

    eff_to_expr = (
        pl.when(
            pl.col("effective_to").is_null()
            | (pl.col("effective_to").cast(pl.Date) > as_of)
        )
        .then(pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date))
        .otherwise(pl.col("effective_to").cast(pl.Date))
    )
    keep_payload = [
        c for c in payload_cols if c in filtered.columns and c not in set(ctx.key_cols)
    ]
    tie_cols = [
        c
        for c in spec.primary_key_columns
        if c in filtered.columns and c not in {"instrument_id", "effective_from"}
    ]
    intervals = (
        filtered.with_columns(
            eff_from_expr.alias("_eff_from"),
            eff_to_expr.alias("_eff_to"),
        )
        .filter(
            pl.col("_eff_from").is_not_null()
            & (pl.col("_eff_from") <= as_of)
            & (pl.col("_eff_from") < pl.col("_eff_to"))
        )
        .sort(["instrument_id", "_eff_from", "_eff_to", *tie_cols], nulls_last=False)
        .unique(subset=["instrument_id", "_eff_from"], keep="last")
        .select(["instrument_id", "_eff_from", "_eff_to", *keep_payload])
        .sort(["instrument_id", "_eff_from"])
    )
    if intervals.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    joined = ctx.spine_indexed.sort(["instrument_id", "trade_date"]).join_asof(
        intervals,
        left_on="trade_date",
        right_on="_eff_from",
        by="instrument_id",
        strategy="backward",
    )
    active = pl.col("_eff_from").is_not_null() & (
        pl.col("trade_date") < pl.col("_eff_to")
    )
    if keep_payload:
        joined = joined.with_columns(
            *[
                pl.when(active).then(pl.col(c)).otherwise(None).alias(c)
                for c in keep_payload
            ]
        )
    return finalize_aligned_output(
        joined,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=payload_cols,
        schema=schema,
    )
