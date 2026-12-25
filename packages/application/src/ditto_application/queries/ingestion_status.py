"""摄取状态查询 Facade (Data Layer v2 LakeCatalogStore watermarks & runs)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ditto_data.catalog import (
    DatasetMetadata,
    default_dataset_metadata,
)
from ditto_data.lake.layout import LAKE_DATASET_SPECS
from ditto_data.services.lake_market import LakeMarketReader

__all__ = [
    "CatalogFreshnessStatus",
    "DatasetMaturitySummary",
    "DatasetStatus",
    "HistoryItem",
    "IngestionStatusQueryFacade",
    "list_c0_lake_datasets",
    "list_known_lake_datasets",
    "summarize_status_by_maturity",
]


def list_known_lake_datasets() -> list[str]:
    """Return all authoritative 39-table lake dataset keys in specification order."""
    return list(LAKE_DATASET_SPECS)


def list_c0_lake_datasets() -> list[str]:
    """Return authoritative C0 core lake dataset keys."""
    return [
        key for key, spec in LAKE_DATASET_SPECS.items() if spec.criticality_tier == "C0"
    ]


type CatalogFreshnessStatus = Literal["fresh", "stale", "missing", "not_applicable"]

_LAKE_WAVE_SLA_HOURS: dict[str, int] = {
    "wave1": 96,
    "wave2": 96,
    "wave3": 96,
    "wave4": 96,
    "weekly": 192,
    "monthly": 840,
}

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


@dataclass(frozen=True, slots=True)
class DatasetStatus:
    """单个数据集的摄取状态."""

    dataset: str
    latest_date: str | None
    latest_status: str | None
    dataset_maturity: str | None
    record_count: int
    last_attempt: str | None
    dataset_maturity_warning: str | None = None
    catalog_freshness_at: datetime | None = None
    catalog_storage_uri: str | None = None
    catalog_schema_hash: str | None = None
    catalog_row_count: int | None = None
    catalog_freshness_status: str | None = None
    catalog_freshness_sla_hours: int | None = None


@dataclass(frozen=True, slots=True)
class DatasetMaturitySummary:
    """Maturity-aware operational status summary."""

    maturity: str
    dataset_count: int
    fresh_count: int
    stale_count: int
    missing_count: int
    not_applicable_count: int
    failed_count: int
    warning_count: int


@dataclass(slots=True)
class _DatasetMaturitySummaryCounts:
    dataset_count: int = 0
    fresh_count: int = 0
    stale_count: int = 0
    missing_count: int = 0
    not_applicable_count: int = 0
    failed_count: int = 0
    warning_count: int = 0


@dataclass(frozen=True, slots=True)
class HistoryItem:
    """单条摄取历史记录."""

    dataset: str
    trade_date: str
    status: str
    rows: int | None
    error_message: str | None
    attempts: int
    last_attempt_at: str | None


_MATURITY_SORT_ORDER = {
    "production": 0,
    "initial-focus": 1,
    "experimental": 2,
    "infrastructure": 3,
    "reserved": 4,
    "historical-compat": 5,
    "unknown": 99,
}


def summarize_status_by_maturity(
    statuses: list[DatasetStatus],
) -> list[DatasetMaturitySummary]:
    """Group dataset status rows by capability maturity for reporting."""
    counts_by_maturity: dict[str, _DatasetMaturitySummaryCounts] = {}
    for status in statuses:
        maturity = status.dataset_maturity or "unknown"
        counts = counts_by_maturity.setdefault(
            maturity,
            _DatasetMaturitySummaryCounts(),
        )
        counts.dataset_count += 1
        match status.catalog_freshness_status:
            case "fresh":
                counts.fresh_count += 1
            case "stale":
                counts.stale_count += 1
            case "missing":
                counts.missing_count += 1
            case "not_applicable":
                counts.not_applicable_count += 1
            case _:
                pass
        if status.latest_status == "failed":
            counts.failed_count += 1
        if status.dataset_maturity_warning is not None:
            counts.warning_count += 1

    return [
        DatasetMaturitySummary(
            maturity=maturity,
            dataset_count=counts.dataset_count,
            fresh_count=counts.fresh_count,
            stale_count=counts.stale_count,
            missing_count=counts.missing_count,
            not_applicable_count=counts.not_applicable_count,
            failed_count=counts.failed_count,
            warning_count=counts.warning_count,
        )
        for maturity, counts in sorted(
            counts_by_maturity.items(),
            key=lambda item: (_MATURITY_SORT_ORDER.get(item[0], 98), item[0]),
        )
    ]


class IngestionStatusQueryFacade:
    """摄取状态查询编排（基于 Tier 2 ``LakeCatalogStore`` watermarks & runs）。"""

    def __init__(self, lake_market: LakeMarketReader) -> None:
        self._lake_market = lake_market

    def get_status(self, datasets: list[str]) -> list[DatasetStatus]:
        """获取各数据集的最新 Lake v2 水位与摄取状态."""
        results: list[DatasetStatus] = []
        dataset_metadata = default_dataset_metadata()
        store = self._lake_market.catalog_store
        for dataset in datasets:
            metadata = dataset_metadata.get(dataset)
            lake_key = (
                dataset
                if dataset in LAKE_DATASET_SPECS
                else _LEGACY_TO_LAKE_KEY.get(dataset, dataset)
            )
            wm = store.get_watermark(lake_key)
            runs = store.list_ingestion_runs(dataset_key=lake_key, limit=1)
            latest_run = runs[0] if runs else None

            latest_date: str | None = (
                wm.latest_business_date.isoformat()
                if wm is not None and wm.latest_business_date is not None
                else (
                    latest_run.target_date.isoformat()
                    if latest_run is not None and latest_run.target_date is not None
                    else None
                )
            )
            latest_status: str | None = None
            if latest_run is not None:
                latest_status = (
                    "failed" if latest_run.status == "failed" else latest_run.status
                )
            elif wm is not None:
                latest_status = "success" if wm.status == "ready" else wm.status

            record_count = wm.row_count if wm is not None else 0
            last_attempt = (
                latest_run.finished_at or latest_run.started_at
                if latest_run is not None
                else (wm.updated_at if wm is not None else None)
            )

            freshness_status: CatalogFreshnessStatus
            lake_spec = LAKE_DATASET_SPECS.get(lake_key)
            if metadata is not None:
                sla_hours = metadata.freshness_sla_hours
                resolved_maturity: str | None = metadata.maturity
            elif lake_spec is not None:
                sla_hours = (
                    int(lake_spec.max_staleness.total_seconds() // 3600)
                    if lake_spec.max_staleness is not None
                    else _LAKE_WAVE_SLA_HOURS.get(lake_spec.wave, 96)
                )
                resolved_maturity = "production"
            else:
                sla_hours = None
                resolved_maturity = None
            freshness_at: datetime | None = None
            storage_uri: str | None = None
            schema_hash: str | None = None
            catalog_row_count: int | None = None

            if wm is not None:
                freshness_status = _watermark_to_freshness(wm.status, wm.optional_skip)
                try:
                    freshness_at = datetime.fromisoformat(
                        wm.updated_at.replace("Z", "+00:00")
                    )
                except ValueError:
                    freshness_at = None
                storage_uri = f"lake://{lake_key}"
                schema_hash = f"gen-{wm.lake_generation_id}"
                catalog_row_count = wm.row_count
            elif sla_hours is None and (metadata is not None or lake_spec is not None):
                freshness_status = "not_applicable"
            else:
                freshness_status = "missing"

            results.append(
                DatasetStatus(
                    dataset=dataset,
                    latest_date=latest_date,
                    latest_status=latest_status,
                    dataset_maturity=resolved_maturity,
                    dataset_maturity_warning=_dataset_maturity_warning(metadata),
                    record_count=record_count,
                    last_attempt=last_attempt,
                    catalog_freshness_at=freshness_at,
                    catalog_storage_uri=storage_uri,
                    catalog_schema_hash=schema_hash,
                    catalog_row_count=catalog_row_count,
                    catalog_freshness_status=freshness_status,
                    catalog_freshness_sla_hours=sla_hours,
                )
            )
        return results

    def get_history(
        self,
        dataset: str,
        limit: int = 20,
    ) -> list[HistoryItem]:
        """获取数据集的近期 Lake v2 摄取执行历史."""
        lake_key = (
            dataset
            if dataset in LAKE_DATASET_SPECS
            else _LEGACY_TO_LAKE_KEY.get(dataset, dataset)
        )
        runs = self._lake_market.catalog_store.list_ingestion_runs(
            dataset_key=lake_key,
            limit=limit,
        )
        history = [
            HistoryItem(
                dataset=dataset,
                trade_date=(
                    run.target_date.isoformat()
                    if run.target_date is not None
                    else run.started_at[:10]
                ),
                status="failed" if run.status == "failed" else run.status,
                rows=run.rows_written,
                error_message=run.error_message,
                attempts=1,
                last_attempt_at=run.finished_at or run.started_at,
            )
            for run in runs
        ]
        history.sort(key=lambda item: item.trade_date, reverse=True)
        return history[:limit]


def _watermark_to_freshness(status: str, optional_skip: bool) -> CatalogFreshnessStatus:
    if optional_skip or status == "optional_skip":
        return "not_applicable"
    if status == "ready":
        return "fresh"
    if status in {"degraded", "empty_suspect"}:
        return "stale"
    return "missing"


def _dataset_maturity_warning(metadata: DatasetMetadata | None) -> str | None:
    if metadata is None:
        return None
    if metadata.maturity == "experimental":
        return (
            "experimental data requires explicit research opt-in before "
            "initial-focus use"
        )
    if metadata.maturity == "reserved":
        return "reserved data is not available for runtime use"
    return None
