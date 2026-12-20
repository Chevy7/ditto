"""Live portfolio risk concentration & active factor IC health route."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppError, AppQueryError
from ditto_application.queries.portfolio_risk import (
    PortfolioRiskOverviewQueryService,
    PortfolioRiskScenarioRecomputeInput,
    ScenarioTradeDraftInput,
)
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Query

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.models.common import APIResponse
from ditto_apps.models.review_cockpit import (
    PortfolioRiskOverviewResponse,
    PortfolioRiskScenarioRecomputeRequest,
    PortfolioRiskScenarioRecomputeResponse,
)

router = APIRouter(prefix="/portfolio/risk", tags=["portfolio"])


def _raise_risk_error(exc: Exception) -> Never:
    if isinstance(exc, AppQueryError):
        code = str(exc.details.get("code", "PORTFOLIO_RISK_INVALID"))
        if code == "ACCOUNT_NOT_FOUND":
            raise NotFoundError(str(exc)) from exc
        raise UnprocessableEntityError(str(exc), error_code=code) from exc
    raise UnprocessableEntityError(
        str(exc), error_code="PORTFOLIO_RISK_INVALID"
    ) from exc


@router.get(
    "/overview",
    response_model=APIResponse[PortfolioRiskOverviewResponse],
    operation_id="portfolio_risk_get_overview",
)
@inject
async def get_portfolio_risk_overview(
    as_of_date: Annotated[date, Query(description="风险评估日期 (YYYY-MM-DD)")],
    query: Annotated[PortfolioRiskOverviewQueryService, FromComponent()],
    phase: Annotated[QueryPhase, Query(description="日内时相")] = "POST_CLOSE",
    account_id: Annotated[str | None, Query(min_length=1)] = None,
    consolidated_manual: Annotated[
        bool,
        Query(description="是否以 ALL_MANUAL 合并全部实盘只读视角汇总"),
    ] = False,
) -> APIResponse[PortfolioRiskOverviewResponse]:
    """Return concentration, SW L1/cap exposure, tail risk & active IC health."""
    effective_as_of = clock_daily_end_bound(as_of_date, phase)
    try:
        view = await asyncio.to_thread(
            query.get_overview,
            account_id=account_id,
            as_of_date=effective_as_of,
            consolidated_manual=consolidated_manual,
        )
    except (AppError, ValueError) as exc:
        _raise_risk_error(exc)
    return APIResponse(
        data=PortfolioRiskOverviewResponse.model_validate(view),
        read_semantics="pit_asof",
    )


@router.post(
    "/scenario-recompute",
    response_model=APIResponse[PortfolioRiskScenarioRecomputeResponse],
    operation_id="portfolio_risk_scenario_recompute",
)
@inject
async def recompute_portfolio_risk_scenario(
    body: PortfolioRiskScenarioRecomputeRequest,
    query: Annotated[PortfolioRiskOverviewQueryService, FromComponent()],
) -> APIResponse[PortfolioRiskScenarioRecomputeResponse]:
    """On-demand recompute of scenario 95% covariance VaR and 3-tier macro shocks."""
    req = PortfolioRiskScenarioRecomputeInput(
        as_of_date=body.as_of_date,
        account_id=body.account_id,
        trades=tuple(
            ScenarioTradeDraftInput(
                instrument_id=t.instrument_id,
                side=t.side,
                amount_cny=t.amount_cny,
                weight_delta=t.weight_delta,
            )
            for t in body.trades
        ),
        target_weights=body.target_weights,
        window_days=body.window_days,
        covariance_method=body.covariance_method,
    )
    try:
        view = await asyncio.to_thread(query.recompute_scenario_risk, req)
    except (AppError, ValueError) as exc:
        _raise_risk_error(exc)
    return APIResponse(
        data=PortfolioRiskScenarioRecomputeResponse.model_validate(view),
        read_semantics="pit_asof",
    )
