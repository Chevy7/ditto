"""Events topology alignment: active-event right-clamping and sparse window sweeps."""

from __future__ import annotations

import math
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from typing import Any, Final

import polars as pl
from ditto_kernel.lake_alignment import (
    EventAggOp,
    EventWindowSpec,
    LakeAlignmentContractError,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.lake._align.spine_context import (
    OPEN_ENDED_SENTINEL,
    AlignmentContext,
    apply_date_map_column,
    finalize_aligned_output,
    map_dates_strictly_after,
)
from ditto_data.lake.corporate_events import (
    latest_unlock_disclosures,
    sessionize_repurchase_events,
    unlock_event_key,
)
from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.layout import LakeDatasetSpec
from ditto_data.lake.unlock_review import UnlockReview

__all__ = ["align_events_to_spine", "prepare_active_events"]

_VALUE_REDUCERS: Final[dict[str, Callable[[list[float]], float]]] = {
    "sum": math.fsum,
    "min": min,
    "max": max,
}

_DIVIDEND_CONFLICT_PRESERVE_DATASETS: Final[frozenset[str]] = frozenset(
    {"corp_dividend_events", "etf_dividend_events"}
)


def _derive_event_key_and_cancelled(
    spec: LakeDatasetSpec,
    frame: pl.DataFrame,
) -> pl.DataFrame:
    """Ensure ``event_key`` and ``is_cancelled`` exist deterministically."""
    out = frame
    if spec.dataset_key == "corp_repurchase_events":
        if "event_key" not in out.columns or "is_cancelled" not in out.columns:
            out = sessionize_repurchase_events(out)
        return out

    if (
        spec.dataset_key == "corp_insider_trade_events"
        and "trade_stage" not in out.columns
    ):
        out = classify_holder_trade_stage(out)

    if "event_key" not in out.columns:
        iid = pl.col("instrument_id").cast(pl.String)
        if spec.dataset_key == "fin_earnings_events":
            key_expr = pl.concat_str(
                [
                    iid,
                    pl.col("event_type").cast(pl.String).fill_null(""),
                    pl.col("period_end_date").cast(pl.String).fill_null(""),
                ],
                separator=":",
            )
        elif spec.dataset_key == "fin_audit_events":
            key_expr = pl.concat_str(
                [iid, pl.col("period_end_date").cast(pl.String).fill_null("")],
                separator=":",
            )
        elif spec.dataset_key == "corp_share_unlock_events":
            key_expr = unlock_event_key()
        elif spec.dataset_key in _DIVIDEND_CONFLICT_PRESERVE_DATASETS:
            period_cols = [
                c
                for c in ("period_end_date", "base_date", "ex_date")
                if c in out.columns
            ]
            anchor = (
                pl.coalesce(period_cols).cast(pl.String).fill_null("")
                if period_cols
                else pl.lit("")
            )
            key_expr = pl.concat_str([iid, anchor], separator=":")
        else:
            key_parts = [
                pl.col(c).cast(pl.String).fill_null("")
                for c in spec.primary_key_columns
                if c in out.columns and c not in {"ann_date", "available_date"}
            ]
            key_expr = pl.concat_str(key_parts, separator=":") if key_parts else iid
        out = out.with_columns(key_expr.alias("event_key"))

    if "is_cancelled" not in out.columns:
        out = out.with_columns(pl.lit(False, dtype=pl.Boolean).alias("is_cancelled"))
    return out


def _empty_active_events_frame(source: pl.DataFrame) -> pl.DataFrame:
    out = source.head(0)
    required_cols: tuple[tuple[str, pl.DataType | type[pl.DataType]], ...] = (
        ("available_date", pl.Date),
        ("event_key", pl.String),
        ("is_cancelled", pl.Boolean),
        ("superseded_date", pl.Date),
    )
    missing = [
        pl.Series(name, [], dtype=dtype)
        for name, dtype in required_cols
        if name not in out.columns
    ]
    return out.with_columns(missing) if missing else out


def _attach_event_available_date(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort,
    exchange: str,
) -> pl.DataFrame:
    if (
        "available_date" in source.columns
        and source.get_column("available_date").null_count() == 0
    ):
        return source.with_columns(pl.col("available_date").cast(pl.Date))
    know_expr = (
        pl.coalesce(["imp_ann_date", "ann_date"])
        if spec.dataset_key == "corp_dividend_events"
        and "imp_ann_date" in source.columns
        else pl.col("ann_date")
    )
    with_know = source.with_columns(know_expr.cast(pl.Date).alias("_know_date")).filter(
        pl.col("_know_date").is_not_null()
    )
    dmap = map_dates_strictly_after(
        with_know.get_column("_know_date"), reference_store, exchange=exchange
    )
    return apply_date_map_column(with_know, "_know_date", "available_date", dmap).drop(
        "_know_date"
    )


def _dedup_event_versions(
    spec: LakeDatasetSpec,
    enriched: pl.DataFrame,
) -> pl.DataFrame:
    if spec.dataset_key == "corp_share_unlock_events":
        # The PK makes the winning announcement unique per holder and share
        # type. Preserve its cancellation until we have closed the prior interval.
        return latest_unlock_disclosures(enriched).sort(["event_key", "available_date"])
    working = enriched
    sort_cols: list[str] = ["event_key", "available_date"]
    if "stage" in working.columns:
        stage_norm = pl.col("stage").cast(pl.String).fill_null("").str.strip_chars()
        stage_rank = (
            pl.when(stage_norm.str.contains("停止|取消|终止|未通过|作废"))
            .then(pl.lit(5, dtype=pl.Int64))
            .when(stage_norm.is_in(["完成", "实施完毕", "已完成", "实施完成"]))
            .then(pl.lit(4, dtype=pl.Int64))
            .when(stage_norm.str.contains("实施"))
            .then(pl.lit(3, dtype=pl.Int64))
            .when(stage_norm.str.contains("通过"))
            .then(pl.lit(2, dtype=pl.Int64))
            .when(stage_norm.str.contains("预案|计划"))
            .then(pl.lit(1, dtype=pl.Int64))
            .otherwise(pl.lit(0, dtype=pl.Int64))
        )
        working = working.with_columns(stage_rank.alias("_stage_priority"))
        sort_cols.append("_stage_priority")
    sort_cols.extend(
        tie
        for tie in ("is_cancelled", "update_flag", "ann_date", "cutoff_date")
        if tie in working.columns
    )

    if spec.dataset_key in _DIVIDEND_CONFLICT_PRESERVE_DATASETS:
        # Preserve distinct same-day dividend terms so resolve_implemented_dividends
        # enforces fail-closed multi-row conflict detection (Rule 4).
        term_cols = [
            c
            for c in (
                "event_key",
                "available_date",
                "stage",
                "ex_date",
                "cash_div_per_share_pretax",
                "stock_div_per_share",
                "bonus_share_ratio",
                "transfer_share_ratio",
            )
            if c in working.columns
        ]
        deduped = (
            working.sort(sort_cols, nulls_last=False)
            .unique(subset=term_cols, keep="last", maintain_order=True)
            .sort(["event_key", "available_date"])
        )
    else:
        deduped = (
            working.sort(sort_cols, nulls_last=False)
            .unique(
                subset=["event_key", "available_date"], keep="last", maintain_order=True
            )
            .sort(["event_key", "available_date"])
        )
    return (
        deduped.drop("_stage_priority")
        if "_stage_priority" in deduped.columns
        else deduped
    )


def _attach_strictly_later_superseded_date(
    deduped: pl.DataFrame,
    *,
    clock: QueryClock,
) -> pl.DataFrame:
    """Compute next strictly later ``available_date`` per key and right-clamp."""
    unique_dates = (
        deduped.select(["event_key", "available_date"])
        .unique()
        .sort(["event_key", "available_date"])
        .with_columns(
            pl.col("available_date")
            .shift(-1)
            .over("event_key")
            .fill_null(OPEN_ENDED_SENTINEL)
            .alias("_next_vis_date")
        )
    )
    joined = deduped.join(unique_dates, on=["event_key", "available_date"], how="left")
    next_vis = pl.col("_next_vis_date").fill_null(OPEN_ENDED_SENTINEL)
    if "superseded_date" in joined.columns:
        clamped_existing = (
            pl.when(
                pl.col("superseded_date").is_null()
                | (pl.col("superseded_date").cast(pl.Date) > clock.as_of_date)
            )
            .then(pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date))
            .otherwise(pl.col("superseded_date").cast(pl.Date))
        )
        raw_sup = pl.min_horizontal(clamped_existing, next_vis)
    else:
        raw_sup = next_vis

    return joined.with_columns(
        pl.when(raw_sup.is_null() | (raw_sup > clock.as_of_date))
        .then(pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date))
        .otherwise(raw_sup)
        .alias("superseded_date")
    ).drop("_next_vis_date")


def prepare_active_events(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    *,
    clock: QueryClock,
    reference_store: ReferenceReaderPort,
    exchange: str,
) -> pl.DataFrame:
    """
    Truncate events at ``clock`` and compute right-clamped ``superseded_date``.

    Invariant: ``available_date <= clock.as_of_date`` truncation and full-chain
    ``superseded_date`` computation + clamping (``> clock.as_of_date -> 9999-12-31``)
    ALWAYS run BEFORE any ``is_cancelled`` drop or caller ``filter_expr``.
    """
    if spec.topology != "events":
        msg = (
            f"Dataset {spec.dataset_key!r} has topology {spec.topology!r}, not 'events'"
        )
        raise LakeAlignmentContractError(msg)
    if source.is_empty():
        return _empty_active_events_frame(source)

    with_avail = _attach_event_available_date(
        spec, source, reference_store=reference_store, exchange=exchange
    )
    truncated = with_avail.filter(
        pl.col("available_date").is_not_null()
        & (pl.col("available_date") <= clock.as_of_date)
    )
    if truncated.is_empty():
        return _empty_active_events_frame(source)

    deduped = _dedup_event_versions(
        spec, _derive_event_key_and_cancelled(spec, truncated)
    )
    return _attach_strictly_later_superseded_date(deduped, clock=clock)


def _sweep_additive_step_table(
    events_idx: pl.DataFrame,
    *,
    by_entity: bool,
    alias: str,
    as_bool: bool,
) -> pl.DataFrame:
    """Build compact ``O(N_events)`` step table via difference-array prefix sum."""
    key_cols = ["instrument_id"] if by_entity else []
    starts = events_idx.select(
        *key_cols,
        pl.col("_lo").alias("_idx"),
        pl.lit(1, dtype=pl.Int64).alias("_delta"),
    )
    ends = events_idx.select(
        *key_cols,
        pl.col("_hi").alias("_idx"),
        pl.lit(-1, dtype=pl.Int64).alias("_delta"),
    )
    deltas = (
        pl.concat([starts, ends], how="vertical")
        .group_by([*key_cols, "_idx"])
        .agg(pl.col("_delta").sum().alias("_delta"))
        .sort([*key_cols, "_idx"])
    )
    running = deltas.with_columns(
        pl.col("_delta").cum_sum().over(key_cols).alias("_cnt")
        if key_cols
        else pl.col("_delta").cum_sum().alias("_cnt")
    )
    val_expr = (
        (pl.col("_cnt") > 0).alias(alias) if as_bool else pl.col("_cnt").alias(alias)
    )
    return running.select(*key_cols, "_idx", val_expr).sort([*key_cols, "_idx"])


def _collect_value_change_points(
    valid: pl.DataFrame,
    *,
    by_entity: bool,
    src_col: str,
) -> dict[int, dict[int, list[tuple[int, int, float]]]]:
    key_cols = ["instrument_id"] if by_entity else []
    grouped: dict[int, dict[int, list[tuple[int, int, float]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    sel_cols = [*key_cols, "_lo", "_hi", src_col]
    for ev_id, row in enumerate(valid.select(sel_cols).iter_rows(named=True)):
        raw_val = row[src_col]
        if raw_val is None or isinstance(raw_val, bool):
            continue
        val = float(raw_val)
        if not math.isfinite(val):
            continue
        ent = int(row["instrument_id"]) if by_entity else 0
        grouped[ent][int(row["_lo"])].append((1, ev_id, val))
        grouped[ent][int(row["_hi"])].append((-1, ev_id, val))
    return grouped


def _sweep_value_step_table(
    events_idx: pl.DataFrame,
    *,
    by_entity: bool,
    src_col: str,
    op: EventAggOp,
    alias: str,
) -> pl.DataFrame:
    """Build exact ``O(N_events log N_events)`` step-function table for sum/min/max."""
    key_cols = ["instrument_id"] if by_entity else []
    empty_schema: dict[str, pl.DataType | type[pl.DataType]] = {
        **({"instrument_id": pl.Int64} if by_entity else {}),
        "_idx": pl.Int64,
        alias: pl.Float64,
    }
    valid = events_idx.filter(pl.col(src_col).is_not_null())
    if valid.is_empty():
        return pl.DataFrame(schema=empty_schema)

    reducer = _VALUE_REDUCERS[op]
    grouped = _collect_value_change_points(valid, by_entity=by_entity, src_col=src_col)
    out_ents: list[int] = []
    out_idxs: list[int] = []
    out_vals: list[float | None] = []

    for ent in sorted(grouped):
        active: dict[int, float] = {}
        for idx, changes in sorted(grouped[ent].items()):
            for sign, ev_id, val in changes:
                if sign > 0:
                    active[ev_id] = val
                else:
                    active.pop(ev_id, None)
            out_ents.append(ent)
            out_idxs.append(idx)
            out_vals.append(reducer(list(active.values())) if active else None)

    if not out_idxs:
        return pl.DataFrame(schema=empty_schema)
    data: dict[str, Any] = {"_idx": out_idxs, alias: out_vals}
    if by_entity:
        data = {"instrument_id": out_ents, **data}
    return pl.DataFrame(data, schema=empty_schema).sort([*key_cols, "_idx"])


def _empty_event_aligned_result(
    ctx: AlignmentContext,
    event_window: EventWindowSpec[pl.Expr],
    payload_cols: list[str],
    agg_schema: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    filled = ctx.spine_indexed.with_columns(
        *[
            pl.lit(0, dtype=pl.Int64).alias(alias)
            if op == "count"
            else (
                pl.lit(False, dtype=pl.Boolean).alias(alias)
                if op == "any"
                else pl.lit(None, dtype=pl.Float64).alias(alias)
            )
            for _src, op, alias in event_window.aggs
        ]
    )
    return finalize_aligned_output(
        filled,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=payload_cols,
        schema=agg_schema,
    )


def _prepare_event_window_ordinals(
    spec: LakeDatasetSpec,
    ev: pl.DataFrame,
    *,
    ctx: AlignmentContext,
    event_window: EventWindowSpec[pl.Expr],
) -> tuple[pl.DataFrame, list[date], bool]:
    anchor_col = event_window.anchor_col
    if anchor_col not in ev.columns:
        msg = (
            f"EventWindowSpec.anchor_col {anchor_col!r} not found in dataset "
            f"{spec.dataset_key!r}"
        )
        raise LakeAlignmentContractError(msg)
    for src_col, op, _alias in event_window.aggs:
        if op in {"sum", "min", "max"} and src_col not in ev.columns:
            msg = (
                f"EventWindowSpec source column {src_col!r} not found in dataset "
                f"{spec.dataset_key!r}"
            )
            raise LakeAlignmentContractError(msg)

    by_entity = "instrument_id" in ctx.key_cols and "instrument_id" in ev.columns
    if by_entity:
        spine_ids = ctx.spine_indexed.get_column("instrument_id").unique().to_list()
        ev = ev.filter(pl.col("instrument_id").is_in(spine_ids))
    # Fail closed on null anchor_col (prevent max_horizontal/min_horizontal bypass!)
    ev = ev.filter(pl.col(anchor_col).is_not_null())
    if ev.is_empty():
        return ev, [], by_entity

    eff_from = pl.max_horizontal(
        pl.col("available_date").cast(pl.Date),
        pl.col(anchor_col).cast(pl.Date) + timedelta(days=-event_window.offset_end),
    )
    eff_to = pl.min_horizontal(
        pl.col("superseded_date").cast(pl.Date),
        pl.col(anchor_col).cast(pl.Date)
        + timedelta(days=1 - event_window.offset_start),
    )
    ev = ev.with_columns(eff_from.alias("_eff_from"), eff_to.alias("_eff_to")).filter(
        pl.col("_eff_from").is_not_null()
        & pl.col("_eff_to").is_not_null()
        & (pl.col("_eff_from") < pl.col("_eff_to"))
    )
    if ev.is_empty():
        return ev, [], by_entity

    grid_dates = ctx.spine_indexed.get_column("trade_date").unique().sort().to_list()
    los = [bisect_left(grid_dates, d) for d in ev.get_column("_eff_from").to_list()]
    his = [bisect_left(grid_dates, d) for d in ev.get_column("_eff_to").to_list()]
    ev_idx = ev.with_columns(
        pl.Series("_lo", los, dtype=pl.Int64),
        pl.Series("_hi", his, dtype=pl.Int64),
    ).filter(pl.col("_lo") < pl.col("_hi"))
    return ev_idx, grid_dates, by_entity


def _apply_event_window_aggs(
    spine_ord: pl.DataFrame,
    ev_idx: pl.DataFrame,
    *,
    event_window: EventWindowSpec[pl.Expr],
    by_entity: bool,
) -> pl.DataFrame:
    join_by = ["instrument_id"] if by_entity else None
    result = spine_ord
    for src_col, op, alias in event_window.aggs:
        if op in {"count", "any"}:
            step = _sweep_additive_step_table(
                ev_idx, by_entity=by_entity, alias=alias, as_bool=(op == "any")
            )
            result = result.join_asof(
                step,
                left_on="_date_idx",
                right_on="_idx",
                by=join_by,
                strategy="backward",
            ).drop("_idx")
            fill_expr = (
                pl.col(alias).fill_null(0).cast(pl.Int64)
                if op == "count"
                else pl.col(alias).fill_null(False).cast(pl.Boolean)
            )
            result = result.with_columns(fill_expr)
        else:
            step = _sweep_value_step_table(
                ev_idx, by_entity=by_entity, src_col=src_col, op=op, alias=alias
            )
            result = result.join_asof(
                step,
                left_on="_date_idx",
                right_on="_idx",
                by=join_by,
                strategy="backward",
            ).drop("_idx")
    return result


def align_events_to_spine(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    ctx: AlignmentContext,
    *,
    event_window: EventWindowSpec[pl.Expr] | None,
    review: UnlockReview | None = None,
) -> pl.DataFrame:
    """Align ``_events`` onto spine via event-side interval pre-intersection."""
    if event_window is None:
        msg = (
            f"Event dataset {spec.dataset_key!r} requires an explicit "
            "EventWindowSpec in query_aligned"
        )
        raise LakeAlignmentContractError(msg)

    agg_schema: dict[str, pl.DataType | type[pl.DataType]] = {
        alias: (
            pl.Int64 if op == "count" else (pl.Boolean if op == "any" else pl.Float64)
        )
        for _src, op, alias in event_window.aggs
    }
    payload_cols = (
        list(dict.fromkeys(ctx.columns))
        if ctx.columns is not None
        else [alias for _src, _op, alias in event_window.aggs]
    )
    if ctx.spine_indexed.is_empty():
        return _empty_event_aligned_result(ctx, event_window, payload_cols, agg_schema)

    active_events = prepare_active_events(
        spec,
        source,
        clock=ctx.clock,
        reference_store=ctx.reference_store,
        exchange=ctx.exchange,
    )
    ev = (
        active_events.filter(~pl.col("is_cancelled").fill_null(False))
        if not active_events.is_empty()
        else active_events
    )
    if review is None and event_window.filter_expr is not None and not ev.is_empty():
        ev = ev.filter(event_window.filter_expr.fill_null(False))
    if ev.is_empty():
        return _empty_event_aligned_result(ctx, event_window, payload_cols, agg_schema)

    ev_idx, grid_dates, by_entity = _prepare_event_window_ordinals(
        spec, ev, ctx=ctx, event_window=event_window
    )
    if review is not None and not ev_idx.is_empty():
        ev_idx = review.apply_to_windows(ev_idx, grid_dates, ctx.decision_phase)
        if event_window.filter_expr is not None:
            ev_idx = ev_idx.filter(event_window.filter_expr.fill_null(False))
    if ev_idx.is_empty():
        return _empty_event_aligned_result(ctx, event_window, payload_cols, agg_schema)

    date_to_idx = pl.DataFrame(
        {"trade_date": grid_dates, "_date_idx": list(range(len(grid_dates)))},
        schema={"trade_date": pl.Date, "_date_idx": pl.Int64},
    )
    spine_ord = ctx.spine_indexed.join(date_to_idx, on="trade_date", how="left").sort(
        ["instrument_id", "_date_idx"] if by_entity else ["_date_idx"]
    )
    result = _apply_event_window_aggs(
        spine_ord, ev_idx, event_window=event_window, by_entity=by_entity
    )
    return finalize_aligned_output(
        result,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=payload_cols,
        schema=agg_schema,
    )
