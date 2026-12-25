"""Application-layer CLI assembly facade for Data Layer v2 operations."""

from __future__ import annotations

from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx
from ditto_data.config import DataSourceSettings
from ditto_data.di.sources import build_lake_source_registry
from ditto_data.ingestion.bootstrap import (
    BootstrapReport,
    BootstrapSources,
    DataLakeBootstrap,
)
from ditto_data.ingestion.bootstrap_lock import (
    BootstrapLockBusyError,
    acquire_bootstrap_lock,
)
from ditto_data.ingestion.doctor import DataLakeDoctor
from ditto_data.ingestion.hole_healer import (
    DEFAULT_MAX_HEAL_HOLES,
    DataLakeHoleHealer,
    HoleHealReport,
)
from ditto_data.ingestion.wave_scheduler import (
    DataLakeWaveScheduler,
    WaveSchedulerHooks,
    WaveTaskPayload,
)
from ditto_data.lake.writer import DEFAULT_BOOTSTRAP_LOCK_TIMEOUT
from ditto_data.quality.lake_dq_gate import LakeDQGateService
from ditto_data.services.lake_runtime import (
    WaveFetchBatch,
    build_equity_adj_refetcher_for_settings,
    build_lake_bootstrap_fetchers,
    build_lake_runtime,
    build_lake_wave3_handlers,
    build_lake_wave4_handlers,
    build_lake_wave_handlers,
    refresh_instrument_master_and_aliases,
    shared_tushare_wave_client,
)
from ditto_data.services.lake_runtime import (
    probe_tushare_points as _data_probe_tushare_points,
)
from ditto_data.services.lake_runtime import (
    run_readonly_proxy_probe as _run_data_proxy_probe,
)
from ditto_data.sources.protocols import (
    CnBondYieldProviderPort,
    SourceId,
    SourceRegistryPort,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupReceipt,
    WorkstationBackupService,
)

from ditto_application.config.backup_spec import ditto_backup_layout
from ditto_application.exceptions import AppProcessError

__all__ = [
    "HealHolesOptions",
    "LakeCliCredentials",
    "build_cli_services",
    "probe_tushare_points",
    "run_cli_bootstrap",
    "run_cli_core_backup",
    "run_cli_heal_holes",
    "run_readonly_proxy_probe",
]


def probe_tushare_points(
    token: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 8.0,
) -> tuple[int | None, str | None]:
    """Delegate Tushare points tier probe to the Tushare source adapter."""
    return _data_probe_tushare_points(token, transport=transport, timeout=timeout)


@dataclass(frozen=True, slots=True)
class HealHolesOptions:
    """Options controlling targeted ``ditto data heal-holes`` execution."""

    datasets: tuple[str, ...] | None = None
    start_date: date | None = None
    end_date: date | None = None
    max_holes: int = DEFAULT_MAX_HEAL_HOLES
    is_dry_run: bool = False
    allow_historical_rewrite: bool = False


@dataclass(frozen=True, slots=True)
class LakeCliCredentials:
    """Optional upstream credentials resolved by the CLI composition root."""

    tushare_token: str | None = None
    fred_api_key: str | None = None
    http_base_url: str | None = None
    fuyao_api_key: str | None = None
    twelvedata_api_key: str | None = None
    rate_limit_profile: str | None = None
    fetch_lanes: int | None = None


def _adapt_wave_handler(
    fn: Callable[[date], WaveFetchBatch],
) -> Callable[[date], WaveTaskPayload]:
    def _wrapped(target_date: date) -> WaveTaskPayload:
        batch = fn(target_date)
        return WaveTaskPayload(
            frame=batch.frame,
            partition_key=batch.partition_key,
            source=batch.source,
            degraded_reason=batch.degraded_reason,
            optional_skip=batch.optional_skip,
            replace_window=batch.replace_window,
            merge_existing=batch.merge_existing,
            coalesce_columns=batch.coalesce_columns,
        )

    return _wrapped


def _build_source_settings(
    credentials: LakeCliCredentials | None,
) -> DataSourceSettings | None:
    if credentials is None or (
        not credentials.tushare_token
        and not credentials.fred_api_key
        and not credentials.fuyao_api_key
        and not credentials.twelvedata_api_key
    ):
        return None
    token = credentials.tushare_token or ""
    fred_key = credentials.fred_api_key or ""
    fuyao_key = credentials.fuyao_api_key or ""
    twelvedata_key = credentials.twelvedata_api_key or ""
    kwargs: dict[str, object] = {
        "tushare_token": token,
        "fred_api_key": fred_key,
        "fuyao_api_key": fuyao_key,
        "twelvedata_api_key": twelvedata_key,
    }
    if credentials.http_base_url:
        kwargs["http_base_url"] = credentials.http_base_url
    if credentials.rate_limit_profile:
        kwargs["rate_limit_profile"] = credentials.rate_limit_profile
    if credentials.fetch_lanes is not None:
        kwargs["fetch_lanes"] = credentials.fetch_lanes
    return DataSourceSettings.model_validate(kwargs)


def _build_cli_workstation_backup(
    *,
    state_root: Path,
    lake_root: Path,
    reference_db_path: Path,
    catalog_db_path: Path,
    workstation_sqlite_path: Path | None = None,
) -> WorkstationBackupService:
    ws_root = state_root.parent if state_root.name == "state" else state_root
    workstation_path = (
        workstation_sqlite_path.expanduser()
        if workstation_sqlite_path is not None
        else ws_root / "workstation" / "workstation.sqlite"
    )
    return WorkstationBackupService(
        ditto_backup_layout(ws_root, lake_root=lake_root),
        db_paths={
            "workstation": workstation_path,
            "reference": reference_db_path,
            "lake_catalog": catalog_db_path,
        },
    )


def run_cli_core_backup(
    backup_service: WorkstationBackupService,
    *,
    enabled_dbs: Sequence[str] | None = None,
    explicit_workstation_path: bool = False,
) -> WorkstationBackupReceipt:
    """
    Run core workstation backup via ``WorkstationBackupService`` for CLI commands.

    ``enabled_dbs`` may add ``lake_catalog`` to the nightly set, while both RPO=0
    databases (``workstation`` and ``reference``) stay protected. Fails closed
    when an explicit workstation DB path was configured but does not exist on
    disk. Only a data-only root that never initialized ``workstation.sqlite``
    (no ``enabled_dbs``, no explicit workstation path, no default file) falls
    back to ``dbs=("reference",)``.
    """
    if enabled_dbs is not None:
        return backup_service.backup(
            profile="core",
            dbs=("workstation", "reference", *enabled_dbs),
        )
    if explicit_workstation_path or backup_service.db_path("workstation").is_file():
        return backup_service.backup(profile="core", dbs=("workstation", "reference"))
    return backup_service.backup(profile="core", dbs=("reference",))


def _assemble_cli_services(
    *,
    data_root: Path,
    state_root: Path,
    credentials: LakeCliCredentials | None = None,
    workstation_sqlite_path: Path | None = None,
    enabled_dbs: Sequence[str] | None = None,
) -> tuple[
    Path,
    WorkstationBackupService,
    DataLakeDoctor,
    DataLakeWaveScheduler,
    SourceRegistryPort,
]:
    source_settings = _build_source_settings(credentials)
    source_registry = build_lake_source_registry(source_settings=source_settings)
    cn_bond_provider = source_registry.get(SourceId.CN_BOND, CnBondYieldProviderPort)
    bundle = build_lake_runtime(
        data_root=data_root,
        state_root=state_root,
        lock_timeout=DEFAULT_BOOTSTRAP_LOCK_TIMEOUT,
        cn_bond_provider=cn_bond_provider,
    )
    resolved_ws_override = workstation_sqlite_path
    backup_service = _build_cli_workstation_backup(
        state_root=bundle.state_root,
        lake_root=bundle.lake_root,
        reference_db_path=bundle.reference_store.db_path,
        catalog_db_path=bundle.catalog_store.db_path,
        workstation_sqlite_path=resolved_ws_override,
    )
    doctor = DataLakeDoctor(
        lake_reader=bundle.partition_reader,
        catalog_store=bundle.catalog_store,
        reference_store=bundle.reference_store,
        backup_service=backup_service,
    )
    raw_handlers = build_lake_wave_handlers(
        reference_store=bundle.reference_store,
        catalog_store=bundle.catalog_store,
        cn_bond_provider=bundle.cn_bond_provider,
        source_settings=source_settings,
        source_registry=source_registry,
        lake_reader=bundle.partition_reader,
        fallback_guard=bundle.fallback_guard,
    )
    raw_wave3_handlers = build_lake_wave3_handlers(
        cn_bond_provider=bundle.cn_bond_provider,
        source_settings=source_settings,
        source_registry=source_registry,
        lake_reader=bundle.partition_reader,
        reference_store=bundle.reference_store,
        catalog_store=bundle.catalog_store,
    )
    raw_wave4_handlers = build_lake_wave4_handlers(
        reference_store=bundle.reference_store,
        catalog_store=bundle.catalog_store,
        source_settings=source_settings,
        source_registry=source_registry,
        lake_reader=bundle.partition_reader,
    )
    on_refresh_master = (
        (
            lambda _d: refresh_instrument_master_and_aliases(
                reference_store=bundle.reference_store,
                catalog_store=bundle.catalog_store,
                source_settings=source_settings,
            )
        )
        if source_settings is not None and source_settings.tushare_token
        else None
    )

    @contextmanager
    def _cli_wave_context() -> Generator[None]:
        try:
            if source_settings is not None and source_settings.tushare_token:
                with shared_tushare_wave_client(source_settings):
                    yield
            else:
                yield
        finally:
            source_registry.close()

    explicit_workstation = resolved_ws_override is not None
    scheduler = DataLakeWaveScheduler(
        reference_store=bundle.reference_store,
        catalog_store=bundle.catalog_store,
        lake_writer=bundle.partition_writer,
        lake_reader=bundle.partition_reader,
        backup_service=lambda: run_cli_core_backup(
            backup_service,
            enabled_dbs=enabled_dbs,
            explicit_workstation_path=explicit_workstation,
        ),
        task_handlers={
            key: _adapt_wave_handler(fn) for key, fn in raw_handlers.items()
        },
    ).with_hooks(
        WaveSchedulerHooks(
            dq_gate=LakeDQGateService(
                catalog_store=bundle.catalog_store,
                refetch_instrument=build_equity_adj_refetcher_for_settings(
                    source_settings
                ),
            ),
            wave_dataset_handlers={
                **{
                    ("wave3", key): _adapt_wave_handler(fn)
                    for key, fn in raw_wave3_handlers.items()
                },
                **{
                    ("wave4", key): _adapt_wave_handler(fn)
                    for key, fn in raw_wave4_handlers.items()
                },
            },
            on_refresh_master=on_refresh_master,
            wave_context_factory=_cli_wave_context,
        )
    )
    return (
        bundle.reference_store.db_path,
        backup_service,
        doctor,
        scheduler,
        source_registry,
    )


def build_cli_services(
    *,
    data_root: Path,
    state_root: Path,
    credentials: LakeCliCredentials | None = None,
    workstation_sqlite_path: Path | None = None,
    enabled_dbs: Sequence[str] | None = None,
) -> tuple[
    Path,
    WorkstationBackupService,
    DataLakeDoctor,
    DataLakeWaveScheduler,
]:
    """Assemble Data Layer v2 CLI services via Application layer."""
    db_path, backup_service, doctor, scheduler, _ = _assemble_cli_services(
        data_root=data_root,
        state_root=state_root,
        credentials=credentials,
        workstation_sqlite_path=workstation_sqlite_path,
        enabled_dbs=enabled_dbs,
    )
    return db_path, backup_service, doctor, scheduler


def run_cli_bootstrap(
    *,
    data_root: Path,
    state_root: Path,
    start_year: int,
    end_year: int,
    credentials: LakeCliCredentials | None = None,
    workstation_sqlite_path: Path | None = None,
    continue_on_error: bool = True,
) -> tuple[Path, BootstrapReport]:
    """Execute real resumable Data Layer v2 bootstrap via Application layer."""
    if end_year < start_year:
        msg = f"end_year ({end_year}) must be >= start_year ({start_year})"
        raise AppProcessError(msg)
    source_settings = _build_source_settings(credentials)
    if source_settings is None or not source_settings.tushare_token:
        msg = (
            "Live bootstrap requires TUSHARE_TOKEN (set env/keyring or pass --dry-run)"
        )
        raise AppProcessError(msg)
    source_registry = build_lake_source_registry(source_settings=source_settings)
    cn_bond_provider = source_registry.get(SourceId.CN_BOND, CnBondYieldProviderPort)
    bundle = build_lake_runtime(
        data_root=data_root,
        state_root=state_root,
        lock_timeout=DEFAULT_BOOTSTRAP_LOCK_TIMEOUT,
        cn_bond_provider=cn_bond_provider,
    )
    backup_service = _build_cli_workstation_backup(
        state_root=bundle.state_root,
        lake_root=bundle.lake_root,
        reference_db_path=bundle.reference_store.db_path,
        catalog_db_path=bundle.catalog_store.db_path,
        workstation_sqlite_path=workstation_sqlite_path,
    )
    doctor = DataLakeDoctor(
        lake_reader=bundle.partition_reader,
        catalog_store=bundle.catalog_store,
        reference_store=bundle.reference_store,
        backup_service=backup_service,
    )
    fetchers = build_lake_bootstrap_fetchers(
        reference_store=bundle.reference_store,
        catalog_store=bundle.catalog_store,
        cn_bond_provider=bundle.cn_bond_provider,
        source_settings=source_settings,
        source_registry=source_registry,
        year_range=(start_year, end_year),
        lake_reader=bundle.partition_reader,
    )
    bootstrap = DataLakeBootstrap(
        reference_store=bundle.reference_store,
        catalog_store=bundle.catalog_store,
        lake_writer=bundle.partition_writer,
        doctor=doctor,
        dq_gate=LakeDQGateService(
            catalog_store=bundle.catalog_store,
            refetch_instrument=build_equity_adj_refetcher_for_settings(source_settings),
        ),
        sources=BootstrapSources(
            calendar_fetcher=fetchers.calendar_fetcher,
            instrument_fetcher=fetchers.instrument_fetcher,
            yearly_dataset_fetcher=fetchers.yearly_dataset_fetcher,
            dataset_keys=fetchers.dataset_keys,
            alias_syncer=fetchers.alias_syncer,
            quarterly_dataset_fetcher=fetchers.quarterly_dataset_fetcher,
        ),
    )
    try:
        with (
            source_registry,
            acquire_bootstrap_lock(
                bundle.state_root,
                kind="cli_bootstrap",
                fetch_lanes=source_settings.fetch_lanes,
            ),
            shared_tushare_wave_client(source_settings),
        ):
            report = bootstrap.run(
                start_year=start_year,
                end_year=end_year,
                continue_on_error=continue_on_error,
            )
    except BootstrapLockBusyError as exc:
        raise AppProcessError(str(exc)) from exc
    return bundle.reference_store.db_path, report


def run_cli_heal_holes(
    *,
    data_root: Path,
    state_root: Path,
    options: HealHolesOptions | None = None,
    credentials: LakeCliCredentials | None = None,
    workstation_sqlite_path: Path | None = None,
    enabled_dbs: Sequence[str] | None = None,
) -> HoleHealReport:
    """Audit and idempotently heal calendar holes while holding .bootstrap.lock."""
    opts = options or HealHolesOptions()
    _, _, doctor, scheduler, source_registry = _assemble_cli_services(
        data_root=data_root,
        state_root=state_root,
        credentials=None if opts.is_dry_run else credentials,
        workstation_sqlite_path=workstation_sqlite_path,
        enabled_dbs=enabled_dbs,
    )
    healer = DataLakeHoleHealer(doctor=doctor, scheduler=scheduler)
    try:
        if opts.is_dry_run:
            return healer.heal(
                datasets=opts.datasets,
                start_date=opts.start_date,
                end_date=opts.end_date,
                max_holes=opts.max_holes,
                dry_run=True,
            )
        source_settings = _build_source_settings(credentials)
        fetch_lanes = source_settings.fetch_lanes if source_settings is not None else 2
        try:
            with acquire_bootstrap_lock(
                state_root,
                kind="heal_holes",
                fetch_lanes=fetch_lanes,
            ):
                if source_settings is not None and source_settings.tushare_token:
                    with shared_tushare_wave_client(source_settings):
                        return healer.heal(
                            datasets=opts.datasets,
                            start_date=opts.start_date,
                            end_date=opts.end_date,
                            max_holes=opts.max_holes,
                            dry_run=False,
                            allow_historical_rewrite=opts.allow_historical_rewrite,
                        )
                return healer.heal(
                    datasets=opts.datasets,
                    start_date=opts.start_date,
                    end_date=opts.end_date,
                    max_holes=opts.max_holes,
                    dry_run=False,
                    allow_historical_rewrite=opts.allow_historical_rewrite,
                )
        except BootstrapLockBusyError as exc:
            raise AppProcessError(str(exc)) from exc
    finally:
        source_registry.close()


def run_readonly_proxy_probe(
    *,
    base_url: str,
    token: str,
    probe_date: date | None = None,
) -> Mapping[str, object]:
    """Run read-only M1 Tushare proxy probe with caller-provided token."""
    return _run_data_proxy_probe(
        base_url=base_url,
        token=token,
        probe_date=probe_date,
    )
