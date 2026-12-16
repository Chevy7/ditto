"""Quantitative x PA/ICT/Wyckoff Review Cockpit routes (/api/v1/portfolio/review/*)."""

from __future__ import annotations

import asyncio
import calendar
from datetime import date
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppError, AppQueryError
from ditto_application.queries.intraday import IntradayTcaQueryService
from ditto_application.queries.live_backtest_drift import (
    LiveBacktestDriftQueryService,
    LiveBacktestDriftView,
)
from ditto_application.queries.review_cockpit import ReviewCockpitQueryService
from ditto_application.queries.review_markdown_export import (
    IntradayTcaReportLike,
    render_periodic_review_markdown,
)
from fastapi import APIRouter, Query

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.common import APIResponse
from ditto_apps.models.review_cockpit import (
    CalendarDayCellResponse,
    LiveBacktestDriftResponse,
    ReviewCalendarResponse,
    ReviewCockpitResponse,
    ReviewMarkdownExportQueryParams,
    ReviewMarkdownExportResponse,
    ReviewTagStatsResponse,
    ReviewTradesResponse,
    TagExpectancyRowResponse,
)

router = APIRouter(prefix="/portfolio/review", tags=["portfolio"])


def _raise_review_error(exc: Exception) -> Never:
    if isinstance(exc, AppQueryError):
        code = str(exc.details.get("code", "REVIEW_COCKPIT_INVALID"))
        if code in {
            "ACCOUNT_NOT_FOUND",
            "STRATEGY_NOT_FOUND",
            "BACKTEST_RUN_NOT_FOUND",
        }:
            raise NotFoundError(str(exc)) from exc
        raise UnprocessableEntityError(str(exc), error_code=code) from exc
    raise UnprocessableEntityError(
        str(exc), error_code="REVIEW_COCKPIT_INVALID"
    ) from exc


@router.get(
    "/cockpit",
    response_model=APIResponse[ReviewCockpitResponse],
    operation_id="portfolio_review_get_cockpit",
)
@inject
async def get_review_cockpit(
    account_id: Annotated[str, Query(min_length=1)],
    start_date: Annotated[date, Query()],
    end_date: Annotated[date, Query()],
    query: Annotated[ReviewCockpitQueryService, FromComponent()],
    paper_account_id: Annotated[str | None, Query(min_length=1)] = None,
    strategy_id: Annotated[str | None, Query(min_length=1)] = None,
    benchmark_index_code: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[ReviewCockpitResponse]:
    """Return Weekly Review identity, 8-step Alpha Waterfall, Carino Brinson & plans."""
    try:
        view = await asyncio.to_thread(
            query.get_cockpit,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            paper_account_id=paper_account_id,
            strategy_id=strategy_id,
            benchmark_index_code=benchmark_index_code,
        )
    except (AppError, ValueError) as exc:
        _raise_review_error(exc)
    return APIResponse(
        data=ReviewCockpitResponse.model_validate(view),
        read_semantics="pit_asof",
    )


@router.get(
    "/trades",
    response_model=APIResponse[ReviewTradesResponse],
    operation_id="portfolio_review_list_trades",
)
@inject
async def list_review_trades(
    account_id: Annotated[str, Query(min_length=1)],
    start_date: Annotated[date, Query()],
    end_date: Annotated[date, Query()],
    query: Annotated[ReviewCockpitQueryService, FromComponent()],
    instrument_id: Annotated[int | None, Query(gt=0)] = None,
    tag: Annotated[str | None, Query(min_length=1)] = None,
    include_overlays: Annotated[bool, Query()] = True,
) -> APIResponse[ReviewTradesResponse]:
    """Return trade-level MAE/MFE, exact 1R multiples & PIT-safe PA/ICT overlays."""
    try:
        view = await asyncio.to_thread(
            query.list_trades,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            instrument_id=instrument_id,
            tag=tag,
            include_overlays=include_overlays,
        )
    except (AppError, ValueError) as exc:
        _raise_review_error(exc)
    return APIResponse(
        data=ReviewTradesResponse.model_validate(view),
        read_semantics="pit_asof",
    )


@router.get(
    "/tag-stats",
    response_model=APIResponse[ReviewTagStatsResponse],
    operation_id="portfolio_review_get_tag_stats",
)
@inject
async def get_review_tag_stats(
    account_id: Annotated[str, Query(min_length=1)],
    start_date: Annotated[date, Query()],
    end_date: Annotated[date, Query()],
    query: Annotated[ReviewCockpitQueryService, FromComponent()],
) -> APIResponse[ReviewTagStatsResponse]:
    """Return PA/ICT/Wyckoff & discipline tag expectancy strictly over risk_1r > 0."""
    try:
        rows = await asyncio.to_thread(
            query.get_tag_stats,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
        )
    except (AppError, ValueError) as exc:
        _raise_review_error(exc)
    return APIResponse(
        data=ReviewTagStatsResponse(
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            rows=tuple(TagExpectancyRowResponse.model_validate(r) for r in rows),
        ),
        read_semantics="pit_asof",
    )


@router.get(
    "/calendar",
    response_model=APIResponse[ReviewCalendarResponse],
    operation_id="portfolio_review_get_calendar",
)
@inject
async def get_review_calendar(
    account_id: Annotated[str, Query(min_length=1)],
    year: Annotated[int, Query(ge=1990, le=2100)],
    month: Annotated[int, Query(ge=1, le=12)],
    query: Annotated[ReviewCockpitQueryService, FromComponent()],
) -> APIResponse[ReviewCalendarResponse]:
    """Return monthly natural-day PnL & discipline calendar heatmap."""
    start_date = date(year, month, 1)
    end_date = date(year, month, calendar.monthrange(year, month)[1])
    try:
        days = await asyncio.to_thread(
            query.get_calendar,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
        )
    except (AppError, ValueError) as exc:
        _raise_review_error(exc)
    return APIResponse(
        data=ReviewCalendarResponse(
            account_id=account_id,
            year=year,
            month=month,
            days=tuple(CalendarDayCellResponse.model_validate(d) for d in days),
        ),
        read_semantics="pit_asof",
    )


@router.get(
    "/live-backtest-drift",
    response_model=APIResponse[LiveBacktestDriftResponse],
    operation_id="portfolio_review_live_backtest_drift",
)
@inject
async def get_live_backtest_drift(
    paper_account_id: Annotated[str, Query(min_length=1)],
    drift_query: Annotated[LiveBacktestDriftQueryService, FromComponent()],
    strategy_id: Annotated[str | None, Query(min_length=1)] = None,
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    backtest_run_id: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[LiveBacktestDriftResponse]:
    """Align Paper NAV vs isolated same-window Track 2 backtest & decompose drift."""
    try:
        view = await asyncio.to_thread(
            drift_query.get_drift,
            paper_account_id=paper_account_id,
            strategy_id=strategy_id,
            start_date=start_date,
            end_date=end_date,
            backtest_run_id=backtest_run_id,
        )
    except (AppError, ValueError) as exc:
        _raise_review_error(exc)
    return APIResponse(
        data=LiveBacktestDriftResponse.model_validate(view),
        read_semantics="pit_asof",
    )


@router.get(
    "/report-markdown",
    response_model=APIResponse[ReviewMarkdownExportResponse],
    operation_id="portfolio_review_export_markdown",
)
@inject
async def export_review_markdown(
    params: Annotated[ReviewMarkdownExportQueryParams, Query()],
    query: Annotated[ReviewCockpitQueryService, FromComponent()],
    drift_query: Annotated[LiveBacktestDriftQueryService, FromComponent()],
    intraday_tca: Annotated[IntradayTcaQueryService, FromComponent()],
) -> APIResponse[ReviewMarkdownExportResponse]:
    """Generate a structured Markdown periodic review report across review views."""

    def _assemble() -> ReviewMarkdownExportResponse:
        cockpit = query.get_cockpit(
            account_id=params.account_id,
            start_date=params.start_date,
            end_date=params.end_date,
            paper_account_id=params.paper_account_id,
            strategy_id=params.strategy_id,
            benchmark_index_code=params.benchmark_index_code,
        )
        tag_stats = query.get_tag_stats(
            account_id=params.account_id,
            start_date=params.start_date,
            end_date=params.end_date,
        )
        tca_report: IntradayTcaReportLike | None = None
        if params.account_id.strip() != "ALL_MANUAL":
            try:
                tca_view = intraday_tca.get_period_tca(
                    account_id=params.account_id,
                    start_date=params.start_date,
                    end_date=params.end_date,
                    as_of_date=params.end_date,
                )
                tca_report = tca_view.report
            except (AppError, ValueError):
                tca_report = None

        drift_view: LiveBacktestDriftView | None = None
        target_paper_id = (
            params.paper_account_id
            if params.paper_account_id
            else (params.account_id if cockpit.account_kind == "paper" else None)
        )
        if target_paper_id is not None:
            try:
                drift_view = drift_query.get_drift(
                    paper_account_id=target_paper_id,
                    strategy_id=params.strategy_id,
                    start_date=params.start_date,
                    end_date=params.end_date,
                )
            except (AppError, ValueError):
                drift_view = None

        exported = render_periodic_review_markdown(
            cockpit=cockpit,
            tag_stats=tag_stats,
            intraday_tca=tca_report,
            drift=drift_view,
            paper_account_id=target_paper_id,
            strategy_id=params.strategy_id,
        )
        return ReviewMarkdownExportResponse.model_validate(exported)

    try:
        payload = await asyncio.to_thread(_assemble)
    except (AppError, ValueError) as exc:
        _raise_review_error(exc)
    return APIResponse(
        data=payload,
        read_semantics="pit_asof",
    )
