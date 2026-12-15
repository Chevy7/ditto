"""Operational API response models."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class HealthFeatures(BaseModel):
    """Live runtime capabilities reported by liveness."""

    scheduler: bool
    backup: bool


class HealthResponse(BaseModel):
    """Liveness response."""

    status: Literal["ok"]
    service: str
    timestamp: float
    features: HealthFeatures


class ReadinessCheckResponse(BaseModel):
    """One readiness dependency result."""

    ok: bool
    detail: str


class ReadinessResponse(BaseModel):
    """Runtime readiness response."""

    status: Literal["ready", "not_ready"]
    service: str
    checks: dict[str, ReadinessCheckResponse]


class SystemFeatures(BaseModel):
    """Product capabilities exposed by the status endpoint."""

    data_collection: bool
    data_validation: bool
    backtest: bool
    trading: bool


class ObservabilityStatus(BaseModel):
    """Active observability settings."""

    level: str
    structured: bool


class SchedulerStatusSummary(BaseModel):
    """Live embedded APScheduler status surfaced on ``/api/v1/status``."""

    running: bool
    alive: bool
    timezone: str
    heartbeat_at: str | None = None
    active_wave: str | None = None


class BackupStatusSummary(BaseModel):
    """Latest workstation backup status surfaced on ``/api/v1/status``."""

    status: Literal["completed", "skipped_unchanged", "failed", "never_run"]
    profile: str | None = None
    last_backup_at: str | None = None
    checked_at: str | None = None
    compressed_bytes: int | None = None
    included_dbs: list[str] = Field(default_factory=list)
    error: str | None = None


class SystemStatusResponse(BaseModel):
    """Product runtime and deployable contract identity."""

    status: Literal["running"]
    version: str
    product_version: str
    git_sha: str
    api_contract_version: str
    api_contract_sha256: str
    environment: str
    features: SystemFeatures
    observability: ObservabilityStatus
    scheduler: SchedulerStatusSummary
    backup: BackupStatusSummary
