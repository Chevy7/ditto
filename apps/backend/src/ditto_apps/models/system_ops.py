"""Pydantic request/response models for System v2 Data Health and Operator Actions."""

from __future__ import annotations

from datetime import date
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ditto_apps.models.intraday import IntradaySystemHealthResponse

__all__ = [
    "BackupSqliteReceiptResponse",
    "DQAnomalyResponse",
    "DatabaseHealthSummaryResponse",
    "DatasetHealthEntryResponse",
    "DoctorActionReceiptResponse",
    "DoctorCheckItemResponse",
    "FallbackSourceActionRequest",
    "FallbackSourceReceiptResponse",
    "HistoricalDriftResponse",
    "IngestionTelemetryResponse",
    "QueryClockBoundaryResponse",
    "RefetchActionReceiptResponse",
    "RefetchActionRequest",
    "SchedulerHealthResponse",
    "StrategyGateDecisionResponse",
    "SystemDataHealthResponse",
    "TradingCalendarResponse",
    "TriggerWaveActionReceiptResponse",
    "TriggerWaveActionRequest",
    "UpstreamSourceStatusResponse",
    "UseReadinessEntryResponse",
    "WaveHealthSummaryResponse",
    "WorkstationBackupSummaryResponse",
]


class QueryClockBoundaryResponse(BaseModel):
    """Current server-side ``QueryClock`` temporal visibility boundary."""

    model_config = ConfigDict(strict=True)

    as_of_date: str
    phase: Literal["PRE_OPEN", "POST_CLOSE"]


class TradingCalendarResponse(BaseModel):
    """Authoritative ordered exchange open trading dates from ``reference.sqlite``."""

    model_config = ConfigDict(strict=True)

    exchange: str = "SSE"
    open_dates: list[str] = Field(default_factory=list)
    earliest_date: str | None = None
    latest_date: str | None = None
    session_count: int = 0


class WaveHealthSummaryResponse(BaseModel):
    """Status summary for one decoupled Data Layer v2 ingestion wave."""

    model_config = ConfigDict(strict=True)

    wave: str
    label: str
    schedule_time_shanghai: str
    cron: str
    latest_status: str
    last_run_at: str | None = None
    last_duration_ms: float | None = None
    ready_datasets: int
    total_datasets: int
    failed_datasets: list[str] = Field(default_factory=list)
    next_run_at: str | None = None
    last_dataset_success_at: str | None = None
    expected_business_date: str | None = None
    cutoff_status: Literal[
        "pending_window", "ready", "caught_up", "overdue", "unknown"
    ] = "unknown"
    lagging_datasets: list[str] = Field(default_factory=list)
    target_date_executed: bool = False


class SchedulerHealthResponse(BaseModel):
    """Embedded APScheduler 3.11 heartbeat and catch-up status."""

    model_config = ConfigDict(strict=True)

    running: bool
    alive: bool
    timezone: str
    heartbeat_at: str | None = None
    started_at: str | None = None
    active_wave: str | None = None
    last_catchup_at: str | None = None
    last_catchup_waves: list[str] = Field(default_factory=list)
    last_wakeup_jump_seconds: float | None = None
    last_alert_summary: str | None = None
    last_alert_at: str | None = None


class DatabaseHealthSummaryResponse(BaseModel):
    """Connectivity, schema version, and size for one active SQLite database."""

    model_config = ConfigDict(strict=True)

    name: str
    ok: bool
    user_version: int
    size_bytes: int
    detail: str


class WorkstationBackupSummaryResponse(BaseModel):
    """Latest tiered workstation hot-backup receipt for ``/system``."""

    model_config = ConfigDict(strict=True)

    status: Literal["completed", "skipped_unchanged", "failed", "never_run"]
    profile: str | None = None
    included_dbs: list[str] = Field(default_factory=list)
    archive_path: str | None = None
    compressed_bytes: int | None = None
    combined_logical_sha256: str | None = None
    skipped_unchanged: bool = False
    retained_archives: int = 0
    dir_total_bytes: int = 0
    created_at: str | None = None
    checked_at: str | None = None
    error: str | None = None


class DatasetHealthEntryResponse(BaseModel):
    """Watermark, storage, and 5D SLO status for one physical Tier 1 lake dataset."""

    model_config = ConfigDict(strict=True)

    dataset_key: str
    family: str
    wave: str
    latest_business_date: str | None = None
    row_count: int
    lake_generation_id: int
    status: str
    source: str
    degraded_reason: str | None = None
    optional_skip: bool = False
    updated_at: str | None = None
    criticality_tier: Literal["C0", "C1", "C2", "C3"] = "C2"
    authority_tier: Literal[
        "statutory_exchange", "official_macro", "vendor_modeled"
    ] = "statutory_exchange"
    data_provenance: str = "tushare"
    calendar_coverage_ratio: float | None = None
    missing_session_count: int = 0
    missing_session_sample: list[str] = Field(default_factory=list)
    staleness_days: int | None = None
    max_staleness_days: int | None = None
    promoted_by_strategies: list[str] = Field(default_factory=list)
    blocked_by_upstream: list[str] = Field(default_factory=list)


class IngestionTelemetryResponse(BaseModel):
    """Global AIMD concurrency, circuit breaker, and bootstrap lock telemetry."""

    model_config = ConfigDict(strict=True)

    effective_fetch_lanes: int
    configured_fetch_lanes: int
    circuit_breaker_state: Literal["closed", "open", "half_open"]
    bootstrap_lock_active: bool = False
    waves_deferred_by_bootstrap: list[str] = Field(default_factory=list)
    last_24h_transient_retries: int = 0


class SignalDispatchResponse(BaseModel):
    """Verified package outcome, distinct from input readiness."""

    model_config = ConfigDict(strict=True, from_attributes=True)
    scheduled_at: AwareDatetime
    state: Literal[
        "pending", "missing", "recovered_not_sent", "sent", "reissued", "unknown"
    ]
    issued_at: AwareDatetime | None = None
    item_count: int | None = Field(default=None, ge=0)
    recovered_at: AwareDatetime | None = None


class StrategyGateDecisionResponse(BaseModel):
    """Per-strategy EOD signal readiness decision (zero collateral)."""

    model_config = ConfigDict(strict=True)

    strategy_id: str
    strategy_name: str
    asset_class: str
    status: Literal["emitted", "held_pending_recovery", "blocked_c0"]
    dispatch: SignalDispatchResponse | None = None
    required_datasets: list[str] = Field(default_factory=list)
    blocked_by_datasets: list[str] = Field(default_factory=list)
    degraded_datasets: list[str] = Field(default_factory=list)


class DQAnomalyResponse(BaseModel):
    """One quarantined or degraded data-quality anomaly from ``dq_anomalies``."""

    model_config = ConfigDict(strict=True)

    anomaly_id: int
    dataset_key: str
    trade_date: str | None = None
    instrument_id: int | None = None
    ticker: str | None = None
    severity: Literal["L1_REJECT_WRITE", "L2_QUARANTINE_ROW", "L3_DEGRADE_WITH_BADGE"]
    rule_code: str
    reason: str
    disposition: Literal["open", "quarantined", "resolved", "ignored"]
    detected_at: str
    resolved_at: str | None = None


class HistoricalDriftResponse(BaseModel):
    """One upstream retroactive rewrite diff record from ``historical_drift_log``."""

    model_config = ConfigDict(strict=True)

    drift_id: int
    dataset_key: str
    partition_key: str
    business_date_min: str | None = None
    business_date_max: str | None = None
    rows_added: int
    rows_removed: int
    rows_modified: int
    sample_keys: list[str] = Field(default_factory=list)
    recorded_at: str


class UpstreamSourceStatusResponse(BaseModel):
    """Read-only upstream source readiness (never contains credentials)."""

    model_config = ConfigDict(strict=True)

    provider: str
    role: Literal["primary", "secondary", "emergency_fallback"]
    active: bool
    status: Literal["ready", "degraded", "standby", "unconfigured"]
    detail: str


class UseReadinessEntryResponse(BaseModel):
    """Use-level readiness status for one workstation business use."""

    model_config = ConfigDict(strict=True)

    use_key: str
    label: str
    status: Literal["ready", "degraded", "lagging", "blocked", "not_initialized"]
    latest_available_date: str | None = None
    required_datasets: list[str] = Field(default_factory=list)
    missing_datasets: list[str] = Field(default_factory=list)
    degraded_datasets: list[str] = Field(default_factory=list)
    recovery_action: str | None = None
    target_date: str | None = None
    lagging_datasets: list[str] = Field(default_factory=list)


class SystemDataHealthResponse(BaseModel):
    """Full System v2 data health payload for ``GET /api/v1/system/data-health``."""

    model_config = ConfigDict(strict=True)

    overall_status: Literal["healthy", "degraded", "critical"]
    service_alive: bool = True
    lake_initialized: bool = True
    latest_available_date: str | None = None
    recommended_action: str | None = None
    use_readiness: list[UseReadinessEntryResponse] = Field(default_factory=list)
    affected_uses: list[str] = Field(default_factory=list)
    current_clock: QueryClockBoundaryResponse
    waves: list[WaveHealthSummaryResponse]
    datasets: list[DatasetHealthEntryResponse]
    anomalies: list[DQAnomalyResponse]
    drift_logs: list[HistoricalDriftResponse]
    sqlite_size_bytes: int
    sqlite_budget_bytes: int
    sqlite_within_budget: bool
    upstream_sources: list[UpstreamSourceStatusResponse]
    scheduler: SchedulerHealthResponse | None = None
    latest_backup: WorkstationBackupSummaryResponse | None = None
    databases: list[DatabaseHealthSummaryResponse] = Field(default_factory=list)
    intraday: IntradaySystemHealthResponse | None = None
    core_backup_estimated_bytes: int | None = Field(
        default=None,
        description="Pre-compression size of the databases in a core hot backup now",
    )
    core_backup_required_free_bytes: int | None = Field(
        default=None,
        description="Free disk space the core hot backup's circuit breaker requires",
    )
    disk_free_bytes: int | None = Field(
        default=None, description="Free disk space on the state root volume"
    )
    ingestion_telemetry: IngestionTelemetryResponse | None = Field(
        default=None,
        description=(
            "Global AIMD concurrency, circuit breaker, and bootstrap lock telemetry"
        ),
    )
    strategy_gate_decisions: list[StrategyGateDecisionResponse] = Field(
        default_factory=list,
        description="Independent per-strategy EOD signal gate verdicts",
    )
    blocking_unresolved_count: int = Field(
        default=0,
        description="Count of unresolved L1_REJECT_WRITE / L2_QUARANTINE_ROW anomalies",
    )
    total_unresolved_count: int = Field(
        default=0,
        description="Count of all unresolved DQ anomalies across the catalog",
    )
    returned_sample_count: int = Field(
        default=0,
        description="Number of anomaly rows returned in this bounded sample",
    )
    sample_limit: int = Field(
        default=100,
        description="Maximum number of anomaly rows returned in this sample",
    )


class TriggerWaveActionRequest(BaseModel):
    """Request body for ``POST /api/v1/system/actions/trigger-wave``."""

    model_config = ConfigDict(extra="forbid")

    wave: Literal["wave4", "wave1", "wave2", "wave3", "weekly", "monthly"] = Field(
        description="Target Data Layer v2 wave to trigger immediately"
    )
    target_date: date | None = Field(
        default=None, description="Target business date (defaults to today)"
    )


class TriggerWaveActionReceiptResponse(BaseModel):
    """Execution receipt returned by ``POST /api/v1/system/actions/trigger-wave``."""

    model_config = ConfigDict(strict=True)

    action: Literal["trigger_wave"] = "trigger_wave"
    ok: bool
    wave: str
    target_date: str
    status: str
    failed_datasets: list[str] = Field(default_factory=list)
    skipped_datasets: list[str] = Field(default_factory=list)
    triggered_downstream_signal: bool = False
    backup_created: bool = False
    backup_status: str | None = None
    backup_path: str | None = None
    duration_ms: float
    detail: str | None = None


class RefetchActionRequest(BaseModel):
    """Request body for ``POST /api/v1/system/actions/refetch``."""

    model_config = ConfigDict(extra="forbid")

    dataset_key: str = Field(min_length=1, description="Target lake dataset key")
    target_date: date | None = Field(
        default=None, description="Target business date (defaults to today)"
    )
    start_date: date | None = Field(
        default=None, description="Optional range start date (defaults to target_date)"
    )
    end_date: date | None = Field(
        default=None, description="Optional range end date (defaults to target_date)"
    )
    wave: Literal["wave4", "wave1", "wave2", "wave3", "weekly", "monthly"] | None = (
        Field(default=None, description="Optional explicit wave context")
    )

    @model_validator(mode="after")
    def validate_date_range(self) -> Self:
        """Reject inverted date ranges fail-closed."""
        if (
            self.start_date is not None
            and self.end_date is not None
            and self.end_date < self.start_date
        ):
            msg = (
                f"end_date ({self.end_date.isoformat()}) must be >= "
                f"start_date ({self.start_date.isoformat()})"
            )
            raise ValueError(msg)
        return self


class RefetchActionReceiptResponse(BaseModel):
    """Execution receipt returned by ``POST /api/v1/system/actions/refetch``."""

    model_config = ConfigDict(strict=True)

    action: Literal["refetch"] = "refetch"
    ok: bool
    dataset_key: str
    status: str
    rows_fetched: int
    rows_written: int
    generation_id: int | None = None
    duration_ms: float
    detail: str | None = None


class DoctorCheckItemResponse(BaseModel):
    """Single check item from ``POST /api/v1/system/actions/doctor``."""

    model_config = ConfigDict(strict=True)

    name: str
    status: Literal["pass", "warn", "fail"]
    detail: str
    duration_ms: float


class DoctorActionReceiptResponse(BaseModel):
    """Execution receipt returned by ``POST /api/v1/system/actions/doctor``."""

    model_config = ConfigDict(strict=True)

    action: Literal["doctor"] = "doctor"
    ok: bool
    checked_at: str
    duration_ms: float
    sqlite_integrity: str
    sqlite_size_bytes: int
    sqlite_budget_bytes: int
    sqlite_within_budget: bool
    latest_backup_valid: bool | None = None
    parquet_files_checked: int
    parquet_errors: list[str] = Field(default_factory=list)
    dataset_watermarks_count: int
    open_anomaly_count: int
    recent_drift_count: int
    checks: list[DoctorCheckItemResponse]


class BackupSqliteReceiptResponse(BaseModel):
    """Execution receipt returned by ``POST /api/v1/system/actions/backup-sqlite``."""

    model_config = ConfigDict(strict=True)

    action: Literal["backup_sqlite"] = "backup_sqlite"
    ok: bool
    backup_path: str
    compression: Literal["zstd", "gzip"]
    raw_bytes: int
    compressed_bytes: int
    sha256: str
    integrity_ok: bool
    duration_ms: float
    created_at: str


class FallbackSourceActionRequest(BaseModel):
    """Request body for ``POST /api/v1/system/actions/fallback-source``."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(description="Enable or disable fuyao emergency fallback")
    reason: str | None = Field(
        default=None, max_length=240, description="Operator reason for toggle"
    )


class FallbackSourceReceiptResponse(BaseModel):
    """Execution receipt returned by ``POST /api/v1/system/actions/fallback-source``."""

    model_config = ConfigDict(strict=True)

    action: Literal["fallback_source"] = "fallback_source"
    ok: bool
    enabled: bool
    active_source: str
    reason: str | None = None
    updated_at: str
    duration_ms: float


class BootstrapActionRequest(BaseModel):
    """Request body for ``POST /api/v1/system/actions/bootstrap``."""

    model_config = ConfigDict(extra="forbid")

    start_date: date = Field(description="Historical backfill start date (YYYY-MM-DD)")
    end_date: date | None = Field(
        default=None, description="Backfill end date (defaults to today)"
    )
    datasets: list[str] | None = Field(
        default=None,
        description="Optional subset of lake datasets (defaults to all 26 tables)",
    )
    run_async: bool = Field(
        default=True,
        description="Run in a background thread and return immediately when True",
    )

    @model_validator(mode="after")
    def validate_bootstrap_range(self) -> Self:
        """Reject inverted date ranges fail-closed."""
        if self.end_date is not None and self.end_date < self.start_date:
            msg = (
                f"end_date ({self.end_date.isoformat()}) must be >= "
                f"start_date ({self.start_date.isoformat()})"
            )
            raise ValueError(msg)
        return self


class BootstrapDatasetProgressResponse(BaseModel):
    """Single dataset status inside a 26-table historical bootstrap run."""

    model_config = ConfigDict(strict=True, from_attributes=True)

    dataset_key: str
    status: Literal["pending", "running", "succeeded", "skipped", "failed"]
    rows_written: int = 0
    detail: str | None = None


class BootstrapStatusResponse(BaseModel):
    """Live progress payload for ``GET /api/v1/system/bootstrap-status`` & action."""

    model_config = ConfigDict(strict=True, from_attributes=True)

    job_id: str | None = None
    status: Literal["idle", "running", "completed", "failed"]
    start_date: str | None = None
    end_date: str | None = None
    total_datasets: int
    completed_datasets: int
    failed_datasets: int
    progress_pct: float
    current_dataset: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    error: str | None = None
    datasets: tuple[BootstrapDatasetProgressResponse, ...] = ()
