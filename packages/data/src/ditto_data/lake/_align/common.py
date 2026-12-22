"""Shared spine validation, partition guards, date mapping, and output finalization."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.lake_alignment import (
    ClockBoundError,
    EvaluationSpine,
    LakeAlignmentContractError,
)
from ditto_kernel.query_clock import ClockPhase, QueryClock
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.lake.layout import LakeDatasetSpec

__all__ = [
    "OPEN_ENDED_SENTINEL",
    "AlignmentContext",
    "apply_date_map_column",
    "finalize_aligned_output",
    "financial_effective_ann_expr",
    "map_dates_strictly_after",
    "validate_and_apply_partition_filter",
    "validate_spine_and_clock",
]

OPEN_ENDED_SENTINEL: Final[date] = date(9999, 12, 31)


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


def financial_effective_ann_expr(frame: pl.DataFrame) -> pl.Expr:
    """Effective announcement date: later restatement ``ann_date``, else ``first``."""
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


def map_dates_strictly_after(
    dates: pl.Series,
    reference_store: ReferenceReaderPort,
    *,
    exchange: str,
) -> dict[date, date | None]:
    """Map unique dates to ``first_trading_day_strictly_after`` (fail-closed)."""
    mapping: dict[date, date | None] = {}
    for raw in dates.drop_nulls().unique().to_list():
        if not isinstance(raw, date):
            continue
        try:
            mapping[raw] = reference_store.first_trading_day_strictly_after(
                raw, exchange=exchange
            )
        except LookupError:
            mapping[raw] = None
    return mapping


def apply_date_map_column(
    frame: pl.DataFrame,
    source_col: str,
    target_col: str,
    date_map: Mapping[date, date | None],
) -> pl.DataFrame:
    """Attach mapped ``pl.Date`` column ``target_col`` via a compact Polars join."""
    if frame.is_empty():
        return frame.with_columns(pl.lit(None, dtype=pl.Date).alias(target_col))
    valid_items = [(k, v) for k, v in date_map.items() if v is not None]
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
    if "sector_code" in out.columns:
        key_cols.append("sector_code")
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


def _filter_column_equals(
    frame: pl.DataFrame,
    *,
    dataset_key: str,
    col: str,
    val: str,
    col_dtype: pl.DataType | type[pl.DataType] | None,
) -> pl.DataFrame:
    if col_dtype not in {pl.Int64, pl.Int32}:
        return frame.filter(pl.col(col) == val)
    try:
        int_val = int(val)
    except ValueError as exc:
        msg = (
            f"partition_filter[{col!r}] must be an integer string for "
            f"{dataset_key!r}, got {val!r}"
        )
        raise LakeAlignmentContractError(msg) from exc
    return frame.filter(pl.col(col) == int_val)


def validate_and_apply_partition_filter(
    spec: LakeDatasetSpec,
    frame: pl.DataFrame,
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
    partition_filter: Mapping[str, str] | None,
) -> pl.DataFrame:
    """Validate required partition columns and apply exact equality filters."""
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
            out = _filter_column_equals(
                out,
                dataset_key=spec.dataset_key,
                col=col,
                val=val,
                col_dtype=schema.get(col),
            )
    return out


def finalize_aligned_output(
    joined: pl.DataFrame,
    *,
    spine_height: int,
    key_cols: tuple[str, ...],
    payload_cols: Sequence[str],
    schema: Mapping[str, pl.DataType | type[pl.DataType]],
) -> pl.DataFrame:
    """Restore original spine order and assert 1:1 row cardinality parity."""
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
