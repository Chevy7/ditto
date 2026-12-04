"""Wire models for the shared close-session evidence projection."""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, Field

type CloseMailEvent = Literal["overdue", "recovered"]
type CloseAlertEvent = Literal[
    "preflight_failed", "nightly_failed", "preflight_recovered"
]


class _CloseNotificationReceipt[EventT](BaseModel):
    event: EventT
    message_id: str
    checked_at: datetime
    status: Literal["not_configured", "failed", "smtp_accepted", "pending_confirmation"]
    reason: str | None = None
    gaps: tuple[str, ...] = ()


class CloseMailReceipt(_CloseNotificationReceipt[CloseMailEvent]):
    """One independently deduplicated SMTP handoff."""


class CloseAlertMailReceipt(_CloseNotificationReceipt[CloseAlertEvent]):
    """Operational alert handoff stored independently of deadline mail."""


class CloseFactorReceipt(BaseModel):
    """Verified target-day factor output within the enclosing data version."""

    derived_id: str
    version: int
    run_id: str | None = None
    candidate_count: int | None = None
    valid_value_count: int
    eligible_count: int | None = None
    missing_row_count: int | None = None
    minimum_coverage: float | None = None
    coverage_reason: str | None = None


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
    factor_outputs: tuple[CloseFactorReceipt, ...] = ()
    published_at: datetime | None = None
    publication_seconds: float | None = None
    factor_seconds: float | None = None
    factors_checked_at: datetime | None = None
    etf_data_version_id: str | None = None
    etf_published_at: datetime | None = None
    scope_issues: dict[str, str] | None = None
    scope_issue_details: dict[str, str] | None = None
    invalidated_at: datetime | None = None
    recovered_at: datetime | None = None
    workstation_baseline_issue: str | None = None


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
    """Historical 09:15 cutoff or 09:50 attempt, and latest margin evidence."""

    trade_date: date | None = None
    deadline: datetime | None = None
    status: str
    latest_status: str | None = None
    first_fetch_at: datetime | None = None
    first_fetch_checked_at: datetime | None = None
    first_fetch_status: str | None = None
    first_fetch_error: str | None = None
    morning: MarginSessionReceipt | None = None
    morning_observations: list[MarginSessionReceipt] = []
    latest: MarginSessionReceipt | None = None


class CloseReleaseReference(BaseModel):
    """Most recent usable publication as a reference when today is pending."""

    data_version_id: str
    through: date
    published_at: datetime | None = None
    verified_at: datetime | None = None


_ArchiveDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class CloseReleaseVerification(BaseModel):
    """Completed archive verification for one exact close release."""

    data_version_id: _ArchiveDigest
    scope_key: str
    trade_date: date
    verified_at: AwareDatetime
    objects: Annotated[
        dict[_ArchiveDigest, Annotated[int, Field(gt=0)]], Field(min_length=1)
    ]


class CloseAdjustmentFinding(BaseModel):
    """Provider ticker, reason and ratios for one investigation."""

    ticker: str
    reason: str
    primary_ratio: float | None = None
    secondary_ratio: float | None = None


class CloseAdjustmentAnchor(BaseModel):
    """Raw Tushare price and session used by the event calculation."""

    ticker: str
    trade_date: date
    close: float


class CloseAdjustmentReceipt(BaseModel):
    """Tushare and Fuyao adjustment evidence for a single A-share session."""

    trade_date: date
    status: Literal[
        "consistent",
        "no_events",
        "partial",
        "conflict",
        "pending",
        "secondary_unavailable",
    ]
    reason: str | None = None
    scope: Literal["a_share_adj_factor"] = "a_share_adj_factor"
    rule_version: str
    primary_source: Literal["tushare"] = "tushare"
    secondary_source: Literal["fuyao"] = "fuyao"
    primary_window_start: date
    primary_cutoff: datetime
    primary_snapshot_ids: tuple[str, ...] = ()
    target_factor_snapshot_id: str | None = None
    fuyao_sha256: str | None = None
    fuyao_observed_at: datetime | None = None
    fuyao_published_at: datetime | None = None
    completed_at: datetime
    primary_changes: int | None = None
    secondary_events: int | None = None
    paired: int | None = None
    comparable: int | None = None
    within_tolerance: int | None = None
    conflicts: int | None = None
    findings: tuple[CloseAdjustmentFinding, ...] = ()
    previous_closes: tuple[CloseAdjustmentAnchor, ...] = ()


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
    scope_status: dict[str, str] = Field(default_factory=dict)
    adjustment_reconciliation: CloseAdjustmentReceipt | None = None


class CloseScheduleEvidence(BaseModel):
    """Host-side observation of the original night run and its recovery."""

    scheduled_at: AwareDatetime
    checked_at: AwareDatetime
    status: str
    deployment_version: str | None = None
    queued_version: str | None = None
    execution_version: str | None = None
    flow_run_id: str | None = None
    original_flow_run_id: str | None = None
    missed_at: datetime | None = None
    initial_issues: tuple[str, ...] = ()
    issues: tuple[str, ...] = ()


class WorkstationBaselineStatus(BaseModel):
    """Active fixed combination and the actual dates of its inputs."""

    baseline_id: _ArchiveDigest
    scope_through: dict[str, date]
    listed_share_through: date | None = None


class WorkstationInputResponse(BaseModel):
    """Rows and provenance from one fixed workstation combination."""

    baseline_id: _ArchiveDigest
    input_identity: str | None = None
    through: date | None = None
    source_cutoff: AwareDatetime | None = None
    joint_versions: dict[str, str] | None = None
    reason: str | None = None
    rows: list[dict[str, object]]


class WorkstationInputQuery(BaseModel):
    """Select a dataset, an optional fixed baseline and the consumer's scope."""

    baseline_id: _ArchiveDigest | None = None
    scope: Literal["csi_a_share", "csi_etf_broad"] | None = None
    trade_date: date | None = None
    instrument_id: Annotated[int, Field(gt=0)] | None = None
    source_ticker: Annotated[str, Field(min_length=1, max_length=32)] | None = None
    joint: bool = Field(
        default=False, description="Require the same business date in both markets"
    )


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
    publication_history: list[ClosePublicationReceipt] = []
    last_available_release: CloseReleaseReference | None = None
    last_available_etf_release: CloseReleaseReference | None = None
    scope_verified_at: dict[str, datetime] = Field(default_factory=dict)
    margin: CloseMarginEvidence
    mail: list[CloseMailReceipt]
    deadlines: list[CloseDeadlineReceipt]
    schedule: CloseScheduleEvidence | None = None
    adjustment_reconciliation: CloseAdjustmentReceipt | None = None
    first_adjustment_reconciliation: CloseAdjustmentReceipt | None = None
    workstation_baseline: WorkstationBaselineStatus | None = None
