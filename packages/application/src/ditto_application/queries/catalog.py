"""DataCatalog query facade."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime

from ditto_data.catalog import (
    DataAssetRef,
    DataCatalogEntry,
    DataCatalogReader,
    default_dataset_metadata,
)
from ditto_data.catalog.dataset_spec import MARKET_ONLY_INGESTION_LOG_DATASETS
from ditto_data.catalog.snapshot_completion import (
    canonical_write_identity,
    margin_market_row_count,
)
from ditto_data.catalog.source_health_evidence import SourceHealthEvidenceReader
from ditto_data.catalog.source_snapshot import ProviderSnapshot, ProviderSnapshotReader
from ditto_data.ingestion.partition_state import PartitionLifecycleReader

from ditto_application.catalog_freshness import (
    SourceCoverageEvidence,
    dataset_namespace,
    observed_at,
    select_source_from_coverage,
    source_coverage_evidence,
    source_coverage_for_scope,
)
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.catalog_source_health import (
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
        fund_share_qualifies: Callable[[ProviderSnapshot, str], bool] | None = None,
        fund_share_gap: Callable[[str, str], str | None] | None = None,
    ) -> None:
        self._data_catalog_reader = data_catalog_reader
        self._snapshot_reader = snapshot_reader
        self._lifecycle_reader = lifecycle_reader
        self._source_health_reader = source_health_reader
        self._fund_share_assess = fund_share_assess
        self._fund_share_qualifies = fund_share_qualifies
        self._fund_share_gap = fund_share_gap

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
        fallback_sources = tuple(
            source for source in candidate_sources if source != default_source
        )
        unsupported_sources = tuple(
            source for source in normalized_sources if source not in candidate_sources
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
        if self._source_health_reader is not None:
            if self._fund_share_assess is not None:
                keys = tuple(
                    dict.fromkeys(
                        (
                            *keys,
                            *(
                                ("etf_daily", source)
                                for dataset, source in keys
                                if dataset == "fund_share"
                            ),
                        )
                    )
                )
            return source_coverage_for_scope(self._source_health_reader, keys, days)
        if self._snapshot_reader is None or self._lifecycle_reader is None:
            return {}
        return {
            (dataset, source, day): source_coverage_evidence(
                self._snapshot_reader,
                self._lifecycle_reader,
                dataset=dataset,
                source=source,
                trade_date=day,
            )
            for dataset, source in keys
            for day in days
        }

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
            )
        snapshot = evidence.snapshot
        status = evidence.status
        freshness_at = observed_at(snapshot) if snapshot is not None else None
        row_count = _source_health_rows(snapshot, trade_date)
        if snapshot is not None and dataset_id in MARKET_ONLY_INGESTION_LOG_DATASETS:
            freshness_at = evidence.completed_at
        coverage_gap = None
        if dataset_id == "fund_share":
            if self._fund_share_assess is not None:
                qualifies, coverage_gap = self._fund_share_assess(
                    snapshot,
                    quote_evidence.snapshot if quote_evidence else None,
                    source,
                    trade_date,
                )
            else:
                qualifies = (
                    snapshot is not None
                    and self._fund_share_qualifies is not None
                    and self._fund_share_qualifies(snapshot, trade_date)
                )
                if self._fund_share_gap is not None:
                    coverage_gap = self._fund_share_gap(source, trade_date)
            if snapshot is not None and not qualifies:
                status = "stale"
        if coverage_gap is not None:
            status = "stale"
        elif dataset_id == "etf_daily" and source == "tushare" and status == "stale":
            coverage_gap = "ETF 行情市场回执的原始候选分类待验。"
        elif (
            dataset_id == "fund_share"
            and (
                self._fund_share_gap is not None or self._fund_share_assess is not None
            )
            and status != "fresh"
        ):
            coverage_gap = "报价 ETF 的已存份额已覆盖。市场范围完成回执待核验。"
        return CatalogSourceHealth(
            source=source,
            supported=True,
            freshness_status=status,
            freshness_sla_hours=evidence.sla_hours,
            freshness_at=freshness_at,
            storage_uri=snapshot.payload_uri if snapshot is not None else None,
            schema_hash=(
                snapshot.schema_fingerprint or snapshot.schema_version
                if snapshot is not None
                else None
            ),
            row_count=row_count,
            coverage_gap=coverage_gap,
        )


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
