"""
数据摄取状态 API 路由.

maturity: infrastructure
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.config import get_all_datasets
from ditto_application.queries.catalog import (
    CatalogAsset,
    CatalogQueryFacade,
)
from ditto_application.queries.ingestion_status import (
    IngestionStatusQueryFacade,
    summarize_status_by_maturity,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.system_data_health import SystemDataHealthQueryService
from fastapi import APIRouter, Depends, Query

from ditto_apps.api.deps import paginate, pagination_params
from ditto_apps.api.errors import NotFoundError
from ditto_apps.api.routes.ingestion_source_health_mapping import (
    to_catalog_source_health_report_response,
    to_catalog_source_health_summary_report_response,
)
from ditto_apps.models.close_session import (
    CloseDatasetEvidence,
    CloseMarginEvidence,
    CloseReadinessResponse,
    WorkstationBaselineStatus,
)
from ditto_apps.models.common import APIResponse, PaginationRequest
from ditto_apps.models.ingestion import (
    CatalogAssetRefResponse,
    CatalogAssetResponse,
    CatalogSchemaResponse,
    CatalogSourceHealthReportResponse,
    CatalogSourceHealthSummaryReportResponse,
    DatasetMaturitySummaryResponse,
    DatasetStatusResponse,
    DQSummaryResponse,
    IngestionHistoryItem,
    IngestionStatusResponse,
)

router = APIRouter(prefix="/ingestion", tags=["ingestion"])
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_CLOSE_CORE_LAKE_DATASETS: tuple[str, ...] = (
    "eq_bars_daily",
    "eq_valuation_daily",
    "etf_bars_nav_daily",
    "idx_bars_daily",
    "idx_valuation_daily",
    "eq_moneyflow_daily",
)
_WORKSTATION_BASELINE_SCOPES: tuple[tuple[str, str], ...] = (
    ("csi_a_share", "eq_bars_daily"),
    ("csi_etf_broad", "etf_bars_nav_daily"),
)
_READY_WATERMARK_STATUSES: frozenset[str] = frozenset({"ready", "degraded"})


async def run_blocking[**P, R](
    func: Callable[P, R], /, *args: P.args, **kwargs: P.kwargs
) -> R:
    """Run blocking application work off the event loop."""
    return await asyncio.to_thread(func, *args, **kwargs)


# 从 Dataset StrEnum 派生，保证单一事实来源
_KNOWN_DATASETS = [dataset.value for dataset in get_all_datasets()]


def to_catalog_asset_response(asset: CatalogAsset) -> CatalogAssetResponse:
    """Map application catalog DTO to API response model."""
    return CatalogAssetResponse(
        asset=CatalogAssetRefResponse(
            dataset_id=asset.asset.dataset_id,
            namespace=asset.asset.namespace,
            partition_keys=list(asset.asset.partition_keys),
        ),
        storage_uri=asset.storage_uri,
        schema_fingerprint=CatalogSchemaResponse(
            schema_hash=asset.schema.schema_hash,
            row_count=asset.schema.row_count,
            created_at=asset.schema.created_at.isoformat()
            if asset.schema.created_at is not None
            else None,
        ),
        source=asset.source,
        freshness_at=asset.freshness_at.isoformat(),
    )


def _build_lake_close_readiness(
    health_service: SystemDataHealthQueryService,
    metadata_facade: MetadataQueryFacade,
    trade_date: date | None,
) -> CloseReadinessResponse:
    """Project Lake v2 watermarks onto the CloseReadinessResponse wire schema."""
    health = health_service.get_data_health()
    checked_at = datetime.now(_SHANGHAI_TZ)
    target = trade_date or health.current_clock.as_of_date
    raw_cal = metadata_facade.calendar_status(target.isoformat())
    cal_status: Literal["open", "closed", "missing"] = (
        "open" if raw_cal == "open" else "closed" if raw_cal == "closed" else "missing"
    )
    by_key = {entry.dataset_key: entry for entry in health.datasets}
    evidences: list[CloseDatasetEvidence] = []
    for ds_key in _CLOSE_CORE_LAKE_DATASETS:
        entry = by_key.get(ds_key)
        ready = (
            entry is not None
            and entry.latest_business_date is not None
            and entry.latest_business_date >= target
            and entry.status in {"ready", "degraded"}
        )
        updated = (
            datetime.fromisoformat(entry.updated_at).astimezone(UTC)
            if entry is not None and entry.updated_at
            else None
        )
        evidences.append(
            CloseDatasetEvidence(
                dataset=ds_key,
                ready=ready,
                reason=None
                if ready
                else (
                    entry.degraded_reason
                    if entry is not None and entry.degraded_reason
                    else "TARGET_ROWS_MISSING"
                ),
                snapshot_id=(
                    f"lake-v2:{ds_key}:gen-{entry.lake_generation_id}"
                    if entry is not None and entry.lake_generation_id > 0
                    else None
                ),
                request_start=target.isoformat(),
                request_end=target.isoformat(),
                completed_at=updated,
                observed_at=updated,
                valid_rows=entry.row_count if entry is not None else 0,
            )
        )
    margin_entry = by_key.get("eq_margin_daily")
    margin_ready = (
        margin_entry is not None
        and margin_entry.latest_business_date is not None
        and margin_entry.latest_business_date >= target
    )
    overall_status: Literal["ready", "incomplete", "skipped"] = (
        "skipped"
        if cal_status == "closed"
        else "ready"
        if evidences and all(item.ready for item in evidences)
        else "incomplete"
    )
    scope_through: dict[str, date] = {}
    baseline_parts: list[str] = []
    for scope_name, ds_key in _WORKSTATION_BASELINE_SCOPES:
        entry = by_key.get(ds_key)
        if (
            entry is not None
            and entry.latest_business_date is not None
            and entry.status in _READY_WATERMARK_STATUSES
        ):
            scope_through[scope_name] = entry.latest_business_date
            baseline_parts.append(
                f"{scope_name}:{ds_key}:gen-{entry.lake_generation_id}:{entry.latest_business_date.isoformat()}"
            )
    workstation_baseline: WorkstationBaselineStatus | None = None
    if scope_through:
        basic_entry = by_key.get("eq_valuation_daily")
        listed_share_through = (
            basic_entry.latest_business_date
            if (
                basic_entry is not None
                and basic_entry.latest_business_date is not None
                and basic_entry.status in _READY_WATERMARK_STATUSES
            )
            else scope_through.get("csi_a_share")
        )
        baseline_id = hashlib.sha256(
            "|".join(baseline_parts).encode("utf-8")
        ).hexdigest()
        workstation_baseline = WorkstationBaselineStatus(
            baseline_id=baseline_id,
            scope_through=scope_through,
            listed_share_through=listed_share_through,
        )
    return CloseReadinessResponse(
        trade_date=target,
        checked_at=checked_at,
        status=overall_status,
        calendar_status=cal_status,
        purpose="lake_v2_close_readiness",
        source="lake_v2",
        datasets=evidences,
        margin=CloseMarginEvidence(
            trade_date=margin_entry.latest_business_date
            if margin_entry is not None
            else None,
            status="ready" if margin_ready else "pending",
            latest_status=margin_entry.status if margin_entry is not None else None,
        ),
        mail=[],
        deadlines=[],
        workstation_baseline=workstation_baseline,
    )


@router.get(
    "/close-readiness",
    response_model=APIResponse[CloseReadinessResponse],
    operation_id="ingestion_get_close_readiness",
)
@inject
async def get_close_readiness(
    health_service: Annotated[SystemDataHealthQueryService, FromComponent()],
    metadata_facade: Annotated[MetadataQueryFacade, FromComponent()],
    trade_date: Annotated[date | None, Query(description="目标交易日 (上海)")] = None,
    view: Annotated[
        Literal["live", "receipt"],
        Query(description="归档复核或读回最近核验回执"),
    ] = "live",
) -> APIResponse[CloseReadinessResponse]:
    """Show Lake v2 close readiness for the selected trading session."""
    del view
    report = await run_blocking(
        _build_lake_close_readiness, health_service, metadata_facade, trade_date
    )
    return APIResponse(data=report)


@router.get(
    "/status",
    response_model=APIResponse[IngestionStatusResponse],
    operation_id="ingestion_get_ingestion_status",
)
@inject
async def get_ingestion_status(
    facade: Annotated[IngestionStatusQueryFacade, FromComponent()],
) -> APIResponse[IngestionStatusResponse]:
    """获取各数据集最新摄取状态."""
    statuses = await run_blocking(facade.get_status, _KNOWN_DATASETS)
    datasets = [
        DatasetStatusResponse(
            dataset=s.dataset,
            latest_date=s.latest_date,
            latest_status=s.latest_status,
            dataset_maturity=s.dataset_maturity,
            dataset_maturity_warning=s.dataset_maturity_warning,
            record_count=s.record_count,
            last_attempt=s.last_attempt,
            catalog_freshness_at=s.catalog_freshness_at.isoformat()
            if s.catalog_freshness_at is not None
            else None,
            catalog_storage_uri=s.catalog_storage_uri,
            catalog_schema_hash=s.catalog_schema_hash,
            catalog_row_count=s.catalog_row_count,
            catalog_freshness_status=s.catalog_freshness_status,
            catalog_freshness_sla_hours=s.catalog_freshness_sla_hours,
        )
        for s in statuses
    ]
    maturity_summary = [
        DatasetMaturitySummaryResponse(
            maturity=s.maturity,
            dataset_count=s.dataset_count,
            fresh_count=s.fresh_count,
            stale_count=s.stale_count,
            missing_count=s.missing_count,
            not_applicable_count=s.not_applicable_count,
            failed_count=s.failed_count,
            warning_count=s.warning_count,
        )
        for s in summarize_status_by_maturity(statuses)
    ]
    return APIResponse(
        data=IngestionStatusResponse(
            datasets=datasets,
            maturity_summary=maturity_summary,
        )
    )


@router.get(
    "/history",
    response_model=APIResponse[list[IngestionHistoryItem]],
    operation_id="ingestion_get_ingestion_history",
)
@inject
async def get_ingestion_history(
    facade: Annotated[IngestionStatusQueryFacade, FromComponent()],
    dataset: str = Query(..., description="数据集名称"),
    limit: int = Query(default=20, ge=1, le=100, description="返回条数上限"),
) -> APIResponse[list[IngestionHistoryItem]]:
    """获取数据集摄取历史."""
    items = await run_blocking(facade.get_history, dataset, limit)
    return APIResponse(
        data=[
            IngestionHistoryItem(
                dataset=i.dataset,
                trade_date=i.trade_date,
                status=i.status,
                rows=i.rows,
                error_message=i.error_message,
                attempts=i.attempts,
                last_attempt_at=i.last_attempt_at,
            )
            for i in items
        ]
    )


@router.get(
    "/dq-summary",
    response_model=APIResponse[DQSummaryResponse],
    operation_id="ingestion_get_dq_summary",
)
@inject
async def get_dq_summary() -> APIResponse[DQSummaryResponse]:
    """
    获取 DQ 检查摘要.

    V1 占位: 返回空列表，待接入 QualityPatrolService 后填充实际数据。
    """
    return APIResponse(data=DQSummaryResponse(datasets=[]))


@router.get(
    "/catalog/assets",
    response_model=APIResponse[list[CatalogAssetResponse]],
    operation_id="ingestion_list_catalog_assets",
)
@inject
async def list_catalog_assets(
    facade: Annotated[CatalogQueryFacade, FromComponent()],
    namespace: str | None = Query(None, description="资产命名空间"),
    dataset_id: str | None = Query(None, description="数据集 ID"),
    pagination: PaginationRequest = Depends(pagination_params),
) -> APIResponse[list[CatalogAssetResponse]]:
    """查询 DataCatalog 资产 freshness/storage/schema 元数据."""
    assets = await run_blocking(
        facade.list_assets,
        namespace=namespace,
        dataset_id=dataset_id,
    )
    return paginate(
        [to_catalog_asset_response(asset) for asset in assets],
        pagination,
    )


@router.get(
    "/catalog/asset",
    response_model=APIResponse[CatalogAssetResponse],
    operation_id="ingestion_get_catalog_asset",
)
@inject
async def get_catalog_asset(
    facade: Annotated[CatalogQueryFacade, FromComponent()],
    namespace: str = Query(..., description="资产命名空间"),
    dataset_id: str = Query(..., description="数据集 ID"),
    partition_keys: list[str] | None = Query(None, description="资产分区键"),
) -> APIResponse[CatalogAssetResponse]:
    """查询单个 DataCatalog 资产 freshness/storage/schema 元数据."""
    asset = await run_blocking(
        facade.get_asset,
        namespace=namespace,
        dataset_id=dataset_id,
        partition_keys=tuple(partition_keys or ()),
    )
    if asset is None:
        raise NotFoundError(f"Catalog asset not found: {namespace}/{dataset_id}")
    return APIResponse(data=to_catalog_asset_response(asset))


@router.get(
    "/catalog/source-health",
    response_model=APIResponse[CatalogSourceHealthReportResponse],
    operation_id="ingestion_get_catalog_source_health_report",
)
@inject
async def get_catalog_source_health_report(
    facade: Annotated[CatalogQueryFacade, FromComponent()],
    dataset_id: str = Query(..., description="数据集 ID"),
    trade_date: str = Query(..., description="交易日期"),
    available_sources: list[str] | None = Query(
        None,
        description="source=auto 可用来源列表; 缺省使用当前后端默认数据源集合",
    ),
) -> APIResponse[CatalogSourceHealthReportResponse]:
    """Return catalog-backed source health evidence for source=auto decisions."""
    report = await run_blocking(
        facade.get_source_health_report,
        dataset_id=dataset_id,
        trade_date=trade_date,
        available_sources=tuple(
            available_sources
            or (("config",) if dataset_id == "etf_reference" else ("tushare", "fred"))
        ),
    )
    return APIResponse(data=to_catalog_source_health_report_response(report))


@router.get(
    "/catalog/source-health/summary",
    response_model=APIResponse[CatalogSourceHealthSummaryReportResponse],
    operation_id="ingestion_get_catalog_source_health_summary_report",
)
@inject
async def get_catalog_source_health_summary_report(
    facade: Annotated[CatalogQueryFacade, FromComponent()],
    dataset_ids: list[str] | None = Query(None, description="缺省使用全部登记数据集"),
    trade_dates: list[str] | None = Query(None, description="缺省使用最近适用的交易日"),
    available_sources: list[str] | None = Query(
        None,
        description="source=auto 可用来源列表; 缺省使用当前后端默认数据源集合",
    ),
) -> APIResponse[CatalogSourceHealthSummaryReportResponse]:
    """Return aggregated catalog-backed source health diagnostics."""
    datasets = tuple(_KNOWN_DATASETS if dataset_ids is None else dataset_ids)
    dates = (
        (await run_blocking(facade.latest_source_health_date),)
        if trade_dates is None
        else tuple(trade_dates)
    )
    default_sources = (
        ("tushare", "fred", "config")
        if "etf_reference" in datasets
        else ("tushare", "fred")
    )
    report = await run_blocking(
        facade.get_source_health_summary,
        dataset_ids=datasets,
        trade_dates=dates,
        available_sources=tuple(available_sources or default_sources),
    )
    return APIResponse(data=to_catalog_source_health_summary_report_response(report))
