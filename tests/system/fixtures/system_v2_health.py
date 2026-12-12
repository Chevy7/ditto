"""Shared read-only System v2 data-health route for minimal E2E fixture apps."""

from __future__ import annotations

from datetime import UTC, datetime

from ditto_apps.models.common import APIResponse
from ditto_apps.models.system_v2 import (
    QueryClockBoundaryResponse,
    SystemDataHealthResponse,
)
from fastapi import FastAPI


def register_fixture_system_data_health(app: FastAPI) -> None:
    """Answer shell QueryClock bootstrap without mounting full Data Layer v2."""

    @app.get(
        "/api/v1/system/data-health",
        response_model=APIResponse[SystemDataHealthResponse],
    )
    async def _fixture_system_data_health() -> APIResponse[SystemDataHealthResponse]:
        return APIResponse(
            data=SystemDataHealthResponse(
                overall_status="healthy",
                affected_uses=[],
                current_clock=QueryClockBoundaryResponse(
                    as_of_date=datetime.now(UTC).date().isoformat(),
                    phase="POST_CLOSE",
                ),
                waves=[],
                datasets=[],
                anomalies=[],
                drift_logs=[],
                sqlite_size_bytes=0,
                sqlite_budget_bytes=1024 * 1024 * 1024,
                sqlite_within_budget=True,
                upstream_sources=[],
            )
        )
