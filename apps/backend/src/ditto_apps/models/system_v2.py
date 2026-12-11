"""Pydantic request/response models for System v2 Data Health and Operator Actions."""

from __future__ import annotations

from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "BackupSqliteReceiptResponse",
    "DQAnomalyResponse",
    "DatasetHealthEntryResponse",
    "DoctorActionReceiptResponse",
    "DoctorCheckItemResponse",
    "FallbackSourceActionRequest",
    "FallbackSourceReceiptResponse",
    "HistoricalDriftResponse",
    "QueryClockBoundaryResponse",
    "RefetchActionReceiptResponse",
    "RefetchActionRequest",
    "SystemDataHealthResponse",
    "UpstreamSourceStatusResponse",
    "WaveHealthSummaryResponse",
]


class QueryClockBoundaryResponse(BaseModel):
    """Current server-side ``QueryClock`` temporal visibility boundary."""

    model_config = ConfigDict(strict=True)

    as_of_date: str
    phase: Literal["PRE_OPEN", "POST_CLOSE"]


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


class DatasetHealthEntryResponse(BaseModel):
    """Watermark and storage status for one physical Tier 1 lake dataset."""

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


class DQAnomalyResponse(BaseModel):
    """One quarantined or degraded data-quality anomaly from ``dq_anomalies``."""

    model_config = ConfigDict(strict=True)

    anomaly_id: int
    dataset_key: str
    trade_date: str | None = None
    instrument_id: int | None = None
    ts_code: str | None = None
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


class SystemDataHealthResponse(BaseModel):
    """Full System v2 data health payload for ``GET /api/v1/system/data-health``."""

    model_config = ConfigDict(strict=True)

    overall_status: Literal["healthy", "degraded", "critical"]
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
