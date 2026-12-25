"""Grid topology alignment: same-calendar Left Equi-Join and bounded ASOF."""

from __future__ import annotations

from collections.abc import Mapping

import polars as pl
from ditto_kernel.lake_alignment import LakeAlignmentContractError
from ditto_kernel.query_clock import ClockPhase

from ditto_data.lake._align.spine_context import (
    AlignmentContext,
    apply_date_map_column,
    finalize_aligned_output,
    map_dates_strictly_after,
    validate_and_apply_partition_filter,
)
from ditto_data.lake.layout import LakeDatasetSpec
from ditto_data.lake.schemas import get_lake_schema

__all__ = ["align_grid_to_spine"]


def _resolve_grid_join_keys(
    spec: LakeDatasetSpec,
    key_cols: tuple[str, ...],
    source: pl.DataFrame,
    partition_filter: Mapping[str, str] | None,
) -> tuple[list[str], pl.DataFrame]:
    """Determine entity join keys for grid alignment; fail closed if ambiguous."""
    spine_key_set = set(key_cols)
    shared_entities = [c for c in spec.entity_columns if c in spine_key_set]
    unpinned_entities = [
        c
        for c in spec.entity_columns
        if c not in spine_key_set
        and (partition_filter is None or c not in partition_filter)
    ]
    if unpinned_entities and not source.is_empty():
        for col in unpinned_entities:
            if col in source.columns and source.get_column(col).n_unique() > 1:
                msg = (
                    f"Dataset {spec.dataset_key!r} has multiple values for entity "
                    f"column {col!r} on a date-only spine; pass partition_filter={{"
                    f"{col!r}: ...}} or include {col!r} in EvaluationSpine"
                )
                raise LakeAlignmentContractError(msg)
    return shared_entities, source


def _dedup_grid_by_align_key(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    join_entities: list[str],
    align_col: str,
) -> pl.DataFrame:
    """Collapse multi-day holiday/source collisions deterministically to latest row."""
    if source.is_empty():
        return source
    subset = [*join_entities, align_col]
    sort_cols: list[str] = [*subset]
    if spec.date_column in source.columns and spec.date_column != align_col:
        sort_cols.append(spec.date_column)
    if "source_caliber" in source.columns:
        sort_cols.append("source_caliber")
    for pk_col in spec.primary_key_columns:
        if pk_col in source.columns and pk_col not in sort_cols:
            sort_cols.append(pk_col)
    return source.sort(sort_cols, nulls_last=False).unique(subset=subset, keep="last")


def _attach_grid_align_date(
    filtered: pl.DataFrame,
    *,
    date_col: str,
    align_col: str,
    availability_phase: str,
    ctx: AlignmentContext,
) -> pl.DataFrame:
    if availability_phase == "NEXT_PRE_OPEN":
        if (
            "available_date" in filtered.columns
            and filtered.get_column("available_date").null_count() == 0
        ):
            aligned = filtered.with_columns(
                pl.col("available_date").cast(pl.Date).alias(align_col)
            )
        else:
            dmap = map_dates_strictly_after(
                filtered.get_column(date_col),
                ctx.reference_store,
                exchange=ctx.exchange,
            )
            aligned = apply_date_map_column(filtered, date_col, align_col, dmap)
        return aligned.filter(
            pl.col(align_col).is_not_null()
            & (pl.col(align_col) <= ctx.clock.as_of_date)
        )
    if ctx.decision_phase == ClockPhase.POST_CLOSE:
        cutoff_expr = (
            (pl.col(align_col) <= ctx.clock.as_of_date)
            if ctx.clock.clock_phase == ClockPhase.POST_CLOSE
            else (pl.col(align_col) < ctx.clock.as_of_date)
        )
        return filtered.with_columns(
            pl.col(date_col).cast(pl.Date).alias(align_col)
        ).filter(pl.col(align_col).is_not_null() & cutoff_expr)
    dmap = map_dates_strictly_after(
        filtered.get_column(date_col), ctx.reference_store, exchange=ctx.exchange
    )
    return apply_date_map_column(filtered, date_col, align_col, dmap).filter(
        pl.col(align_col).is_not_null() & (pl.col(align_col) <= ctx.clock.as_of_date)
    )


def _align_single_grid_mode(
    spec: LakeDatasetSpec,
    filtered: pl.DataFrame,
    *,
    ctx: AlignmentContext,
    join_entities: list[str],
    payload_cols: list[str],
    mode_pair: tuple[str, str],
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    alignment_mode, availability_phase = mode_pair
    align_col = "_align_date"
    aligned_src = _attach_grid_align_date(
        filtered,
        date_col=spec.date_column,
        align_col=align_col,
        availability_phase=(
            availability_phase
            if alignment_mode == "same_calendar_equi"
            else "NEXT_PRE_OPEN"
        ),
        ctx=ctx,
    )
    if aligned_src.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    deduped = _dedup_grid_by_align_key(spec, aligned_src, join_entities, align_col)
    keep_payload = [
        c for c in payload_cols if c in deduped.columns and c not in set(ctx.key_cols)
    ]

    if alignment_mode == "same_calendar_equi":
        right = deduped.select([*join_entities, align_col, *keep_payload])
        joined = ctx.spine_indexed.join(
            right,
            left_on=[*join_entities, "trade_date"],
            right_on=[*join_entities, align_col],
            how="left",
        )
        return finalize_aligned_output(
            joined,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    extra_aux: list[str] = []
    if (
        spec.dataset_key == "etf_nav_daily"
        and "fund_shares" in keep_payload
        and "share_available_date" in deduped.columns
        and "share_available_date" not in keep_payload
    ):
        extra_aux.append("share_available_date")

    right = (
        deduped.with_columns(pl.col(align_col).alias("_matched_avail_date"))
        .select(
            [
                *join_entities,
                align_col,
                "_matched_avail_date",
                *keep_payload,
                *extra_aux,
            ]
        )
        .sort([*join_entities, align_col])
    )
    left = ctx.spine_indexed.sort([*join_entities, "trade_date"])
    joined = left.join_asof(
        right,
        left_on="trade_date",
        right_on=align_col,
        by=join_entities or None,
        strategy="backward",
    )
    if (
        spec.dataset_key == "etf_nav_daily"
        and "share_available_date" in joined.columns
        and ("fund_shares" in keep_payload or "share_available_date" in keep_payload)
    ):
        share_ok = pl.col("share_available_date").is_null() | (
            (pl.col("share_available_date") <= pl.col("trade_date"))
            & (pl.col("share_available_date") <= ctx.clock.as_of_date)
        )
        mask_cols = [
            c for c in ("fund_shares", "share_available_date") if c in keep_payload
        ]
        joined = joined.with_columns(
            *[
                pl.when(share_ok).then(pl.col(c)).otherwise(None).alias(c)
                for c in mask_cols
            ]
        )
    if spec.max_staleness is not None and keep_payload:
        max_days = spec.max_staleness.days
        fresh = pl.col("_matched_avail_date").is_not_null() & (
            (pl.col("trade_date") - pl.col("_matched_avail_date")).dt.total_days()
            <= max_days
        )
        joined = joined.with_columns(
            *[
                pl.when(fresh).then(pl.col(c)).otherwise(None).alias(c)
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


def align_grid_to_spine(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    ctx: AlignmentContext,
) -> pl.DataFrame:
    """Align fixed-frequency ``_daily``/``_weekly``/``_monthly`` tables onto spine."""
    schema = get_lake_schema(spec.dataset_key)
    filtered = validate_and_apply_partition_filter(
        spec, source, schema, ctx.partition_filter
    )
    join_entities, filtered = _resolve_grid_join_keys(
        spec, ctx.key_cols, filtered, ctx.partition_filter
    )
    payload_cols = (
        list(dict.fromkeys(ctx.columns))
        if ctx.columns is not None
        else [c for c in schema if c not in set(ctx.key_cols)]
    )
    if ctx.spine_indexed.is_empty() or filtered.is_empty():
        return finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    return _align_single_grid_mode(
        spec,
        filtered,
        ctx=ctx,
        join_entities=join_entities,
        payload_cols=payload_cols,
        mode_pair=(spec.alignment_mode, spec.availability_phase),
        schema=schema,
    )
