"""Data Lake v2 runtime facade over declarative descriptors and SourceRegistry."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Final, Literal, TypeVar
from zoneinfo import ZoneInfo

import polars as pl
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_platform.foundation import failure_detail

from ditto_data.catalog.lake_catalog_store import DQAnomalyInput, LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.bootstrap import BootstrapSources
from ditto_data.ingestion.descriptors import (
    AUXILIARY_PERMISSION_DATASETS,
    DEFAULT_DESCRIPTOR_REGISTRY,
    BootstrapRuntimeContext,
    DatasetDescriptorRegistry,
    IngestionRuntimeContext,
    WaveFetchBatch,
    clamped_dataset_range,
)
from ditto_data.ingestion.descriptors.equities import (
    fetch_c0_bars_eltdx_emergency as _fetch_c0_eltdx,
)
from ditto_data.ingestion.descriptors.rates_macro import ingest_cn_rate_day
from ditto_data.ingestion.fetchers.convertible_bonds import sync_cb_basic_and_profiles
from ditto_data.ingestion.fetchers.equities import build_equity_adj_refetcher
from ditto_data.ingestion.fetchers.etfs import build_etf_adj_refetcher
from ditto_data.ingestion.guards import (
    FuyaoEmergencyFallbackGuard,
    validate_explicit_data_roots,
)
from ditto_data.lake.cache import LakeHotCache
from ditto_data.lake.layout import LAKE_DATASET_SPECS, WaveName
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.lake.writer import DEFAULT_WAVE_LOCK_TIMEOUT, LakePartitionWriter
from ditto_data.quality.dual_source_audit import AdjResidualAuditReport
from ditto_data.quality.eltdx_market_sample_audit import MarketSampleAuditReport
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.master_refresh import (
    build_weekly_dividend_reconciler,
    fetch_bootstrap_instruments,
    parse_trading_calendar,
    sync_bse_code_aliases,
)
from ditto_data.services.master_refresh import (
    build_weekly_dual_source_auditor as _build_weekly_dual_source_auditor,
)
from ditto_data.services.master_refresh import (
    refresh_instrument_master_and_aliases as _refresh_master_and_aliases,
)
from ditto_data.services.master_refresh import (
    refresh_trading_calendar as _refresh_trading_calendar,
)
from ditto_data.sources.protocols import (
    CnBondYieldProviderPort,
    FredMacroSyncPort,
    SourceId,
    SourceRegistryPort,
)
from ditto_data.sources.registry import SourceRegistry
from ditto_data.sources.tushare import (
    probe_tushare_points as _source_probe_tushare_points,
)
from ditto_data.sources.tushare.client import (
    TushareClient,
    observe_tushare_field_omissions,
)
from ditto_data.sources.tushare.proxy_probe import (
    ProxyProbeReport,
    TushareProxyProbe,
    is_permission_denied_error,
)
from ditto_data.sources.tushare.transport.aimd_limiter import (
    TushareTransportTelemetrySnapshot,
    get_tushare_transport_telemetry,
    register_circuit_open_listener,
    tushare_criticality_tier,
)

__all__ = [
    "AUXILIARY_PERMISSION_DATASETS",
    "CANONICAL_BOOTSTRAP_DATASETS",
    "LakeBootstrapFetchers",
    "LakeRuntimeBundle",
    "TushareTransportTelemetrySnapshot",
    "WaveFetchBatch",
    "build_equity_adj_refetcher_for_settings",
    "build_etf_adj_refetcher_for_settings",
    "build_lake_bootstrap_fetchers",
    "build_lake_monthly_handlers",
    "build_lake_runtime",
    "build_lake_wave3_handlers",
    "build_lake_wave4_handlers",
    "build_lake_wave_handlers",
    "build_lake_weekly_handlers",
    "build_weekly_dividend_reconciler",
    "build_weekly_dual_source_auditor",
    "fetch_c0_bars_eltdx_emergency",
    "get_upstream_transport_telemetry",
    "probe_tushare_points",
    "refresh_instrument_master_and_aliases",
    "refresh_trading_calendar",
    "register_upstream_circuit_open_listener",
    "run_readonly_proxy_probe",
    "shared_tushare_wave_client",
    "sync_bse_code_aliases",
]

_SHANGHAI_TZ: Final = ZoneInfo("Asia/Shanghai")
_TSource = TypeVar("_TSource")

CANONICAL_BOOTSTRAP_DATASETS: Final[tuple[str, ...]] = (
    DEFAULT_DESCRIPTOR_REGISTRY.bootstrap_dataset_keys(
        enabled_optional_sources=(SourceId.FRED,)
    )
)

_wave_shared_tushare_client: ContextVar[TushareClient | None] = ContextVar(
    "ditto_wave_shared_tushare_client", default=None
)


def _today() -> date:
    """Business ``today`` on the Shanghai wall clock, not the host timezone."""
    return datetime.now(_SHANGHAI_TZ).date()


def _clamped_bootstrap_range(
    dataset_key: str, start: date, end: date
) -> tuple[date, date] | None:
    return clamped_dataset_range(dataset_key, start, end)


class _OverrideSourceRegistry:
    """Non-mutating overlay placing explicit overrides ahead of a base registry."""

    def __init__(
        self,
        base: SourceRegistryPort,
        overrides: Mapping[tuple[str, type[Any]], Any],
    ) -> None:
        self._base = base
        self._overrides = dict(overrides)

    def try_get(self, name: str, protocol: type[_TSource]) -> _TSource | None:
        key = (str(name), protocol)
        if key in self._overrides:
            return self._overrides[key]
        return self._base.try_get(name, protocol)

    def get(self, name: str, protocol: type[_TSource]) -> _TSource:
        resolved = self.try_get(name, protocol)
        if resolved is None:
            return self._base.get(name, protocol)
        return resolved

    def has(self, name: str, protocol: type[object]) -> bool:
        return (str(name), protocol) in self._overrides or self._base.has(
            name, protocol
        )

    def registered_sources(self) -> tuple[str, ...]:
        base_fn = getattr(self._base, "registered_sources", None)
        base_names: tuple[str, ...] = tuple(base_fn()) if callable(base_fn) else ()
        override_names = [name for name, _ in self._overrides]
        return tuple(sorted(set(base_names) | set(override_names)))

    def get_all(self, protocol: type[_TSource]) -> list[_TSource]:
        overridden_names = {
            name for name, proto in self._overrides if proto is protocol
        }
        results: list[_TSource] = [
            val for (_n, proto), val in self._overrides.items() if proto is protocol
        ]
        seen = {id(item) for item in results}
        base_names_fn = getattr(self._base, "registered_sources", None)
        if callable(base_names_fn):
            for name in base_names_fn():
                if name in overridden_names:
                    continue
                item = self._base.try_get(name, protocol)
                if item is not None and id(item) not in seen:
                    results.append(item)
                    seen.add(id(item))
            return results
        if not overridden_names:
            for item in self._base.get_all(protocol):
                if id(item) not in seen:
                    results.append(item)
                    seen.add(id(item))
        return results

    def close(self) -> None:
        self._base.close()


@dataclass(frozen=True, slots=True)
class LakeRuntimeBundle:
    """Assembled Tier 1 Parquet + Tier 2 SQLite runtime handles for explicit roots."""

    data_root: Path
    state_root: Path
    lake_root: Path
    reference_store: ReferenceStore
    catalog_store: LakeCatalogStore
    partition_reader: LakePartitionReader
    hot_cache: LakeHotCache
    partition_writer: LakePartitionWriter
    query_service: LakeQueryService
    fallback_guard: FuyaoEmergencyFallbackGuard
    cn_bond_provider: CnBondYieldProviderPort | None = None


def build_lake_runtime(
    *,
    data_root: Path,
    state_root: Path,
    lock_timeout: float = DEFAULT_WAVE_LOCK_TIMEOUT,
    cn_bond_provider: CnBondYieldProviderPort | None = None,
) -> LakeRuntimeBundle:
    """Build Data Lake v2 storage and control services for explicit absolute roots."""
    validated_data, validated_state = validate_explicit_data_roots(
        data_root=data_root,
        state_root=state_root,
    )
    lake_root = validated_data / "lake"
    reference_store = ReferenceStore(validated_state)
    catalog_store = LakeCatalogStore(validated_state)
    reader = LakePartitionReader(lake_root=lake_root)
    cache = LakeHotCache(reader=reader, catalog_store=catalog_store)
    writer = LakePartitionWriter(
        lake_root=lake_root,
        catalog_store=catalog_store,
        reference_store=reference_store,
        lock_timeout=lock_timeout,
    )
    query_svc = LakeQueryService(cache=cache, reference_store=reference_store)
    fallback = FuyaoEmergencyFallbackGuard(state_root=validated_state / "runtime")
    return LakeRuntimeBundle(
        data_root=validated_data,
        state_root=validated_state,
        lake_root=lake_root,
        reference_store=reference_store,
        catalog_store=catalog_store,
        partition_reader=reader,
        hot_cache=cache,
        partition_writer=writer,
        query_service=query_svc,
        fallback_guard=fallback,
        cn_bond_provider=cn_bond_provider,
    )


def register_upstream_circuit_open_listener(listener: Callable[[str], None]) -> None:
    """Register callback notified when the shared upstream circuit breaker opens."""
    register_circuit_open_listener(listener)


def get_upstream_transport_telemetry() -> TushareTransportTelemetrySnapshot:
    """Return live process-wide AIMD concurrency and circuit breaker telemetry."""
    return get_tushare_transport_telemetry()


def _make_tushare_client(ts_settings: DataSourceSettings) -> TushareClient:
    params = inspect.signature(TushareClient).parameters
    if "share_limiter" in params:
        return TushareClient(
            settings=ts_settings,
            token=ts_settings.tushare_token,
            share_limiter=True,
        )
    return TushareClient(settings=ts_settings, token=ts_settings.tushare_token)


@contextmanager
def shared_tushare_wave_client(
    ts_settings: DataSourceSettings | None,
) -> Generator[TushareClient | None]:
    """Share ONE ``TushareClient`` (HTTP pool + limiter) across a single wave run."""
    if ts_settings is None or not ts_settings.tushare_token:
        yield None
        return
    existing = _wave_shared_tushare_client.get()
    if existing is not None:
        yield existing
        return
    with _make_tushare_client(ts_settings) as client:
        token = _wave_shared_tushare_client.set(client)
        try:
            yield client
        finally:
            _wave_shared_tushare_client.reset(token)


@contextmanager
def _borrow_tushare_client(
    ts_settings: DataSourceSettings,
) -> Generator[TushareClient]:
    shared = _wave_shared_tushare_client.get()
    if shared is not None:
        yield shared
        return
    with _make_tushare_client(ts_settings) as client:
        yield client


def _field_omission_context(
    catalog_store: LakeCatalogStore | None,
    *,
    dataset_key: str,
    trade_date: date | None = None,
) -> AbstractContextManager[None]:
    if catalog_store is None:
        return nullcontext()

    def _on_omitted(api_name: str, missing_fields: tuple[str, ...]) -> None:
        catalog_store.record_dq_anomaly(
            DQAnomalyInput(
                dataset_key=dataset_key,
                trade_date=trade_date,
                severity="L3_DEGRADE_WITH_BADGE",
                rule_code="UPSTREAM_FIELD_OMITTED",
                reason=(
                    f"{api_name} omitted requested fields: {', '.join(missing_fields)}"
                ),
                disposition="open",
            )
        )

    return observe_tushare_field_omissions(_on_omitted)


def _dataset_tier_context(dataset_key: str) -> AbstractContextManager[None]:
    spec = LAKE_DATASET_SPECS.get(dataset_key)
    if spec is None:
        return nullcontext()
    return tushare_criticality_tier(spec.criticality_tier)


def _run_tushare_wave_batch(
    *,
    ts_settings: DataSourceSettings,
    dataset_key: str,
    fn: Callable[[TushareClient], pl.DataFrame],
    partition_key: str,
    source: str = SourceId.TUSHARE,
    catalog_store: LakeCatalogStore | None = None,
    trade_date: date | None = None,
) -> WaveFetchBatch:
    try:
        with (
            _dataset_tier_context(dataset_key),
            _field_omission_context(
                catalog_store, dataset_key=dataset_key, trade_date=trade_date
            ),
            _borrow_tushare_client(ts_settings) as client,
        ):
            frame = fn(client)
    except Exception as exc:
        if dataset_key in AUXILIARY_PERMISSION_DATASETS and is_permission_denied_error(
            exc
        ):
            return WaveFetchBatch(
                frame=empty_lake_frame(dataset_key),
                partition_key=partition_key,
                source=source,
                degraded_reason=f"tushare_permission_denied: {failure_detail(exc)}",
                optional_skip=True,
            )
        raise
    return WaveFetchBatch(frame=frame, partition_key=partition_key, source=source)


class _SettingsBoundRefetcher:
    """Lazy settings-bound refetcher supporting single-symbol and batch calls."""

    def __init__(
        self,
        ts_settings: DataSourceSettings,
        builder: Callable[[TushareClient], Callable[[str], pl.DataFrame]],
    ) -> None:
        self._ts_settings = ts_settings
        self._builder = builder

    def __call__(self, ticker: str) -> pl.DataFrame:
        with _borrow_tushare_client(self._ts_settings) as client:
            return self._builder(client)(ticker)

    def refetch_batch(self, ts_codes: Sequence[str]) -> dict[str, pl.DataFrame]:
        with _borrow_tushare_client(self._ts_settings) as client:
            refetcher = self._builder(client)
            batch_fn = getattr(refetcher, "refetch_batch", None)
            if callable(batch_fn):
                res = batch_fn(ts_codes)
                if isinstance(res, Mapping):
                    return {
                        str(k): v for k, v in res.items() if isinstance(v, pl.DataFrame)
                    }
            return {code: refetcher(code) for code in dict.fromkeys(ts_codes)}


def build_equity_adj_refetcher_for_settings(
    source_settings: DataSourceSettings | None,
) -> Callable[[str], pl.DataFrame] | None:
    """Build a lazy multi-lane ``adj_factor`` refetcher for DQ gate."""
    if source_settings is None or not source_settings.tushare_token:
        return None
    return _SettingsBoundRefetcher(source_settings, build_equity_adj_refetcher)


def build_etf_adj_refetcher_for_settings(
    source_settings: DataSourceSettings | None,
) -> Callable[[str], pl.DataFrame] | None:
    """Build a lazy multi-lane ``fund_adj`` refetcher for DQ gate."""
    if source_settings is None or not source_settings.tushare_token:
        return None
    return _SettingsBoundRefetcher(source_settings, build_etf_adj_refetcher)


def fetch_c0_bars_eltdx_emergency(
    *,
    dataset_key: Literal["eq_bar_daily", "etf_bar_daily", "idx_bar_daily"],
    eltdx_adapter: object,
    reference_store: ReferenceReaderPort,
    target_date: date,
    fallback_guard: FuyaoEmergencyFallbackGuard | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> WaveFetchBatch:
    """Emergency C0 OHLCV fetch via local eltdx direct quote servers + cached adj."""
    return _fetch_c0_eltdx(
        dataset_key=dataset_key,
        eltdx_adapter=eltdx_adapter,
        reference_store=reference_store,
        target_date=target_date,
        fallback_guard=fallback_guard,
        lake_reader=lake_reader,
        today=_today(),
    )


def _resolve_runtime_registry(
    source_registry: SourceRegistryPort | None,
    *,
    cn_bond_provider: CnBondYieldProviderPort | None = None,
) -> SourceRegistryPort:
    base: SourceRegistryPort = (
        source_registry if source_registry is not None else SourceRegistry()
    )
    if cn_bond_provider is None:
        return base
    return _OverrideSourceRegistry(
        base,
        {(str(SourceId.CN_BOND), CnBondYieldProviderPort): cn_bond_provider},
    )


def _make_ingestion_context(
    *,
    reference_store: ReferenceReaderPort | None,
    catalog_store: LakeCatalogStore | None,
    source_settings: DataSourceSettings | None,
    source_registry: SourceRegistryPort | None,
    cn_bond_provider: CnBondYieldProviderPort | None = None,
    lake_reader: LakePartitionReader | None = None,
    fallback_guard: FuyaoEmergencyFallbackGuard | None = None,
    eltdx_emergency_adapter: object | None = None,
) -> IngestionRuntimeContext:
    resolved_registry = _resolve_runtime_registry(
        source_registry, cn_bond_provider=cn_bond_provider
    )
    return IngestionRuntimeContext(
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        source_registry=resolved_registry,
        lake_reader=lake_reader,
        fallback_guard=fallback_guard,
        eltdx_emergency_adapter=eltdx_emergency_adapter,
        run_tushare_batch=_run_tushare_wave_batch,
        borrow_tushare_client=_borrow_tushare_client,
        field_omission_context=_field_omission_context,
        dataset_tier_context=_dataset_tier_context,
        today_fn=_today,
    )


def _build_cn_rate_wave_handler(
    *,
    cn_bond_provider: CnBondYieldProviderPort,
    lake_reader: LakePartitionReader | None,
    reference_store: ReferenceReaderPort | None = None,
    allow_empty_lake_skip: bool = True,
) -> Callable[[date], WaveFetchBatch]:
    ctx = _make_ingestion_context(
        reference_store=reference_store,
        catalog_store=None,
        source_settings=None,
        source_registry=None,
        cn_bond_provider=cn_bond_provider,
        lake_reader=lake_reader,
    )
    return lambda target_date: ingest_cn_rate_day(
        ctx, target_date, allow_empty_lake_skip=allow_empty_lake_skip
    )


def build_lake_wave_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    cn_bond_provider: CnBondYieldProviderPort | None = None,
    source_settings: DataSourceSettings | None = None,
    source_registry: SourceRegistryPort | None = None,
    lake_reader: LakePartitionReader | None = None,
    fallback_guard: FuyaoEmergencyFallbackGuard | None = None,
    eltdx_emergency_adapter: object | None = None,
    descriptor_registry: DatasetDescriptorRegistry = DEFAULT_DESCRIPTOR_REGISTRY,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Data Lake v2 dataset fetch handlers from declarative descriptors."""
    ctx = _make_ingestion_context(
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        source_registry=source_registry,
        cn_bond_provider=cn_bond_provider,
        lake_reader=lake_reader,
        fallback_guard=fallback_guard,
        eltdx_emergency_adapter=eltdx_emergency_adapter,
    )
    return descriptor_registry.build_wave_handlers(ctx)


def _build_wave_overrides(
    wave: WaveName,
    *,
    reference_store: ReferenceReaderPort | None,
    catalog_store: LakeCatalogStore | None,
    source_settings: DataSourceSettings | None,
    source_registry: SourceRegistryPort | None,
    cn_bond_provider: CnBondYieldProviderPort | None = None,
    lake_reader: LakePartitionReader | None = None,
    descriptor_registry: DatasetDescriptorRegistry = DEFAULT_DESCRIPTOR_REGISTRY,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    ctx = _make_ingestion_context(
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        source_registry=source_registry,
        cn_bond_provider=cn_bond_provider,
        lake_reader=lake_reader,
    )
    return descriptor_registry.build_wave_override_handlers(wave, ctx)


def build_lake_wave3_handlers(
    *,
    cn_bond_provider: CnBondYieldProviderPort | None = None,
    source_settings: DataSourceSettings | None = None,
    source_registry: SourceRegistryPort | None = None,
    lake_reader: LakePartitionReader | None = None,
    reference_store: ReferenceReaderPort | None = None,
    catalog_store: LakeCatalogStore | None = None,
    descriptor_registry: DatasetDescriptorRegistry = DEFAULT_DESCRIPTOR_REGISTRY,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Wave 3 strict overrides (CN rate, CN macro, and 3d ETF NAV coalesce)."""
    return _build_wave_overrides(
        "wave3",
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        source_registry=source_registry,
        cn_bond_provider=cn_bond_provider,
        lake_reader=lake_reader,
        descriptor_registry=descriptor_registry,
    )


def build_lake_wave4_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings | None = None,
    source_registry: SourceRegistryPort | None = None,
    lake_reader: LakePartitionReader | None = None,
    descriptor_registry: DatasetDescriptorRegistry = DEFAULT_DESCRIPTOR_REGISTRY,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Wave 4 pre-open multi-session re-read overrides."""
    return _build_wave_overrides(
        "wave4",
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        source_registry=source_registry,
        lake_reader=lake_reader,
        descriptor_registry=descriptor_registry,
    )


def build_lake_weekly_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings | None = None,
    source_registry: SourceRegistryPort | None = None,
    descriptor_registry: DatasetDescriptorRegistry = DEFAULT_DESCRIPTOR_REGISTRY,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Weekly wave overrides (global indices and weekly equity pledge)."""
    return _build_wave_overrides(
        "weekly",
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        source_registry=source_registry,
        descriptor_registry=descriptor_registry,
    )


def build_lake_monthly_handlers(
    *,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore,
    source_settings: DataSourceSettings | None = None,
    source_registry: SourceRegistryPort | None = None,
    lake_reader: LakePartitionReader | None = None,
    descriptor_registry: DatasetDescriptorRegistry = DEFAULT_DESCRIPTOR_REGISTRY,
) -> dict[str, Callable[[date], WaveFetchBatch]]:
    """Build Monthly wave overrides: 8-period financial rescan and 12-period TTM."""
    return _build_wave_overrides(
        "monthly",
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        source_registry=source_registry,
        lake_reader=lake_reader,
        descriptor_registry=descriptor_registry,
    )


def refresh_trading_calendar(
    *,
    reference_store: ReferenceStore,
    source_settings: DataSourceSettings,
    target_date: date,
) -> int:
    """Rolling monthly ``trade_cal`` refresh covering ``[year, year + 1]``."""
    return _refresh_trading_calendar(
        reference_store=reference_store,
        source_settings=source_settings,
        target_date=target_date,
        borrow_tushare_client=_borrow_tushare_client,
    )


def _fetch_bootstrap_instruments(
    reference_store: ReferenceReaderPort,
    source_settings: DataSourceSettings,
    *,
    client: TushareClient | None = None,
) -> list[InstrumentMasterRow]:
    return fetch_bootstrap_instruments(
        reference_store,
        source_settings,
        make_tushare_client=_make_tushare_client,
        client=client,
    )


def refresh_instrument_master_and_aliases(
    *,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore | None = None,
    source_settings: DataSourceSettings,
) -> tuple[int, int]:
    """Refresh security master and BSE code aliases without deleting existing rows."""
    return _refresh_master_and_aliases(
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        make_tushare_client=_make_tushare_client,
        field_omission_context=_field_omission_context,
    )


def build_weekly_dual_source_auditor(
    *,
    lake_reader: LakePartitionReader,
    catalog_store: LakeCatalogStore,
    eltdx_adapter: object | None,
    reference_store: ReferenceReaderPort | None = None,
    source_settings: DataSourceSettings | None = None,
    priority_ts_codes_provider: Callable[[], Sequence[str]] | None = None,
) -> (
    Callable[
        [date],
        tuple[AdjResidualAuditReport | None, MarketSampleAuditReport | None],
    ]
    | None
):
    """Build isolated weekly ``eltdx`` dual-source residual + sample auditor."""
    return _build_weekly_dual_source_auditor(
        lake_reader=lake_reader,
        catalog_store=catalog_store,
        eltdx_adapter=eltdx_adapter,
        reference_store=reference_store,
        eq_refetch=build_equity_adj_refetcher_for_settings(source_settings),
        etf_refetch=build_etf_adj_refetcher_for_settings(source_settings),
        priority_ts_codes_provider=priority_ts_codes_provider,
    )


@dataclass(frozen=True, slots=True)
class LakeBootstrapFetchers:
    """Data-layer fetcher callbacks powering live Data Lake v2 cold-start bootstrap."""

    calendar_fetcher: Callable[[], Iterable[tuple[date, bool]]]
    instrument_fetcher: Callable[[], Iterable[InstrumentMasterRow]]
    yearly_dataset_fetcher: Callable[[str, int], pl.DataFrame]
    dataset_keys: tuple[str, ...]
    alias_syncer: Callable[[], int] | None = None
    quarterly_dataset_fetcher: Callable[[str, int, int], pl.DataFrame] | None = None
    full_end: date | None = None

    def as_sources(self) -> BootstrapSources:
        """Bind the effective source window to both bootstrap entry points."""
        return BootstrapSources(
            calendar_fetcher=self.calendar_fetcher,
            instrument_fetcher=self.instrument_fetcher,
            yearly_dataset_fetcher=self.yearly_dataset_fetcher,
            dataset_keys=self.dataset_keys,
            alias_syncer=self.alias_syncer,
            quarterly_dataset_fetcher=self.quarterly_dataset_fetcher,
            full_end=self.full_end,
        )


def _fetch_bootstrap_calendar(
    source_settings: DataSourceSettings,
    start_year: int,
    end_year: int,
) -> list[tuple[date, bool]]:
    with (
        tushare_criticality_tier("C0"),
        _borrow_tushare_client(source_settings) as client,
    ):
        df = client.query(
            "trade_cal",
            "cal_date,is_open",
            exchange="SSE",
            start_date=f"{start_year}0101",
            end_date=f"{end_year + 1}1231",
        )
    return parse_trading_calendar(df)


def _select_bootstrap_datasets(
    dataset_keys: Sequence[str] | None,
    source_settings: DataSourceSettings,
    resolved_registry: SourceRegistryPort,
    descriptor_registry: DatasetDescriptorRegistry,
) -> tuple[str, ...]:
    if dataset_keys is not None:
        return tuple(dataset_keys)
    optional_sources: list[SourceId] = []
    if source_settings.fred_api_key or resolved_registry.has(
        SourceId.FRED, FredMacroSyncPort
    ):
        optional_sources.append(SourceId.FRED)
    return descriptor_registry.bootstrap_dataset_keys(
        enabled_optional_sources=optional_sources
    )


def build_lake_bootstrap_fetchers(
    *,
    reference_store: ReferenceStore,
    catalog_store: LakeCatalogStore,
    cn_bond_provider: CnBondYieldProviderPort | None = None,
    source_settings: DataSourceSettings,
    year_range: tuple[int, int],
    dataset_keys: Sequence[str] | None = None,
    lake_reader: LakePartitionReader | None = None,
    source_registry: SourceRegistryPort | None = None,
    descriptor_registry: DatasetDescriptorRegistry = DEFAULT_DESCRIPTOR_REGISTRY,
) -> LakeBootstrapFetchers:
    """Build live bootstrap fetchers from the declarative descriptor registry."""
    start_year, end_year = year_range
    if not source_settings.tushare_token:
        msg = "Live bootstrap requires a configured Tushare token"
        raise ValueError(msg)

    resolved_registry = _resolve_runtime_registry(
        source_registry, cn_bond_provider=cn_bond_provider
    )

    def _run_tushare(
        fn: Callable[[TushareClient], pl.DataFrame],
        dataset_key: str = "bootstrap",
    ) -> pl.DataFrame:
        with (
            _dataset_tier_context(dataset_key),
            _field_omission_context(catalog_store, dataset_key=dataset_key),
            _borrow_tushare_client(source_settings) as client,
        ):
            return fn(client)

    request_day = _today()
    ctx = BootstrapRuntimeContext(
        reference_store=reference_store,
        catalog_store=catalog_store,
        source_settings=source_settings,
        source_registry=resolved_registry,
        start_year=start_year,
        end_year=end_year,
        lake_reader=lake_reader,
        run_tushare=_run_tushare,
        borrow_tushare_client=_borrow_tushare_client,
        make_tushare_client=_make_tushare_client,
        field_omission_context=_field_omission_context,
        dataset_tier_context=_dataset_tier_context,
        today_fn=lambda: request_day,
    )

    selected_keys = _select_bootstrap_datasets(
        dataset_keys, source_settings, resolved_registry, descriptor_registry
    )
    dispatch = descriptor_registry.build_bootstrap_dispatch(ctx)

    def _fetch_dataset(dataset_key: str, year: int) -> pl.DataFrame:
        fetcher = dispatch.get(dataset_key)
        if fetcher is None:
            return pl.DataFrame()
        with _dataset_tier_context(dataset_key):
            return fetcher(year)

    quarterly_fetcher = descriptor_registry.build_quarterly_bootstrap_fetcher(
        ctx, _fetch_dataset
    )

    def _sync_aliases() -> int:
        seeded = seed_cross_market_instruments(reference_store)
        with (
            tushare_criticality_tier("C0"),
            _borrow_tushare_client(source_settings) as client,
        ):
            bse_count = sync_bse_code_aliases(
                reference_store=reference_store, client=client
            )
            cb_count, _cb_profiles = sync_cb_basic_and_profiles(
                client=client, reference_store=reference_store
            )
        return seeded.aliases_written + bse_count + cb_count

    return LakeBootstrapFetchers(
        calendar_fetcher=lambda: _fetch_bootstrap_calendar(
            source_settings, start_year, end_year
        ),
        instrument_fetcher=lambda: _fetch_bootstrap_instruments(
            reference_store, source_settings
        ),
        yearly_dataset_fetcher=_fetch_dataset,
        dataset_keys=selected_keys,
        alias_syncer=_sync_aliases,
        quarterly_dataset_fetcher=quarterly_fetcher,
        full_end=ctx.full_end,
    )


def run_readonly_proxy_probe(
    *,
    base_url: str,
    token: str,
    probe_date: date | None = None,
) -> Mapping[str, object]:
    """Run read-only M1 Tushare proxy probe using caller-supplied credentials."""
    if not token.strip():
        msg = "Tushare token must be supplied explicitly by caller"
        raise ValueError(msg)
    settings = DataSourceSettings(http_base_url=base_url, tushare_token=token)
    with TushareClient(settings=settings, token=token) as client:
        probe = TushareProxyProbe(
            client,
            base_url=base_url,
            redact_secrets=(token,),
        )
        report: ProxyProbeReport = probe.run(probe_trade_date=probe_date or _today())
    return report.to_dict()


def probe_tushare_points(
    token: str,
    *,
    transport: object | None = None,
    timeout: float = 8.0,
) -> tuple[int | None, str | None]:
    """Delegate Tushare points tier probe through the data service seam."""
    return _source_probe_tushare_points(
        token,
        transport=transport,
        timeout=timeout,
    )
