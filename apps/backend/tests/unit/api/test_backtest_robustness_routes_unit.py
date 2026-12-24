"""Unit tests for BacktestRobustness HTTP route error-mapping branches."""

from __future__ import annotations

from datetime import date
from typing import cast

import pytest
from dishka import Provider, Scope, make_async_container, provide
from dishka.integrations.fastapi import setup_dishka
from ditto_application.exceptions import (
    AppCommandError,
    AppErrorCategory,
    AppNotFoundError,
    AppValidationError,
)
from ditto_application.processes.execution.backtest_robustness import (
    BacktestRobustnessService,
)
from ditto_apps.openapi_contract import create_openapi_app
from fastapi.testclient import TestClient


class _RaisingRobustnessService:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def run_rebalance_timing_sensitivity(self, _req: object) -> object:
        raise self._exc

    def run_cost_sensitivity(self, _req: object) -> object:
        raise self._exc

    def run_block_bootstrap(self, _req: object) -> object:
        raise self._exc


class _StubProvider(Provider):
    scope = Scope.APP

    def __init__(self, svc: _RaisingRobustnessService) -> None:
        super().__init__()
        self._svc = svc

    @provide
    def robustness(self) -> BacktestRobustnessService:
        return cast(BacktestRobustnessService, self._svc)


def _client_with_error(exc: Exception) -> TestClient:
    app = create_openapi_app(include_debug=False)
    container = make_async_container(_StubProvider(_RaisingRobustnessService(exc)))
    setup_dishka(container, app)
    return TestClient(app)


@pytest.mark.parametrize(
    ("exc", "expected_status"),
    [
        (AppNotFoundError("run missing"), 404),
        (AppValidationError("bad expression"), 422),
        (AppCommandError("business err", code="ROBUSTNESS_FAILED"), 422),
        (
            AppCommandError(
                "Interactive backtest queue is full; retry shortly",
                category=AppErrorCategory.BAD_REQUEST,
                code="COMPUTATION_QUEUE_FULL",
            ),
            400,
        ),
    ],
)
def test_backtest_robustness_routes_map_all_exception_classes(
    exc: Exception,
    expected_status: int,
) -> None:
    """Every robustness route maps NotFound, Validation, and App errors cleanly."""
    client = _client_with_error(exc)
    window = {
        "start_date": date(2025, 1, 2).isoformat(),
        "end_date": date(2025, 3, 31).isoformat(),
        "expression": "ts_pct_change(close, 5)",
    }

    r1 = client.post("/api/v1/backtests/rebalance-timing-sensitivity", json=window)
    assert r1.status_code == expected_status

    r2 = client.post("/api/v1/backtests/cost-sensitivity", json=window)
    assert r2.status_code == expected_status

    r3 = client.post(
        "/api/v1/backtests/block-bootstrap",
        json={"daily_returns": [0.01, -0.01, 0.005, 0.002, -0.003]},
    )
    assert r3.status_code == expected_status
