"""DataCatalog query facade backed by DataCatalogReader + LakeMarketReader."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

from ditto_data.catalog import (
    DataAssetRef,
    DataCatalogEntry,
    DataCatalogReader,
    default_dataset_metadata,
)
from ditto_data.catalog.lake_catalog_store import DatasetWatermarkRow
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.services.lake_market import LakeMarketReader

from ditto_application.exceptions import AppQueryError
from ditto_application.queries.catalog_source_health import (
    CatalogCoverageReason,
    CatalogFreshnessStatus,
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

_LEGACY_TO_LAKE_KEY: dict[str, str] = {
    "stock_daily": "eq_bar_daily",
    "adj_factor": "eq_bar_daily",
    "stock_limit": "eq_bar_daily",
    "stock_status": "ref_security_status_intervals",
    "valuation_metrics": "eq_valuation_daily",
    "moneyflow": "eq_moneyflow_daily",
    "cyq_perf": "eq_chip_distribution_daily",
    "balance_sheet": "fin_statement_vintages",
    "income_statement": "fin_statement_vintages",
    "cash_flow": "fin_statement_vintages",
    "fina_indicator": "fin_metric_vintages",
    "earnings_express": "fin_earnings_events",
    "earnings_forecast": "fin_earnings_events",
    "limit_list": "eq_limit_hit_daily",
    "top_list": "eq_dragon_tiger_seat_daily",
    "top_inst": "eq_dragon_tiger_seat_daily",
    "margin_trading": "eq_margin_daily",
    "pledge_ratio": "corp_equity_pledge_weekly",
    "etf_daily": "etf_bar_daily",
    "fund_share": "etf_nav_daily",
    "fund_adj": "etf_bar_daily",
    "etf_nav": "etf_nav_daily",
    "etf_dividend": "etf_dividend_events",
    "index_daily": "idx_bar_daily",
    "global_index_daily": "idx_global_bar_daily",
    "index_weight": "idx_constituent_weight_monthly",
    "index_valuation": "idx_valuation_daily",
    "macro_indicators": "macro_cn_indicator_vintages",
    "fx_daily": "fx_bar_daily",
    "commodity_daily": "commodity_spot_bar_daily",
    "dividend": "corp_dividend_events",
    "corporate_actions": "corp_dividend_events",
}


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
    """Read-only catalog & source-health facade backed by LakeMarketReader."""

    def __init__(
        self,
        data_catalog_reader: DataCatalogReader,
        *,
        lake_market: LakeMarketReader | None = None,
    ) -> None:
        self._data_catalog_reader = data_catalog_reader
        self._lake_market = lake_market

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

    def latest_source_health_date(self) -> str:
        """Resolve latest A-share business date from Tier 2 watermark or calendar."""
        if self._lake_market is not None:
            wm_day = self._lake_market.latest_business_date("eq_bar_daily")
            if wm_day is not None:
                return wm_day.isoformat()
            _min_d, max_d = self._lake_market.reference_store.calendar_bounds()
            if max_d is not None:
                return max_d.isoformat()
        raise AppQueryError(
            "source health requires a populated Lake v2 watermark or calendar"
        )

    def get_source_health_report(
        self,
        *,
        dataset_id: str,
        trade_date: str,
        available_sources: tuple[str, ...],
    ) -> CatalogSourceHealthReport:
        """Return per-source health report derived from Tier 2 watermarks & runs."""
        normalized_sources = _dedupe_tuple(
            tuple(source.lower() for source in available_sources)
        )
        if not normalized_sources:
            raise AppQueryError("available_sources must not be empty")
        return self._build_report(dataset_id, trade_date, normalized_sources)

    def get_source_health_summary(
        self,
        *,
        dataset_ids: tuple[str, ...],
        trade_dates: tuple[str, ...],
        available_sources: tuple[str, ...],
    ) -> CatalogSourceHealthSummaryReport:
        """Return aggregated source-health evidence across datasets and dates."""
        normalized_dataset_ids = _dedupe_tuple(dataset_ids)
        if not normalized_dataset_ids:
            raise AppQueryError("dataset_ids must not be empty")
        normalized_trade_dates = _dedupe_tuple(trade_dates)
        if not normalized_trade_dates:
            raise AppQueryError("trade_dates must not be empty")
        normalized_sources = _dedupe_tuple(
            tuple(source.lower() for source in available_sources)
        )
        if not normalized_sources:
            raise AppQueryError("available_sources must not be empty")

        reports = tuple(
            self._build_report(dataset_id, trade_date, normalized_sources)
            for dataset_id in normalized_dataset_ids
            for trade_date in normalized_trade_dates
        )
        required_attention = attention_required(reports)
        return CatalogSourceHealthSummaryReport(
            dataset_ids=normalized_dataset_ids,
            trade_dates=normalized_trade_dates,
            available_sources=normalized_sources,
            total_reports=len(reports),
            status_counts=source_health_status_counts(reports),
            selected_source_counts=selected_source_counts(reports),
            attention_required=required_attention,
            reports=reports,
            source_selection_status_counts=source_selection_status_counts(reports),
            failover_count=failover_count(reports),
            no_fallback_source_count=no_fallback_source_count(reports),
            fallback_source_counts=fallback_source_counts(reports),
            attention_reason_counts=attention_reason_counts(reports),
            attention_severity_counts=attention_severity_counts(required_attention),
        )

    def _build_report(
        self,
        dataset_id: str,
        trade_date: str,
        normalized_sources: tuple[str, ...],
    ) -> CatalogSourceHealthReport:
        target_day = _parse_iso_trade_date(trade_date)
        metadata = default_dataset_metadata().get(dataset_id)
        candidate_sources = _supported_sources(dataset_id, normalized_sources)
        default_source = (
            metadata.default_source
            if metadata is not None and metadata.default_source in candidate_sources
            else (candidate_sources[0] if candidate_sources else normalized_sources[0])
        )
        lake_key = _resolve_lake_key(dataset_id)
        watermark = (
            self._lake_market.catalog_store.get_watermark(lake_key)
            if self._lake_market is not None and lake_key is not None
            else None
        )
        sla_hours = metadata.freshness_sla_hours if metadata is not None else None
        is_closed = self._is_market_closed(target_day)

        source_health = tuple(
            self._source_health_item(
                source=source,
                target_day=target_day,
                watermark=watermark,
                sla_hours=sla_hours,
                is_closed=is_closed,
                lake_key=lake_key,
            )
            for source in candidate_sources
        )
        selected_source = _select_best_source(source_health, default_source)
        fallback_sources = tuple(
            source for source in candidate_sources if source != default_source
        )
        unsupported_sources = tuple(
            source
            for source in normalized_sources
            if source not in candidate_sources and source != "config"
        )
        failover_from_default = selected_source != default_source
        selected_health = source_health_for_source(source_health, selected_source)
        blockers = build_source_selection_blockers(selected_health)
        selection_status: CatalogSourceSelectionStatus = (
            "blocked" if blockers else "ready"
        )
        reasons = source_health_attention_reasons(
            selected_freshness_status=selected_health.freshness_status,
            failover_from_default=failover_from_default,
            fallback_sources=fallback_sources,
            unsupported_sources=unsupported_sources,
        )
        return CatalogSourceHealthReport(
            dataset_id=dataset_id,
            namespace=_dataset_namespace(dataset_id),
            trade_date=trade_date,
            default_source=default_source,
            selected_source=selected_source,
            selected_freshness_status=selected_health.freshness_status,
            selected_source_health=selected_health,
            source_selection_status=selection_status,
            source_selection_blockers=blockers,
            attention_reasons=reasons,
            sources=source_health,
            unsupported_sources=unsupported_sources,
            failover_from_default=failover_from_default,
            fallback_sources=fallback_sources,
        )

    def _is_market_closed(self, target_day: date) -> bool:
        if self._lake_market is None:
            return False
        try:
            return not self._lake_market.reference_store.is_trading_day(target_day)
        except LookupError:
            return False

    def _source_health_item(
        self,
        *,
        source: str,
        target_day: date,
        watermark: DatasetWatermarkRow | None,
        sla_hours: int | None,
        is_closed: bool,
        lake_key: str | None,
    ) -> CatalogSourceHealth:
        if is_closed:
            return CatalogSourceHealth(
                source=source,
                supported=True,
                freshness_status="not_applicable",
                freshness_sla_hours=sla_hours,
                coverage_reason="market_closed",
            )
        if watermark is None:
            return CatalogSourceHealth(
                source=source,
                supported=True,
                freshness_status="missing",
                freshness_sla_hours=sla_hours,
                coverage_reason="never_attempted",
            )

        status: CatalogFreshnessStatus
        reason: CatalogCoverageReason | None = None
        if watermark.optional_skip or watermark.status == "optional_skip":
            status = "not_applicable"
            reason = "cycle_not_applicable"
        elif watermark.status == "failed":
            status = "missing"
            reason = "fetch_failed"
        elif watermark.status in {"degraded", "empty_suspect"}:
            status = "stale"
            reason = "partial_market"
        elif (
            watermark.latest_business_date is not None
            and watermark.latest_business_date >= target_day
        ):
            status = "fresh"
        elif watermark.latest_business_date is not None:
            status = "stale"
            reason = "pending_publication"
        else:
            status = "missing"
            reason = "never_attempted"

        freshness_at: datetime | None = None
        try:
            freshness_at = datetime.fromisoformat(
                watermark.updated_at.replace("Z", "+00:00")
            )
        except ValueError:
            freshness_at = None

        return CatalogSourceHealth(
            source=source,
            supported=True,
            freshness_status=status,
            freshness_sla_hours=sla_hours,
            freshness_at=freshness_at,
            storage_uri=f"lake-v2://{lake_key}" if lake_key else None,
            schema_hash=f"gen-{watermark.lake_generation_id}",
            row_count=watermark.row_count,
            coverage_gap=watermark.degraded_reason,
            coverage_reason=reason,
            stored_row_count=watermark.row_count,
            last_error_code=watermark.degraded_reason if status != "fresh" else None,
            last_error_permanent=False if watermark.status == "failed" else None,
        )


def _resolve_lake_key(dataset_id: str) -> str | None:
    if dataset_id in LAKE_DATASET_SPECS:
        return dataset_id
    return _LEGACY_TO_LAKE_KEY.get(dataset_id)


def _dataset_namespace(dataset_id: str) -> str:
    metadata = default_dataset_metadata().get(dataset_id)
    if metadata is not None:
        return metadata.domain
    if dataset_id in LAKE_DATASET_SPECS:
        return "lake_v2"
    return "market"


def _supported_sources(dataset: str, sources: tuple[str, ...]) -> tuple[str, ...]:
    metadata = default_dataset_metadata().get(dataset)
    supported = metadata.supported_sources if metadata is not None else sources
    return tuple(source for source in supported if source in sources)


def _select_best_source(
    items: tuple[CatalogSourceHealth, ...],
    default_source: str,
) -> str:
    rank = {"fresh": 0, "stale": 1, "not_applicable": 2, "missing": 3}
    if not items:
        return default_source
    best = min(
        items,
        key=lambda item: (
            rank.get(item.freshness_status, 9),
            0 if item.source == default_source else 1,
            item.source,
        ),
    )
    return best.source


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


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_iso_trade_date(trade_date: str) -> date:
    if _ISO_DATE_RE.fullmatch(trade_date) is None:
        raise AppQueryError(f"Invalid ISO trade_date: {trade_date!r}")
    try:
        return date.fromisoformat(trade_date)
    except ValueError as exc:
        raise AppQueryError(f"Invalid ISO trade_date: {trade_date!r}") from exc


def _dedupe_tuple(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))
