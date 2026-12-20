"""Ingestion 状态 API 路由单元测试."""

from __future__ import annotations

import inspect
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import cast
from unittest.mock import MagicMock

import ditto_application.queries.ingestion_status as ingestion_status_module
import httpx
import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.queries.ingestion_status import (
    DatasetStatus,
    HistoryItem,
    IngestionStatusQueryFacade,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.system_data_health import (
    DatasetHealthEntry,
    SystemDataHealthQueryService,
    SystemDataHealthView,
)
from ditto_apps.api.routes.ingestion import (
    _CLOSE_CORE_LAKE_DATASETS,
    get_dq_summary,
    get_ingestion_history,
    get_ingestion_status,
)
from ditto_apps.api.routes.ingestion import router as ingestion_router
from ditto_apps.models.common import APIResponse
from ditto_apps.models.ingestion import (
    DQSummaryResponse,
    IngestionHistoryItem,
    IngestionStatusResponse,
)
from ditto_kernel.query_clock import QueryClock
from fastapi import FastAPI
from fastapi.params import Query

_StatusRoute = Callable[..., Awaitable[APIResponse[IngestionStatusResponse]]]
_HistoryRoute = Callable[..., Awaitable[APIResponse[list[IngestionHistoryItem]]]]
_DQSummaryRoute = Callable[..., Awaitable[APIResponse[DQSummaryResponse]]]


@pytest.fixture
def mock_facade() -> MagicMock:
    return MagicMock(spec=IngestionStatusQueryFacade)


@pytest.fixture(autouse=True)
def _inline_ingestion_route_thread_bridge(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run_inline(
        func: Callable[..., object], /, *args: object, **kwargs: object
    ) -> object:
        return func(*args, **kwargs)

    monkeypatch.setattr("ditto_apps.api.routes.ingestion.run_blocking", run_inline)


async def _call_status(
    facade: IngestionStatusQueryFacade,
) -> APIResponse[IngestionStatusResponse]:
    route = cast(
        _StatusRoute,
        getattr(get_ingestion_status, "__dishka_orig_func__", get_ingestion_status),
    )
    return await route(facade=facade)


async def _call_history(
    facade: IngestionStatusQueryFacade,
    *,
    dataset: str,
    limit: int = 20,
) -> APIResponse[list[IngestionHistoryItem]]:
    route = cast(
        _HistoryRoute,
        getattr(get_ingestion_history, "__dishka_orig_func__", get_ingestion_history),
    )
    return await route(facade=facade, dataset=dataset, limit=limit)


async def _call_dq_summary() -> APIResponse[DQSummaryResponse]:
    route = cast(
        _DQSummaryRoute,
        getattr(get_dq_summary, "__dishka_orig_func__", get_dq_summary),
    )
    return await route()


@pytest.mark.asyncio
class TestGetIngestionStatus:
    """GET /ingestion/status — 各数据集最新摄取状态."""

    async def test_returns_status_for_known_datasets(
        self,
        mock_facade: MagicMock,
    ) -> None:
        """返回所有已知数据集的摄取状态."""
        mock_facade.get_status.return_value = [
            DatasetStatus(
                dataset="stock_daily",
                latest_date="2024-01-15",
                latest_status="success",
                dataset_maturity="experimental",
                dataset_maturity_warning="experimental data requires research opt-in",
                record_count=5000,
                last_attempt=None,
                catalog_freshness_at=datetime(2026, 6, 1, 10, 1, tzinfo=UTC),
                catalog_storage_uri="stock_daily/2026",
                catalog_schema_hash="schema:stock_daily:v1",
                catalog_row_count=17,
                catalog_freshness_status="fresh",
                catalog_freshness_sla_hours=36,
            ),
            DatasetStatus(
                dataset="etf_daily",
                latest_date="2024-01-14",
                latest_status="failed",
                dataset_maturity="initial-focus",
                record_count=0,
                last_attempt=None,
                catalog_freshness_at=None,
                catalog_storage_uri=None,
                catalog_schema_hash=None,
                catalog_row_count=None,
                catalog_freshness_status="missing",
                catalog_freshness_sla_hours=36,
            ),
            DatasetStatus(
                dataset="macro_indicators",
                latest_date="2024-01-13",
                latest_status="success",
                dataset_maturity="experimental",
                record_count=10,
                last_attempt=None,
                catalog_freshness_at=None,
                catalog_storage_uri=None,
                catalog_schema_hash=None,
                catalog_row_count=None,
                catalog_freshness_status="stale",
                catalog_freshness_sla_hours=24,
            ),
        ]

        response = await _call_status(mock_facade)

        datasets = response.data.datasets
        assert len(datasets) == 3
        assert datasets[0].dataset == "stock_daily"
        assert datasets[0].latest_date == "2024-01-15"
        assert datasets[0].latest_status == "success"
        assert datasets[0].dataset_maturity == "experimental"
        assert datasets[0].dataset_maturity_warning == (
            "experimental data requires research opt-in"
        )
        assert datasets[0].record_count == 5000
        assert datasets[0].catalog_freshness_at == "2026-06-01T10:01:00+00:00"
        assert datasets[0].catalog_storage_uri == "stock_daily/2026"
        assert datasets[0].catalog_schema_hash == "schema:stock_daily:v1"
        assert datasets[0].catalog_row_count == 17
        assert datasets[0].catalog_freshness_status == "fresh"
        assert datasets[0].catalog_freshness_sla_hours == 36
        assert datasets[1].dataset == "etf_daily"
        assert datasets[1].latest_status == "failed"
        assert datasets[1].catalog_freshness_at is None
        assert datasets[1].catalog_freshness_status == "missing"
        summary = response.data.maturity_summary
        assert [(item.maturity, item.dataset_count) for item in summary] == [
            ("initial-focus", 1),
            ("experimental", 2),
        ]
        assert summary[0].fresh_count == 0
        assert summary[0].missing_count == 1
        assert summary[0].failed_count == 1
        assert summary[1].fresh_count == 1
        assert summary[1].stale_count == 1
        assert summary[1].warning_count == 1

    async def test_uses_application_maturity_summary_helper(
        self,
        mock_facade: MagicMock,
    ) -> None:
        """API summary mirrors the application query helper."""
        statuses = [
            DatasetStatus(
                dataset="stock_daily",
                latest_date="2024-01-15",
                latest_status="success",
                dataset_maturity="experimental",
                record_count=5000,
                last_attempt=None,
                catalog_freshness_status="fresh",
            )
        ]
        mock_facade.get_status.return_value = statuses

        response = await _call_status(mock_facade)

        expected = ingestion_status_module.summarize_status_by_maturity(statuses)
        assert [
            (
                item.maturity,
                item.dataset_count,
                item.fresh_count,
                item.failed_count,
            )
            for item in response.data.maturity_summary
        ] == [
            (
                item.maturity,
                item.dataset_count,
                item.fresh_count,
                item.failed_count,
            )
            for item in expected
        ]

    async def test_returns_empty_when_no_data(
        self,
        mock_facade: MagicMock,
    ) -> None:
        """无数据时返回空列表."""
        mock_facade.get_status.return_value = []

        response = await _call_status(mock_facade)

        assert response.data.datasets == []
        assert response.data.maturity_summary == []


@pytest.mark.unit
class TestGetIngestionHistory:
    """GET /ingestion/history — 数据集摄取历史."""

    @pytest.mark.asyncio
    async def test_returns_history_for_dataset(
        self,
        mock_facade: MagicMock,
    ) -> None:
        """返回指定数据集的摄取历史."""
        mock_facade.get_history.return_value = [
            HistoryItem(
                dataset="stock_daily",
                trade_date="2024-01-15",
                status="success",
                rows=5000,
                error_message=None,
                attempts=1,
                last_attempt_at="2024-01-15T18:05:00",
            ),
            HistoryItem(
                dataset="stock_daily",
                trade_date="2024-01-14",
                status="failed",
                rows=None,
                error_message="Connection timeout",
                attempts=2,
                last_attempt_at="2024-01-14T18:10:00",
            ),
        ]

        response = await _call_history(mock_facade, dataset="stock_daily", limit=10)

        items = response.data
        assert len(items) == 2
        assert items[0].trade_date == "2024-01-15"
        assert items[0].status == "success"
        assert items[0].rows == 5000
        assert items[1].status == "failed"
        assert items[1].error_message == "Connection timeout"

    def test_requires_dataset_param(
        self,
    ) -> None:
        """dataset 参数由 FastAPI 声明为必填."""
        route = getattr(
            get_ingestion_history, "__dishka_orig_func__", get_ingestion_history
        )
        default = inspect.signature(route).parameters["dataset"].default
        assert isinstance(default, Query)
        assert default.is_required()

    @pytest.mark.asyncio
    async def test_respects_limit_param(
        self,
        mock_facade: MagicMock,
    ) -> None:
        """limit 参数传递到 facade."""
        mock_facade.get_history.return_value = []

        await _call_history(mock_facade, dataset="etf_daily", limit=5)

        mock_facade.get_history.assert_called_once_with("etf_daily", 5)


@pytest.mark.unit
@pytest.mark.asyncio
class TestGetDQSummary:
    """GET /ingestion/dq-summary — DQ 检查摘要."""

    async def test_returns_empty_datasets_placeholder(
        self,
    ) -> None:
        """V1 占位: 返回空 datasets 列表."""
        response = await _call_dq_summary()

        assert response.data.datasets == []


def _make_close_readiness_app(
    entries: tuple[DatasetHealthEntry, ...],
    *,
    as_of: date = date(2026, 6, 2),
    calendar_status: str = "open",
) -> FastAPI:
    health_view = SystemDataHealthView(
        overall_status="healthy",
        affected_uses=(),
        current_clock=QueryClock(as_of_date=as_of, phase="POST_CLOSE"),
        waves=(),
        datasets=entries,
        anomalies=(),
        drift_logs=(),
        sqlite_size_bytes=1024,
        sqlite_budget_bytes=50 * 1024 * 1024,
        sqlite_within_budget=True,
        upstream_sources=(),
    )
    health_service = MagicMock(spec=SystemDataHealthQueryService)
    health_service.get_data_health.return_value = health_view
    metadata_facade = MagicMock(spec=MetadataQueryFacade)
    metadata_facade.calendar_status.return_value = calendar_status

    class _Provider(Provider):
        scope = Scope.APP

        @provide
        def provide_health(self) -> SystemDataHealthQueryService:
            return health_service

        @provide
        def provide_metadata(self) -> MetadataQueryFacade:
            return metadata_facade

    app = FastAPI()
    app.include_router(ingestion_router, prefix="/api/v1")
    setup_dishka(make_async_container(_Provider()), app)
    return app


def _lake_entry(
    dataset_key: str,
    *,
    latest_business_date: date | None = date(2026, 6, 2),
    status: str = "ready",
    degraded_reason: str | None = None,
) -> DatasetHealthEntry:
    return DatasetHealthEntry(
        dataset_key=dataset_key,
        family="equity",
        wave="wave1",
        latest_business_date=latest_business_date,
        row_count=5000,
        lake_generation_id=7,
        status=status,
        source="tushare",
        degraded_reason=degraded_reason,
        optional_skip=False,
        updated_at="2026-06-02T17:30:00+08:00",
    )


@pytest.mark.unit
@pytest.mark.asyncio
class TestGetCloseReadiness:
    """GET /api/v1/ingestion/close-readiness — Lake v2 watermark readiness."""

    async def test_returns_ready_when_all_core_lake_datasets_have_ready_status(
        self,
    ) -> None:
        """All 6 core datasets with status='ready' yield overall status='ready'."""
        target = date(2026, 6, 2)
        entries = tuple(
            _lake_entry(ds_key, latest_business_date=target, status="ready")
            for ds_key in _CLOSE_CORE_LAKE_DATASETS
        )
        app = _make_close_readiness_app(entries, as_of=target)

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            resp = await client.get(
                "/api/v1/ingestion/close-readiness",
                params={"trade_date": target.isoformat()},
            )

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["status"] == "ready"
        assert data["calendar_status"] == "open"
        assert len(data["datasets"]) == len(_CLOSE_CORE_LAKE_DATASETS)
        assert all(item["ready"] is True for item in data["datasets"])
        assert all(item["reason"] is None for item in data["datasets"])
        baseline = data["workstation_baseline"]
        assert baseline is not None
        assert len(baseline["baseline_id"]) == 64
        assert baseline["scope_through"] == {
            "csi_a_share": target.isoformat(),
            "csi_etf_broad": target.isoformat(),
        }
        assert baseline["listed_share_through"] == target.isoformat()

    async def test_workstation_baseline_is_none_when_no_ready_market_watermarks(
        self,
    ) -> None:
        """Empty or failed market watermarks leave workstation_baseline as None."""
        target = date(2026, 6, 2)
        entries = (
            _lake_entry("eq_bars_daily", latest_business_date=target, status="failed"),
            _lake_entry(
                "etf_bars_nav_daily", latest_business_date=None, status="pending"
            ),
        )
        app = _make_close_readiness_app(entries, as_of=target)

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            resp = await client.get(
                "/api/v1/ingestion/close-readiness",
                params={"trade_date": target.isoformat(), "view": "receipt"},
            )

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["workstation_baseline"] is None

    async def test_accepts_degraded_and_marks_failed_or_non_watermark_status_incomplete(
        self,
    ) -> None:
        """Status='degraded' stays ready; 'failed' or 'success' marks incomplete."""
        target = date(2026, 6, 2)
        entries = (
            _lake_entry("eq_bars_daily", latest_business_date=target, status="ready"),
            _lake_entry(
                "eq_valuation_daily",
                latest_business_date=target,
                status="degraded",
                degraded_reason="PARTIAL_COVERAGE",
            ),
            _lake_entry(
                "etf_bars_nav_daily", latest_business_date=target, status="ready"
            ),
            _lake_entry("idx_bars_daily", latest_business_date=target, status="ready"),
            _lake_entry(
                "idx_valuation_daily",
                latest_business_date=target,
                status="failed",
                degraded_reason="UPSTREAM_TIMEOUT",
            ),
            _lake_entry(
                "eq_moneyflow_daily",
                latest_business_date=target,
                status="success",
            ),
        )
        app = _make_close_readiness_app(entries, as_of=target)

        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client,
        ):
            resp = await client.get(
                "/api/v1/ingestion/close-readiness",
                params={"trade_date": target.isoformat()},
            )

        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["status"] == "incomplete"
        by_ds = {item["dataset"]: item for item in data["datasets"]}
        assert by_ds["eq_bars_daily"]["ready"] is True
        assert by_ds["eq_valuation_daily"]["ready"] is True
        assert by_ds["idx_valuation_daily"]["ready"] is False
        assert by_ds["idx_valuation_daily"]["reason"] == "UPSTREAM_TIMEOUT"
        assert by_ds["eq_moneyflow_daily"]["ready"] is False
