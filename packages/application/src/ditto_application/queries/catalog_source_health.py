"""Source-health DTOs, freshness assessment, and pure rollup helpers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from ditto_data.catalog import (
    DataCatalogEntry,
    DataCatalogReader,
    default_dataset_metadata,
)

__all__ = [
    "CatalogCoverageReason",
    "CatalogFreshnessAssessment",
    "CatalogFreshnessStatus",
    "CatalogSourceHealth",
    "CatalogSourceHealthAttentionItem",
    "CatalogSourceHealthAttentionReason",
    "CatalogSourceHealthAttentionReasonCount",
    "CatalogSourceHealthAttentionSeverity",
    "CatalogSourceHealthAttentionSeverityCount",
    "CatalogSourceHealthReport",
    "CatalogSourceHealthStatusCount",
    "CatalogSourceHealthSummaryReport",
    "CatalogSourceSelectionBlocker",
    "CatalogSourceSelectionCount",
    "CatalogSourceSelectionStatus",
    "CatalogSourceSelectionStatusCount",
    "assess_catalog_freshness",
    "attention_reason_counts",
    "attention_required",
    "attention_severity_counts",
    "failover_count",
    "fallback_source_counts",
    "latest_catalog_entry_for_dataset",
    "no_fallback_source_count",
    "selected_source_counts",
    "source_health_attention_reasons",
    "source_health_attention_severity",
    "source_health_for_source",
    "source_health_status_counts",
    "source_selection_blockers",
    "source_selection_status_counts",
]

type CatalogFreshnessStatus = Literal["fresh", "stale", "missing", "not_applicable"]
type CatalogSourceHealthAttentionReason = Literal[
    "selected_source_missing",
    "selected_source_stale",
    "selected_source_not_applicable",
    "default_source_failover",
    "no_fallback_source",
    "unsupported_sources_present",
]
type CatalogSourceHealthAttentionSeverity = Literal["critical", "warning", "info"]
type CatalogSourceSelectionBlocker = Literal["selected_source_unsupported"]
type CatalogSourceSelectionStatus = Literal["ready", "blocked"]
type CatalogCoverageReason = Literal[
    "cycle_not_applicable",
    "market_closed",
    "regime_not_applicable",
    "no_events",
    "stored_pending_verification",
    "partial_market",
    "fetch_failed",
    "never_attempted",
    "pending_publication",
    "suspected_supply_stop",
    "registered_not_live",
    "unknown",
]


@dataclass(frozen=True, slots=True)
class CatalogFreshnessAssessment:
    """Catalog freshness classification against configured dataset SLA."""

    status: CatalogFreshnessStatus
    sla_hours: int | None


def latest_catalog_entry_for_dataset(
    reader: DataCatalogReader | None,
    dataset: str,
) -> DataCatalogEntry | None:
    """Return the most recently refreshed catalog entry matching ``dataset``."""
    if reader is None:
        return None
    matches = [
        entry for entry in reader.list_assets() if entry.asset.dataset_id == dataset
    ]
    if not matches:
        return None
    return max(matches, key=lambda entry: entry.freshness_at)


def assess_catalog_freshness(
    *,
    dataset: str,
    catalog_entry: DataCatalogEntry | None,
    now: Callable[[], datetime] | None = None,
) -> CatalogFreshnessAssessment:
    """Evaluate freshness of one catalog entry against metadata SLA."""
    metadata = default_dataset_metadata().get(dataset)
    sla_hours = metadata.freshness_sla_hours if metadata is not None else None
    if sla_hours is None:
        return CatalogFreshnessAssessment(status="not_applicable", sla_hours=None)
    if catalog_entry is None:
        return CatalogFreshnessAssessment(status="missing", sla_hours=sla_hours)
    current = (now or _utcnow)()
    entry_time = (
        catalog_entry.freshness_at.astimezone(UTC)
        if catalog_entry.freshness_at.tzinfo is not None
        else catalog_entry.freshness_at.replace(tzinfo=UTC)
    )
    current_utc = (
        current.astimezone(UTC)
        if current.tzinfo is not None
        else current.replace(tzinfo=UTC)
    )
    status: CatalogFreshnessStatus = (
        "fresh" if current_utc - entry_time <= timedelta(hours=sla_hours) else "stale"
    )
    return CatalogFreshnessAssessment(status=status, sla_hours=sla_hours)


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class CatalogSourceHealth:
    """Per-source catalog freshness evidence for one dataset/date."""

    source: str
    supported: bool
    freshness_status: CatalogFreshnessStatus
    freshness_sla_hours: int | None
    freshness_at: datetime | None = None
    storage_uri: str | None = None
    schema_hash: str | None = None
    row_count: int | None = None
    coverage_gap: str | None = None
    coverage_reason: CatalogCoverageReason | None = None
    stored_row_count: int | None = None
    last_error_code: str | None = None
    last_error_permanent: bool | None = None


@dataclass(frozen=True)
class CatalogSourceHealthReport:
    """Application-facing source health report for `source=auto` decisions."""

    dataset_id: str
    namespace: str
    trade_date: str
    default_source: str
    selected_source: str
    selected_freshness_status: CatalogFreshnessStatus
    selected_source_health: CatalogSourceHealth
    source_selection_status: CatalogSourceSelectionStatus
    source_selection_blockers: tuple[CatalogSourceSelectionBlocker, ...]
    attention_reasons: tuple[CatalogSourceHealthAttentionReason, ...]
    sources: tuple[CatalogSourceHealth, ...]
    unsupported_sources: tuple[str, ...] = ()
    failover_from_default: bool = False
    fallback_sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatalogSourceHealthStatusCount:
    """Aggregated freshness status count across source-health reports."""

    status: CatalogFreshnessStatus
    count: int


@dataclass(frozen=True)
class CatalogSourceSelectionCount:
    """Aggregated selected-source count across source-health reports."""

    source: str
    count: int


@dataclass(frozen=True)
class CatalogSourceSelectionStatusCount:
    """Aggregated source-selection readiness count across reports."""

    status: CatalogSourceSelectionStatus
    count: int


@dataclass(frozen=True)
class CatalogSourceHealthAttentionReasonCount:
    """Aggregated attention reason count across source-health reports."""

    reason: CatalogSourceHealthAttentionReason
    count: int


@dataclass(frozen=True)
class CatalogSourceHealthAttentionSeverityCount:
    """Aggregated attention severity count across source-health reports."""

    severity: CatalogSourceHealthAttentionSeverity
    count: int


@dataclass(frozen=True)
class CatalogSourceHealthAttentionItem:
    """One source-health summary item that needs operator attention."""

    dataset_id: str
    namespace: str
    trade_date: str
    default_source: str
    selected_source: str
    selected_freshness_status: CatalogFreshnessStatus
    selected_source_health: CatalogSourceHealth
    attention_reasons: tuple[CatalogSourceHealthAttentionReason, ...]
    attention_severity: CatalogSourceHealthAttentionSeverity
    source_selection_status: CatalogSourceSelectionStatus = "ready"
    source_selection_blockers: tuple[CatalogSourceSelectionBlocker, ...] = ()
    unsupported_sources: tuple[str, ...] = ()
    failover_from_default: bool = False
    fallback_sources: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatalogSourceHealthSummaryReport:
    """Aggregated source-health report for backend diagnostics."""

    dataset_ids: tuple[str, ...]
    trade_dates: tuple[str, ...]
    available_sources: tuple[str, ...]
    total_reports: int
    status_counts: tuple[CatalogSourceHealthStatusCount, ...]
    selected_source_counts: tuple[CatalogSourceSelectionCount, ...]
    attention_required: tuple[CatalogSourceHealthAttentionItem, ...]
    reports: tuple[CatalogSourceHealthReport, ...]
    source_selection_status_counts: tuple[CatalogSourceSelectionStatusCount, ...] = ()
    failover_count: int = 0
    no_fallback_source_count: int = 0
    fallback_source_counts: tuple[CatalogSourceSelectionCount, ...] = ()
    attention_reason_counts: tuple[CatalogSourceHealthAttentionReasonCount, ...] = ()
    attention_severity_counts: tuple[
        CatalogSourceHealthAttentionSeverityCount, ...
    ] = ()


def source_health_status_counts(
    reports: tuple[CatalogSourceHealthReport, ...],
) -> tuple[CatalogSourceHealthStatusCount, ...]:
    """Return fixed-order freshness status counts across reports."""
    counts: dict[CatalogFreshnessStatus, int] = {
        "fresh": 0,
        "stale": 0,
        "missing": 0,
        "not_applicable": 0,
    }
    for report in reports:
        counts[report.selected_freshness_status] += 1
    return tuple(
        CatalogSourceHealthStatusCount(status=status, count=count)
        for status, count in counts.items()
    )


def selected_source_counts(
    reports: tuple[CatalogSourceHealthReport, ...],
) -> tuple[CatalogSourceSelectionCount, ...]:
    """Return selected-source counts across source-health reports."""
    counts: dict[str, int] = {}
    for report in reports:
        counts[report.selected_source] = counts.get(report.selected_source, 0) + 1
    return tuple(
        CatalogSourceSelectionCount(source=source, count=counts[source])
        for source in sorted(counts)
    )


def source_selection_status_counts(
    reports: tuple[CatalogSourceHealthReport, ...],
) -> tuple[CatalogSourceSelectionStatusCount, ...]:
    """Return fixed-order selected-source readiness counts."""
    counts: dict[CatalogSourceSelectionStatus, int] = {
        "ready": 0,
        "blocked": 0,
    }
    for report in reports:
        counts[report.source_selection_status] += 1
    return tuple(
        CatalogSourceSelectionStatusCount(status=status, count=counts[status])
        for status in counts
    )


def attention_required(
    reports: tuple[CatalogSourceHealthReport, ...],
) -> tuple[CatalogSourceHealthAttentionItem, ...]:
    """Return severity-ranked source-health attention items."""
    return tuple(
        CatalogSourceHealthAttentionItem(
            dataset_id=report.dataset_id,
            namespace=report.namespace,
            trade_date=report.trade_date,
            default_source=report.default_source,
            selected_source=report.selected_source,
            selected_freshness_status=status,
            selected_source_health=selected_source_health,
            attention_reasons=report.attention_reasons,
            attention_severity=source_health_attention_severity(
                report.attention_reasons
            ),
            source_selection_status=report.source_selection_status,
            source_selection_blockers=report.source_selection_blockers,
            unsupported_sources=report.unsupported_sources,
            failover_from_default=report.failover_from_default,
            fallback_sources=report.fallback_sources,
        )
        for report in reports
        for selected_source_health in (report.selected_source_health,)
        for status in (selected_source_health.freshness_status,)
        if report.attention_reasons
    )


def failover_count(reports: tuple[CatalogSourceHealthReport, ...]) -> int:
    """Return number of reports where selected source differs from default source."""
    return sum(1 for report in reports if report.failover_from_default)


def no_fallback_source_count(reports: tuple[CatalogSourceHealthReport, ...]) -> int:
    """Return number of reports without non-default fallback candidates."""
    return sum(1 for report in reports if not report.fallback_sources)


def fallback_source_counts(
    reports: tuple[CatalogSourceHealthReport, ...],
) -> tuple[CatalogSourceSelectionCount, ...]:
    """Return counts for non-default fallback candidate sources."""
    counts: dict[str, int] = {}
    for report in reports:
        for source in report.fallback_sources:
            counts[source] = counts.get(source, 0) + 1
    return tuple(
        CatalogSourceSelectionCount(source=source, count=counts[source])
        for source in sorted(counts)
    )


def attention_reason_counts(
    reports: tuple[CatalogSourceHealthReport, ...],
) -> tuple[CatalogSourceHealthAttentionReasonCount, ...]:
    """Return sorted attention reason counts across reports."""
    counts: dict[CatalogSourceHealthAttentionReason, int] = {}
    for report in reports:
        for reason in report.attention_reasons:
            counts[reason] = counts.get(reason, 0) + 1
    return tuple(
        CatalogSourceHealthAttentionReasonCount(
            reason=reason,
            count=counts[reason],
        )
        for reason in sorted(counts)
    )


def attention_severity_counts(
    attention_items: tuple[CatalogSourceHealthAttentionItem, ...],
) -> tuple[CatalogSourceHealthAttentionSeverityCount, ...]:
    """Return fixed-order attention severity counts."""
    severity_order: tuple[CatalogSourceHealthAttentionSeverity, ...] = (
        "critical",
        "warning",
        "info",
    )
    counts = dict.fromkeys(severity_order, 0)
    for item in attention_items:
        counts[item.attention_severity] += 1
    return tuple(
        CatalogSourceHealthAttentionSeverityCount(
            severity=severity,
            count=counts[severity],
        )
        for severity in severity_order
    )


def source_health_for_source(
    sources: tuple[CatalogSourceHealth, ...],
    selected_source: str,
) -> CatalogSourceHealth:
    """Return selected source evidence, or an unsupported missing placeholder."""
    for source in sources:
        if source.source == selected_source:
            return source
    return CatalogSourceHealth(
        source=selected_source,
        supported=False,
        freshness_status="missing",
        freshness_sla_hours=None,
        coverage_reason="unknown",
    )


def source_selection_blockers(
    selected_source_health: CatalogSourceHealth,
) -> tuple[CatalogSourceSelectionBlocker, ...]:
    """Return selected-source readiness blockers."""
    if not selected_source_health.supported:
        return ("selected_source_unsupported",)
    return ()


def source_health_attention_reasons(
    *,
    selected_freshness_status: CatalogFreshnessStatus,
    failover_from_default: bool,
    fallback_sources: tuple[str, ...],
    unsupported_sources: tuple[str, ...],
) -> tuple[CatalogSourceHealthAttentionReason, ...]:
    """Return stable source-health attention reason codes."""
    reasons: list[CatalogSourceHealthAttentionReason] = []
    if selected_freshness_status == "stale":
        reasons.append("selected_source_stale")
    elif selected_freshness_status == "missing":
        reasons.append("selected_source_missing")
    elif selected_freshness_status == "not_applicable":
        reasons.append("selected_source_not_applicable")

    if failover_from_default:
        reasons.append("default_source_failover")
    if selected_freshness_status in {"missing", "stale"} and not fallback_sources:
        reasons.append("no_fallback_source")
    if unsupported_sources:
        reasons.append("unsupported_sources_present")
    return tuple(reasons)


def source_health_attention_severity(
    reasons: tuple[CatalogSourceHealthAttentionReason, ...],
) -> CatalogSourceHealthAttentionSeverity:
    """Return the highest source-health attention severity for reason codes."""
    critical_reasons: frozenset[CatalogSourceHealthAttentionReason] = frozenset(
        {
            "selected_source_missing",
            "selected_source_stale",
        }
    )
    warning_reasons: frozenset[CatalogSourceHealthAttentionReason] = frozenset(
        {
            "default_source_failover",
            "no_fallback_source",
        }
    )
    if any(reason in critical_reasons for reason in reasons):
        return "critical"
    if any(reason in warning_reasons for reason in reasons):
        return "warning"
    return "info"
