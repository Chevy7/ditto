"""HTTP route for multi-run Backtest first-divergence-day comparison."""

from __future__ import annotations

import asyncio
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.queries.backtest_divergence import (
    BacktestDivergenceQueryService,
)
from fastapi import APIRouter, Query

from ditto_apps.models.backtest_divergence import (
    BacktestCostBreakdownResponse,
    BacktestCostComparisonResponse,
    BacktestDivergenceAnalysisResponse,
    BacktestDivergenceComparisonResponse,
    DivergencePointSeriesItemResponse,
    Post5dImpactContributorResponse,
)
from ditto_apps.models.envelope import APIResponse

__all__ = ["router"]

router = APIRouter(prefix="/backtests", tags=["backtests"])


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
    post_window_days: Annotated[int, Query(ge=5, le=5)] = 5,
) -> APIResponse[BacktestDivergenceComparisonResponse]:
    """Compare two backtest runs for first divergence, post-5d & 4-item costs."""
    view = await asyncio.to_thread(
        service.compare_runs,
        baseline_run_id=baseline_run_id,
        variant_run_id=variant_run_id,
        significance_threshold_pp=significance_threshold_pp,
        post_window_days=post_window_days,
    )

    a = view.analysis
    return APIResponse(
        data=BacktestDivergenceComparisonResponse(
            baseline_run_id=view.baseline_run_id,
            variant_run_id=view.variant_run_id,
            baseline_strategy_id=view.baseline_strategy_id,
            variant_strategy_id=view.variant_strategy_id,
            analysis=BacktestDivergenceAnalysisResponse(
                is_coincident=a.is_coincident,
                comparison_status=a.comparison_status,
                common_date_count=a.common_date_count,
                post_window_observed_days=a.post_window_observed_days,
                missing_trading_days=a.missing_trading_days,
                unexplained_return_diff_pp=a.unexplained_return_diff_pp,
                summary_sentence=a.summary_sentence,
                first_divergence_date=a.first_divergence_date,
                same_day_return_diff_pp=a.same_day_return_diff_pp,
                post_5d_window_dates=a.post_5d_window_dates,
                post_5d_cumulative_diff_pp=a.post_5d_cumulative_diff_pp,
                post_5d_impact_contributors=tuple(
                    Post5dImpactContributorResponse.model_validate(c)
                    for c in a.post_5d_impact_contributors
                ),
                cost_breakdown=None
                if a.cost_breakdown is None
                or a.comparison_status == "incomparable_no_overlap"
                else BacktestCostComparisonResponse(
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
