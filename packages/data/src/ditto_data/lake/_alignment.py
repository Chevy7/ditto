"""
Temporal topology alignment engine backing ``LakeQueryService`` (local-221 G5B-1).

Implements the four orthogonal temporal topologies for ``AlignedLakeReader``:
1. Grid (``same_calendar_equi`` & ``bounded_asof`` with ``max_staleness``)
2. Vintages (per-instrument transition pre-folding, monotonic ``q0``, dual
   ``(q0, q0_ttm)`` anchor, calendar-quarter ``fiscal_lags``, and global macro)
3. Intervals (known-axis ``O(N)`` ``join_asof``, ``9999-12-31`` clamping,
   multi-taxonomy partition guards, and boundary-column stripping)
4. Events (full-chain ``superseded_date`` with ``clock`` right-clamping BEFORE
   ``is_cancelled`` / ``filter_expr``, plus ``O(N_spine + N_events)`` event-side
   interval pre-intersection and sparse difference-array / change-point sweep)
"""

from __future__ import annotations

import math
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Final

import polars as pl
from ditto_kernel.lake_alignment import (
    ClockBoundError,
    EvaluationSpine,
    EventAggOp,
    EventWindowSpec,
    LakeAlignmentContractError,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.lake.corporate_events import sessionize_repurchase_events
from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.layout import LakeDatasetSpec
from ditto_data.lake.schemas import get_lake_schema

__all__ = [
    "OPEN_ENDED_SENTINEL",
    "AlignmentContext",
    "align_events_to_spine",
    "align_grid_to_spine",
    "align_intervals_to_spine",
    "align_macro_vintages_to_spine",
    "align_vintages_to_spine",
    "prepare_active_events",
    "validate_spine_and_clock",
]


@dataclass(frozen=True, slots=True)
class AlignmentContext:
    """Shared validated spine, clock, calendar, and column request context."""

    spine_indexed: pl.DataFrame
    key_cols: tuple[str, ...]
    decision_phase: ClockPhase
    clock: QueryClock
    reference_store: ReferenceReaderPort
    exchange: str
    columns: Sequence[str] | None
    partition_filter: Mapping[str, str] | None


OPEN_ENDED_SENTINEL: Final[date] = date(9999, 12, 31)

_CN_INDEX_MARKETS: Final[frozenset[str]] = frozenset(
    {"CN", "SSE", "SZSE", "BSE", "CSI", "SW", "SW_L1", "SW_L2", "SW_L3"}
)

_INTERVAL_BOUNDARY_COLUMNS: Final[frozenset[str]] = frozenset(
    {"effective_from", "effective_to", "raw_effective_from", "available_date"}
)

_FINANCIAL_META_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "instrument_id",
        "ticker",
        "period_end_date",
        "first_ann_date",
        "ann_date",
        "available_date",
        "statement_type",
        "report_type",
        "update_flag",
        "company_type",
        "period_type",
    }
)

_AUDIT_ANCHOR_COLUMNS: Final[frozenset[str]] = frozenset(
    {"_anchor_period_end", "_ttm_anchor_period_end"}
)

_TTM_CHAIN_COLUMNS: Final[frozenset[str]] = frozenset(
    {
        "revenue_ttm",
        "op_profit_ttm",
        "net_profit_ttm",
        "ocf_ttm",
        "eps_ttm",
        "deducted_net_profit_ttm",
        "fcff_ttm",
        "roe_ttm",
        "roa_ttm",
        "roe_stability_8q",
        "earnings_smoothness_8q",
        "growth_stability_8q",
    }
)

_TTM_CLOSED_PROBE_COLUMNS: Final[tuple[str, ...]] = (
    "revenue_ttm",
    "net_profit_ttm",
    "op_profit_ttm",
    "ocf_ttm",
    "roe_ttm",
)

_QUARTER_MONTHS: Final[frozenset[int]] = frozenset({3, 6, 9, 12})


def _quarter_index(period_end: date) -> int | None:
    if period_end.month not in _QUARTER_MONTHS:
        return None
    return period_end.year * 4 + (period_end.month // 3 - 1)


def _end_date_from_quarter_index(q_idx: int) -> date:
    year, q_zero = divmod(q_idx, 4)
    month_days = ((3, 31), (6, 30), (9, 30), (12, 31))
    month, day = month_days[q_zero]
    return date(year, month, day)


def _map_dates_strictly_after(
    series: pl.Series,
    reference_store: ReferenceReaderPort,
    *,
    exchange: str,
) -> dict[date, date | None]:
    mapping: dict[date, date | None] = {}
    for raw in series.drop_nulls().unique().to_list():
        if not isinstance(raw, date):
            continue
        try:
            mapping[raw] = reference_store.first_trading_day_strictly_after(
                raw, exchange=exchange
            )
        except LookupError:
            mapping[raw] = None
    return mapping


def _apply_date_map_column(
    frame: pl.DataFrame,
    source_col: str,
    target_col: str,
    mapping: Mapping[date, date | None],
) -> pl.DataFrame:
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(target_col))
    valid_items = [(k, v) for k, v in mapping.items() if v is not None]
    if not valid_items:
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(target_col))
    map_df = pl.DataFrame(
        {
            source_col: [k for k, _ in valid_items],
            target_col: [v for _, v in valid_items],
        },
        schema={source_col: pl.Date, target_col: pl.Date},
    )
    return frame.join(map_df, on=source_col, how="left")


def _extract_spine_key_columns(
    df: pl.DataFrame,
) -> tuple[pl.DataFrame, tuple[str, ...]]:
    key_cols: list[str] = []
    out = df
    if "instrument_id" in out.columns:
        out = out.with_columns(pl.col("instrument_id").cast(pl.Int64))
        key_cols.append("instrument_id")
    for extra_entity in ("index_code", "product", "sector_code", "symbol"):
        if extra_entity in out.columns:
            key_cols.append(extra_entity)
    key_cols.append("trade_date")
    return out.select(key_cols).with_row_index("_spine_row_id"), tuple(key_cols)


def validate_spine_and_clock(
    spine: EvaluationSpine[pl.DataFrame],
    clock: QueryClock,
) -> tuple[pl.DataFrame, tuple[str, ...]]:
    """Validate spine structure and enforce ``(max_date, phase) <= (clock)``."""
    if not isinstance(spine, EvaluationSpine):
        msg = (
            "query_aligned requires an EvaluationSpine instance, "
            + f"got {type(spine).__name__}"
        )
        raise LakeAlignmentContractError(msg)
    if not isinstance(spine.frame, pl.DataFrame):
        msg = (
            "EvaluationSpine.frame must be a Polars DataFrame, "
            + f"got {type(spine.frame).__name__}"
        )
        raise LakeAlignmentContractError(msg)
    if "trade_date" not in spine.frame.columns:
        msg = "EvaluationSpine.frame must contain a 'trade_date' column"
        raise LakeAlignmentContractError(msg)

    df = spine.frame.with_columns(pl.col("trade_date").cast(pl.Date))
    if df.get_column("trade_date").null_count() > 0:
        msg = "EvaluationSpine.frame contains null 'trade_date' values"
        raise LakeAlignmentContractError(msg)

    if not df.is_empty():
        max_date = df.get_column("trade_date").max()
        if isinstance(max_date, date) and (
            (max_date, spine.decision_phase) > (clock.as_of_date, clock.clock_phase)
        ):
            msg = (
                f"EvaluationSpine bound ({max_date.isoformat()}, "
                f"{spine.decision_phase.name}) exceeds QueryClock "
                f"({clock.as_of_date.isoformat()}, {clock.phase})"
            )
            raise ClockBoundError(msg)

    return _extract_spine_key_columns(df)


def _validate_and_apply_partition_filter(
    spec: LakeDatasetSpec,
    frame: pl.DataFrame,
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
    partition_filter: Mapping[str, str] | None,
) -> pl.DataFrame:
    required = set(spec.required_partition_columns)
    if "taxonomy" in schema or "taxonomy" in frame.columns:
        required.add("taxonomy")

    if required:
        if not partition_filter:
            msg = (
                f"Dataset {spec.dataset_key!r} requires partition_filter for "
                f"{sorted(required)}"
            )
            raise LakeAlignmentContractError(msg)
        for req_col in sorted(required):
            val = partition_filter.get(req_col)
            if not isinstance(val, str) or not val.strip():
                msg = (
                    f"Dataset {spec.dataset_key!r} requires non-empty "
                    f"partition_filter[{req_col!r}]"
                )
                raise LakeAlignmentContractError(msg)

    if not partition_filter:
        return frame

    out = frame
    for col, val in partition_filter.items():
        if col not in schema and col not in out.columns:
            msg = (
                f"Unknown partition_filter column {col!r} for dataset "
                f"{spec.dataset_key!r}"
            )
            raise LakeAlignmentContractError(msg)
        if col in out.columns:
            out = out.filter(pl.col(col) == val)
    return out


def _finalize_aligned_output(
    joined: pl.DataFrame,
    *,
    spine_height: int,
    key_cols: tuple[str, ...],
    payload_cols: Sequence[str],
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    ordered = joined.sort("_spine_row_id")
    if ordered.height != spine_height:
        msg = (
            f"AlignedLakeReader 1:1 cardinality invariant violated: "
            f"expected {spine_height} rows, got {ordered.height}"
        )
        raise LakeAlignmentContractError(msg)

    exprs: list[pl.Expr] = [pl.col(c) for c in key_cols]
    seen = set(key_cols)
    for col in payload_cols:
        if col in seen:
            continue
        seen.add(col)
        if col in ordered.columns:
            exprs.append(pl.col(col))
        elif col in schema:
            exprs.append(pl.lit(None, dtype=schema[col]).alias(col))
        else:
            exprs.append(pl.lit(None).alias(col))
    return ordered.select(exprs)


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
    if source.is_empty():
        return source
    subset = [*join_entities, align_col]
    sort_cols = [*subset]
    if spec.date_column in source.columns and spec.date_column != align_col:
        sort_cols.append(spec.date_column)
    if "source_caliber" in source.columns:
        sort_cols.append("source_caliber")
    return source.sort(sort_cols).unique(subset=subset, keep="last")


def _resolve_grid_mode(
    spec: LakeDatasetSpec,
    filtered: pl.DataFrame,
) -> tuple[str, str]:
    alignment_mode = spec.alignment_mode
    availability_phase = spec.availability_phase
    if spec.dataset_key == "idx_bars_daily" and "market" in filtered.columns:
        markets = {
            str(m).upper()
            for m in filtered.get_column("market").drop_nulls().unique().to_list()
        }
        if markets and markets.isdisjoint(_CN_INDEX_MARKETS):
            return "bounded_asof", "NEXT_PRE_OPEN"
    return alignment_mode, availability_phase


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
            dmap = _map_dates_strictly_after(
                filtered.get_column(date_col),
                ctx.reference_store,
                exchange=ctx.exchange,
            )
            aligned = _apply_date_map_column(filtered, date_col, align_col, dmap)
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
    dmap = _map_dates_strictly_after(
        filtered.get_column(date_col), ctx.reference_store, exchange=ctx.exchange
    )
    return _apply_date_map_column(filtered, date_col, align_col, dmap).filter(
        pl.col(align_col).is_not_null() & (pl.col(align_col) <= ctx.clock.as_of_date)
    )


def align_grid_to_spine(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    ctx: AlignmentContext,
) -> pl.DataFrame:
    """Align fixed-frequency ``_daily``/``_weekly``/``_monthly`` tables onto spine."""
    schema = get_lake_schema(spec.dataset_key)
    filtered = _validate_and_apply_partition_filter(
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
        return _finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    alignment_mode, availability_phase = _resolve_grid_mode(spec, filtered)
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
        return _finalize_aligned_output(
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
        return _finalize_aligned_output(
            joined,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    right = (
        deduped.with_columns(pl.col(align_col).alias("_matched_avail_date"))
        .select([*join_entities, align_col, "_matched_avail_date", *keep_payload])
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
    return _finalize_aligned_output(
        joined,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=payload_cols,
        schema=schema,
    )


def _has_closed_ttm(row: Mapping[str, object]) -> bool:
    return any(row.get(col) is not None for col in _TTM_CLOSED_PROBE_COLUMNS)


def _financial_effective_ann_expr(frame: pl.DataFrame) -> pl.Expr:
    base = pl.coalesce(["first_ann_date", "ann_date"])
    if "update_flag" not in frame.columns:
        return base
    is_restated = (
        (pl.col("update_flag").cast(pl.Int64, strict=False) == 1)
        & pl.col("first_ann_date").is_not_null()
        & pl.col("ann_date").is_not_null()
        & (pl.col("ann_date") > pl.col("first_ann_date"))
    )
    return pl.when(is_restated).then(pl.col("ann_date")).otherwise(base)


def _expand_vintage_output_columns(
    base_cols: Sequence[str],
    lags: tuple[int, ...],
) -> tuple[list[str], list[str], list[str]]:
    """Split requested columns into audit cols, value cols, and lag output names."""
    audit_cols: list[str] = []
    value_cols: list[str] = []
    for col in dict.fromkeys(base_cols):
        if col in _AUDIT_ANCHOR_COLUMNS:
            audit_cols.append(col)
        else:
            value_cols.append(col)
    out_cols: list[str] = []
    for lag in lags:
        for col in value_cols:
            out_cols.append(col if lag == 0 else f"{col}_fq{lag}")
    out_cols.extend(audit_cols)
    return audit_cols, value_cols, out_cols


@dataclass(frozen=True, slots=True)
class _VintageFoldConfig:
    value_cols: list[str]
    audit_cols: list[str]
    lags: tuple[int, ...]
    prevent_period_regression: bool
    dual_ttm_anchor: bool


def _build_vintage_snapshot_row(
    *,
    iid: int,
    av_date: date,
    state_by_period: dict[date, dict[str, object]],
    updated_periods: list[date],
    cfg: _VintageFoldConfig,
) -> dict[str, object]:
    q0 = max(state_by_period) if cfg.prevent_period_regression else max(updated_periods)
    q0_ttm: date | None = None
    if cfg.dual_ttm_anchor:
        closed = [p for p, rec in state_by_period.items() if _has_closed_ttm(rec)]
        q0_ttm = max(closed) if closed else None

    out_row: dict[str, object] = {"instrument_id": iid, "_avail_date": av_date}
    if "_anchor_period_end" in cfg.audit_cols:
        out_row["_anchor_period_end"] = q0
    if "_ttm_anchor_period_end" in cfg.audit_cols:
        out_row["_ttm_anchor_period_end"] = q0_ttm

    q0_idx = _quarter_index(q0)
    q0_ttm_idx = _quarter_index(q0_ttm) if q0_ttm is not None else None
    for lag in cfg.lags:
        target_q = (
            q0
            if lag == 0
            else (
                _end_date_from_quarter_index(q0_idx - lag)
                if q0_idx is not None
                else None
            )
        )
        target_ttm_q = (
            q0_ttm
            if lag == 0
            else (
                _end_date_from_quarter_index(q0_ttm_idx - lag)
                if q0_ttm_idx is not None
                else None
            )
        )
        rec_q = state_by_period.get(target_q) if target_q is not None else None
        rec_ttm = (
            state_by_period.get(target_ttm_q) if target_ttm_q is not None else None
        )
        for col in cfg.value_cols:
            out_name = col if lag == 0 else f"{col}_fq{lag}"
            rec = (
                rec_ttm
                if (cfg.dual_ttm_anchor and col in _TTM_CHAIN_COLUMNS)
                else rec_q
            )
            out_row[out_name] = rec.get(col) if rec is not None else None
    return out_row


def _group_vintage_rows_by_inst_avail(
    source: pl.DataFrame,
    *,
    value_cols: list[str],
    dual_ttm_anchor: bool,
) -> tuple[dict[int, dict[date, list[dict[str, object]]]], list[str]]:
    probe_and_value = list(
        dict.fromkeys(
            [
                *value_cols,
                *(
                    c
                    for c in _TTM_CLOSED_PROBE_COLUMNS
                    if dual_ttm_anchor and c in source.columns
                ),
            ]
        )
    )
    keep_src_cols = list(
        dict.fromkeys(
            [
                "instrument_id",
                "_avail_date",
                "period_end_date",
                *(c for c in probe_and_value if c in source.columns),
            ]
        )
    )
    sort_cols = ["instrument_id", "_avail_date", "period_end_date"]
    if "update_flag" in source.columns:
        sort_cols.append("update_flag")
    ordered = source.sort(sort_cols).select(keep_src_cols)

    by_inst: dict[int, dict[date, list[dict[str, object]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    for row in ordered.iter_rows(named=True):
        av = row["_avail_date"]
        pe = row["period_end_date"]
        if isinstance(av, date) and isinstance(pe, date):
            by_inst[int(row["instrument_id"])][av].append(row)
    return by_inst, probe_and_value


def _build_vintage_transition_frame(
    source: pl.DataFrame,
    *,
    value_cols: list[str],
    audit_cols: list[str],
    lags: tuple[int, ...],
    prevent_period_regression: bool,
    dual_ttm_anchor: bool,
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    """Fold raw disclosures at ``(instrument_id, _avail_date)`` transition points."""
    out_schema: dict[str, pl.DataType | type[pl.DataType]] = {
        "instrument_id": pl.Int64,
        "_avail_date": pl.Date,
        **{
            (col if lag == 0 else f"{col}_fq{lag}"): schema.get(col, pl.Float64)
            for lag in lags
            for col in value_cols
        },
        **dict.fromkeys(audit_cols, pl.Date),
    }
    if source.is_empty():
        return pl.DataFrame(schema=out_schema)

    by_inst, probe_and_value = _group_vintage_rows_by_inst_avail(
        source, value_cols=value_cols, dual_ttm_anchor=dual_ttm_anchor
    )
    cfg = _VintageFoldConfig(
        value_cols=value_cols,
        audit_cols=audit_cols,
        lags=lags,
        prevent_period_regression=prevent_period_regression,
        dual_ttm_anchor=dual_ttm_anchor,
    )
    folded_rows: list[dict[str, object]] = []
    for iid in sorted(by_inst):
        state_by_period: dict[date, dict[str, object]] = {}
        for av_date in sorted(by_inst[iid]):
            updated_periods: list[date] = []
            for row in by_inst[iid][av_date]:
                pe = row["period_end_date"]
                if not isinstance(pe, date):
                    continue
                updated_periods.append(pe)
                cur = state_by_period.setdefault(pe, {})
                for col in probe_and_value:
                    val = row.get(col)
                    if val is not None:
                        cur[col] = val
            if not state_by_period:
                continue
            folded_rows.append(
                _build_vintage_snapshot_row(
                    iid=iid,
                    av_date=av_date,
                    state_by_period=state_by_period,
                    updated_periods=updated_periods,
                    cfg=cfg,
                )
            )
    if not folded_rows:
        return pl.DataFrame(schema=out_schema)
    return pl.DataFrame(folded_rows, schema=out_schema).sort(
        ["instrument_id", "_avail_date"]
    )


def align_vintages_to_spine(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    ctx: AlignmentContext,
    *,
    vintage_spec: VintageAlignSpec | None,
) -> pl.DataFrame:
    """Align financial ``_vintages`` via transition-point pre-folding + linear ASOF."""
    if "instrument_id" not in ctx.key_cols:
        msg = (
            f"Dataset {spec.dataset_key!r} requires 'instrument_id' in "
            "EvaluationSpine.frame"
        )
        raise LakeAlignmentContractError(msg)

    schema = get_lake_schema(spec.dataset_key)
    vspec = vintage_spec or VintageAlignSpec()
    use_dual_ttm = vspec.dual_ttm_anchor and spec.dataset_key in {
        "fin_metrics_ttm",
        "fin_metric_vintages",
    }
    base_cols = (
        list(ctx.columns)
        if ctx.columns is not None
        else [
            *(c for c in schema if c not in _FINANCIAL_META_COLUMNS),
            "_anchor_period_end",
            *(("_ttm_anchor_period_end",) if use_dual_ttm else ()),
        ]
    )
    audit_cols, value_cols, expanded_out_cols = _expand_vintage_output_columns(
        base_cols, vspec.fiscal_lags
    )
    expanded_schema: dict[str, pl.DataType | type[pl.DataType]] = {
        **schema,
        **{
            f"{col}_fq{lag}": schema.get(col, pl.Float64)
            for lag in vspec.fiscal_lags
            if lag >= 1
            for col in value_cols
        },
        "_anchor_period_end": pl.Date,
        "_ttm_anchor_period_end": pl.Date,
    }
    filtered = _validate_and_apply_partition_filter(
        spec, source, schema, ctx.partition_filter
    )
    if ctx.spine_indexed.is_empty() or filtered.is_empty():
        return _finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=expanded_out_cols,
            schema=expanded_schema,
        )

    with_eff = filtered.with_columns(
        _financial_effective_ann_expr(filtered).alias("_eff_ann")
    ).filter(pl.col("_eff_ann").is_not_null() & pl.col("period_end_date").is_not_null())
    if vspec.max_announcement_date is not None:
        with_eff = with_eff.filter(pl.col("_eff_ann") <= vspec.max_announcement_date)
    if with_eff.is_empty():
        return _finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=expanded_out_cols,
            schema=expanded_schema,
        )

    dmap = _map_dates_strictly_after(
        with_eff.get_column("_eff_ann"), ctx.reference_store, exchange=ctx.exchange
    )
    with_avail = _apply_date_map_column(
        with_eff, "_eff_ann", "_avail_date", dmap
    ).filter(
        pl.col("_avail_date").is_not_null()
        & (pl.col("_avail_date") <= ctx.clock.as_of_date)
    )
    folded = _build_vintage_transition_frame(
        with_avail,
        value_cols=value_cols,
        audit_cols=audit_cols,
        lags=vspec.fiscal_lags,
        prevent_period_regression=vspec.prevent_period_regression,
        dual_ttm_anchor=use_dual_ttm,
        schema=schema,
    )
    if folded.is_empty():
        return _finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=expanded_out_cols,
            schema=expanded_schema,
        )
    joined = ctx.spine_indexed.sort(["instrument_id", "trade_date"]).join_asof(
        folded,
        left_on="trade_date",
        right_on="_avail_date",
        by="instrument_id",
        strategy="backward",
    )
    return _finalize_aligned_output(
        joined,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=expanded_out_cols,
        schema=expanded_schema,
    )


def _next_open_within_clock(
    day: date,
    *,
    clock: QueryClock,
    reference_store: ReferenceReaderPort,
    exchange: str,
) -> date | None:
    try:
        nd = reference_store.first_trading_day_strictly_after(day, exchange=exchange)
    except LookupError:
        return None
    return nd if nd <= clock.as_of_date else None


def _resolve_single_cn_macro_day(
    raw_d: date,
    *,
    is_next_pre: bool,
    decision_phase: ClockPhase,
    clock: QueryClock,
    reference_store: ReferenceReaderPort,
    exchange: str,
) -> date | None:
    if is_next_pre:
        return _next_open_within_clock(
            raw_d, clock=clock, reference_store=reference_store, exchange=exchange
        )
    try:
        is_open = reference_store.is_trading_day(raw_d, exchange=exchange)
    except LookupError:
        is_open = False
    if not is_open:
        return _next_open_within_clock(
            raw_d, clock=clock, reference_store=reference_store, exchange=exchange
        )
    if QueryClock.post_close(raw_d) > clock:
        return None
    if decision_phase == ClockPhase.POST_CLOSE:
        return raw_d
    return _next_open_within_clock(
        raw_d, clock=clock, reference_store=reference_store, exchange=exchange
    )


def _compute_cn_macro_avail_dates(
    frame: pl.DataFrame,
    ctx: AlignmentContext,
) -> pl.DataFrame:
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias("_avail_date"))

    next_pre_mask = pl.lit(False)
    if "source" in frame.columns:
        next_pre_mask = next_pre_mask | (pl.col("source") == "tushare:cn_schedule")
    if "indicator_code" in frame.columns:
        next_pre_mask = next_pre_mask | (
            pl.col("indicator_code") == "CN_MARGIN_BALANCE"
        )

    avail_vals = frame.get_column("available_date").to_list()
    is_next_list = frame.select(next_pre_mask.alias("_np"))["_np"].to_list()
    day_cache: dict[tuple[date, bool], date | None] = {}
    resolved: list[date | None] = []
    for raw_d, is_np in zip(avail_vals, is_next_list, strict=True):
        if not isinstance(raw_d, date):
            resolved.append(None)
            continue
        cache_key = (raw_d, bool(is_np))
        if cache_key not in day_cache:
            day_cache[cache_key] = _resolve_single_cn_macro_day(
                raw_d,
                is_next_pre=bool(is_np),
                decision_phase=ctx.decision_phase,
                clock=ctx.clock,
                reference_store=ctx.reference_store,
                exchange=ctx.exchange,
            )
        resolved.append(day_cache[cache_key])

    return frame.with_columns(pl.Series("_avail_date", resolved, dtype=pl.Date)).filter(
        pl.col("_avail_date").is_not_null()
    )


def _fold_macro_vintage_rows(
    with_avail: pl.DataFrame,
    *,
    keep_payload: list[str],
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    sort_cols = [
        c
        for c in ("_avail_date", "obs_date", "realtime_start")
        if c in with_avail.columns
    ]
    ordered = with_avail.sort(sort_cols)
    by_avail: dict[date, list[dict[str, object]]] = defaultdict(list)
    for row in ordered.iter_rows(named=True):
        av = row["_avail_date"]
        if isinstance(av, date):
            by_avail[av].append(row)

    state_by_obs: dict[date, dict[str, object]] = {}
    folded_rows: list[dict[str, object]] = []
    for av in sorted(by_avail):
        for row in by_avail[av]:
            obs = row.get("obs_date")
            if isinstance(obs, date):
                state_by_obs[obs] = row
        valid_obs = [
            obs for obs, rec in state_by_obs.items() if rec.get("value") is not None
        ]
        if not valid_obs:
            continue
        latest_rec = state_by_obs[max(valid_obs)]
        out_r: dict[str, object] = {"_avail_date": av, "_matched_avail_date": av}
        for c in keep_payload:
            out_r[c] = latest_rec.get(c)
        folded_rows.append(out_r)

    folded_schema: dict[str, pl.DataType | type[pl.DataType]] = {
        "_avail_date": pl.Date,
        "_matched_avail_date": pl.Date,
        **{c: schema.get(c, pl.Float64) for c in keep_payload},
    }
    if not folded_rows:
        return pl.DataFrame(schema=folded_schema)
    return pl.DataFrame(folded_rows, schema=folded_schema).sort("_avail_date")


def align_macro_vintages_to_spine(
    spec: LakeDatasetSpec,
    source: pl.DataFrame,
    ctx: AlignmentContext,
) -> pl.DataFrame:
    """Align global macro vintage tables on deduplicated spine dates then broadcast."""
    schema = get_lake_schema(spec.dataset_key)
    filtered = _validate_and_apply_partition_filter(
        spec, source, schema, ctx.partition_filter
    )
    payload_cols = (
        list(dict.fromkeys(ctx.columns))
        if ctx.columns is not None
        else [c for c in schema if c not in set(ctx.key_cols)]
    )
    if ctx.spine_indexed.is_empty() or filtered.is_empty():
        return _finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    if (
        "indicator_code" in filtered.columns
        and filtered.get_column("indicator_code").n_unique() > 1
    ):
        msg = (
            f"Global macro dataset {spec.dataset_key!r} contains multiple "
            "indicator_code series; supply partition_filter={'indicator_code': ...} "
            "(or {'series_id': ...}) for 1:1 spine alignment"
        )
        raise LakeAlignmentContractError(msg)

    if spec.visibility_rule == "us_fred_alfred":
        with_rel = filtered.with_columns(
            pl.max_horizontal(
                pl.col("obs_date").cast(pl.Date),
                pl.col("realtime_start").cast(pl.Date),
            ).alias("_eff_release")
        ).filter(pl.col("_eff_release").is_not_null())
        dmap = _map_dates_strictly_after(
            with_rel.get_column("_eff_release"),
            ctx.reference_store,
            exchange=ctx.exchange,
        )
        with_avail = _apply_date_map_column(
            with_rel, "_eff_release", "_avail_date", dmap
        ).filter(
            pl.col("_avail_date").is_not_null()
            & (pl.col("_avail_date") <= ctx.clock.as_of_date)
        )
    else:
        with_avail = _compute_cn_macro_avail_dates(
            filtered.filter(pl.col("available_date").is_not_null()), ctx
        )

    keep_payload = [c for c in payload_cols if c in with_avail.columns]
    folded_df = (
        _fold_macro_vintage_rows(with_avail, keep_payload=keep_payload, schema=schema)
        if not with_avail.is_empty()
        else pl.DataFrame()
    )
    if folded_df.is_empty():
        return _finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    unique_dates = ctx.spine_indexed.select("trade_date").unique().sort("trade_date")
    aligned_dates = unique_dates.join_asof(
        folded_df,
        left_on="trade_date",
        right_on="_avail_date",
        strategy="backward",
    )
    if spec.max_staleness is not None and keep_payload:
        max_days = spec.max_staleness.days
        fresh = pl.col("_matched_avail_date").is_not_null() & (
            (pl.col("trade_date") - pl.col("_matched_avail_date")).dt.total_days()
            <= max_days
        )
        aligned_dates = aligned_dates.with_columns(
            *[
                pl.when(fresh).then(pl.col(c)).otherwise(None).alias(c)
                for c in keep_payload
            ]
        )
    broadcast = aligned_dates.select(["trade_date", *keep_payload])
    joined = ctx.spine_indexed.join(broadcast, on="trade_date", how="left")
    return _finalize_aligned_output(
        joined,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=payload_cols,
        schema=schema,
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
    filtered = _validate_and_apply_partition_filter(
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
        return _finalize_aligned_output(
            ctx.spine_indexed,
            spine_height=ctx.spine_indexed.height,
            key_cols=ctx.key_cols,
            payload_cols=payload_cols,
            schema=schema,
        )

    as_of = ctx.clock.as_of_date
    eff_from_expr = (
        pl.max_horizontal(
            pl.col("effective_from").cast(pl.Date),
            pl.col("available_date").cast(pl.Date),
        )
        if "available_date" in filtered.columns
        else pl.col("effective_from").cast(pl.Date)
    )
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
        .sort(["instrument_id", "_eff_from"])
        .unique(subset=["instrument_id", "_eff_from"], keep="last")
        .select(["instrument_id", "_eff_from", "_eff_to", *keep_payload])
        .sort(["instrument_id", "_eff_from"])
    )
    if intervals.is_empty():
        return _finalize_aligned_output(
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
    return _finalize_aligned_output(
        joined,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=payload_cols,
        schema=schema,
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
        cols = set(out.columns)
        if spec.dataset_key in {"corp_dividend_events", "etf_dividend_events"}:
            anchor_parts = [
                c for c in ("period_end_date", "base_date", "ex_date") if c in cols
            ]
            key_anchor = (
                pl.coalesce(
                    [pl.col(c).cast(pl.String) for c in anchor_parts]
                ).fill_null("")
                if anchor_parts
                else pl.lit("")
            )
            key_expr = pl.concat_str(
                [pl.col("instrument_id").cast(pl.String), key_anchor], separator=":"
            )
        elif spec.dataset_key == "fin_earnings_events":
            key_expr = pl.concat_str(
                [
                    pl.col("instrument_id").cast(pl.String),
                    pl.col("event_type").cast(pl.String).fill_null(""),
                    pl.col("period_end_date").cast(pl.String).fill_null(""),
                ],
                separator=":",
            )
        elif spec.dataset_key == "corp_holder_count_events":
            key_expr = pl.concat_str(
                [
                    pl.col("instrument_id").cast(pl.String),
                    pl.col("record_date").cast(pl.String).fill_null(""),
                ],
                separator=":",
            )
        elif spec.dataset_key == "corp_share_unlock_events":
            key_expr = pl.concat_str(
                [
                    pl.col("instrument_id").cast(pl.String),
                    pl.col("unlock_date").cast(pl.String).fill_null(""),
                    pl.col("holder_name").cast(pl.String).fill_null(""),
                    pl.col("share_type").cast(pl.String).fill_null(""),
                ],
                separator=":",
            )
        else:
            pk_parts = [
                pl.col(c).cast(pl.String).fill_null("")
                for c in spec.primary_key_columns
                if c in cols and c != "ann_date"
            ]
            key_expr = (
                pl.concat_str(pk_parts, separator=":")
                if pk_parts
                else pl.col("instrument_id").cast(pl.String)
            )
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
    dmap = _map_dates_strictly_after(
        with_know.get_column("_know_date"), reference_store, exchange=exchange
    )
    return _apply_date_map_column(with_know, "_know_date", "available_date", dmap).drop(
        "_know_date"
    )


def _dedup_event_versions(enriched: pl.DataFrame) -> pl.DataFrame:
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

    deduped = _dedup_event_versions(_derive_event_key_and_cancelled(spec, truncated))
    next_vis = (
        pl.col("available_date")
        .shift(-1)
        .over("event_key")
        .fill_null(OPEN_ENDED_SENTINEL)
    )
    if "superseded_date" in deduped.columns:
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

    return deduped.with_columns(
        pl.when(raw_sup.is_null() | (raw_sup > clock.as_of_date))
        .then(pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date))
        .otherwise(raw_sup)
        .alias("superseded_date")
    )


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


_VALUE_REDUCERS: Final[dict[str, Callable[[list[float]], float]]] = {
    "sum": math.fsum,
    "min": min,
    "max": max,
}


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
    return _finalize_aligned_output(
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
    if event_window.filter_expr is not None and not ev.is_empty():
        ev = ev.filter(event_window.filter_expr.fill_null(False))
    if ev.is_empty():
        return _empty_event_aligned_result(ctx, event_window, payload_cols, agg_schema)

    ev_idx, grid_dates, by_entity = _prepare_event_window_ordinals(
        spec, ev, ctx=ctx, event_window=event_window
    )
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
    return _finalize_aligned_output(
        result,
        spine_height=ctx.spine_indexed.height,
        key_cols=ctx.key_cols,
        payload_cols=payload_cols,
        schema=agg_schema,
    )
