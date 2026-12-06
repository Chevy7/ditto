"""DataCatalog query facade."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import partial
from zoneinfo import ZoneInfo

from ditto_data.catalog import (
    DataAssetRef,
    DataCatalogEntry,
    DataCatalogReader,
    default_dataset_metadata,
)
from ditto_data.catalog.dataset_spec import MARKET_ONLY_INGESTION_LOG_DATASETS
from ditto_data.catalog.exchange_fund_share import EXCHANGE_FUND_SHARE_SOURCE
from ditto_data.catalog.snapshot_completion import (
    attests_empty_provider_response,
    canonical_write_identity,
    is_completed_checkpoint,
    margin_market_row_count,
)
from ditto_data.catalog.source_health_evidence import SourceHealthEvidenceReader
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotReader
from ditto_data.ingestion.partition_state import PartitionLifecycleReader
from ditto_data.models.ingestion import (
    IngestionFailureKind,
    IngestionStatus,
    classify_ingestion_failure,
)
from ditto_data.services.metadata.calendar import CalendarService

from ditto_application.catalog_freshness import (
    CatalogFreshnessStatus,
    SourceCoverageEvidence,
    dataset_namespace,
    observation_exemption,
    observed_at,
    pledge_report_pending,
    select_source_from_coverage,
    source_coverage_evidence,
    source_coverage_for_scope,
)
from ditto_application.exceptions import AppQueryError
from ditto_application.fund_share_coverage import fund_share_quote_source
from ditto_application.queries.catalog_source_health import (
    CatalogCoverageReason,
    CatalogSourceHealth,
    CatalogSourceHealthAttentionItem,
    CatalogSourceHealthAttentionReason,
    CatalogSourceHealthAttentionReasonCount,
    CatalogSourceHealthAttentionSeverity,
    CatalogSourceHealthAttentionSeverityCount,
    CatalogSourceHealthReport,
    CatalogSourceHealthStatusCount,
    CatalogSourceHealthSummaryReport,
    CatalogSourceSelectionBlocker,
    CatalogSourceSelectionCount,
    CatalogSourceSelectionStatus,
    CatalogSourceSelectionStatusCount,
    attention_reason_counts,
    attention_required,
    attention_severity_counts,
    failover_count,
    fallback_source_counts,
    no_fallback_source_count,
    selected_source_counts,
    source_health_attention_reasons,
    source_health_for_source,
    source_health_status_counts,
    source_selection_status_counts,
)
from ditto_application.queries.catalog_source_health import (
    source_selection_blockers as build_source_selection_blockers,
)

__all__ = [
    "CatalogAsset",
    "CatalogAssetRef",
    "CatalogQueryFacade",
    "CatalogSchemaFingerprint",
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
]


@dataclass(frozen=True)
class CatalogAssetRef:
    """Application-facing catalog asset identity."""

    dataset_id: str
    namespace: str
    partition_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class CatalogSchemaFingerprint:
    """Application-facing schema fingerprint metadata."""

    schema_hash: str
    row_count: int | None
    created_at: datetime | None


@dataclass(frozen=True)
class CatalogAsset:
    """Application-facing catalog asset metadata."""

    asset: CatalogAssetRef
    storage_uri: str
    schema: CatalogSchemaFingerprint
    source: str
    freshness_at: datetime


class CatalogQueryFacade:
    """Read-only application facade over the data-owned catalog runtime."""

    def __init__(
        self,
        data_catalog_reader: DataCatalogReader,
        *,
        snapshot_reader: ProviderSnapshotReader | None = None,
        lifecycle_reader: PartitionLifecycleReader | None = None,
        source_health_reader: SourceHealthEvidenceReader | None = None,
        fund_share_assess: Callable[
            [ProviderSnapshot | None, ProviderSnapshot | None, str, str],
            tuple[bool, str | None],
        ]
        | None = None,
        stored_rows: Callable[[str, str], int | None] | None = None,
        calendar: CalendarService | None = None,
    ) -> None:
        self._data_catalog_reader = data_catalog_reader
        self._snapshot_reader = snapshot_reader
        self._lifecycle_reader = lifecycle_reader
        self._source_health_reader = source_health_reader
        self._fund_share_assess = fund_share_assess
        self._stored_rows = stored_rows
        self._calendar = calendar

    def list_assets(
        self,
        *,
        namespace: str | None = None,
        dataset_id: str | None = None,
    ) -> tuple[CatalogAsset, ...]:
        """Return catalog assets, optionally filtered by namespace and dataset ID."""
        entries = self._data_catalog_reader.list_assets(namespace=namespace)
        if dataset_id is not None:
            entries = tuple(e for e in entries if e.asset.dataset_id == dataset_id)
        assets = tuple(_to_catalog_asset(entry) for entry in entries)
        return tuple(sorted(assets, key=_catalog_asset_sort_key))

    def get_asset(
        self,
        *,
        namespace: str,
        dataset_id: str,
        partition_keys: tuple[str, ...] = (),
    ) -> CatalogAsset | None:
        """Return one catalog asset by exact identity if registered."""
        entry = self._data_catalog_reader.get_asset(
            DataAssetRef(
                dataset_id=dataset_id,
                namespace=namespace,
                partition_keys=partition_keys,
            )
        )
        if entry is None:
            return None
        return _to_catalog_asset(entry)

    def get_source_health_report(
        self,
        *,
        dataset_id: str,
        trade_date: str,
        available_sources: tuple[str, ...],
    ) -> CatalogSourceHealthReport:
        """Return per-source catalog evidence used by automatic source selection."""
        normalized_sources = tuple(
            dict.fromkeys(source.lower() for source in available_sources)
        )
        if not normalized_sources:
            msg = "available_sources must not be empty"
            raise AppQueryError(msg)
        evidence = self._source_coverage(
            (dataset_id,), (trade_date,), normalized_sources
        )
        return self._source_health_report(
            dataset_id, trade_date, normalized_sources, evidence
        )

    def latest_source_health_date(self) -> str:
        """Choose the most recent applicable A-share session for the overview."""
        now = datetime.now(ZoneInfo("Asia/Shanghai"))
        day = now.date() - timedelta(days=now.time() < time(15))
        dates = (
            self._calendar.list_trading_days(
                (day - timedelta(days=31)).isoformat(), day.isoformat()
            )
            if self._calendar is not None
            else ()
        )
        if not dates:
            raise AppQueryError("source health requires a populated trading calendar")
        return max(dates)

    def _source_health_report(
        self,
        dataset_id: str,
        trade_date: str,
        normalized_sources: tuple[str, ...],
        evidence: Mapping[tuple[str, str, str], SourceCoverageEvidence],
    ) -> CatalogSourceHealthReport:
        metadata = default_dataset_metadata().get(dataset_id)
        candidate_sources = _supported_sources(dataset_id, normalized_sources)
        default_source = (
            metadata.default_source
            if metadata is not None and metadata.default_source in candidate_sources
            else candidate_sources[0]
            if candidate_sources
            else normalized_sources[0]
        )
        assessments = tuple(
            evidence[dataset_id, source, trade_date]
            for source in candidate_sources
            if (dataset_id, source, trade_date) in evidence
        )
        selected_source = select_source_from_coverage(assessments, default_source)
        source_health = tuple(
            self._to_source_health(
                dataset_id=dataset_id,
                source=source,
                trade_date=trade_date,
                evidence=evidence.get((dataset_id, source, trade_date)),
                quote_evidence=evidence.get(("etf_daily", source, trade_date)),
            )
            for source in candidate_sources
        )
        if (
            dataset_id == "fund_share"
            and (
                archive := evidence.get(
                    (dataset_id, EXCHANGE_FUND_SHARE_SOURCE, trade_date)
                )
            )
            is not None
            and archive.snapshot is not None
        ):
            archive_health = self._to_source_health(
                dataset_id=dataset_id,
                source=archive.source,
                trade_date=trade_date,
                evidence=archive,
                quote_evidence=evidence.get(
                    ("etf_daily", fund_share_quote_source(archive.source), trade_date)
                ),
            )
            candidate_sources = (*candidate_sources, archive.source)
            source_health = (*source_health, archive_health)
            if archive_health.freshness_status == "fresh":
                selected_source = archive.source
        fallback_sources = tuple(
            source for source in candidate_sources if source != default_source
        )
        unsupported_sources = tuple(
            source
            for source in normalized_sources
            if source not in candidate_sources and source != "config"
        )
        failover_from_default = selected_source != default_source
        selected_source_health = source_health_for_source(
            source_health,
            selected_source,
        )
        selected_freshness_status = selected_source_health.freshness_status
        source_selection_blockers = build_source_selection_blockers(
            selected_source_health
        )
        source_selection_status: CatalogSourceSelectionStatus = (
            "blocked" if source_selection_blockers else "ready"
        )
        attention_reasons = source_health_attention_reasons(
            selected_freshness_status=selected_freshness_status,
            failover_from_default=failover_from_default,
            fallback_sources=fallback_sources,
            unsupported_sources=unsupported_sources,
        )
        return CatalogSourceHealthReport(
            dataset_id=dataset_id,
            namespace=dataset_namespace(dataset_id),
            trade_date=trade_date,
            default_source=default_source,
            selected_source=selected_source,
            selected_freshness_status=selected_freshness_status,
            selected_source_health=selected_source_health,
            source_selection_status=source_selection_status,
            source_selection_blockers=source_selection_blockers,
            attention_reasons=attention_reasons,
            sources=source_health,
            unsupported_sources=unsupported_sources,
            failover_from_default=failover_from_default,
            fallback_sources=fallback_sources,
        )

    def get_source_health_summary(
        self,
        *,
        dataset_ids: tuple[str, ...],
        trade_dates: tuple[str, ...],
        available_sources: tuple[str, ...],
    ) -> CatalogSourceHealthSummaryReport:
        """Return aggregated source-health evidence for datasets and dates."""
        normalized_dataset_ids = _dedupe_tuple(dataset_ids)
        if not normalized_dataset_ids:
            msg = "dataset_ids must not be empty"
            raise AppQueryError(msg)
        normalized_trade_dates = _dedupe_tuple(trade_dates)
        if not normalized_trade_dates:
            msg = "trade_dates must not be empty"
            raise AppQueryError(msg)
        normalized_sources = _dedupe_tuple(
            tuple(source.lower() for source in available_sources)
        )
        if not normalized_sources:
            msg = "available_sources must not be empty"
            raise AppQueryError(msg)

        evidence = self._source_coverage(
            normalized_dataset_ids, normalized_trade_dates, normalized_sources
        )
        reports = tuple(
            self._source_health_report(
                dataset_id, trade_date, normalized_sources, evidence
            )
            for dataset_id in normalized_dataset_ids
            for trade_date in normalized_trade_dates
        )
        status_counts = source_health_status_counts(reports)
        selected_counts = selected_source_counts(reports)
        required_attention = attention_required(reports)
        return CatalogSourceHealthSummaryReport(
            dataset_ids=normalized_dataset_ids,
            trade_dates=normalized_trade_dates,
            available_sources=normalized_sources,
            total_reports=len(reports),
            status_counts=status_counts,
            selected_source_counts=selected_counts,
            attention_required=required_attention,
            reports=reports,
            source_selection_status_counts=source_selection_status_counts(reports),
            failover_count=failover_count(reports),
            no_fallback_source_count=no_fallback_source_count(reports),
            fallback_source_counts=fallback_source_counts(reports),
            attention_reason_counts=attention_reason_counts(reports),
            attention_severity_counts=attention_severity_counts(required_attention),
        )

    def _source_coverage(
        self,
        datasets: tuple[str, ...],
        days: tuple[str, ...],
        sources: tuple[str, ...],
    ) -> Mapping[tuple[str, str, str], SourceCoverageEvidence]:
        keys = tuple(
            (dataset, source)
            for dataset in datasets
            for source in _supported_sources(dataset, sources)
        )
        if self._fund_share_assess is not None:
            quote_keys = (
                ("etf_daily", source)
                for dataset, source in keys
                if dataset == "fund_share"
            )
            keys = tuple(dict.fromkeys((*keys, *quote_keys)))
            if ("fund_share", "tushare") in keys:
                keys = (*keys, ("fund_share", EXCHANGE_FUND_SHARE_SOURCE))
        if self._source_health_reader is not None:
            evidence = source_coverage_for_scope(self._source_health_reader, keys, days)
        elif self._snapshot_reader is not None and self._lifecycle_reader is not None:
            coverage_for_date = partial(
                source_coverage_evidence, self._snapshot_reader, self._lifecycle_reader
            )
            evidence = {
                (dataset, source, day): coverage_for_date(
                    dataset=dataset, source=source, trade_date=day
                )
                for dataset, source in keys
                for day in days
            }
        else:
            evidence = {}
        if ("etf_reference", "config") in keys:
            evidence.update(self._reference_coverage(days))
        return evidence

    def _reference_coverage(
        self, days: tuple[str, ...]
    ) -> dict[tuple[str, str, str], SourceCoverageEvidence]:
        """An observed static reference carries forward within its freshness SLA."""
        if self._snapshot_reader is None or self._lifecycle_reader is None:
            return {}
        spec = default_dataset_metadata()["etf_reference"]
        sla = spec.freshness_sla_hours
        if sla is None:
            return {}
        results: dict[tuple[str, str, str], SourceCoverageEvidence] = {}
        zone = ZoneInfo("Asia/Shanghai")
        samples = self._snapshot_reader.list_snapshots(
            dataset_id="etf_reference", source="config"
        )
        samples_by_id = {item.snapshot_id: item for item in samples}
        completed = [
            (snapshot, checkpoint.updated_at)
            for checkpoint in self._lifecycle_reader.list_complete(
                dataset_id="etf_reference", source="config"
            )
            if (snapshot := samples_by_id.get(checkpoint.complete_evidence_id or ""))
            is not None
            and is_completed_checkpoint(checkpoint, snapshot, None)
        ]
        now = datetime.now(zone)
        for day in days:
            cutoff = min(
                datetime.combine(date.fromisoformat(day), time.max, tzinfo=zone),
                now,
            )
            visible = [
                (moment, snapshot)
                for snapshot, completed_at in completed
                if snapshot.request_end <= day and completed_at <= cutoff
                for moment in snapshot.observations
                if moment <= cutoff
            ]
            key = ("etf_reference", "config", day)
            if visible:
                observation, snapshot = max(
                    visible, key=lambda pair: (pair[0], pair[1].snapshot_id)
                )
                status = (
                    "fresh" if cutoff - observation <= timedelta(hours=sla) else "stale"
                )
                results[key] = SourceCoverageEvidence(
                    "config", status, sla, snapshot, observation, snapshot
                )
            else:
                results[key] = SourceCoverageEvidence("config", "missing", sla)
        return results

    def _to_source_health(
        self,
        *,
        dataset_id: str,
        source: str,
        trade_date: str,
        evidence: SourceCoverageEvidence | None,
        quote_evidence: SourceCoverageEvidence | None,
    ) -> CatalogSourceHealth:
        """Present consumption qualification from the selected completion facts."""
        if evidence is None:
            return CatalogSourceHealth(
                source=source,
                supported=True,
                freshness_status="missing",
                freshness_sla_hours=None,
                coverage_reason="unknown",
            )
        snapshot = evidence.snapshot
        status, coverage_gap = self._etf_coverage(
            dataset_id, trade_date, evidence, quote_evidence
        )
        stored_row_count = (
            self._stored_rows(dataset_id, trade_date)
            if self._stored_rows is not None
            and source in ("tushare", EXCHANGE_FUND_SHARE_SOURCE)
            else None
        )
        reason = self._coverage_reason(
            dataset_id, trade_date, evidence, status, stored_row_count
        )
        if reason in {
            "cycle_not_applicable",
            "pending_publication",
            "regime_not_applicable",
            "registered_not_live",
            "market_closed",
        }:
            status = "not_applicable"
        elif reason in {"stored_pending_verification", "partial_market"}:
            status = "stale"
        log = evidence.latest_log
        error_code = log.error_code if log else None
        return CatalogSourceHealth(
            source=source,
            supported=True,
            freshness_status=status,
            freshness_sla_hours=evidence.sla_hours,
            freshness_at=_source_health_time(dataset_id, evidence),
            storage_uri=snapshot.payload_uri if snapshot is not None else None,
            schema_hash=(
                snapshot.schema_fingerprint or snapshot.schema_version
                if snapshot is not None
                else None
            ),
            row_count=_source_health_rows(snapshot, trade_date),
            coverage_gap=coverage_gap,
            coverage_reason=reason,
            stored_row_count=stored_row_count,
            last_error_code=error_code,
            last_error_permanent=(
                classify_ingestion_failure(error_code) is IngestionFailureKind.PERMANENT
                if log is not None and log.status == IngestionStatus.FAIL
                else None
            ),
        )

    def _etf_coverage(
        self,
        dataset: str,
        day: str,
        evidence: SourceCoverageEvidence,
        quotes: SourceCoverageEvidence | None,
    ) -> tuple[CatalogFreshnessStatus, str | None]:
        if (
            dataset == "etf_daily"
            and evidence.source == "tushare"
            and evidence.status == "stale"
        ):
            return "stale", "ETF 行情市场回执的原始候选分类待验。"
        if dataset != "fund_share":
            return evidence.status, None
        if self._fund_share_assess is None:
            return ("stale" if evidence.snapshot is not None else evidence.status), None
        qualified, gap = self._fund_share_assess(
            evidence.snapshot, quotes.snapshot if quotes else None, evidence.source, day
        )
        if gap is not None:
            return "stale", gap
        if qualified:
            return evidence.status, None
        return (
            "stale" if evidence.snapshot is not None else evidence.status,
            "ETF 市场份额完成回执待核验。",
        )

    def _coverage_reason(
        self,
        dataset: str,
        day: str,
        evidence: SourceCoverageEvidence,
        status: CatalogFreshnessStatus,
        stored_rows: int | None,
    ) -> CatalogCoverageReason | None:
        if dataset == "etf_dividend":
            return "registered_not_live"
        if status == "fresh":
            return (
                "no_events"
                if evidence.snapshot
                and attests_empty_provider_response(evidence.snapshot)
                else None
            )
        metadata = default_dataset_metadata().get(dataset)
        if (
            metadata is not None
            and metadata.schedule == "trading_days"
            and dataset != "etf_reference"
            and self._calendar is not None
        ):
            calendar_rows = self._calendar.list_calendar_range(
                day, day, only_open=False
            )
            if calendar_rows.height == 1 and calendar_rows["is_open"].item() is False:
                return "market_closed"
        trading_days = self._calendar.list_trading_days if self._calendar else None
        reason = observation_exemption(
            dataset, day, trading_days
        ) or _incomplete_reason(dataset, evidence, stored_rows)
        if (
            dataset == "pledge_ratio"
            and reason in {"never_attempted", "suspected_supply_stop"}
            and pledge_report_pending(
                day, datetime.now(ZoneInfo("Asia/Shanghai")).date()
            )
        ):
            return "pending_publication"
        return reason


def _incomplete_reason(
    dataset: str, evidence: SourceCoverageEvidence, stored_rows: int | None
) -> CatalogCoverageReason:
    log = evidence.latest_log
    error = log.error_code if log is not None else None
    if error in {"ETF_COVERAGE_PENDING", "MARGIN_COVERAGE_PENDING"}:
        return "partial_market"
    if (
        evidence.write_pending
        or (stored_rows or 0) > 0
        or (log is not None and (log.rows or 0) > 0)
    ):
        return "stored_pending_verification"
    if dataset == "pledge_ratio" and error == "EMPTY_DATA_UNEXPECTED":
        return "suspected_supply_stop"
    if error in {
        "FETCH_ERROR",
        "NETWORK_ERROR",
        "RATE_LIMIT",
        "SOURCE_AUTH_ERROR",
        "SOURCE_PERMISSION_DENIED",
        "CHUNK_DAY_FETCH_FAILED",
    }:
        return "fetch_failed"
    return "unknown" if evidence.observed else "never_attempted"


def _supported_sources(dataset: str, sources: tuple[str, ...]) -> tuple[str, ...]:
    metadata = default_dataset_metadata().get(dataset)
    supported = metadata.supported_sources if metadata is not None else sources
    return tuple(source for source in supported if source in sources)


def _source_health_rows(
    snapshot: ProviderSnapshot | None, trade_date: str
) -> int | None:
    if snapshot is None:
        return None
    if snapshot.dataset_id == "margin_trading":
        return margin_market_row_count(snapshot, trade_date)
    if snapshot.dataset_id in MARKET_ONLY_INGESTION_LOG_DATASETS:
        written = canonical_write_identity(snapshot)
        return written[1] if written is not None else None
    return snapshot.row_count


def _source_health_time(
    dataset: str, evidence: SourceCoverageEvidence
) -> datetime | None:
    if dataset == "etf_reference" or dataset in MARKET_ONLY_INGESTION_LOG_DATASETS:
        return evidence.completed_at
    return observed_at(evidence.snapshot) if evidence.snapshot is not None else None


def _to_catalog_asset(entry: DataCatalogEntry) -> CatalogAsset:
    return CatalogAsset(
        asset=CatalogAssetRef(
            dataset_id=entry.asset.dataset_id,
            namespace=entry.asset.namespace,
            partition_keys=entry.asset.partition_keys,
        ),
        storage_uri=entry.storage_uri,
        schema=CatalogSchemaFingerprint(
            schema_hash=entry.schema.schema_hash,
            row_count=entry.schema.row_count,
            created_at=entry.schema.created_at,
        ),
        source=entry.source,
        freshness_at=entry.freshness_at,
    )


def _catalog_asset_sort_key(asset: CatalogAsset) -> tuple[str, str, tuple[str, ...]]:
    return (
        asset.asset.namespace,
        asset.asset.dataset_id,
        asset.asset.partition_keys,
    )


def _dedupe_tuple(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))
