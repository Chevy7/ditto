"""Cold-scan column projection pushdown and dual-tier raw loading for alignment."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.lake_alignment import EventWindowSpec, VintageAlignSpec
from ditto_kernel.query_clock import QueryClock

from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.layout import LakeDatasetSpec
from ditto_data.lake.schemas import empty_lake_frame, get_lake_schema
from ditto_data.lake.unlock_review import UnlockReview

__all__ = [
    "AlignmentLoadRequest",
    "load_raw_for_alignment",
    "resolve_alignment_load_bounds",
    "resolve_cold_projection",
]


@dataclass(frozen=True, slots=True)
class AlignmentLoadRequest:
    """Bundled partition, date-window, entity, and projection params for raw loading."""

    years: tuple[int, ...] | None
    target_partitions: Sequence[str]
    clock: QueryClock
    start_date: date | None = None
    end_date: date | None = None
    instrument_ids: Sequence[int] | None = None
    include_quarantined: bool = False
    projection: Sequence[str] | None = None


_TTM_PROBE_COLS: Final[tuple[str, ...]] = (
    "revenue_ttm",
    "net_profit_ttm",
    "op_profit_ttm",
    "ocf_ttm",
    "roe_ttm",
    "roa_ttm",
    "eps_ttm",
    "deducted_net_profit_ttm",
    "fcff_ttm",
    "roe_stability_8q",
    "earnings_smoothness_8q",
    "growth_stability_8q",
)

_EVENT_META_COLS: Final[tuple[str, ...]] = (
    "instrument_id",
    "ann_date",
    "imp_ann_date",
    "available_date",
    "superseded_date",
    "event_key",
    "event_stage",
    "is_cancelled",
    "stage",
    "update_flag",
    "cutoff_date",
    "expiration_date",
    "period_end_date",
    "event_type",
    "base_date",
    "ex_date",
    "unlock_date",
    "holder_name",
    "trade_direction",
    "begin_date",
    "close_date",
    "cash_div_per_share_pretax",
    "stock_div_per_share",
    "bonus_share_ratio",
    "transfer_share_ratio",
)


_INT64_MIN: Final[int] = -(1 << 63)
_INT64_MAX: Final[int] = (1 << 63) - 1


def _valid_instrument_ids(instrument_ids: Sequence[int]) -> list[int]:
    seen: set[int] = set()
    valid: list[int] = []
    for raw in instrument_ids:
        if (
            isinstance(raw, bool)
            or not isinstance(raw, int)
            or not (_INT64_MIN <= raw <= _INT64_MAX)
        ):
            continue
        if raw not in seen:
            seen.add(raw)
            valid.append(raw)
    return valid


_TOPOLOGY_META_COLS: Final[dict[str, tuple[str, ...]]] = {
    "vintages": (
        "period_end_date",
        "first_ann_date",
        "ann_date",
        "available_date",
        "update_flag",
        "report_type",
        "obs_date",
        "realtime_start",
        "value",
        "indicator_code",
    ),
    "intervals": ("effective_from", "effective_to", "available_date", "taxonomy"),
    "events": _EVENT_META_COLS,
}

_DATASET_EXTRA_COLS: Final[dict[str, tuple[str, ...]]] = {
    "etf_nav_daily": ("share_available_date",),
}


def resolve_cold_projection(
    spec: LakeDatasetSpec,
    *,
    columns: Sequence[str] | None,
    partition_filter: Mapping[str, str] | None,
    vintage_spec: VintageAlignSpec | None,
    event_window: EventWindowSpec[pl.Expr] | None,
) -> list[str] | None:
    """Compute minimal Parquet projection list for cold ``scan_dataset`` pushdown."""
    if columns is None or event_window is not None:
        return None
    schema = get_lake_schema(spec.dataset_key)
    needed: list[str] = [
        *columns,
        *spec.entity_columns,
        *spec.primary_key_columns,
        spec.date_column,
        "available_date",
        "source_caliber",
        *_DATASET_EXTRA_COLS.get(spec.dataset_key, ()),
        *_TOPOLOGY_META_COLS.get(spec.topology, ()),
    ]
    if spec.quarantine_column is not None:
        needed.append(spec.quarantine_column)
    if partition_filter:
        needed.extend(partition_filter.keys())
    if spec.topology == "vintages" and (
        vintage_spec is None or vintage_spec.dual_ttm_anchor
    ):
        needed.extend(_TTM_PROBE_COLS)
    projected = [c for c in dict.fromkeys(needed) if c in schema]
    return projected if projected else None


def resolve_alignment_load_bounds(
    spec: LakeDatasetSpec,
    spine_indexed: pl.DataFrame,
    key_cols: tuple[str, ...],
    clock_as_of_date: date,
) -> tuple[list[int] | None, date | None, date | None]:
    """Compute ``(spine_ids, grid_start, grid_end)`` bounds for raw loading."""
    spine_ids: list[int] | None = None
    if "instrument_id" in key_cols:
        spine_ids = [
            int(x)
            for x in spine_indexed.get_column("instrument_id")
            .drop_nulls()
            .unique()
            .to_list()
        ]
    grid_start: date | None = None
    grid_end: date | None = None
    if spec.topology == "grid":
        min_d = spine_indexed.get_column("trade_date").min()
        max_d = spine_indexed.get_column("trade_date").max()
        if isinstance(min_d, date) and isinstance(max_d, date):
            pad_days = (
                (spec.max_staleness.days + 14) if spec.max_staleness is not None else 14
            )
            grid_start = min_d - timedelta(days=pad_days)
            grid_end = min(max_d, clock_as_of_date)
    return spine_ids, grid_start, grid_end


def _scan_cold_partitions(
    cache: LakeHotCache,
    spec: LakeDatasetSpec,
    req: AlignmentLoadRequest,
) -> pl.DataFrame:
    if not req.target_partitions:
        return empty_lake_frame(spec.dataset_key)
    schema = get_lake_schema(spec.dataset_key)
    valid_ids: list[int] | None = None
    if req.instrument_ids is not None and "instrument_id" in schema:
        valid_ids = _valid_instrument_ids(req.instrument_ids)
        if not valid_ids:
            return empty_lake_frame(spec.dataset_key)
    lf = cache.reader.scan_dataset(
        spec.dataset_key,
        partition_keys=req.target_partitions,
        columns=req.projection,
    )
    if valid_ids is not None and "instrument_id" in schema:
        lf = lf.filter(pl.col("instrument_id").is_in(valid_ids))
    if (
        spec.quarantine_column is not None
        and not req.include_quarantined
        and spec.quarantine_column in schema
    ):
        lf = lf.filter(
            pl.col(spec.quarantine_column).is_null()
            | (pl.col(spec.quarantine_column) != "SUSPECT_JUMP")
        )
    if spec.date_column in schema and spec.topology == "grid":
        if req.start_date is not None:
            lf = lf.filter(pl.col(spec.date_column) >= req.start_date)
        if req.end_date is not None:
            lf = lf.filter(pl.col(spec.date_column) <= req.end_date)
    return lf.collect()


def load_raw_for_alignment(
    cache: LakeHotCache,
    spec: LakeDatasetSpec,
    req: AlignmentLoadRequest,
) -> tuple[pl.DataFrame, UnlockReview | None]:
    """Load raw partitions via cold projection pushdown or locked hot cache."""
    hot_partitions = set(cache.hot_partition_keys(spec.dataset_key))
    touches_cold = spec.partitioned_by_year and any(
        part not in hot_partitions for part in req.target_partitions
    )
    if touches_cold:
        return _scan_cold_partitions(cache, spec, req), None

    frame, review = cache.read_snapshot(
        spec.dataset_key, years=req.years, clock=req.clock
    )
    if frame.is_empty():
        return frame, review
    if req.instrument_ids is not None and "instrument_id" in frame.columns:
        valid_ids = _valid_instrument_ids(req.instrument_ids)
        if not valid_ids:
            return frame.head(0), None
        frame = frame.filter(pl.col("instrument_id").is_in(valid_ids))
        if frame.is_empty():
            return frame, review
    if (
        spec.quarantine_column is not None
        and not req.include_quarantined
        and spec.quarantine_column in frame.columns
    ):
        frame = frame.filter(
            pl.col(spec.quarantine_column).is_null()
            | (pl.col(spec.quarantine_column) != "SUSPECT_JUMP")
        )
    return frame, review
