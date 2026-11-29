"""Unit tests for saved factor evaluation run routes — DTO + error mapping."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import cast
from unittest.mock import MagicMock

import pytest
from ditto_application.exceptions import AppCommandError, AppQueryError
from ditto_application.processes.research.create_factor_evaluation_run import (
    CreateFactorEvaluationRun,
    CreateFactorEvaluationRunRequest,
)
from ditto_application.queries.factor_evaluation_runs import (
    FactorEvaluationRunQueryService,
    to_factor_evaluation_run_detail,
    to_factor_evaluation_run_summary,
)
from ditto_apps.api.routes import research_factor_evaluation_routes as routes
from ditto_apps.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.common import APIResponse
from ditto_apps.models.research import (
    CreateFactorEvaluationRunBody,
    FactorEvaluationRunDetailResponse,
    FactorEvaluationRunSummaryResponse,
)
from ditto_features.evaluation.input_identity import FactorEvaluationInput
from ditto_features.evaluation.r3_diagnostics_identity import (
    R3FactorDiagnosticsProvenance,
)
from ditto_features.evaluation.report import ICSummary
from ditto_features.evaluation.run_records import (
    FACTOR_EVALUATION_LABEL_DEFINITION_V2,
    FactorEvaluationRunRecord,
    MonthlyIcObservation,
    QuantileNavPath,
)
from fastapi import Response

pytestmark = pytest.mark.asyncio

_CreateRoute = Callable[..., Awaitable[APIResponse[FactorEvaluationRunSummaryResponse]]]
_ListRoute = Callable[
    ..., Awaitable[APIResponse[tuple[FactorEvaluationRunSummaryResponse, ...]]]
]
_DetailRoute = Callable[..., Awaitable[APIResponse[FactorEvaluationRunDetailResponse]]]

FACTOR_ID = "fx-momentum-20"


def _record(**overrides: object) -> FactorEvaluationRunRecord:
    return replace(_base_record(), **overrides)


def _base_record() -> FactorEvaluationRunRecord:
    return FactorEvaluationRunRecord(
        input_identity=FactorEvaluationInput(
            "1" * 64, "factor-run", "2" * 64, ("historical reconstruction",)
        ),
        provenance=R3FactorDiagnosticsProvenance(
            factor_id=FACTOR_ID,
            factor_version=1,
            evaluation_period=("2026-01-05", "2026-02-13"),
            dataset_id="dataset-fx",
            catalog_snapshot_id="snap-fx",
            universe="etf-fixture",
            cost_bps=0.0,
        ),
        asset_class="etf",
        adj="none",
        holding_period=5,
        n_quantiles=2,
        rolling_ir_window=2,
        label_definition=FACTOR_EVALUATION_LABEL_DEFINITION_V2,
        n_dates=2,
        dates=("2026-01-05", "2026-01-06"),
        ic=(0.2, -0.1),
        rolling_ir=(None, 1.0),
        quantile_nav=(
            QuantileNavPath(quantile=1, nav=(1.0, 0.99)),
            QuantileNavPath(quantile=2, nav=(1.0, 1.01)),
        ),
        ls_nav=(1.0, 1.02),
        monthly_ic=(MonthlyIcObservation(year=2026, month=1, mean_ic=0.05, days=2),),
        ic_summary=ICSummary(
            mean=0.05, std=0.21, icir=0.24, t_stat=0.34, p_value=0.79, win_rate=0.5
        ),
        created_at=datetime(2026, 11, 12, 9, 30, tzinfo=UTC),
    )


def _unwrap(route: Callable[..., object]) -> Callable[..., object]:
    return cast(Callable[..., object], getattr(route, "__dishka_orig_func__", route))


def _body() -> CreateFactorEvaluationRunBody:
    return CreateFactorEvaluationRunBody(
        start_date=date(2026, 1, 5),
        end_date=date(2026, 2, 13),
        dataset_id="dataset-fx",
        catalog_snapshot_id="snap-fx",
        universe="etf-fixture",
    )


async def test_create_maps_request_and_returns_summary() -> None:
    process = MagicMock(spec=CreateFactorEvaluationRun)
    process.create.return_value = _record()
    route = cast(_CreateRoute, _unwrap(routes.create_factor_evaluation_run))

    result = await route(
        FACTOR_ID,
        _body(),
        process,
        "key-1",
    )

    request = process.create.call_args.args[0]
    assert isinstance(request, CreateFactorEvaluationRunRequest)
    assert request.factor_id == FACTOR_ID
    assert request.dataset_id == "dataset-fx"
    assert request.catalog_snapshot_id == "snap-fx"
    assert request.universe == "etf-fixture"
    assert request.start == "2026-01-05"
    assert request.end == "2026-02-13"
    assert request.idempotency is not None
    assert request.idempotency.operation_id == "research_create_factor_evaluation_run"
    assert result.data.run_id.startswith("factor-evaluation:sha256:")
    assert result.data.period_start == date(2026, 1, 5)
    assert result.data.label_definition == FACTOR_EVALUATION_LABEL_DEFINITION_V2


async def test_create_maps_missing_input_to_unprocessable() -> None:
    process = MagicMock(spec=CreateFactorEvaluationRun)
    process.create.side_effect = AppQueryError(
        "无物化输入可评估",
        details={"reason": "MATERIALIZED_INPUT_MISSING"},
    )
    route = cast(_CreateRoute, _unwrap(routes.create_factor_evaluation_run))
    with pytest.raises(UnprocessableEntityError) as excinfo:
        await route(FACTOR_ID, _body(), process, "key-2")
    assert excinfo.value.error_code == "MATERIALIZED_INPUT_MISSING"


async def test_create_maps_command_errors_to_unprocessable() -> None:
    process = MagicMock(spec=CreateFactorEvaluationRun)
    process.create.side_effect = AppCommandError(
        "Idempotency-Key was reused with a different request",
        details={"code": "IDEMPOTENCY_KEY_REUSED"},
    )
    route = cast(_CreateRoute, _unwrap(routes.create_factor_evaluation_run))
    with pytest.raises(UnprocessableEntityError) as excinfo:
        await route(FACTOR_ID, _body(), process, "key-3")
    assert excinfo.value.error_code == "IDEMPOTENCY_KEY_REUSED"


async def test_list_projects_summaries() -> None:
    query = MagicMock(spec=FactorEvaluationRunQueryService)
    query.recent_page.return_value = (
        (to_factor_evaluation_run_summary(_record()),),
        21,
    )
    route = cast(_ListRoute, _unwrap(routes.list_factor_evaluation_runs))

    result = await route(FACTOR_ID, Response(), query, limit=5)

    query.recent_page.assert_called_once_with(FACTOR_ID, limit=5)
    assert result.pagination is not None
    assert result.pagination.total == 21
    assert len(result.data) == 1
    assert result.data[0].factor_id == FACTOR_ID
    assert result.data[0].n_dates == 2


async def test_detail_returns_series_and_summary_as_stored() -> None:
    query = MagicMock(spec=FactorEvaluationRunQueryService)
    record = _record()
    query.get.return_value = to_factor_evaluation_run_detail(record)
    route = cast(_DetailRoute, _unwrap(routes.get_factor_evaluation_run))

    result = await route(FACTOR_ID, Response(), record.run_id, query)

    assert result.data.run_id == record.run_id
    assert result.data.ic_summary.icir == pytest.approx(0.24)
    assert result.data.series.dates == ["2026-01-05", "2026-01-06"]
    assert result.data.series.ic == [0.2, -0.1]
    assert [column.quantile for column in result.data.series.quantile_nav] == [1, 2]
    assert result.data.series.monthly_ic[0].days == 2


async def test_detail_maps_not_found() -> None:
    query = MagicMock(spec=FactorEvaluationRunQueryService)
    query.get.side_effect = AppQueryError(
        "评价运行不存在",
        details={"reason": "evaluation_run_not_found"},
    )
    route = cast(_DetailRoute, _unwrap(routes.get_factor_evaluation_run))
    with pytest.raises(NotFoundError):
        await route(
            FACTOR_ID, Response(), "factor-evaluation:sha256:" + "0" * 64, query
        )
