"""HTTP route for multi-run Backtest first-divergence-day comparison."""

from __future__ import annotations

import asyncio
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppError, AppNotFoundError, AppQueryError
from ditto_application.queries.backtest_divergence import (
    BacktestDivergenceQueryService,
)
from fastapi import APIRouter, Query

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.backtest_divergence import (
    BacktestCostBreakdownResponse,
    BacktestCostComparisonResponse,
    BacktestDivergenceAnalysisResponse,
    BacktestDivergenceComparisonResponse,
    DivergencePointSeriesItemResponse,
    Post5dImpactContributorResponse,
)
from ditto_apps.models.common import APIResponse

__all__ = ["router"]

router = APIRouter(prefix="/backtests", tags=["backtests"])


def _raise_divergence_error(exc: Exception) -> Never:
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    code = (
        str(exc.details.get("code", "BACKTEST_DIVERGENCE_INVALID"))
        if isinstance(exc, AppQueryError)
        else "BACKTEST_DIVERGENCE_INVALID"
    )
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


@router.get(
    "/compare-divergence",
    response_model=APIResponse[BacktestDivergenceComparisonResponse],
    operation_id="backtests_compare_divergence",
)
@inject
async def compare_backtest_divergence(
    baseline_run_id: Annotated[str, Query(min_length=1)],
    variant_run_id: Annotated[str, Query(min_length=1)],
    service: Annotated[BacktestDivergenceQueryService, FromComponent()],
    significance_threshold_pp: Annotated[float, Query(ge=0.0, le=50.0)] = 0.15,
    post_window_days: Annotated[int, Query(ge=1, le=30)] = 5,
) -> APIResponse[BacktestDivergenceComparisonResponse]:
    """Compare two backtest runs for first divergence, post-5d & 4-item costs."""
    try:
        view = await asyncio.to_thread(
            service.compare_runs,
            baseline_run_id=baseline_run_id,
            variant_run_id=variant_run_id,
            significance_threshold_pp=significance_threshold_pp,
            post_window_days=post_window_days,
        )
    except (AppError, ValueError) as exc:
        _raise_divergence_error(exc)

    a = view.analysis
    return APIResponse(
        data=BacktestDivergenceComparisonResponse(
            baseline_run_id=view.baseline_run_id,
            variant_run_id=view.variant_run_id,
            baseline_strategy_id=view.baseline_strategy_id,
            variant_strategy_id=view.variant_strategy_id,
            analysis=BacktestDivergenceAnalysisResponse(
                is_coincident=a.is_coincident,
                summary_sentence=a.summary_sentence,
                first_divergence_date=a.first_divergence_date,
                same_day_return_diff_pp=a.same_day_return_diff_pp,
                post_5d_window_dates=a.post_5d_window_dates,
                post_5d_cumulative_diff_pp=a.post_5d_cumulative_diff_pp,
                post_5d_impact_contributors=tuple(
                    Post5dImpactContributorResponse.model_validate(c)
                    for c in a.post_5d_impact_contributors
                ),
                cost_breakdown=BacktestCostComparisonResponse(
                    baseline=BacktestCostBreakdownResponse.model_validate(
                        a.cost_breakdown.baseline
                    ),
                    variant=BacktestCostBreakdownResponse.model_validate(
                        a.cost_breakdown.variant
                    ),
                    delta=BacktestCostBreakdownResponse.model_validate(
                        a.cost_breakdown.delta
                    ),
                ),
                aligned_series=tuple(
                    DivergencePointSeriesItemResponse.model_validate(s)
                    for s in a.aligned_series
                ),
            ),
        ),
        read_semantics="frozen_snapshot",
    )
