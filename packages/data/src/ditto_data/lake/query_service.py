"""
Unified fail-closed two-phase PIT query service across all 34 Tier 1 lake tables.

Every query requires an explicit :class:`ditto_kernel.query_clock.QueryClock`
(``PRE_OPEN(D)`` or ``POST_CLOSE(D)``). Wall-clock ``date.today()`` is never
substituted.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from typing import Final

import polars as pl
from ditto_kernel.lake_alignment import (
    EvaluationSpine,
    EventWindowSpec,
    LakeAlignmentContractError,
    VintageAlignSpec,
)
from ditto_kernel.query_clock import POST_CLOSE, QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_data.lake._align import (
    OPEN_ENDED_SENTINEL,
    AlignmentContext,
    AlignmentLoadRequest,
    align_events_to_spine,
    align_grid_to_spine,
    align_intervals_to_spine,
    align_macro_vintages_to_spine,
    align_vintages_to_spine,
    financial_effective_ann_expr,
    load_raw_for_alignment,
    prepare_active_events,
    resolve_alignment_load_bounds,
    resolve_cold_projection,
    validate_spine_and_clock,
)
from ditto_data.lake._partition_integrity import PartitionRevision
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.corporate_events import (
    active_event_versions,
    aggregate_share_float_by_unlock_date,
)
from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.layout import (
    LAKE_DATASET_SPECS,
    LakeDatasetSpec,
    get_lake_dataset_spec,
)
from ditto_data.lake.protocols import BarSpineDatasetKey
from ditto_data.lake.schemas import empty_lake_frame, get_lake_schema

__all__ = ["LakeQueryService", "collect_query_partitions"]


@dataclass(frozen=True, slots=True)
class _PartitionWindow:
    """A query selects a year range or all keys, even when none exist yet."""

    first: int | None
    last: int | None

    def matches(self, part: str) -> bool:
        if self.last is None:
            return True
        if self.first is None:
            return not part.isdigit() or int(part) <= self.last
        return part.isdigit() and self.first <= int(part) <= self.last

    @classmethod
    def from_receipt(cls, pair: object) -> _PartitionWindow:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("invalid lake query window")
        first, last = pair
        for year in (first, last):
            if year is not None and (
                type(year) is not int or not date.min.year <= year <= date.max.year
            ):
                raise ValueError("invalid lake query year")
        if first is not None and (last is None or first > last):
            raise ValueError("invalid lake query bounds")
        return cls(first, last)


@dataclass(slots=True)
class _PartitionReads:
    windows: dict[str, dict[_PartitionWindow, None]] = field(default_factory=dict)
    revisions: dict[str, dict[str, PartitionRevision | None]] = field(
        default_factory=dict
    )
    declared: dict[str, frozenset[str]] = field(default_factory=dict)

    def observe(
        self,
        cache: LakeHotCache,
        key: str,
        parts: tuple[str, ...],
        window: _PartitionWindow,
    ) -> None:
        self.windows.setdefault(key, {})[window] = None
        if key not in self.declared:
            self.declared[key] = cache.declared_partition_keys(key)
        missing = {p for p in self.declared[key].difference(parts) if window.matches(p)}
        if not missing and not parts:
            return
        reads = self.revisions.setdefault(key, {})
        for part in missing:
            reads[part] = None
        for part in parts:
            if part not in reads:
                reads[part] = cache.reader.partition_revision(key, part)


_read_set: ContextVar[_PartitionReads | None] = ContextVar(
    "lake_query_partitions", default=None
)


@contextmanager
def collect_query_partitions() -> Generator[None]:
    """Collect resolved partitions for a single job, including warm reads."""
    seen = _PartitionReads()
    token = _read_set.set(seen)
    try:
        yield
    finally:
        _read_set.reset(token)


_BAR_SPINE_DATASETS: Final[frozenset[str]] = frozenset(
    {"eq_bar_daily", "etf_bar_daily", "cb_bar_daily"}
)


def _require_clock(clock: object) -> QueryClock:
    if not isinstance(clock, QueryClock):
        msg = (
            "LakeQueryService requires an explicit QueryClock(as_of_date, phase) "
            + f"(fail-closed), got {type(clock).__name__}"
        )
        raise TypeError(msg)
    return clock


def _valid_instrument_ids(instrument_ids: Sequence[int]) -> list[int]:
    return [
        int(item)
        for item in instrument_ids
        if not isinstance(item, bool) and is_sqlite_int64(int(item))
    ]


def _filter_instrument_ids(
    frame: pl.DataFrame, instrument_ids: Sequence[int]
) -> pl.DataFrame:
    valid_ids = _valid_instrument_ids(instrument_ids)
    if not valid_ids:
        return frame.head(0)
    return frame.filter(pl.col("instrument_id").is_in(valid_ids))


_VISIBILITY_REQUIRED_COLUMNS: Final[dict[str, tuple[str, ...]]] = {
    "available_date": ("available_date", "share_available_date"),
    "financial_available_date": (
        "available_date",
        "first_ann_date",
        "ann_date",
        "update_flag",
    ),
    "event_available_date": ("available_date", "superseded_date"),
    "intervals_half_open": ("effective_from", "effective_to", "available_date"),
    "us_fred_alfred": (
        "indicator_code",
        "obs_date",
        "available_date",
        "realtime_start",
        "value",
    ),
    "cn_macro_vintages": ("indicator_code", "obs_date", "available_date"),
}


def _select_requested_columns(
    frame: pl.DataFrame,
    dataset_key: str,
    columns: Sequence[str] | None,
) -> pl.DataFrame:
    if columns is None:
        return frame
    schema = get_lake_schema(dataset_key)
    ordered = list(dict.fromkeys(columns))
    exprs: list[pl.Expr] = []
    for col in ordered:
        if col in frame.columns:
            exprs.append(pl.col(col))
        elif col in schema:
            exprs.append(pl.lit(None, dtype=schema[col]).alias(col))
    return frame.select(exprs) if exprs else frame.select([])


def _compute_cold_scan_columns(
    spec: LakeDatasetSpec,
    schema: Mapping[str, object],
    *,
    columns: Sequence[str] | None,
    has_instrument_filter: bool,
) -> list[str] | None:
    if columns is None:
        return None
    needed: list[str] = list(dict.fromkeys(columns))
    for col in (
        spec.date_column,
        spec.quarantine_column,
        "instrument_id" if has_instrument_filter else None,
        *_VISIBILITY_REQUIRED_COLUMNS.get(spec.visibility_rule, ()),
    ):
        if col and col in schema and col not in needed:
            needed.append(col)
    return [col for col in needed if col in schema]


_DIRECT_DATE_BOUND_VISIBILITY_RULES: Final[frozenset[str]] = frozenset(
    {
        "post_close_trade_date",
        "available_date",
        "financial_available_date",
        "event_available_date",
    }
)


def _apply_cold_lazy_predicates(
    lf: pl.LazyFrame,
    spec: LakeDatasetSpec,
    schema: Mapping[str, object],
    *,
    clock: QueryClock,
    start_date: date | None,
    end_date: date | None,
    include_quarantined: bool,
    valid_ids: list[int] | None,
) -> pl.LazyFrame:
    if valid_ids is not None and "instrument_id" in schema:
        lf = lf.filter(pl.col("instrument_id").is_in(valid_ids))
    if (
        spec.quarantine_column is not None
        and not include_quarantined
        and spec.quarantine_column in schema
    ):
        lf = lf.filter(
            pl.col(spec.quarantine_column).is_null()
            | (pl.col(spec.quarantine_column) != "SUSPECT_JUMP")
        )
    if spec.date_column in schema:
        if start_date is not None:
            lf = lf.filter(pl.col(spec.date_column) >= start_date)
        if end_date is not None:
            lf = lf.filter(pl.col(spec.date_column) <= end_date)
        if spec.visibility_rule in _DIRECT_DATE_BOUND_VISIBILITY_RULES:
            bound_col = (
                "available_date"
                if "available_date" in schema
                and spec.visibility_rule != "post_close_trade_date"
                else spec.date_column
            )
            lf = lf.filter(pl.col(bound_col) <= clock.as_of_date)
    return lf


class LakeQueryService:
    """PIT-enforced read facade over the Tier 1 Parquet lake and hot cache."""

    def __init__(
        self,
        *,
        cache: LakeHotCache,
        reference_store: ReferenceReaderPort,
        exchange: str = "SSE",
    ) -> None:
        self._cache = cache
        self._reference_store = reference_store
        self._exchange = exchange

    def latest_generation_id(self) -> int:
        """Return the current global catalog watermark, including an empty lake (0)."""
        return self._cache.latest_generation_id()

    def dataset_revisions(
        self, keys: Iterable[str] = LAKE_DATASET_SPECS
    ) -> dict[str, str]:
        """Capture local file identities without reading the rows."""
        reader = self._cache.reader
        result: dict[str, str] = {}
        for key in keys:
            parts = [
                (part, reader.partition_revision(key, part))
                for part in reader.list_partitions(key)
            ]
            encoded = json.dumps(parts, separators=(",", ":")).encode()
            result[key] = sha256(encoded).hexdigest()
        return result

    def observed_partition_checksums(self) -> dict[str, dict[str, str]] | None:
        """Bind a receipt to the files seen by this job, including cache hits."""
        scope = _read_set.get()
        if scope is None or not scope.revisions:
            return None
        seen = scope.revisions
        if any(None in parts.values() for parts in seen.values()):
            return None
        verified = self.verified_partition_checksums(
            {key: sorted(parts) for key, parts in sorted(seen.items())}
        )
        for key, parts in seen.items():
            for part, initial in parts.items():
                if (
                    initial is None
                    or self._cache.reader.partition_revision(key, part) != initial
                ):
                    return None
        return verified

    def observed_partition_windows(
        self,
    ) -> dict[str, list[tuple[int | None, int | None]]] | None:
        scope = _read_set.get()
        if scope is None:
            return None
        return {
            key: [(w.first, w.last) for w in windows]
            for key, windows in scope.windows.items()
        }

    def recheck_partition_windows(
        self, saved: object
    ) -> dict[str, dict[str, str]] | None:
        """Recheck logical reads, including sources empty at the first run."""
        if not isinstance(saved, dict) or not saved:
            return None
        selected: dict[str, list[str]] = {}
        for key, bounds in saved.items():
            if not isinstance(key, str) or not isinstance(bounds, list) or not bounds:
                return None
            try:
                get_lake_dataset_spec(key)
                windows = [_PartitionWindow.from_receipt(pair) for pair in bounds]
            except (KeyError, ValueError):
                return None
            candidates = self._cache.declared_partition_keys(key).union(
                self._cache.reader.list_partitions(key)
            )
            parts = [p for p in candidates if any(w.matches(p) for w in windows)]
            if parts:
                selected[key] = sorted(parts)
        return self.verified_partition_checksums(selected)

    def verified_partition_checksums(
        self,
        partitions: Mapping[str, Sequence[str]],
    ) -> dict[str, dict[str, str]] | None:
        """Return an all-or-nothing receipt for the actual files behind a report."""
        verified: dict[str, dict[str, str]] = {}
        for key, parts in partitions.items():
            actual = self._cache.verified_partition_checksums(key, parts)
            if not actual:
                return None
            verified[key] = actual
        return verified or None

    @property
    def reference_store(self) -> ReferenceReaderPort:
        """Read-only reference master/calendar store bound to this query facade."""
        return self._reference_store

    @property
    def exchange(self) -> str:
        """Default trading calendar exchange bound to this query facade."""
        return self._exchange

    def _next_cn_trading_day(self, day: date) -> date:
        """First CN trading day > ``day`` (fail-closed if calendar missing)."""
        return self._reference_store.first_trading_day_strictly_after(
            day, exchange=self._exchange
        )

    def _is_next_pre_open_visible(
        self, business_day: date | None, clock: QueryClock
    ) -> bool:
        if business_day is None:
            return False
        try:
            next_open = self._next_cn_trading_day(business_day)
        except LookupError:
            return False
        return QueryClock.pre_open(next_open) <= clock

    def _apply_visibility_rule(
        self,
        spec: LakeDatasetSpec,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        handlers: dict[str, Callable[[pl.DataFrame, QueryClock], pl.DataFrame]] = {
            "post_close_trade_date": lambda df, clk: self._apply_post_close_filter(
                df, spec.date_column, clk
            ),
            "available_date": lambda df, clk: self._apply_available_date_filter(
                spec, df, clk
            ),
            "financial_available_date": self._apply_financial_visibility,
            "event_available_date": lambda df, clk: self._apply_event_visibility(
                df,
                clk,
                require_date_column=(
                    spec.date_column if spec.date_column == "imp_ann_date" else None
                ),
            ),
            "intervals_half_open": self._apply_intervals_half_open,
            "us_fred_alfred": self._apply_us_fred_alfred_visibility,
            "cn_macro_vintages": self._apply_cn_macro_visibility,
        }
        handler = handlers.get(spec.visibility_rule)
        if handler is None:
            raise ValueError(
                f"Unsupported lake visibility_rule {spec.visibility_rule!r} "
                f"for dataset {spec.dataset_key!r} (fail-closed)."
            )
        return handler(frame, clock)

    def _resolve_target_partitions(
        self,
        spec: LakeDatasetSpec,
        *,
        clock: QueryClock,
        start_date: date | None,
        end_date: date | None,
    ) -> tuple[tuple[int, ...] | None, tuple[str, ...]]:
        disk_parts = self._cache.reader.list_partitions(spec.dataset_key)
        years: tuple[int, ...] | None = None
        first = last = None
        if spec.partitioned_by_year and (
            start_date is not None or end_date is not None
        ):
            last = (
                min(end_date, clock.as_of_date).year
                if end_date is not None
                else clock.as_of_date.year
            )
            if start_date is not None:
                first = start_date.year
                years = tuple(range(first, last + 1))
                if not years:
                    return (), ()
        window = _PartitionWindow(first, last)
        selected = (
            disk_parts
            if last is None
            else tuple(p for p in disk_parts if window.matches(p))
        )
        seen = _read_set.get()
        if seen is not None:
            seen.observe(self._cache, spec.dataset_key, selected, window)
        return years, selected

    def _query_lazy_cold_path(
        self,
        spec: LakeDatasetSpec,
        *,
        partition_keys: tuple[str, ...],
        clock: QueryClock,
        start_date: date | None,
        end_date: date | None,
        instrument_ids: Sequence[int] | None,
        include_quarantined: bool,
        columns: Sequence[str] | None,
    ) -> pl.DataFrame:
        """Execute cold/projected scan via Polars ``scan_parquet`` off-cache."""
        schema = get_lake_schema(spec.dataset_key)
        if not partition_keys:
            return _select_requested_columns(
                empty_lake_frame(spec.dataset_key), spec.dataset_key, columns
            )
        valid_ids: list[int] | None = None
        if instrument_ids is not None and "instrument_id" in schema:
            valid_ids = _valid_instrument_ids(instrument_ids)
            if not valid_ids:
                return _select_requested_columns(
                    empty_lake_frame(spec.dataset_key), spec.dataset_key, columns
                )

        scan_cols = _compute_cold_scan_columns(
            spec,
            schema,
            columns=columns,
            has_instrument_filter=valid_ids is not None,
        )
        lf = self._cache.reader.scan_dataset(
            spec.dataset_key,
            partition_keys=partition_keys,
            columns=scan_cols,
        )
        lf = _apply_cold_lazy_predicates(
            lf,
            spec,
            schema,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            include_quarantined=include_quarantined,
            valid_ids=valid_ids,
        )
        frame = lf.collect()
        if frame.is_empty():
            return _select_requested_columns(frame, spec.dataset_key, columns)

        frame = self._apply_visibility_rule(spec, frame, clock)
        frame = self._apply_date_window(
            spec, frame, start_date=start_date, end_date=end_date
        )
        projected = _select_requested_columns(frame, spec.dataset_key, columns)
        if (
            not projected.is_empty()
            and spec.sort_columns
            and spec.sort_columns[0] in projected.columns
        ):
            sort_cols = [c for c in spec.sort_columns if c in projected.columns]
            if sort_cols:
                projected = projected.sort(sort_cols).with_columns(
                    pl.col(sort_cols[0]).set_sorted()
                )
        return projected

    def _apply_date_window(
        self,
        spec: LakeDatasetSpec,
        frame: pl.DataFrame,
        *,
        start_date: date | None,
        end_date: date | None,
    ) -> pl.DataFrame:
        if frame.is_empty() or spec.date_column not in frame.columns:
            return frame
        date_expr = pl.col(spec.date_column)
        if start_date is not None:
            frame = frame.filter(date_expr >= start_date)
        if end_date is not None:
            frame = frame.filter(date_expr <= end_date)
        return frame

    def query(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
        columns: Sequence[str] | None = None,
        require_partition: bool = False,
    ) -> pl.DataFrame:
        """
        Read rows visible at ``clock``, optionally requiring physical coverage.

        Callers reporting an observed zero (e.g. disclosures) must distinguish
        a missing source from an existing partition with no PIT-visible rows.
        """
        validated_clock = _require_clock(clock)
        spec = get_lake_dataset_spec(dataset_key)

        years, target_partitions = self._resolve_target_partitions(
            spec,
            clock=validated_clock,
            start_date=start_date,
            end_date=end_date,
        )
        if require_partition and not target_partitions:
            raise FileNotFoundError(f"No source partition for {dataset_key}")
        hot_partitions = set(self._cache.hot_partition_keys(dataset_key))
        touches_cold = spec.partitioned_by_year and any(
            part not in hot_partitions for part in target_partitions
        )
        if touches_cold:
            return self._query_lazy_cold_path(
                spec,
                partition_keys=target_partitions,
                clock=validated_clock,
                start_date=start_date,
                end_date=end_date,
                instrument_ids=instrument_ids,
                include_quarantined=include_quarantined,
                columns=columns,
            )

        frame, review = self._cache.read_snapshot(
            dataset_key, years=years, clock=validated_clock
        )
        if frame.is_empty():
            return _select_requested_columns(frame, dataset_key, columns)

        if instrument_ids is not None and "instrument_id" in frame.columns:
            frame = _filter_instrument_ids(frame, instrument_ids)
            if frame.is_empty():
                return _select_requested_columns(frame, dataset_key, columns)

        if (
            spec.quarantine_column is not None
            and not include_quarantined
            and spec.quarantine_column in frame.columns
        ):
            frame = frame.filter(
                pl.col(spec.quarantine_column).is_null()
                | (pl.col(spec.quarantine_column) != "SUSPECT_JUMP")
            )
            if frame.is_empty():
                return _select_requested_columns(frame, dataset_key, columns)

        frame = self._apply_visibility_rule(spec, frame, validated_clock)
        if review is not None:
            frame = review.apply(frame, as_of=validated_clock.as_of_date)
        frame = self._apply_date_window(
            spec, frame, start_date=start_date, end_date=end_date
        )

        return _select_requested_columns(frame, dataset_key, columns)

    def query_bar_spine(
        self,
        dataset_key: BarSpineDatasetKey,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read canonical equity/ETF bar grid to construct an ``EvaluationSpine``."""
        if dataset_key not in _BAR_SPINE_DATASETS:
            msg = (
                f"query_bar_spine only allows canonical equity/ETF bar datasets "
                f"{sorted(_BAR_SPINE_DATASETS)}, got {dataset_key!r}"
            )
            raise LakeAlignmentContractError(msg)
        return self.query(
            dataset_key,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
            include_quarantined=include_quarantined,
            columns=columns,
        )

    def query_active_events(
        self,
        dataset_key: str,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        columns: Sequence[str] | None = None,
    ) -> pl.DataFrame:
        """Read PIT-visible event rows with ``superseded_date`` clamped at ``clock``."""
        validated_clock = _require_clock(clock)
        spec = get_lake_dataset_spec(dataset_key)
        if spec.topology != "events":
            msg = (
                f"query_active_events only supports '_events' topology datasets, "
                f"got {dataset_key!r} ({spec.topology!r})"
            )
            raise LakeAlignmentContractError(msg)

        years, target_partitions = self._resolve_target_partitions(
            spec,
            clock=validated_clock,
            start_date=None,
            end_date=None,
        )
        projection = resolve_cold_projection(
            spec,
            columns=columns,
            partition_filter=None,
            vintage_spec=None,
            event_window=None,
        )
        raw, review = load_raw_for_alignment(
            self._cache,
            spec,
            AlignmentLoadRequest(
                clock=validated_clock,
                years=years,
                target_partitions=target_partitions,
                instrument_ids=instrument_ids,
                projection=projection,
            ),
        )
        active = prepare_active_events(
            spec,
            raw,
            clock=validated_clock,
            reference_store=self._reference_store,
            exchange=self._exchange,
        )
        if review is not None:
            active = review.apply(active, as_of=validated_clock.as_of_date)
        if not active.is_empty():
            if start_date is not None:
                active = active.filter(pl.col("available_date") >= start_date)
            if end_date is not None:
                active = active.filter(pl.col("available_date") <= end_date)
        if columns is None:
            return active
        ordered = [c for c in dict.fromkeys(columns) if c in active.columns]
        return active.select(ordered)

    def query_upcoming_unlocks(
        self,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int],
        available_since: date,
        unlock_through: date,
    ) -> pl.DataFrame:
        """Read one total per upcoming unlock day with a newly active disclosure."""
        visible = self.query_active_events(
            "corp_share_unlock_events", clock=clock, instrument_ids=instrument_ids
        )
        # A new disclosure triggers the check. Older active rows for that
        # unlock day remain part of the total and can invalidate it.
        keys = ["instrument_id", "unlock_date"]
        upcoming = active_event_versions(visible, as_of=clock.as_of_date).filter(
            pl.col("unlock_date").is_between(clock.as_of_date, unlock_through)
        )
        fresh = (
            upcoming.filter(pl.col("available_date") >= available_since)
            .group_by(keys)
            .agg(pl.col("available_date").max())
        )
        totals = aggregate_share_float_by_unlock_date(
            upcoming.join(fresh, on=keys, how="semi")
        )
        return (
            totals.join(fresh, on=keys)
            .select(*keys, "available_date", "unlock_shares", "unlock_share_ratio")
            .sort(keys)
        )

    def query_aligned(
        self,
        dataset_key: str,
        *,
        spine: EvaluationSpine[pl.DataFrame],
        clock: QueryClock,
        columns: Sequence[str] | None = None,
        partition_filter: Mapping[str, str] | None = None,
        vintage_spec: VintageAlignSpec | None = None,
        event_window: EventWindowSpec[pl.Expr] | None = None,
    ) -> pl.DataFrame:
        """Align ``dataset_key`` onto ``spine`` under ``clock`` with 1:1 row parity."""
        validated_clock = _require_clock(clock)
        spec = get_lake_dataset_spec(dataset_key)
        spine_indexed, key_cols = validate_spine_and_clock(spine, validated_clock)

        if spine_indexed.is_empty():
            raw = empty_lake_frame(spec.dataset_key)
            review = None
        else:
            spine_ids, grid_start, grid_end = resolve_alignment_load_bounds(
                spec, spine_indexed, key_cols, validated_clock.as_of_date
            )
            years, target_partitions = self._resolve_target_partitions(
                spec,
                clock=validated_clock,
                start_date=grid_start,
                end_date=grid_end,
            )
            projection = resolve_cold_projection(
                spec,
                columns=columns,
                partition_filter=partition_filter,
                vintage_spec=vintage_spec,
                event_window=event_window,
            )
            raw, review = load_raw_for_alignment(
                self._cache,
                spec,
                AlignmentLoadRequest(
                    clock=validated_clock,
                    years=years,
                    target_partitions=target_partitions,
                    start_date=grid_start,
                    end_date=grid_end,
                    instrument_ids=spine_ids,
                    projection=projection,
                ),
            )

        ctx = AlignmentContext(
            spine_indexed=spine_indexed,
            key_cols=key_cols,
            decision_phase=spine.decision_phase,
            clock=validated_clock,
            reference_store=self._reference_store,
            exchange=self._exchange,
            columns=columns,
            partition_filter=partition_filter,
        )
        if spec.alignment_mode in {"same_calendar_equi", "bounded_asof"}:
            return align_grid_to_spine(spec, raw, ctx)
        if spec.alignment_mode == "vintages":
            return align_vintages_to_spine(spec, raw, ctx, vintage_spec=vintage_spec)
        if spec.alignment_mode == "vintages_macro":
            return align_macro_vintages_to_spine(spec, raw, ctx)
        if spec.alignment_mode == "intervals":
            return align_intervals_to_spine(spec, raw, ctx)
        return align_events_to_spine(
            spec, raw, ctx, event_window=event_window, review=review
        )

    @staticmethod
    def _apply_post_close_filter(
        frame: pl.DataFrame,
        date_col: str,
        clock: QueryClock,
    ) -> pl.DataFrame:
        if clock.phase == POST_CLOSE:
            return frame.filter(pl.col(date_col) <= clock.as_of_date)
        return frame.filter(pl.col(date_col) < clock.as_of_date)

    @staticmethod
    def _apply_available_date_filter(
        spec: LakeDatasetSpec,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        if "available_date" not in frame.columns:
            return frame.head(0)
        visible = frame.filter(
            pl.col("available_date").is_not_null()
            & (pl.col("available_date") <= clock.as_of_date)
        )
        if (
            spec.dataset_key == "etf_nav_daily"
            and not visible.is_empty()
            and "share_available_date" in visible.columns
        ):
            share_ok = pl.col("share_available_date").is_null() | (
                pl.col("share_available_date") <= clock.as_of_date
            )
            updates: list[pl.Expr] = []
            if "fund_shares" in visible.columns:
                updates.append(
                    pl.when(share_ok)
                    .then(pl.col("fund_shares"))
                    .otherwise(None)
                    .alias("fund_shares")
                )
            updates.append(
                pl.when(share_ok)
                .then(pl.col("share_available_date"))
                .otherwise(None)
                .alias("share_available_date")
            )
            visible = visible.with_columns(updates)
        return visible

    def _apply_financial_visibility(
        self,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        if (
            "available_date" in frame.columns
            and frame.get_column("available_date").null_count() == 0
        ):
            return frame.filter(pl.col("available_date") <= clock.as_of_date)
        with_anchor = frame.with_columns(
            financial_effective_ann_expr(frame).alias("_effective_ann_date")
        ).filter(pl.col("_effective_ann_date").is_not_null())
        if with_anchor.is_empty():
            return frame.head(0)
        unique_days = with_anchor.get_column("_effective_ann_date").unique().to_list()
        visible_days = [
            day
            for day in unique_days
            if isinstance(day, date) and self._is_next_pre_open_visible(day, clock)
        ]
        if not visible_days:
            return frame.head(0)
        return with_anchor.filter(
            pl.col("_effective_ann_date").is_in(visible_days)
        ).drop("_effective_ann_date")

    @staticmethod
    def _apply_event_visibility(
        frame: pl.DataFrame,
        clock: QueryClock,
        *,
        require_date_column: str | None = None,
    ) -> pl.DataFrame:
        if "available_date" not in frame.columns:
            return frame.head(0)
        cond = pl.col("available_date").is_not_null() & (
            pl.col("available_date") <= clock.as_of_date
        )
        if require_date_column is not None and require_date_column in frame.columns:
            cond = cond & pl.col(require_date_column).is_not_null()
        visible = frame.filter(cond)
        if not visible.is_empty() and "superseded_date" in visible.columns:
            visible = visible.with_columns(
                pl.when(
                    pl.col("superseded_date").is_null()
                    | (pl.col("superseded_date") > clock.as_of_date)
                )
                .then(pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date))
                .otherwise(pl.col("superseded_date"))
                .alias("superseded_date")
            )
        return visible

    def _whole_dataset(self, key: str, clock: QueryClock) -> pl.DataFrame:
        if _read_set.get() is not None:
            self._resolve_target_partitions(
                get_lake_dataset_spec(key), clock=clock, start_date=None, end_date=None
            )
        return self._cache.get_dataset(key)

    def query_raw_dividends(
        self,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """Read raw ``corp_dividend_events`` (all stages) visible at ``clock``."""
        validated_clock = _require_clock(clock)
        frame = self._whole_dataset("corp_dividend_events", validated_clock)
        if frame.is_empty():
            return frame
        if instrument_ids is not None and "instrument_id" in frame.columns:
            frame = _filter_instrument_ids(frame, instrument_ids)
            if frame.is_empty():
                return frame
        visible = self._apply_event_visibility(frame, validated_clock)
        if visible.is_empty():
            return visible
        know_expr = (
            pl.coalesce(["imp_ann_date", "ann_date"])
            if "imp_ann_date" in visible.columns
            else pl.col("ann_date")
        )
        if start_date is not None:
            visible = visible.filter(know_expr >= start_date)
        if end_date is not None:
            visible = visible.filter(know_expr <= end_date)
        return visible

    @staticmethod
    def _apply_intervals_half_open(
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        as_of = clock.as_of_date
        mask = (pl.col("effective_from") <= as_of) & (
            pl.col("effective_to").is_null() | (pl.col("effective_to") > as_of)
        )
        if "available_date" in frame.columns:
            mask = mask & (
                pl.col("available_date").is_not_null()
                & (pl.col("available_date") <= as_of)
            )
        visible = frame.filter(mask)
        if not visible.is_empty() and "effective_to" in visible.columns:
            visible = visible.with_columns(
                pl.when(
                    pl.col("effective_to").is_null() | (pl.col("effective_to") > as_of)
                )
                .then(pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date))
                .otherwise(pl.col("effective_to"))
                .alias("effective_to")
            )
        return visible

    def visible_instrument_names(self, *, clock: QueryClock) -> list[tuple[int, str]]:
        """Published current and former names for display lookup only."""
        day = _require_clock(clock).as_of_date
        frame = self._cache.get_dataset("ref_security_status_intervals")
        if frame.is_empty():
            return []
        visible = frame.filter(
            (pl.col("effective_from") <= day)
            & (pl.col("available_date") <= day)
            & pl.col("historical_name").is_not_null()
        )
        return visible.select("instrument_id", "historical_name").unique().rows()

    def query_industry_history(
        self,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None = None,
        taxonomy: str = "sw_pit",
    ) -> pl.DataFrame:
        """Read PIT-visible industry intervals up to ``clock`` for ``taxonomy``."""
        validated_clock = _require_clock(clock)
        frame = self._whole_dataset("ref_industry_intervals", validated_clock)
        if frame.is_empty():
            return frame
        if "taxonomy" in frame.columns:
            frame = frame.filter(pl.col("taxonomy") == taxonomy)
            if frame.is_empty():
                return frame
        if instrument_ids is not None and "instrument_id" in frame.columns:
            frame = _filter_instrument_ids(frame, instrument_ids)
            if frame.is_empty():
                return frame
        as_of = validated_clock.as_of_date
        return frame.filter(
            pl.col("effective_from").is_not_null()
            & (pl.col("effective_from") <= as_of)
            & pl.col("available_date").is_not_null()
            & (pl.col("available_date") <= as_of)
        ).with_columns(
            pl.when(pl.col("effective_to").is_null() | (pl.col("effective_to") > as_of))
            .then(pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date))
            .otherwise(pl.col("effective_to"))
            .alias("effective_to")
        )

    def classify_holder_trade_stage(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Classify ``corp_insider_trade_events`` rows into plan/plan_summary/actual."""
        return classify_holder_trade_stage(frame)

    def query_us_macro_vintage_revisions(
        self,
        *,
        clock: QueryClock,
    ) -> pl.DataFrame:
        """Read PIT-visible revised ALFRED vintage rows up to ``clock``."""
        validated_clock = _require_clock(clock)
        frame = self._whole_dataset("macro_us_indicator_vintages", validated_clock)
        if frame.is_empty():
            return frame
        pit_df = frame.filter(
            pl.col("is_pit_revised").fill_null(False)
            & pl.col("obs_date").is_not_null()
            & pl.col("realtime_start").is_not_null()
        )
        if "available_date" in pit_df.columns:
            pit_df = pit_df.filter(
                pl.col("available_date").is_not_null()
                & (pl.col("available_date") <= validated_clock.as_of_date)
            )
        if pit_df.is_empty():
            return pit_df
        visible_pairs = [
            (obs_d, rt_d)
            for obs_d, rt_d in (
                pit_df.select(["obs_date", "realtime_start"]).unique().iter_rows()
            )
            if isinstance(obs_d, date)
            and isinstance(rt_d, date)
            and self._is_next_pre_open_visible(max(obs_d, rt_d), validated_clock)
        ]
        if not visible_pairs:
            return pit_df.head(0)
        allowed = pl.DataFrame(
            {
                "obs_date": [p[0] for p in visible_pairs],
                "realtime_start": [p[1] for p in visible_pairs],
            },
            schema={"obs_date": pl.Date, "realtime_start": pl.Date},
        )
        return pit_df.join(allowed, on=["obs_date", "realtime_start"], how="semi")

    @staticmethod
    def _apply_us_fred_alfred_visibility(
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        visible = frame.filter(
            pl.col("available_date").is_not_null()
            & (pl.col("available_date") <= clock.as_of_date)
        )
        if visible.is_empty():
            return frame.head(0)
        return (
            visible.sort(
                ["indicator_code", "obs_date", "available_date", "realtime_start"]
            )
            .unique(subset=["indicator_code", "obs_date"], keep="last")
            .filter(pl.col("value").is_not_null())
            .sort(["indicator_code", "obs_date", "available_date"])
        )

    @staticmethod
    def _apply_cn_macro_visibility(
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        visible = frame.filter(
            pl.col("available_date").is_not_null()
            & (pl.col("available_date") <= clock.as_of_date)
        )
        if visible.is_empty():
            return frame.head(0)
        return (
            visible.sort(["indicator_code", "obs_date", "available_date"])
            .unique(subset=["indicator_code", "obs_date"], keep="last")
            .sort(["indicator_code", "obs_date", "available_date"])
        )
