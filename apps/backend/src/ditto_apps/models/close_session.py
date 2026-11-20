"""Wire models for the shared close-session evidence projection."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel

type CloseMailEvent = Literal["overdue", "recovered"]


class CloseMailReceipt(BaseModel):
    """One independently deduplicated SMTP handoff."""

    event: CloseMailEvent
    message_id: str
    checked_at: datetime
    status: Literal["not_configured", "failed", "smtp_accepted", "pending_confirmation"]
    reason: str | None = None
    gaps: tuple[str, ...] = ()


class ClosePublicationReceipt(BaseModel):
    """Durable outcome for one trade date, including exact factor input."""

    trade_date: date
    checked_at: datetime
    status: Literal["waiting", "blocked", "published", "skipped"]
    reason: str | None = None
    data_version_id: str | None = None
    factor_status: Literal["waiting", "not_configured", "complete", "blocked"] = (
        "waiting"
    )
    expected_factors: int | None = None
    completed_factors: int | None = None
    published_at: datetime | None = None
    publication_seconds: float | None = None
    factor_seconds: float | None = None
    factors_checked_at: datetime | None = None


class CloseDatasetEvidence(BaseModel):
    """Target-day source rows and exact completion evidence."""

    dataset: str
    ready: bool
    reason: str | None
    snapshot_id: str | None
    request_start: str | None
    request_end: str | None
    completed_at: datetime | None
    observed_at: datetime | None
    valid_rows: int | None


class MarginSessionReceipt(BaseModel):
    """Retained evidence at one margin cutoff."""

    snapshot_id: str
    rows: int
    exchanges: list[str]
    observed_at: datetime
    completed_at: datetime


class CloseMarginEvidence(BaseModel):
    """09:15 and latest margin results for the prior session."""

    trade_date: date | None = None
    deadline: datetime | None = None
    status: str
    latest_status: str | None = None
    morning: MarginSessionReceipt | None = None
    morning_observations: list[MarginSessionReceipt] = []
    latest: MarginSessionReceipt | None = None


class CloseReleaseReference(BaseModel):
    """Most recent usable publication as a reference when today is pending."""

    data_version_id: str
    through: date
    published_at: datetime | None = None


class CloseDeadlineReceipt(BaseModel):
    """First observed facts and publication timing for a scheduled check."""

    scheduled_at: datetime
    checked_at: datetime
    status: Literal[
        "closed",
        "ready_by_deadline",
        "open_at_check",
        "published_after_deadline",
        "unknown_at_deadline",
    ]
    publication: ClosePublicationReceipt
    missing: tuple[str, ...]


class CloseReadinessResponse(BaseModel):
    """Core data arrival, publication, factors and email for one business date."""

    trade_date: date
    checked_at: datetime
    status: Literal["ready", "incomplete", "skipped"]
    calendar_status: Literal["open", "closed", "missing"]
    purpose: str
    source: str
    datasets: list[CloseDatasetEvidence]
    publication: ClosePublicationReceipt | None = None
    last_available_release: CloseReleaseReference | None = None
    margin: CloseMarginEvidence
    mail: list[CloseMailReceipt]
    deadlines: list[CloseDeadlineReceipt]
