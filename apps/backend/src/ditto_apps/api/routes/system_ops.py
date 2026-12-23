"""System v2 Data Health & Operator Action HTTP routes (Data Layer v2)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppProcessError
from ditto_application.processes.ingestion.system_actions import (
    SystemOperatorActions,
)
from ditto_application.queries.intraday import IntradayOpsQueryService
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupError,
    WorkstationBackupService,
    WorkstationBackupSpaceError,
)
from fastapi import APIRouter, Request, status

from ditto_apps.api.errors import APIError, UnprocessableEntityError
from ditto_apps.config.runtime import RuntimePaths
from ditto_apps.jobs.scheduler import EmbeddedWaveScheduler
from ditto_apps.models.common import APIResponse
from ditto_apps.models.intraday import (
    IntradayCacheHealthResponse,
    IntradaySourceHealthResponse,
    IntradaySystemHealthResponse,
)
from ditto_apps.models.system_ops import (
    BackupSqliteReceiptResponse,
    BootstrapActionRequest,
    BootstrapStatusResponse,
    DatabaseHealthSummaryResponse,
    DatasetHealthEntryResponse,
    DoctorActionReceiptResponse,
    DoctorCheckItemResponse,
    DQAnomalyResponse,
    FallbackSourceActionRequest,
    FallbackSourceReceiptResponse,
    HistoricalDriftResponse,
    IngestionTelemetryResponse,
    QueryClockBoundaryResponse,
    RefetchActionReceiptResponse,
    RefetchActionRequest,
    SchedulerHealthResponse,
    StrategyGateDecisionResponse,
    SystemDataHealthResponse,
    TradingCalendarResponse,
    TriggerWaveActionReceiptResponse,
    TriggerWaveActionRequest,
    UpstreamSourceStatusResponse,
    UseReadinessEntryResponse,
    WaveHealthSummaryResponse,
    WorkstationBackupSummaryResponse,
)
from ditto_apps.registry.runtime_handles import (
    RuntimeDatabaseHandles,
    read_latest_backup_summary,
)

__all__ = ["router"]

router = APIRouter(prefix="/system", tags=["system"])
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _build_scheduler_health(
    request: Request,
) -> tuple[SchedulerHealthResponse | None, dict[str, str | None], list[str]]:
    scheduler = getattr(request.app.state, "wave_scheduler", None)
    if not isinstance(scheduler, EmbeddedWaveScheduler):
        return None, {}, []
    snap = scheduler.snapshot()
    last_alert = snap.last_alert
    return (
        SchedulerHealthResponse(
            running=snap.running,
            alive=snap.alive,
            timezone=snap.timezone,
            heartbeat_at=snap.heartbeat_at,
            started_at=snap.started_at,
            active_wave=snap.active_wave,
            last_catchup_at=snap.last_catchup_at,
            last_catchup_waves=list(snap.last_catchup_waves),
            last_wakeup_jump_seconds=snap.last_wakeup_jump_seconds,
            last_alert_summary=(
                str(last_alert["summary"])
                if isinstance(last_alert, dict) and last_alert.get("summary")
                else None
            ),
            last_alert_at=(
                str(last_alert["sent_at"])
                if isinstance(last_alert, dict) and last_alert.get("sent_at")
                else None
            ),
        ),
        dict(snap.next_run_by_wave),
        list(snap.waves_deferred_by_bootstrap),
    )


def _build_latest_backup_summary(
    request: Request,
) -> WorkstationBackupSummaryResponse | None:
    paths = getattr(request.app.state, "runtime_paths", None)
    if not isinstance(paths, RuntimePaths):
        return None
    summary = read_latest_backup_summary(paths.state_root)
    return WorkstationBackupSummaryResponse(
        status=summary.status,
        profile=summary.profile,
        included_dbs=list(summary.included_dbs),
        archive_path=summary.archive_path,
        compressed_bytes=summary.compressed_bytes,
        combined_logical_sha256=summary.combined_logical_sha256,
        skipped_unchanged=summary.skipped_unchanged,
        retained_archives=summary.retained_archives,
        dir_total_bytes=summary.dir_total_bytes,
        created_at=summary.created_at,
        checked_at=summary.checked_at,
        error=summary.error,
    )


async def _build_database_summaries(
    request: Request,
) -> list[DatabaseHealthSummaryResponse]:
    handles = getattr(request.app.state, "runtime_handles", None)
    if not isinstance(handles, RuntimeDatabaseHandles):
        return []
    summaries = await asyncio.to_thread(handles.database_summaries)
    return [
        DatabaseHealthSummaryResponse(
            name=item.name,
            ok=item.ok,
            user_version=item.user_version,
            size_bytes=item.size_bytes,
            detail=item.detail,
        )
        for item in summaries
    ]


def _build_storage_outlook(
    backup_service: WorkstationBackupService,
) -> tuple[int | None, int | None, int | None]:
    """Estimated core hot-backup size, the free space it needs, and what is free."""
    try:
        return backup_service.core_backup_outlook()
    except (WorkstationBackupError, OSError):
        # An unusable DITTO_BACKUP_ENABLED_DBS fails the nightly backup itself.
        return None, None, None


async def _build_intraday_health(
    ops: IntradayOpsQueryService | None,
) -> IntradaySystemHealthResponse | None:
    if ops is None:
        return None
    snap = await asyncio.to_thread(ops.get_health)
    p = snap.primary_source
    f = snap.fallback_source
    c = snap.cache
    return IntradaySystemHealthResponse(
        freshness_semantics=snap.freshness_semantics,
        primary_source=IntradaySourceHealthResponse(
            provider=p.provider,
            enabled=p.enabled,
            status=p.status,
            circuit_open=p.circuit_open,
            consecutive_failures=p.consecutive_failures,
            cooldown_remaining_seconds=p.cooldown_remaining_seconds,
            connected_clients=p.connected_clients,
            last_latency_ms=p.last_latency_ms,
            last_error=p.last_error,
        ),
        fallback_source=IntradaySourceHealthResponse(
            provider=f.provider,
            enabled=f.enabled,
            status=f.status,
            circuit_open=f.circuit_open,
            consecutive_failures=f.consecutive_failures,
            cooldown_remaining_seconds=f.cooldown_remaining_seconds,
            connected_clients=f.connected_clients,
            last_latency_ms=f.last_latency_ms,
            last_error=f.last_error,
        ),
        cache=IntradayCacheHealthResponse(
            total_bytes=c.total_bytes,
            max_total_bytes=c.max_total_bytes,
            usage_ratio=c.usage_ratio,
            bars_file_count=c.bars_file_count,
            ticks_file_count=c.ticks_file_count,
            cache_hits=c.cache_hits,
            cache_misses=c.cache_misses,
            hit_rate=c.hit_rate,
        ),
    )


@router.get(
    "/trading-calendar",
    response_model=APIResponse[TradingCalendarResponse],
    operation_id="system_get_trading_calendar",
)
@inject
async def get_system_trading_calendar(
    service: Annotated[SystemDataHealthQueryService, FromComponent()],
    exchange: str = "SSE",
) -> APIResponse[TradingCalendarResponse]:
    """Return authoritative ordered open trading dates from ``reference.sqlite``."""
    open_days = await asyncio.to_thread(
        service.get_open_trading_dates, exchange=exchange
    )
    iso_dates = [day.isoformat() for day in open_days]
    return APIResponse(
        read_semantics="latest_available",
        data=TradingCalendarResponse(
            exchange=exchange,
            open_dates=iso_dates,
            earliest_date=iso_dates[0] if iso_dates else None,
            latest_date=iso_dates[-1] if iso_dates else None,
            session_count=len(iso_dates),
        ),
    )


@router.get(
    "/data-health",
    response_model=APIResponse[SystemDataHealthResponse],
    operation_id="system_get_data_health",
)
@inject
async def get_system_data_health(
    request: Request,
    service: Annotated[SystemDataHealthQueryService, FromComponent()],
    intraday_ops: Annotated[IntradayOpsQueryService | None, FromComponent()],
    backup_service: Annotated[WorkstationBackupService, FromComponent()],
) -> APIResponse[SystemDataHealthResponse]:
    """Read Data Layer v2 health: scheduler, 3 DBs, backup receipt, waves & DQ."""
    view = await asyncio.to_thread(service.get_data_health)
    scheduler_health, next_run_by_wave, deferred_waves = _build_scheduler_health(
        request
    )
    latest_backup = _build_latest_backup_summary(request)
    databases = await _build_database_summaries(request)
    intraday_health = await _build_intraday_health(intraday_ops)
    estimated, required_free, disk_free = await asyncio.to_thread(
        _build_storage_outlook, backup_service
    )

    return APIResponse(
        read_semantics="latest_available",
        data=SystemDataHealthResponse(
            overall_status=view.overall_status,
            service_alive=view.service_alive,
            lake_initialized=view.lake_initialized,
            latest_available_date=(
                view.latest_available_date.isoformat()
                if view.latest_available_date
                else None
            ),
            recommended_action=view.recommended_action,
            use_readiness=[
                UseReadinessEntryResponse(
                    use_key=u.use_key,
                    label=u.label,
                    status=u.status,
                    latest_available_date=(
                        u.latest_available_date.isoformat()
                        if u.latest_available_date
                        else None
                    ),
                    required_datasets=list(u.required_datasets),
                    missing_datasets=list(u.missing_datasets),
                    degraded_datasets=list(u.degraded_datasets),
                    recovery_action=u.recovery_action,
                )
                for u in view.use_readiness
            ],
            affected_uses=list(view.affected_uses),
            current_clock=QueryClockBoundaryResponse(
                as_of_date=view.current_clock.as_of_date.isoformat(),
                phase=view.current_clock.phase,
            ),
            waves=[
                WaveHealthSummaryResponse(
                    wave=w.wave,
                    label=w.label,
                    schedule_time_shanghai=w.schedule_time_shanghai,
                    cron=w.cron,
                    latest_status=w.latest_status,
                    last_run_at=w.last_run_at,
                    last_duration_ms=w.last_duration_ms,
                    ready_datasets=w.ready_datasets,
                    total_datasets=w.total_datasets,
                    failed_datasets=list(w.failed_datasets),
                    next_run_at=next_run_by_wave.get(w.wave),
                )
                for w in view.waves
            ],
            datasets=[
                DatasetHealthEntryResponse(
                    dataset_key=d.dataset_key,
                    family=d.family,
                    wave=d.wave,
                    latest_business_date=(
                        d.latest_business_date.isoformat()
                        if d.latest_business_date
                        else None
                    ),
                    row_count=d.row_count,
                    lake_generation_id=d.lake_generation_id,
                    status=d.status,
                    source=d.source,
                    degraded_reason=d.degraded_reason,
                    optional_skip=d.optional_skip,
                    updated_at=d.updated_at,
                    criticality_tier=d.criticality_tier,
                    authority_tier=d.authority_tier,
                    data_provenance=d.data_provenance,
                    calendar_coverage_ratio=d.calendar_coverage_ratio,
                    missing_session_count=d.missing_session_count,
                    missing_session_sample=[
                        day.isoformat() for day in d.missing_session_sample
                    ],
                    staleness_days=d.staleness_days,
                    max_staleness_days=d.max_staleness_days,
                    promoted_by_strategies=list(d.promoted_by_strategies),
                    blocked_by_upstream=list(d.blocked_by_upstream),
                )
                for d in view.datasets
            ],
            anomalies=[
                DQAnomalyResponse(
                    anomaly_id=a.anomaly_id,
                    dataset_key=a.dataset_key,
                    trade_date=a.trade_date.isoformat() if a.trade_date else None,
                    instrument_id=a.instrument_id,
                    ticker=(
                        view.anomaly_tickers.get(a.instrument_id)
                        if a.instrument_id is not None
                        else None
                    ),
                    severity=a.severity,
                    rule_code=a.rule_code,
                    reason=a.reason,
                    disposition=a.disposition,
                    detected_at=a.detected_at,
                    resolved_at=a.resolved_at,
                )
                for a in view.anomalies
            ],
            drift_logs=[
                HistoricalDriftResponse(
                    drift_id=dl.drift_id,
                    dataset_key=dl.dataset_key,
                    partition_key=dl.partition_key,
                    business_date_min=(
                        dl.business_date_min.isoformat()
                        if dl.business_date_min
                        else None
                    ),
                    business_date_max=(
                        dl.business_date_max.isoformat()
                        if dl.business_date_max
                        else None
                    ),
                    rows_added=dl.rows_added,
                    rows_removed=dl.rows_removed,
                    rows_modified=dl.rows_modified,
                    sample_keys=list(dl.sample_keys),
                    recorded_at=dl.recorded_at,
                )
                for dl in view.drift_logs
            ],
            sqlite_size_bytes=view.sqlite_size_bytes,
            sqlite_budget_bytes=view.sqlite_budget_bytes,
            sqlite_within_budget=view.sqlite_within_budget,
            upstream_sources=[
                UpstreamSourceStatusResponse(
                    provider=s.provider,
                    role=s.role,
                    active=s.active,
                    status=s.status,
                    detail=s.detail,
                )
                for s in view.upstream_sources
            ],
            scheduler=scheduler_health,
            latest_backup=latest_backup,
            databases=databases,
            intraday=intraday_health,
            core_backup_estimated_bytes=estimated,
            core_backup_required_free_bytes=required_free,
            disk_free_bytes=disk_free,
            ingestion_telemetry=(
                IngestionTelemetryResponse(
                    effective_fetch_lanes=view.ingestion_telemetry.effective_fetch_lanes,
                    configured_fetch_lanes=view.ingestion_telemetry.configured_fetch_lanes,
                    circuit_breaker_state=view.ingestion_telemetry.circuit_breaker_state,
                    bootstrap_lock_active=view.ingestion_telemetry.bootstrap_lock_active,
                    waves_deferred_by_bootstrap=deferred_waves
                    or list(view.ingestion_telemetry.waves_deferred_by_bootstrap),
                    last_24h_transient_retries=(
                        view.ingestion_telemetry.last_24h_transient_retries
                    ),
                )
                if view.ingestion_telemetry is not None
                else None
            ),
            strategy_gate_decisions=[
                StrategyGateDecisionResponse(
                    strategy_id=dec.strategy_id,
                    strategy_name=dec.strategy_name,
                    asset_class=dec.asset_class,
                    status=dec.status,
                    required_datasets=list(dec.required_datasets),
                    blocked_by_datasets=list(dec.blocked_by_datasets),
                    degraded_datasets=list(dec.degraded_datasets),
                )
                for dec in view.strategy_gate_decisions
            ],
        ),
    )


@router.post(
    "/actions/trigger-wave",
    response_model=APIResponse[TriggerWaveActionReceiptResponse],
    operation_id="system_action_trigger_wave",
)
@inject
async def action_trigger_wave(
    request: Request,
    body: TriggerWaveActionRequest,
    actions: Annotated[SystemOperatorActions, FromComponent()],
) -> APIResponse[TriggerWaveActionReceiptResponse]:
    """Manually trigger one Data Layer v2 wave on demand and return receipt."""
    scheduler = getattr(request.app.state, "wave_scheduler", None)
    if isinstance(scheduler, EmbeddedWaveScheduler):
        outcome = await scheduler.trigger_wave(
            body.wave,
            target_date=body.target_date,
            request_id=getattr(request.state, "request_id", None),
        )
        return APIResponse(
            data=TriggerWaveActionReceiptResponse(
                ok=outcome.status in {"success", "degraded"},
                wave=outcome.wave,
                target_date=outcome.target_date,
                status=outcome.status,
                failed_datasets=list(outcome.failed_datasets),
                skipped_datasets=list(outcome.skipped_datasets),
                triggered_downstream_signal=outcome.triggered_downstream_signal,
                backup_created=outcome.backup_created,
                backup_status=outcome.backup_status,
                backup_path=outcome.backup_path,
                duration_ms=round(outcome.duration_ms, 2),
                detail=outcome.error_message,
            )
        )

    target = body.target_date or datetime.now(_SHANGHAI_TZ).date()
    report = await asyncio.to_thread(
        actions.trigger_wave,
        body.wave,
        target_date=target,
    )
    if report.failed_datasets or report.backup_status == "failed":
        status = "failed"
    elif any(item.status == "degraded" for item in report.outcomes):
        status = "degraded"
    else:
        status = "success"
    return APIResponse(
        data=TriggerWaveActionReceiptResponse(
            ok=status in {"success", "degraded"},
            wave=report.wave,
            target_date=report.target_date.isoformat(),
            status=status,
            failed_datasets=list(report.failed_datasets),
            skipped_datasets=list(report.skipped_datasets),
            triggered_downstream_signal=report.triggered_downstream_signal,
            backup_created=report.backup_created,
            backup_status=report.backup_status,
            backup_path=report.backup_path,
            duration_ms=round(report.duration_ms, 2),
            detail=report.backup_error,
        )
    )


@router.post(
    "/actions/refetch",
    response_model=APIResponse[RefetchActionReceiptResponse],
    operation_id="system_action_refetch",
)
@inject
async def action_refetch_dataset(
    body: RefetchActionRequest,
    actions: Annotated[SystemOperatorActions, FromComponent()],
) -> APIResponse[RefetchActionReceiptResponse]:
    """Trigger targeted refetch for one Tier 1 dataset and return execution receipt."""
    target = (
        body.target_date
        or body.end_date
        or body.start_date
        or datetime.now(_SHANGHAI_TZ).date()
    )
    try:
        outcome = await asyncio.to_thread(
            actions.refetch_dataset,
            dataset_key=body.dataset_key,
            target_date=target,
            start_date=body.start_date,
            end_date=body.end_date,
            wave=body.wave,
        )
    except AppProcessError as exc:
        raise UnprocessableEntityError(
            str(exc), error_code="SYSTEM_REFETCH_INVALID"
        ) from exc
    return APIResponse(
        data=RefetchActionReceiptResponse(
            ok=outcome.status in {"success", "degraded"},
            dataset_key=outcome.dataset_key,
            status=outcome.status,
            rows_fetched=outcome.rows_fetched,
            rows_written=outcome.rows_written,
            generation_id=outcome.generation_id,
            duration_ms=round(outcome.duration_ms, 2),
            detail=outcome.error_message,
        )
    )


@router.post(
    "/actions/doctor",
    response_model=APIResponse[DoctorActionReceiptResponse],
    operation_id="system_action_doctor",
)
@inject
async def action_run_doctor(
    actions: Annotated[SystemOperatorActions, FromComponent()],
) -> APIResponse[DoctorActionReceiptResponse]:
    """Run Tier 1 Parquet + Tier 2 SQLite doctor inspection and return real receipt."""
    report = await asyncio.to_thread(actions.run_doctor)
    return APIResponse(
        data=DoctorActionReceiptResponse(
            ok=report.ok,
            checked_at=report.checked_at,
            duration_ms=round(report.duration_ms, 2),
            sqlite_integrity=report.sqlite_integrity,
            sqlite_size_bytes=report.sqlite_size_bytes,
            sqlite_budget_bytes=report.sqlite_budget_bytes,
            sqlite_within_budget=report.sqlite_within_budget,
            latest_backup_valid=report.latest_backup_valid,
            parquet_files_checked=report.parquet_files_checked,
            parquet_errors=list(report.parquet_errors),
            dataset_watermarks_count=report.dataset_watermarks_count,
            open_anomaly_count=report.open_anomaly_count,
            recent_drift_count=report.recent_drift_count,
            checks=[
                DoctorCheckItemResponse(
                    name=c.name,
                    status=c.status,
                    detail=c.detail,
                    duration_ms=round(c.duration_ms, 2),
                )
                for c in report.checks
            ],
        )
    )


@router.post(
    "/actions/backup-sqlite",
    response_model=APIResponse[BackupSqliteReceiptResponse],
    operation_id="system_action_backup_sqlite",
)
@inject
async def action_backup_sqlite(
    actions: Annotated[SystemOperatorActions, FromComponent()],
) -> APIResponse[BackupSqliteReceiptResponse]:
    """Create a verified online SQLite hot backup and return exact receipt."""
    try:
        receipt = await asyncio.to_thread(actions.backup_sqlite)
    except WorkstationBackupSpaceError as exc:
        raise APIError(
            str(exc),
            status_code=507,
            error_code="WORKSTATION_BACKUP_LOW_DISK_SPACE",
        ) from exc
    except WorkstationBackupError as exc:
        raise APIError(
            str(exc),
            status_code=500,
            error_code="WORKSTATION_BACKUP_FAILED",
        ) from exc
    ok = receipt.succeeded
    raw_sha = receipt.archive_sha256 or receipt.combined_logical_sha256
    return APIResponse(
        data=BackupSqliteReceiptResponse(
            ok=ok,
            backup_path=str(receipt.archive_path or ""),
            compression=receipt.compression,
            raw_bytes=receipt.raw_bytes,
            compressed_bytes=receipt.compressed_bytes,
            sha256=raw_sha.removeprefix("sha256:"),
            integrity_ok=ok,
            duration_ms=round(receipt.duration_ms, 2),
            created_at=receipt.created_at,
        )
    )


@router.post(
    "/actions/fallback-source",
    response_model=APIResponse[FallbackSourceReceiptResponse],
    operation_id="system_action_fallback_source",
)
@inject
async def action_toggle_fallback_source(
    body: FallbackSourceActionRequest,
    actions: Annotated[SystemOperatorActions, FromComponent()],
) -> APIResponse[FallbackSourceReceiptResponse]:
    """Toggle manual ``fuyao_fallback`` emergency source and persist state."""
    receipt = await asyncio.to_thread(
        actions.set_fallback_source,
        enabled=body.enabled,
        reason=body.reason,
    )
    return APIResponse(
        data=FallbackSourceReceiptResponse(
            ok=True,
            enabled=receipt.enabled,
            active_source=receipt.active_source,
            reason=receipt.reason,
            updated_at=receipt.updated_at,
            duration_ms=round(receipt.duration_ms, 2),
        )
    )


@router.post(
    "/actions/bootstrap",
    response_model=APIResponse[BootstrapStatusResponse],
    status_code=status.HTTP_202_ACCEPTED,
    operation_id="system_action_bootstrap",
)
@inject
async def action_start_bootstrap(
    body: BootstrapActionRequest,
    actions: Annotated[SystemOperatorActions, FromComponent()],
) -> APIResponse[BootstrapStatusResponse]:
    """Trigger background or synchronous 26-table historical lake bootstrap."""
    resolved_end = body.end_date or datetime.now(_SHANGHAI_TZ).date()
    try:
        snapshot = await asyncio.to_thread(
            actions.start_bootstrap,
            start_date=body.start_date,
            end_date=resolved_end,
            datasets=body.datasets,
            run_async=body.run_async,
        )
    except AppProcessError as exc:
        raise APIError(
            str(exc), status_code=422, error_code="SYSTEM_BOOTSTRAP_INVALID"
        ) from exc
    return APIResponse(
        data=BootstrapStatusResponse.model_validate(snapshot),
        read_semantics="latest_available",
    )


@router.get(
    "/bootstrap-status",
    response_model=APIResponse[BootstrapStatusResponse],
    operation_id="system_get_bootstrap_status",
)
@inject
async def get_bootstrap_status(
    actions: Annotated[SystemOperatorActions, FromComponent()],
) -> APIResponse[BootstrapStatusResponse]:
    """Return live progress for the 26-table historical lake bootstrap."""
    snapshot = await asyncio.to_thread(actions.get_bootstrap_status)
    return APIResponse(
        data=BootstrapStatusResponse.model_validate(snapshot),
        read_semantics="latest_available",
    )
