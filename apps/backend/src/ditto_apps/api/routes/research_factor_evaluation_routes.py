"""
Saved factor evaluation run create/read routes.

Maturity: experimental — explicit evaluation-run artifacts over the governed
factor surface. POST runs the real evaluator synchronously over the already
materialized derived frame (research scale) and persists the complete series;
GET reads saved artifacts only and never computes forward returns.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal, Never, cast

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppCommandError, AppQueryError
from ditto_application.processes.research.create_factor_evaluation_run import (
    CreateFactorEvaluationRun,
    CreateFactorEvaluationRunRequest,
)
from ditto_application.queries.factor_evaluation_runs import (
    FactorEvaluationRunDetailView,
    FactorEvaluationRunQueryService,
    FactorEvaluationRunSummaryView,
    to_factor_evaluation_run_summary,
)
from ditto_application.runtime.mutation_idempotency import canonical_request_hash
from fastapi import APIRouter, Path, Query, Response, status

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.api.mutation_idempotency import (
    IdempotencyKeyHeader,
    mutation_idempotency,
)
from ditto_apps.models.common import APIResponse, PaginationResponse
from ditto_apps.models.research import (
    CreateFactorEvaluationRunBody,
    FactorDailyCoverageResponse,
    FactorEvaluationInputResponse,
    FactorEvaluationRunDetailResponse,
    FactorEvaluationRunSummaryResponse,
    FactorEvaluationSampleResponse,
    FactorEvaluationSeriesResponse,
    GrossForwardReturnsResponse,
    ICSummaryResponse,
    MonthlyIcCell,
    QuantileNavColumn,
)

router = APIRouter(
    prefix="/research/factors/{factor_id}/evaluation-runs",
    tags=["research"],
)

_OPERATION_ID = "research_create_factor_evaluation_run"


def _to_summary_dto(
    view: FactorEvaluationRunSummaryView,
) -> FactorEvaluationRunSummaryResponse:
    """Project one saved run summary into its API DTO."""
    # asset_class/adj 的取值域在 FactorEvaluationRunRecord.__post_init__
    # fail-closed 校验；view/record 层以 str 传递，契约层收紧为 Literal。
    return FactorEvaluationRunSummaryResponse(
        run_id=view.run_id,
        input_identity=FactorEvaluationInputResponse.model_validate(
            view.input_identity
        ),
        factor_id=view.factor_id,
        factor_version=view.factor_version,
        period_start=view.period_start,
        period_end=view.period_end,
        holding_period=view.holding_period,
        n_quantiles=view.n_quantiles,
        rolling_ir_window=view.rolling_ir_window,
        asset_class=cast("Literal['stock', 'etf']", view.asset_class),
        adj=cast("Literal['none', 'qfq', 'hfq']", view.adj),
        dataset_id=view.dataset_id,
        catalog_snapshot_id=view.catalog_snapshot_id,
        universe=view.universe,
        cost_bps=view.cost_bps,
        label_definition=view.label_definition,
        corrects_run_id=view.corrects_run_id,
        n_dates=view.n_dates,
        created_at=view.created_at,
        unavailable_reason=view.unavailable_reason,
        sample=FactorEvaluationSampleResponse.model_validate(view.sample)
        if view.sample is not None
        else None,
    )


def _to_detail_dto(
    view: FactorEvaluationRunDetailView,
) -> FactorEvaluationRunDetailResponse:
    """Project one saved run with its summary and stored series."""
    stats = view.ic_summary
    sample = view.summary.sample
    summary = ICSummaryResponse(
        mean=stats.mean if stats.mean is not None else 0.0,
        std=stats.std if stats.std is not None else 0.0,
        icir=stats.icir if stats.icir is not None else 0.0,
        t_stat=stats.t_stat if stats.t_stat is not None else 0.0,
        p_value=stats.p_value if stats.p_value is not None else 1.0,
        win_rate=stats.win_rate if stats.win_rate is not None else 0.0,
        valid_days=stats.valid_days,
    )
    return FactorEvaluationRunDetailResponse(
        **_to_summary_dto(view.summary).model_dump(exclude={"unavailable_reason"}),
        ic_summary=summary,
        ic_statistics=summary if stats.p_value is not None else None,
        daily_coverage=[
            FactorDailyCoverageResponse.model_validate(item)
            for item in sample.daily_coverage
        ]
        if sample is not None and sample.daily_coverage is not None
        else None,
        series=FactorEvaluationSeriesResponse(
            input_identity=FactorEvaluationInputResponse.model_validate(
                view.series.input_identity
            ),
            factor_id=view.series.factor_id,
            factor_version=view.series.factor_version,
            holding_period=view.series.holding_period,
            n_quantiles=view.series.n_quantiles,
            rolling_ir_window=view.series.rolling_ir_window,
            period_start=view.series.period_start,
            period_end=view.series.period_end,
            n_dates=view.series.n_dates,
            dates=list(view.series.dates),
            ic=list(view.series.ic),
            rolling_ir=list(view.series.rolling_ir),
            quantile_nav=[
                QuantileNavColumn(quantile=column.quantile, nav=list(column.nav))
                for column in view.series.quantile_nav
            ],
            ls_nav=list(view.series.ls_nav),
            gross_forward_returns=GrossForwardReturnsResponse.model_validate(
                view.series.gross_forward_returns
            )
            if view.series.gross_forward_returns is not None
            else None,
            monthly_ic=[
                MonthlyIcCell(
                    year=cell.year,
                    month=cell.month,
                    mean_ic=cell.mean_ic,
                    days=cell.days,
                )
                for cell in view.series.monthly_ic
            ],
        ),
    )


@router.post(
    "",
    response_model=APIResponse[FactorEvaluationRunSummaryResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id=_OPERATION_ID,
)
@inject
async def create_factor_evaluation_run(
    factor_id: str,
    body: CreateFactorEvaluationRunBody,
    process: Annotated[CreateFactorEvaluationRun, FromComponent()],
    idempotency_key: IdempotencyKeyHeader,
) -> APIResponse[FactorEvaluationRunSummaryResponse]:
    """Explicitly evaluate one factor once and save the complete run artifact."""
    payload = {
        "factor_id": factor_id,
        **body.model_dump(
            mode="json",
            exclude={"corrects_run_id"} if body.corrects_run_id is None else None,
        ),
    }
    try:
        idempotency = mutation_idempotency(
            operation_id=_OPERATION_ID,
            resource_id=f"factor-evaluation:{factor_id}",
            raw_key=idempotency_key,
            request_payload=payload,
        )
        legacy_hash = (
            canonical_request_hash({**payload, "adj": "none"})
            if "adj" not in body.model_fields_set
            else None
        )
    except AppCommandError as exc:
        _raise_evaluation_run_error(exc)
    try:
        record = await asyncio.to_thread(
            process.create,
            CreateFactorEvaluationRunRequest(
                factor_id=factor_id,
                version=body.version,
                start=body.start_date.isoformat() if body.start_date else None,
                end=body.end_date.isoformat() if body.end_date else None,
                holding_period=body.holding_period,
                n_quantiles=body.n_quantiles,
                rolling_ir_window=body.rolling_ir_window,
                asset_class=body.asset_class,
                adj=body.adj,
                dataset_id=body.dataset_id or "",
                catalog_snapshot_id=body.catalog_snapshot_id or "",
                universe=body.universe or "",
                cost_bps=body.cost_bps,
                idempotency=idempotency,
                corrects_run_id=body.corrects_run_id,
                legacy_omitted_adj_hash=legacy_hash,
            ),
        )
    except AppCommandError as exc:
        _raise_evaluation_run_error(exc)
    except AppQueryError as exc:
        reason = str(exc.details.get("reason", "FACTOR_EVALUATION_REFUSED"))
        raise UnprocessableEntityError(str(exc), error_code=reason) from exc
    return APIResponse(data=_to_summary_dto(to_factor_evaluation_run_summary(record)))


@router.get(
    "",
    response_model=APIResponse[tuple[FactorEvaluationRunSummaryResponse, ...]],
    operation_id="research_list_factor_evaluation_runs",
)
@inject
async def list_factor_evaluation_runs(
    factor_id: str,
    response: Response,
    query: Annotated[FactorEvaluationRunQueryService, FromComponent()],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> APIResponse[tuple[FactorEvaluationRunSummaryResponse, ...]]:
    """List saved evaluation runs for one factor; missing artifacts stay empty."""
    try:
        summaries, total = await asyncio.to_thread(
            query.recent_page, factor_id, limit=limit
        )
    except AppQueryError as exc:
        _raise_evaluation_run_error(exc)
    response.headers["Cache-Control"] = "no-store"
    return APIResponse(
        data=tuple(_to_summary_dto(view) for view in summaries),
        pagination=PaginationResponse(total=total, limit=limit, offset=0),
    )


@router.get(
    "/{run_id}",
    response_model=APIResponse[FactorEvaluationRunDetailResponse],
    operation_id="research_get_factor_evaluation_run",
)
@inject
async def get_factor_evaluation_run(
    factor_id: str,
    response: Response,
    run_id: Annotated[str, Path(min_length=1)],
    query: Annotated[FactorEvaluationRunQueryService, FromComponent()],
) -> APIResponse[FactorEvaluationRunDetailResponse]:
    """Read one saved run's series and summary exactly as stored."""
    try:
        detail = await asyncio.to_thread(query.get, factor_id, run_id)
    except AppQueryError as exc:
        reason = str(exc.details.get("reason", ""))
        if reason == "evaluation_run_not_found":
            raise NotFoundError(str(exc)) from exc
        _raise_evaluation_run_error(exc)
    response.headers["Cache-Control"] = "no-store"
    return APIResponse(data=_to_detail_dto(detail))


def _raise_evaluation_run_error(exc: AppCommandError | AppQueryError) -> Never:
    code = exc.details.get("code")
    if not isinstance(code, str):
        code = str(exc.details.get("reason", "FACTOR_EVALUATION_RUN_INVALID"))
    raise UnprocessableEntityError(str(exc), error_code=code) from exc
