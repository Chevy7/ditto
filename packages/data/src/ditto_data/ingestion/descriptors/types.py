"""Declarative 39-table ``DatasetIngestionDescriptor`` contracts and registry."""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Final, TypeVar

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.guards import FuyaoEmergencyFallbackGuard
from ditto_data.lake.layout import (
    LAKE_DATASET_SPECS,
    CriticalityTier,
    WaveName,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.store import ReferenceStore
from ditto_data.sources.protocols import SourceRegistryPort
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "AUXILIARY_PERMISSION_DATASETS",
    "CROSS_MARKET_WAVE_LOOKBACK_DAYS",
    "BootstrapRuntimeContext",
    "DatasetAvailabilityPredicate",
    "DatasetBootstrapHandler",
    "DatasetDescriptorRegistry",
    "DatasetIngestHandler",
    "DatasetIngestionDescriptor",
    "DatasetQuarterlyBootstrapHandler",
    "IngestionRuntimeContext",
    "WaveFetchBatch",
    "clamped_dataset_range",
    "make_descriptor",
]

_TSource = TypeVar("_TSource")

AUXILIARY_PERMISSION_DATASETS: Final[frozenset[str]] = frozenset(
    key
    for key, spec in LAKE_DATASET_SPECS.items()
    if spec.auxiliary_permission_degradable
)

# Keep Wave 4 cross-market re-reads inside LakePartitionWriter's 3-trading-day
# unsealed window while capping end_date at target_date - 1d so unclosed
# intraday bars at 08:45 CST are never ingested prematurely.
CROSS_MARKET_WAVE_LOOKBACK_DAYS: Final[int] = 3
_WEEKDAY_SATURDAY: Final[int] = 5


@dataclass(frozen=True, slots=True)
class WaveFetchBatch:
    """Data-layer batch returned by one Data Lake v2 wave fetch handler."""

    frame: pl.DataFrame
    partition_key: str
    source: str = "tushare"
    degraded_reason: str | None = None
    optional_skip: bool = False
    replace_window: tuple[str, date, date] | None = None
    merge_existing: bool = True
    coalesce_columns: tuple[str, ...] | None = None


@dataclass(frozen=True, slots=True)
class IngestionRuntimeContext:
    """
    Execution context supplied to declarative dataset ingestion descriptors.

    Encapsulates storage handles, upstream source registry resolution, Tushare
    wave-client borrowing, and calendar helpers behind one cohesive interface.
    """

    reference_store: ReferenceReaderPort | None
    catalog_store: LakeCatalogStore | None
    source_settings: DataSourceSettings | None
    source_registry: SourceRegistryPort
    lake_reader: LakePartitionReader | None
    fallback_guard: FuyaoEmergencyFallbackGuard | None
    eltdx_emergency_adapter: object | None
    run_tushare_batch: Callable[..., WaveFetchBatch]
    borrow_tushare_client: Callable[
        [DataSourceSettings], AbstractContextManager[TushareClient]
    ]
    field_omission_context: Callable[..., AbstractContextManager[None]]
    dataset_tier_context: Callable[[str], AbstractContextManager[None]]
    today_fn: Callable[[], date]
    fred_wave_cache: dict[date, tuple[pl.DataFrame, pl.DataFrame]] = field(
        default_factory=dict
    )

    @property
    def has_tushare(self) -> bool:
        """Return whether a non-empty Tushare token is configured."""
        return bool(
            self.source_settings is not None and self.source_settings.tushare_token
        )

    def require_tushare_settings(self) -> DataSourceSettings:
        """Return configured ``DataSourceSettings`` with a Tushare token."""
        if self.source_settings is None or not self.source_settings.tushare_token:
            msg = "Tushare token is not configured in DataSourceSettings"
            raise ValueError(msg)
        return self.source_settings

    def require_reference_store(self) -> ReferenceReaderPort:
        """Return non-null ``ReferenceReaderPort`` or fail closed."""
        if self.reference_store is None:
            msg = "ReferenceReaderPort is required for this ingestion descriptor"
            raise ValueError(msg)
        return self.reference_store

    def run_tushare(
        self,
        dataset_key: str,
        fn: Callable[[TushareClient], pl.DataFrame],
        *,
        partition_key: str,
        source: str = "tushare",
        trade_date: date | None = None,
    ) -> WaveFetchBatch:
        """Execute one Tushare fetch under tier/field-omission/permission guards."""
        return self.run_tushare_batch(
            ts_settings=self.require_tushare_settings(),
            dataset_key=dataset_key,
            fn=fn,
            partition_key=partition_key,
            source=source,
            catalog_store=self.catalog_store,
            trade_date=trade_date,
        )

    def try_source(self, name: str, protocol: type[_TSource]) -> _TSource | None:
        """Resolve an optional upstream client from ``source_registry``."""
        return self.source_registry.try_get(name, protocol)

    def is_cn_open_day(self, target_date: date) -> bool:
        """Return whether ``target_date`` is an open A-share trading session."""
        ref = self.reference_store
        if ref is None:
            return target_date.weekday() < _WEEKDAY_SATURDAY
        try:
            return ref.is_trading_day(target_date)
        except LookupError:
            return target_date.weekday() < _WEEKDAY_SATURDAY

    def prev_or_same_open_date(self, target_date: date) -> date:
        """Clamp non-trading target dates (e.g. Saturday weekly) to last open day."""
        ref = self.reference_store
        if ref is None:
            return target_date
        open_days = ref.list_trading_days(target_date - timedelta(days=20), target_date)
        return open_days[-1] if open_days else target_date

    def previous_sessions(self, day: date, count: int) -> tuple[date, ...]:
        """Return the ``count`` open sessions strictly before ``day``."""
        ref = self.require_reference_store()
        previous = ref.prev_trading_day(day)
        return tuple(
            ref.list_trading_days(
                ref.offset_trading_days(previous, 1 - count), previous
            )
        )

    def recent_sessions_inclusive(self, day: date, count: int) -> tuple[date, ...]:
        """Return up to ``count`` open sessions ending on last open day <= ``day``."""
        ref = self.require_reference_store()
        anchor = self.prev_or_same_open_date(day)
        try:
            start_day = ref.offset_trading_days(anchor, 1 - count)
            days = tuple(ref.list_trading_days(start_day, anchor))
            if days:
                return days
        except LookupError:
            pass
        return (anchor,)

    def load_open_interval_ids(self, dataset_key: str, *, flag_col: str) -> set[int]:
        """Load active open-ended SCD2 interval ``instrument_id``s from disk."""
        reader = self.lake_reader
        if reader is None or "all" not in reader.list_partitions(dataset_key):
            return set()
        frame = reader.read_partition(dataset_key, "all")
        if frame.is_empty() or not {"instrument_id", "effective_to", flag_col}.issubset(
            frame.columns
        ):
            return set()
        active = frame.filter(
            (pl.col("effective_to") == date(9999, 12, 31))
            & pl.col(flag_col).fill_null(False)
        )
        return {
            int(v) for v in active.get_column("instrument_id").drop_nulls().to_list()
        }

    def field_omission_guard(
        self, dataset_key: str, trade_date: date | None = None
    ) -> AbstractContextManager[None]:
        """Return field-omission DQ observation context for ``dataset_key``."""
        if self.catalog_store is None:
            return nullcontext()
        return self.field_omission_context(
            self.catalog_store, dataset_key=dataset_key, trade_date=trade_date
        )


def clamped_dataset_range(
    dataset_key: str, start: date, end: date
) -> tuple[date, date] | None:
    """Clamp ``[start, end]`` to ``LAKE_DATASET_SPECS[dataset_key].available_from``."""
    avail = LAKE_DATASET_SPECS[dataset_key].available_from
    eff_start = max(start, avail) if avail is not None else start
    return None if eff_start > end else (eff_start, end)


@dataclass(slots=True)
class BootstrapRuntimeContext:
    """
    Shared state and source-resolution context for one full lake bootstrap run.

    Coordinates cross-dataset in-memory accumulators (index spot -> basis,
    CN futures -> basis, financial raw -> TTM, multi-year cross-market slicing,
    and FRED macro/rate split) without scattering closure state across modules.
    """

    reference_store: ReferenceStore
    catalog_store: LakeCatalogStore
    source_settings: DataSourceSettings
    source_registry: SourceRegistryPort
    start_year: int
    end_year: int
    lake_reader: LakePartitionReader | None
    run_tushare: Callable[[Callable[[TushareClient], pl.DataFrame], str], pl.DataFrame]
    borrow_tushare_client: Callable[
        [DataSourceSettings], AbstractContextManager[TushareClient]
    ]
    make_tushare_client: Callable[
        [DataSourceSettings], AbstractContextManager[TushareClient]
    ]
    field_omission_context: Callable[..., AbstractContextManager[None]]
    dataset_tier_context: Callable[[str], AbstractContextManager[None]]
    today_fn: Callable[[], date]

    full_start: date = field(init=False)
    full_end: date = field(init=False)
    expected_years: tuple[int, ...] = field(init=False)
    acc_index_by_year: dict[int, pl.DataFrame] = field(default_factory=dict, init=False)
    fetched_index_years: set[int] = field(default_factory=set, init=False)
    acc_fut_cn_by_year: dict[int, pl.DataFrame] = field(
        default_factory=dict, init=False
    )
    acc_fin_raw_by_year: dict[int, pl.DataFrame] = field(
        default_factory=dict, init=False
    )
    acc_fina_ind_by_year: dict[int, pl.DataFrame] = field(
        default_factory=dict, init=False
    )
    fetched_fin_years: set[int] = field(default_factory=set, init=False)
    _slice_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    _full_range_cache: dict[str, pl.DataFrame] = field(default_factory=dict, init=False)
    _fred_split_cache: tuple[pl.DataFrame, pl.DataFrame] | None = field(
        default=None, init=False
    )

    def __post_init__(self) -> None:
        """Compute bounded full date range and expected year sequence."""
        self.full_start = date(self.start_year, 1, 1)
        self.full_end = min(date(self.end_year, 12, 31), self.today_fn())
        self.expected_years = tuple(range(self.start_year, self.end_year + 1))

    def resolve_reader(self) -> LakePartitionReader | None:
        """Return explicit ``lake_reader`` or probe conventional lake directories."""
        if self.lake_reader is not None:
            return self.lake_reader
        root = self.catalog_store.state_root
        for candidate in (
            root / "lake",
            root.parent / "lake",
            root.parent / "data" / "lake",
        ):
            if candidate.is_dir():
                return LakePartitionReader(lake_root=candidate)
        return None

    def year_bounds(self, year: int) -> tuple[date, date]:
        """Clamp calendar ``year`` into ``[full_start, full_end]``."""
        return (
            max(self.full_start, date(year, 1, 1)),
            min(self.full_end, date(year, 12, 31)),
        )

    def open_days(self, year: int, *, dataset_key: str | None = None) -> list[date]:
        """Return open A-share trading days in ``year`` after ``available_from``."""
        y_start = date(year, 1, 1)
        y_end = min(date(year, 12, 31), self.today_fn())
        if dataset_key is not None:
            avail = LAKE_DATASET_SPECS[dataset_key].available_from
            if avail is not None:
                y_start = max(y_start, avail)
        return (
            self.reference_store.list_trading_days(y_start, y_end)
            if y_start <= y_end
            else []
        )

    def get_yearly_slice(
        self,
        dataset_key: str,
        year: int,
        fetch_all: Callable[[], pl.DataFrame],
    ) -> pl.DataFrame:
        """Fetch a multi-year cross-market dataset once and slice yearly partitions."""
        y_start, y_end = self.year_bounds(year)
        if clamped_dataset_range(dataset_key, y_start, y_end) is None:
            return empty_lake_frame(dataset_key)
        with self._slice_lock:
            cached = self._full_range_cache.get(dataset_key)
        if cached is None:
            fetched = fetch_all()
            with self._slice_lock:
                self._full_range_cache[dataset_key] = fetched
                cached = fetched
        if cached.is_empty():
            return empty_lake_frame(dataset_key)
        sliced = cached.filter(pl.col("trade_date").dt.year() == year)
        return sliced if not sliced.is_empty() else empty_lake_frame(dataset_key)

    def get_fred_split(
        self,
        fetch_split: Callable[[], tuple[pl.DataFrame, pl.DataFrame]],
    ) -> tuple[pl.DataFrame, pl.DataFrame]:
        """Fetch and cache the paired ``(macro_us, rate_us)`` bootstrap frames once."""
        with self._slice_lock:
            if self._fred_split_cache is not None:
                return self._fred_split_cache
        result = fetch_split()
        with self._slice_lock:
            self._fred_split_cache = result
            return result


type DatasetIngestHandler = Callable[[IngestionRuntimeContext, date], WaveFetchBatch]
type DatasetBootstrapHandler = Callable[[BootstrapRuntimeContext, int], pl.DataFrame]
type DatasetQuarterlyBootstrapHandler = Callable[
    [BootstrapRuntimeContext, int, int], pl.DataFrame
]
type DatasetAvailabilityPredicate = Callable[[IngestionRuntimeContext], bool]


def _default_is_available(
    required_sources: tuple[str, ...], ctx: IngestionRuntimeContext
) -> bool:
    return not ("tushare" in required_sources and not ctx.has_tushare)


@dataclass(frozen=True, slots=True)
class DatasetIngestionDescriptor:
    """
    Declarative ingestion specification for one canonical Data Lake v2 table.

    Adding a 40th dataset requires only registering one descriptor in its
    owning domain module—zero branches in the generic wave or bootstrap engine.
    """

    dataset_key: str
    wave: WaveName
    criticality: CriticalityTier
    hard_dependencies: tuple[str, ...]
    required_sources: tuple[str, ...]
    extract_and_shape: DatasetIngestHandler
    wave_overrides: Mapping[WaveName, DatasetIngestHandler] = field(
        default_factory=dict
    )
    wave_override_predicates: Mapping[WaveName, DatasetAvailabilityPredicate] = field(
        default_factory=dict
    )
    bootstrap_handler: DatasetBootstrapHandler | None = None
    quarterly_bootstrap_handler: DatasetQuarterlyBootstrapHandler | None = None
    availability_predicate: DatasetAvailabilityPredicate | None = None

    def is_available_for_wave(self, ctx: IngestionRuntimeContext) -> bool:
        """Return whether this dataset can produce a wave handler under ``ctx``."""
        if self.availability_predicate is not None:
            return self.availability_predicate(ctx)
        return _default_is_available(self.required_sources, ctx)

    def is_override_available(
        self, wave: WaveName, ctx: IngestionRuntimeContext
    ) -> bool:
        """Return whether ``wave_overrides[wave]`` should activate under ``ctx``."""
        if wave not in self.wave_overrides:
            return False
        pred = self.wave_override_predicates.get(wave)
        if pred is not None:
            return pred(ctx)
        return self.is_available_for_wave(ctx)


def make_descriptor(
    dataset_key: str,
    *,
    required_sources: tuple[str, ...],
    extract_and_shape: DatasetIngestHandler,
    wave_overrides: Mapping[WaveName, DatasetIngestHandler] | None = None,
    wave_override_predicates: Mapping[WaveName, DatasetAvailabilityPredicate]
    | None = None,
    bootstrap_handler: DatasetBootstrapHandler | None = None,
    quarterly_bootstrap_handler: DatasetQuarterlyBootstrapHandler | None = None,
    availability_predicate: DatasetAvailabilityPredicate | None = None,
) -> DatasetIngestionDescriptor:
    """
    Build one ``DatasetIngestionDescriptor`` anchored to ``LAKE_DATASET_SPECS``.

    Derives ``wave``, ``criticality``, and ``hard_dependencies`` directly from
    the authoritative ``LakeDatasetSpec`` to eliminate metadata drift.
    """
    spec = LAKE_DATASET_SPECS[dataset_key]
    return DatasetIngestionDescriptor(
        dataset_key=dataset_key,
        wave=spec.wave,
        criticality=spec.criticality_tier,
        hard_dependencies=spec.hard_dependencies,
        required_sources=required_sources,
        extract_and_shape=extract_and_shape,
        wave_overrides=dict(wave_overrides or {}),
        wave_override_predicates=dict(wave_override_predicates or {}),
        bootstrap_handler=bootstrap_handler,
        quarterly_bootstrap_handler=quarterly_bootstrap_handler,
        availability_predicate=availability_predicate,
    )


class DatasetDescriptorRegistry:
    """
    Immutable declarative registry covering all 39 canonical Data Lake v2 tables.

    Validates 1:1 parity with ``LAKE_DATASET_SPECS`` at construction time and
    materializes wave handlers, wave overrides, and bootstrap dispatchers
    without any dataset-key branching in the orchestration engine.
    """

    def __init__(
        self,
        descriptors: Sequence[DatasetIngestionDescriptor],
        *,
        require_complete: bool = True,
    ) -> None:
        by_key: dict[str, DatasetIngestionDescriptor] = {}
        for desc in descriptors:
            if desc.dataset_key in by_key:
                msg = f"Duplicate DatasetIngestionDescriptor for {desc.dataset_key!r}"
                raise ValueError(msg)
            spec = LAKE_DATASET_SPECS.get(desc.dataset_key)
            if spec is None:
                msg = f"Unknown lake dataset_key in descriptor: {desc.dataset_key!r}"
                raise ValueError(msg)
            if (
                desc.wave != spec.wave
                or desc.criticality != spec.criticality_tier
                or desc.hard_dependencies != spec.hard_dependencies
            ):
                msg = (
                    f"Descriptor metadata mismatch for {desc.dataset_key!r} "
                    "against LAKE_DATASET_SPECS"
                )
                raise ValueError(msg)
            by_key[desc.dataset_key] = desc
        if require_complete:
            missing = sorted(set(LAKE_DATASET_SPECS) - set(by_key))
            if missing:
                msg = f"Incomplete DatasetDescriptorRegistry; missing: {missing}"
                raise ValueError(msg)
        self._by_key = by_key

    def get(self, dataset_key: str) -> DatasetIngestionDescriptor:
        """Resolve descriptor for ``dataset_key`` or raise ``KeyError``."""
        return self._by_key[dataset_key]

    def all_descriptors(self) -> tuple[DatasetIngestionDescriptor, ...]:
        """Return all registered descriptors in registration order."""
        return tuple(self._by_key.values())

    def dataset_keys(self) -> tuple[str, ...]:
        """Return all registered dataset keys."""
        return tuple(self._by_key.keys())

    def build_wave_handlers(
        self, ctx: IngestionRuntimeContext
    ) -> dict[str, Callable[[date], WaveFetchBatch]]:
        """Materialize default daily/wave fetch handlers for all available datasets."""
        handlers: dict[str, Callable[[date], WaveFetchBatch]] = {}
        for key, desc in self._by_key.items():
            if not desc.is_available_for_wave(ctx):
                continue
            handler = desc.extract_and_shape
            handlers[key] = lambda d, _fn=handler: _fn(ctx, d)
        return handlers

    def build_wave_override_handlers(
        self, wave: WaveName, ctx: IngestionRuntimeContext
    ) -> dict[str, Callable[[date], WaveFetchBatch]]:
        """Materialize wave-specific override handlers (wave3/wave4/weekly/monthly)."""
        handlers: dict[str, Callable[[date], WaveFetchBatch]] = {}
        for key, desc in self._by_key.items():
            if not desc.is_override_available(wave, ctx):
                continue
            override_fn = desc.wave_overrides[wave]
            handlers[key] = lambda d, _fn=override_fn: _fn(ctx, d)
        return handlers

    def build_bootstrap_dispatch(
        self, ctx: BootstrapRuntimeContext
    ) -> dict[str, Callable[[int], pl.DataFrame]]:
        """Materialize yearly bootstrap handlers for every dataset with a handler."""
        dispatch: dict[str, Callable[[int], pl.DataFrame]] = {}
        for key, desc in self._by_key.items():
            if desc.bootstrap_handler is None:
                continue
            bs_fn = desc.bootstrap_handler
            dispatch[key] = lambda y, _fn=bs_fn: _fn(ctx, y)
        return dispatch

    def build_quarterly_bootstrap_fetcher(
        self,
        ctx: BootstrapRuntimeContext,
        fallback_yearly: Callable[[str, int], pl.DataFrame],
    ) -> Callable[[str, int, int], pl.DataFrame]:
        """Materialize quarterly bootstrap dispatcher falling back to yearly fetches."""
        quarterly_map = {
            key: desc.quarterly_bootstrap_handler
            for key, desc in self._by_key.items()
            if desc.quarterly_bootstrap_handler is not None
        }

        def _fetch_quarter(dataset_key: str, year: int, quarter: int) -> pl.DataFrame:
            q_handler = quarterly_map.get(dataset_key)
            if q_handler is not None:
                return q_handler(ctx, year, quarter)
            return fallback_yearly(dataset_key, year)

        return _fetch_quarter
