"""
Unified fail-closed two-phase PIT query service across all 18 Tier 1 lake families.

Every query requires an explicit :class:`ditto_kernel.query_clock.QueryClock`
(``PRE_OPEN(D)`` or ``POST_CLOSE(D)``). Wall-clock ``date.today()`` is never
substituted.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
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

from ditto_data.lake._alignment import (
    AlignmentContext,
    align_events_to_spine,
    align_grid_to_spine,
    align_intervals_to_spine,
    align_macro_vintages_to_spine,
    align_vintages_to_spine,
    prepare_active_events,
    validate_spine_and_clock,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.holder_trade import classify_holder_trade_stage
from ditto_data.lake.layout import LakeDatasetSpec, get_lake_dataset_spec
from ditto_data.lake.protocols import BarSpineDatasetKey
from ditto_data.lake.schemas import empty_lake_frame, get_lake_schema

__all__ = ["LakeQueryService"]

_BAR_SPINE_DATASETS: Final[frozenset[str]] = frozenset(
    {"eq_bars_daily", "etf_bars_nav_daily", "eq_bar_daily", "etf_bar_daily"}
)

_CN_INDEX_MARKETS: Final[tuple[str, ...]] = (
    "CN",
    "SSE",
    "SZSE",
    "BSE",
    "CSI",
    "SW",
    "SW_L1",
    "SW_L2",
    "SW_L3",
)

# Shares (and the flow they imply) arrive a day after the bar. ``est_net_flow_cny``
# multiplies the share change by a NAV that was already known on the bar's day
# (the day's own NAV for domestic ETFs, the latest published one for QDII), so
# share visibility alone gates it. ``lagged_premium_rate`` likewise uses only
# NAVs published by the bar's day and is visible with the bar itself.
_ETF_SHARE_COLUMNS = (
    "fund_shares",
    "share_as_of_date",
    "share_change_1d",
    "est_net_flow_cny",
)
# The day's own NAV and its premium wait for ``nav_available_date``.
_ETF_NAV_COLUMNS = (
    "unit_nav",
    "accum_nav",
    "nav_as_of_date",
    "nav_available_date",
    "nav_premium_rate",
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
    "etf_daily_composite": ("trade_date", "share_as_of_date", "nav_available_date"),
    "financial_ann_date": ("first_ann_date", "ann_date", "update_flag"),
    "index_daily_market": ("trade_date", "index_code", "market"),
    "index_weights_next_pre_open": ("obs_date",),
    "industry_half_open": ("effective_from", "effective_to"),
    "us_fred_alfred": ("indicator_code", "obs_date", "realtime_start", "value"),
    "cn_macro_empirical_lag": ("available_date",),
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


@dataclass(frozen=True, slots=True)
class _ColdScanRequest:
    """Bundled parameters for lazy cold/projected Parquet scans."""

    partition_keys: tuple[str, ...]
    clock: QueryClock
    start_date: date | None
    end_date: date | None
    instrument_ids: Sequence[int] | None
    include_quarantined: bool
    columns: Sequence[str] | None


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
        "next_pre_open_trade_date",
        "etf_daily_composite",
        "index_daily_market",
        "index_weights_next_pre_open",
        "event_ann_date",
    }
)


def _apply_cold_lazy_predicates(
    lf: pl.LazyFrame,
    spec: LakeDatasetSpec,
    schema: Mapping[str, object],
    *,
    req: _ColdScanRequest,
    valid_ids: list[int] | None,
) -> pl.LazyFrame:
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
    if spec.date_column in schema and spec.date_column != "first_ann_date":
        if req.start_date is not None:
            lf = lf.filter(pl.col(spec.date_column) >= req.start_date)
        if req.end_date is not None:
            lf = lf.filter(pl.col(spec.date_column) <= req.end_date)
        if spec.visibility_rule in _DIRECT_DATE_BOUND_VISIBILITY_RULES:
            lf = lf.filter(pl.col(spec.date_column) <= req.clock.as_of_date)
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

    @property
    def reference_store(self) -> ReferenceReaderPort:
        """Read-only reference master/calendar store bound to this query facade."""
        return self._reference_store

    @property
    def exchange(self) -> str:
        """Default trading calendar exchange bound to this query facade."""
        return self._exchange

    def _slot_for_announcement_date(self, ann_date: date) -> QueryClock:
        """Align disclosure visibility to live Wave 2: PRE_OPEN(next_open(A))."""
        return QueryClock.pre_open(self._next_cn_trading_day(ann_date))

    def _slot_for_cn_macro_date(self, avail_date: date) -> QueryClock:
        """CN macro/bond slot: open day -> POST_CLOSE(D); closed -> next PRE_OPEN."""
        is_open = self._reference_store.is_trading_day(
            avail_date, exchange=self._exchange
        )
        if is_open:
            return QueryClock.post_close(avail_date)
        return QueryClock.pre_open(self._next_cn_trading_day(avail_date))

    def _next_cn_trading_day(self, day: date) -> date:
        """First CN trading day > ``day`` (fail-closed if calendar missing)."""
        return self._reference_store.next_trading_day(day, exchange=self._exchange)

    def _is_post_close_visible(
        self, business_day: date | None, clock: QueryClock
    ) -> bool:
        if business_day is None:
            return False
        return QueryClock.post_close(business_day) <= clock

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

    def _is_announcement_visible(self, ann_day: date | None, clock: QueryClock) -> bool:
        if ann_day is None:
            return False
        try:
            slot = self._slot_for_announcement_date(ann_day)
        except LookupError:
            return False
        return slot <= clock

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
            "next_pre_open_trade_date": lambda df, clk: (
                self._apply_next_pre_open_filter(df, spec.date_column, clk)
            ),
            "etf_daily_composite": self._apply_etf_daily_visibility,
            "financial_ann_date": self._apply_financial_visibility,
            "event_ann_date": lambda df, clk: self._apply_event_visibility(
                df, spec.date_column, clk
            ),
            "index_daily_market": self._apply_index_daily_visibility,
            "index_weights_next_pre_open": lambda df, clk: (
                self._apply_next_pre_open_filter(df, "obs_date", clk)
            ),
            "industry_half_open": self._apply_industry_half_open,
            "us_fred_alfred": self._apply_us_fred_alfred_visibility,
            "cn_macro_empirical_lag": self._apply_cn_macro_visibility,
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
        if not spec.partitioned_by_year:
            return None, disk_parts
        if start_date is None and end_date is None:
            return None, disk_parts
        upper_year = (
            min(end_date.year, clock.as_of_date.year)
            if end_date is not None
            else clock.as_of_date.year
        )
        if start_date is not None:
            years = tuple(range(start_date.year, upper_year + 1))
            allowed = {str(y) for y in years}
            return years, tuple(p for p in disk_parts if p in allowed)
        selected = tuple(
            p for p in disk_parts if not p.isdigit() or int(p) <= upper_year
        )
        return None, selected

    def _query_lazy_cold_path(
        self,
        spec: LakeDatasetSpec,
        req: _ColdScanRequest,
    ) -> pl.DataFrame:
        """Execute cold/projected scan via Polars ``scan_parquet`` off-cache."""
        schema = get_lake_schema(spec.dataset_key)
        if not req.partition_keys:
            return _select_requested_columns(
                empty_lake_frame(spec.dataset_key), spec.dataset_key, req.columns
            )
        valid_ids: list[int] | None = None
        if req.instrument_ids is not None and "instrument_id" in schema:
            valid_ids = _valid_instrument_ids(req.instrument_ids)
            if not valid_ids:
                return _select_requested_columns(
                    empty_lake_frame(spec.dataset_key), spec.dataset_key, req.columns
                )

        scan_cols = _compute_cold_scan_columns(
            spec,
            schema,
            columns=req.columns,
            has_instrument_filter=valid_ids is not None,
        )
        lf = self._cache.reader.scan_dataset(
            spec.dataset_key,
            partition_keys=req.partition_keys,
            columns=scan_cols,
        )
        lf = _apply_cold_lazy_predicates(lf, spec, schema, req=req, valid_ids=valid_ids)
        frame = lf.collect()
        if frame.is_empty():
            return _select_requested_columns(frame, spec.dataset_key, req.columns)

        frame = self._apply_visibility_rule(spec, frame, req.clock)
        frame = self._apply_date_window(
            spec, frame, start_date=req.start_date, end_date=req.end_date
        )
        projected = _select_requested_columns(frame, spec.dataset_key, req.columns)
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
        date_expr = (
            self._financial_effective_ann_expr(frame)
            if spec.date_column == "first_ann_date" and "ann_date" in frame.columns
            else pl.col(spec.date_column)
        )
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
    ) -> pl.DataFrame:
        """Read PIT-visible rows of ``dataset_key`` strictly truncated at ``clock``."""
        validated_clock = _require_clock(clock)
        spec = get_lake_dataset_spec(dataset_key)

        years, target_partitions = self._resolve_target_partitions(
            spec,
            clock=validated_clock,
            start_date=start_date,
            end_date=end_date,
        )
        hot_partitions = set(self._cache.hot_partition_keys(dataset_key))
        touches_cold = spec.partitioned_by_year and any(
            part not in hot_partitions for part in target_partitions
        )
        # Dual-tier read routing (local-215 T3.4):
        # - Cold partitions (>2yr tail) use Polars ``scan_parquet`` predicate +
        #   projection pushdown without polluting/evicting ``LakeHotCache``.
        # - Hot tail (<=2yr) and compact single-file tables stay on ``LakeHotCache``
        #   with zero-copy in-memory column projection.
        if touches_cold:
            return self._query_lazy_cold_path(
                spec,
                _ColdScanRequest(
                    partition_keys=target_partitions,
                    clock=validated_clock,
                    start_date=start_date,
                    end_date=end_date,
                    instrument_ids=instrument_ids,
                    include_quarantined=include_quarantined,
                    columns=columns,
                ),
            )

        frame = self._cache.get_dataset(dataset_key, years=years)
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
        frame = self._apply_date_window(
            spec, frame, start_date=start_date, end_date=end_date
        )

        return _select_requested_columns(frame, dataset_key, columns)

    def _scan_cold_for_alignment(
        self,
        spec: LakeDatasetSpec,
        *,
        target_partitions: Sequence[str],
        start_date: date | None,
        end_date: date | None,
        instrument_ids: Sequence[int] | None,
        include_quarantined: bool,
    ) -> pl.DataFrame:
        if not target_partitions:
            return empty_lake_frame(spec.dataset_key)
        schema = get_lake_schema(spec.dataset_key)
        valid_ids: list[int] | None = None
        if instrument_ids is not None and "instrument_id" in schema:
            valid_ids = _valid_instrument_ids(instrument_ids)
            if not valid_ids:
                return empty_lake_frame(spec.dataset_key)
        lf = self._cache.reader.scan_dataset(
            spec.dataset_key,
            partition_keys=target_partitions,
            columns=None,
        )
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
        if spec.date_column in schema and spec.topology == "grid":
            if start_date is not None:
                lf = lf.filter(pl.col(spec.date_column) >= start_date)
            if end_date is not None:
                lf = lf.filter(pl.col(spec.date_column) <= end_date)
        return lf.collect()

    def _load_raw_for_alignment(
        self,
        spec: LakeDatasetSpec,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
        include_quarantined: bool = False,
    ) -> pl.DataFrame:
        """Load raw partitions bounded by ``clock`` year without premature masking."""
        years, target_partitions = self._resolve_target_partitions(
            spec,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
        )
        hot_partitions = set(self._cache.hot_partition_keys(spec.dataset_key))
        touches_cold = spec.partitioned_by_year and any(
            part not in hot_partitions for part in target_partitions
        )
        if touches_cold:
            return self._scan_cold_for_alignment(
                spec,
                target_partitions=target_partitions,
                start_date=start_date,
                end_date=end_date,
                instrument_ids=instrument_ids,
                include_quarantined=include_quarantined,
            )

        frame = self._cache.get_dataset(spec.dataset_key, years=years)
        if frame.is_empty():
            return frame
        if instrument_ids is not None and "instrument_id" in frame.columns:
            frame = _filter_instrument_ids(frame, instrument_ids)
            if frame.is_empty():
                return frame
        if (
            spec.quarantine_column is not None
            and not include_quarantined
            and spec.quarantine_column in frame.columns
        ):
            frame = frame.filter(
                pl.col(spec.quarantine_column).is_null()
                | (pl.col(spec.quarantine_column) != "SUSPECT_JUMP")
            )
        return frame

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

        raw = self._load_raw_for_alignment(
            spec,
            clock=validated_clock,
            instrument_ids=instrument_ids,
        )
        active = prepare_active_events(
            spec,
            raw,
            clock=validated_clock,
            reference_store=self._reference_store,
            exchange=self._exchange,
        )
        if not active.is_empty():
            if start_date is not None:
                active = active.filter(pl.col("available_date") >= start_date)
            if end_date is not None:
                active = active.filter(pl.col("available_date") <= end_date)
        if columns is None:
            return active
        ordered = [c for c in dict.fromkeys(columns) if c in active.columns]
        return active.select(ordered)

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

        spine_ids: list[int] | None = None
        if "instrument_id" in key_cols and not spine_indexed.is_empty():
            spine_ids = [
                int(x)
                for x in spine_indexed.get_column("instrument_id")
                .drop_nulls()
                .unique()
                .to_list()
            ]

        grid_start: date | None = None
        grid_end: date | None = None
        if spec.topology == "grid" and not spine_indexed.is_empty():
            min_d = spine_indexed.get_column("trade_date").min()
            max_d = spine_indexed.get_column("trade_date").max()
            if isinstance(min_d, date) and isinstance(max_d, date):
                pad_days = (
                    (spec.max_staleness.days + 14)
                    if spec.max_staleness is not None
                    else 14
                )
                grid_start = min_d - timedelta(days=pad_days)
                grid_end = min(max_d, validated_clock.as_of_date)

        raw = self._load_raw_for_alignment(
            spec,
            clock=validated_clock,
            start_date=grid_start,
            end_date=grid_end,
            instrument_ids=spine_ids,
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
        return align_events_to_spine(spec, raw, ctx, event_window=event_window)

    @staticmethod
    def _apply_post_close_filter(
        frame: pl.DataFrame,
        date_col: str,
        clock: QueryClock,
    ) -> pl.DataFrame:
        if clock.phase == POST_CLOSE:
            return frame.filter(pl.col(date_col) <= clock.as_of_date)
        return frame.filter(pl.col(date_col) < clock.as_of_date)

    def _apply_next_pre_open_filter(
        self,
        frame: pl.DataFrame,
        date_col: str,
        clock: QueryClock,
    ) -> pl.DataFrame:
        unique_days = frame.get_column(date_col).drop_nulls().unique().to_list()
        visible_days = [
            day
            for day in unique_days
            if isinstance(day, date) and self._is_next_pre_open_visible(day, clock)
        ]
        if not visible_days:
            return frame.head(0)
        return frame.filter(pl.col(date_col).is_in(visible_days))

    def _apply_etf_daily_visibility(
        self,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        # 1. Price/bar rows visible at POST_CLOSE(trade_date)
        visible = self._apply_post_close_filter(frame, "trade_date", clock)
        if visible.is_empty():
            return visible

        # 2. Shares visible only at PRE_OPEN(next_trading_day(share_as_of_date))
        share_days = (
            visible.get_column("share_as_of_date").drop_nulls().unique().to_list()
        )
        visible_share_days = [
            day
            for day in share_days
            if isinstance(day, date) and self._is_next_pre_open_visible(day, clock)
        ]
        share_ok = (
            pl.col("share_as_of_date").is_in(visible_share_days)
            if visible_share_days
            else pl.lit(False)
        )

        # 3. NAV visible at PRE_OPEN(next_trading_day(nav_available_date))
        # (official fund_nav updates ~20:30, after 20:15 Wave 2 signal generation).
        nav_days = (
            visible.get_column("nav_available_date").drop_nulls().unique().to_list()
        )
        visible_nav_days = [
            day
            for day in nav_days
            if isinstance(day, date) and self._is_next_pre_open_visible(day, clock)
        ]
        nav_ok = (
            pl.col("nav_available_date").is_in(visible_nav_days)
            if visible_nav_days
            else pl.lit(False)
        )

        return visible.with_columns(
            *[
                pl.when(share_ok).then(pl.col(col)).otherwise(None).alias(col)
                for col in _ETF_SHARE_COLUMNS
                if col in visible.columns
            ],
            *[
                pl.when(nav_ok).then(pl.col(col)).otherwise(None).alias(col)
                for col in _ETF_NAV_COLUMNS
                if col in visible.columns
            ],
        )

    @staticmethod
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

    def _apply_financial_visibility(
        self,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        with_anchor = frame.with_columns(
            self._financial_effective_ann_expr(frame).alias("_effective_ann_date")
        ).filter(pl.col("_effective_ann_date").is_not_null())
        if with_anchor.is_empty():
            return frame.head(0)
        unique_days = with_anchor.get_column("_effective_ann_date").unique().to_list()
        visible_days = [
            day
            for day in unique_days
            if isinstance(day, date) and self._is_announcement_visible(day, clock)
        ]
        if not visible_days:
            return frame.head(0)
        return with_anchor.filter(
            pl.col("_effective_ann_date").is_in(visible_days)
        ).drop("_effective_ann_date")

    def _apply_event_visibility(
        self,
        frame: pl.DataFrame,
        date_col: str,
        clock: QueryClock,
    ) -> pl.DataFrame:
        non_null = frame.filter(pl.col(date_col).is_not_null())
        if non_null.is_empty():
            return frame.head(0)
        unique_days = non_null.get_column(date_col).unique().to_list()
        visible_days = [
            day
            for day in unique_days
            if isinstance(day, date) and self._is_announcement_visible(day, clock)
        ]
        if not visible_days:
            return frame.head(0)
        return non_null.filter(pl.col(date_col).is_in(visible_days))

    def query_raw_dividends(
        self,
        *,
        clock: QueryClock,
        start_date: date | None = None,
        end_date: date | None = None,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """
        Read raw ``corp_dividend_events`` rows (incl. stages) visible at ``clock``.

        Per ``local-208`` D3/D7: implemented rows use ``imp_ann_date`` as their
        knowledge date while stage rows (which carry no ``imp_ann_date``) use
        ``ann_date`` so human-facing inspection endpoints can display raw stage
        and duplicate rows without leaking future implementation dates.
        """
        validated_clock = _require_clock(clock)
        frame = self._cache.get_dataset("corp_dividend_events")
        if frame.is_empty():
            return frame
        if instrument_ids is not None and "instrument_id" in frame.columns:
            frame = _filter_instrument_ids(frame, instrument_ids)
            if frame.is_empty():
                return frame
        if "imp_ann_date" in frame.columns:
            know_expr = pl.coalesce(["imp_ann_date", "ann_date"])
        else:
            know_expr = pl.col("ann_date")
        with_know = frame.with_columns(know_expr.alias("_know_date")).filter(
            pl.col("_know_date").is_not_null()
        )
        if with_know.is_empty():
            return frame.head(0)
        unique_days = with_know.get_column("_know_date").unique().to_list()
        visible_days = [
            day
            for day in unique_days
            if isinstance(day, date)
            and self._is_announcement_visible(day, validated_clock)
        ]
        if not visible_days:
            return frame.head(0)
        visible = with_know.filter(pl.col("_know_date").is_in(visible_days))
        if start_date is not None:
            visible = visible.filter(pl.col("_know_date") >= start_date)
        if end_date is not None:
            visible = visible.filter(pl.col("_know_date") <= end_date)
        return visible.drop("_know_date")

    def _apply_index_daily_visibility(
        self,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        is_cn = pl.col("market").is_not_null() & (
            pl.col("market").cast(pl.String).str.to_uppercase().is_in(_CN_INDEX_MARKETS)
        )
        cn_rows = frame.filter(is_cn)
        global_rows = frame.filter(~is_cn)

        visible_global = (
            self._apply_next_pre_open_filter(global_rows, "trade_date", clock)
            if not global_rows.is_empty()
            else global_rows
        )
        visible_cn = (
            self._apply_post_close_filter(cn_rows, "trade_date", clock)
            if not cn_rows.is_empty()
            else cn_rows
        )
        if visible_global.is_empty():
            return visible_cn
        if visible_cn.is_empty():
            return visible_global
        return pl.concat([visible_cn, visible_global]).sort(
            ["trade_date", "index_code"]
        )

    @staticmethod
    def _apply_industry_half_open(
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        return frame.filter(
            (pl.col("effective_from") <= clock.as_of_date)
            & (
                pl.col("effective_to").is_null()
                | (pl.col("effective_to") > clock.as_of_date)
            )
        )

    def query_industry_history(
        self,
        *,
        clock: QueryClock,
        instrument_ids: Sequence[int] | None = None,
    ) -> pl.DataFrame:
        """
        Read all PIT-visible industry membership intervals known up to ``clock``.

        Preserves historical intervals with ``effective_to <= clock.as_of_date`` so
        multi-date panels can perform exact historical ``join_asof`` attribution,
        while excluding future switches (``effective_from > clock.as_of_date``) and
        masking future terminations (``effective_to > clock.as_of_date``) to null.
        """
        validated_clock = _require_clock(clock)
        frame = self._cache.get_dataset("ref_industry_membership_intervals")
        if frame.is_empty():
            return frame
        if instrument_ids is not None and "instrument_id" in frame.columns:
            frame = _filter_instrument_ids(frame, instrument_ids)
            if frame.is_empty():
                return frame
        as_of = validated_clock.as_of_date
        return frame.filter(
            pl.col("effective_from").is_not_null() & (pl.col("effective_from") <= as_of)
        ).with_columns(
            pl.when(
                pl.col("effective_to").is_not_null() & (pl.col("effective_to") > as_of)
            )
            .then(None)
            .otherwise(pl.col("effective_to"))
            .alias("effective_to")
        )

    def classify_holder_trade_stage(self, frame: pl.DataFrame) -> pl.DataFrame:
        """Classify ``corp_insider_trade_events`` rows into plan/plan_summary/actual."""
        return classify_holder_trade_stage(frame)

    def _apply_us_fred_alfred_visibility(
        self,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        if frame.is_empty():
            return frame
        eff_release = pl.max_horizontal(
            pl.col("obs_date").cast(pl.Date),
            pl.col("realtime_start").cast(pl.Date),
        ).alias("_eff_release")
        with_rel = frame.with_columns(eff_release).filter(
            pl.col("_eff_release").is_not_null()
        )
        if with_rel.is_empty():
            return frame.head(0)
        unique_days = with_rel.get_column("_eff_release").unique().to_list()
        visible_days = [
            day
            for day in unique_days
            if isinstance(day, date) and self._is_next_pre_open_visible(day, clock)
        ]
        if not visible_days:
            return frame.head(0)
        # Apply backward as-of latest-vintage deduplication uniformly across ALL
        # FRED series (both need_pit=True and need_pit=False, eliminating NFCI/IMF
        # multi-vintage duplicates). Null retractions stay until after dedup so
        # retracted values never resurrect, then are dropped.
        return (
            with_rel.filter(pl.col("_eff_release").is_in(visible_days))
            .drop("_eff_release")
            .sort(["indicator_code", "obs_date", "realtime_start"])
            .unique(subset=["indicator_code", "obs_date"], keep="last")
            .filter(pl.col("value").is_not_null())
            .sort(["indicator_code", "obs_date", "realtime_start"])
        )

    def _apply_standard_cn_macro_filter(
        self,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        unique_days = frame.get_column("available_date").unique().to_list()
        visible_days: list[date] = []
        for day in unique_days:
            if not isinstance(day, date):
                continue
            try:
                slot = self._slot_for_cn_macro_date(day)
            except LookupError:
                continue
            if slot <= clock:
                visible_days.append(day)
        if not visible_days:
            return frame.head(0)
        return frame.filter(pl.col("available_date").is_in(visible_days))

    def _apply_cn_macro_visibility(
        self,
        frame: pl.DataFrame,
        clock: QueryClock,
    ) -> pl.DataFrame:
        non_null = frame.filter(pl.col("available_date").is_not_null())
        if non_null.is_empty():
            return frame.head(0)
        # Rows published via official cn_schedule or exchange next-morning
        # margin totals (CN_MARGIN_BALANCE) follow PRE_OPEN(next_trading_day)
        # to eliminate intraday publication look-ahead (local-215 D2.3).
        is_next_pre_open = pl.lit(False)
        if "source" in non_null.columns:
            is_next_pre_open = is_next_pre_open | (
                pl.col("source") == "tushare:cn_schedule"
            )
        if "indicator_code" in non_null.columns:
            is_next_pre_open = is_next_pre_open | (
                pl.col("indicator_code") == "CN_MARGIN_BALANCE"
            )

        next_open_rows = non_null.filter(is_next_pre_open)
        standard_rows = non_null.filter(~is_next_pre_open)
        parts = [
            part
            for part in (
                self._apply_next_pre_open_filter(
                    next_open_rows, "available_date", clock
                )
                if not next_open_rows.is_empty()
                else next_open_rows,
                self._apply_standard_cn_macro_filter(standard_rows, clock)
                if not standard_rows.is_empty()
                else standard_rows,
            )
            if not part.is_empty()
        ]
        if not parts:
            return frame.head(0)
        return (
            parts[0]
            if len(parts) == 1
            else pl.concat(parts).sort(["indicator_code", "obs_date"])
        )
