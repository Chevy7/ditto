"""行情数据与单标的技术曲线 API 路由."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time
from typing import Annotated, Literal, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.contracts.next_day_plan import NextDayPlanScreenerSourceInput
from ditto_application.exceptions import (
    AppCommandError,
    AppQueryError,
)
from ditto_application.processes.markets.record_next_day_plan import (
    RecordNextDayPlan,
    RecordNextDayPlanRequest,
)
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.market_chart import (
    MarketChartQueryFacade,
)
from ditto_application.queries.market_chart import (
    MarketChartRequest as AppMarketChartRequest,
)
from ditto_application.queries.market_context import (
    MarketContextFacade,
    MarketContextRequest,
    MarketContextView,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.next_day_plans import NextDayPlanQueryService
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService
from ditto_kernel.query_clock import QueryClock, QueryPhase
from fastapi import APIRouter, Path, Query, status
from pydantic import BaseModel, Field

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.api.query_clock import (
    SHANGHAI_TZ,
    clock_daily_end_bound,
    clock_to_shanghai_cutoff,
)
from ditto_apps.models.common import APIResponse, DataCoverageInfo
from ditto_apps.models.market import (
    Adjustment,
    CreateNextDayPlanRequest,
    EtfNavPoint,
    EtfNavResponse,
    IndicatorSeriesColumn,
    IndicatorSeriesResponse,
    MarketChartResponse,
    MarketContextDriverResponse,
    MarketContextImpactResponse,
    MarketContextMetricResponse,
    MarketContextResponse,
    NextDayPlanResponse,
    NextDayPlanSummaryResponse,
    WatchlistQuoteItemResponse,
    WatchlistQuotesRequest,
    WatchlistQuotesResponse,
)

router = APIRouter(prefix="/markets", tags=["markets"])
instruments_router = APIRouter(prefix="/instruments", tags=["instruments"])

_DEFAULT_MA_WINDOWS: tuple[int, ...] = (5, 20, 60)


def _resolve_clock_chart_bounds(
    *,
    start_date: date,
    end_date: date,
    clock: QueryClock,
    now: datetime,
) -> tuple[date, datetime, bool]:
    """Resolve ``(end_date, effective_now, historical_cutoff)`` for a ``QueryClock``."""
    now_shanghai = now.astimezone(SHANGHAI_TZ)
    if clock.as_of_date > now_shanghai.date() or (
        clock.as_of_date == now_shanghai.date()
        and clock.phase == "POST_CLOSE"
        and now_shanghai.time() < time(15, 0)
    ):
        raise UnprocessableEntityError(
            "Chart cutoff must not be in the future",
            error_code="MARKET_CHART_UNAVAILABLE",
        )

    clock_end_date = clock_daily_end_bound(clock.as_of_date, clock.phase, end_date)
    clock_cutoff = clock_to_shanghai_cutoff(clock.as_of_date, clock.phase)

    if clock_end_date < start_date:
        clamp_dt = min(
            datetime.combine(clock_end_date, time(20, 30), tzinfo=SHANGHAI_TZ),
            now,
        )
        return end_date, clamp_dt, True

    if clock.phase == "POST_CLOSE" and clock.as_of_date == now_shanghai.date():
        return clock_end_date, now, False

    return clock_end_date, min(clock_cutoff, now), True


class _ChartQueryParams(BaseModel):
    start_date: date = Field(description="开始日期 (YYYY-MM-DD)")
    end_date: date = Field(description="结束日期 (YYYY-MM-DD)")
    period: Literal["daily", "weekly", "monthly"] = Field(
        default="daily", description="K 线周期"
    )
    adjustment: Adjustment = Field(
        default=Adjustment.NONE, description="复权类型 (none/qfq/hfq)"
    )
    allow_experimental_data: bool = Field(
        default=False, description="显式允许 experimental 数据集"
    )
    as_of_date: date | None = Field(
        default=None, description="PIT 观察截止日期 (YYYY-MM-DD)"
    )
    phase: QueryPhase = Field(default="POST_CLOSE", description="日内时相")


@instruments_router.get(
    "/{instrument_id}/chart",
    response_model=APIResponse[MarketChartResponse],
    operation_id="instruments_get_chart",
)
@inject
async def get_instrument_chart(
    instrument_id: Annotated[int, Path(gt=0, description="标的 ID")],
    params: Annotated[_ChartQueryParams, Query()],
    chart: Annotated[MarketChartQueryFacade, FromComponent()],
    metadata: Annotated[MetadataQueryFacade, FromComponent()],
) -> APIResponse[MarketChartResponse]:
    """Read exact retained price and calendar evidence for one instrument chart."""
    start_date = params.start_date
    end_date = params.end_date
    period = params.period
    adjustment = params.adjustment
    allow_experimental_data = params.allow_experimental_data
    as_of_date = params.as_of_date
    phase = params.phase
    if start_date > end_date:
        raise UnprocessableEntityError(
            "start_date must not exceed end_date",
            error_code="MARKET_CHART_UNAVAILABLE",
        )
    now = datetime.now(UTC)
    explicit_clock: QueryClock | None = None
    if as_of_date is not None:
        explicit_clock = QueryClock(as_of_date=as_of_date, phase=phase)
        effective_end_date, effective_now, historical_cutoff = (
            _resolve_clock_chart_bounds(
                start_date=start_date,
                end_date=end_date,
                clock=explicit_clock,
                now=now,
            )
        )
    else:
        effective_end_date = end_date
        effective_now = now
        historical_cutoff = False

    instrument = await asyncio.to_thread(metadata.get_instrument, instrument_id)
    if instrument is None:
        raise NotFoundError("Instrument not found")
    try:
        view = await asyncio.to_thread(
            chart.get_chart,
            AppMarketChartRequest(
                instrument_id=instrument_id,
                asset_class=str(instrument["asset_class"]),
                start_date=start_date,
                end_date=effective_end_date,
                period=period,
                adjustment=adjustment.value,
                allow_experimental_data=allow_experimental_data,
                now=effective_now,
                historical_cutoff=historical_cutoff,
                clock=explicit_clock,
                delisted_on=date.fromisoformat(str(instrument["delist_date"]))
                if not historical_cutoff and instrument.get("delist_date")
                else None,
                listed_on=date.fromisoformat(str(instrument["list_date"]))
                if not historical_cutoff and instrument.get("list_date")
                else None,
                exchange=str(instrument.get("exchange") or "SSE"),
            ),
        )
    except (AppQueryError, ValueError) as error:
        raise UnprocessableEntityError(
            str(error), error_code="MARKET_CHART_UNAVAILABLE"
        ) from error
    return APIResponse(
        data=MarketChartResponse.model_validate(view),
        read_semantics="pit_asof" if explicit_clock is not None else "latest_available",
    )


def _market_context_response(view: MarketContextView) -> MarketContextResponse:
    return MarketContextResponse(
        as_of=view.as_of,
        knowledge_cutoff=view.knowledge_cutoff,
        publication_cutoff=view.publication_cutoff,
        source_snapshot_ids=list(view.source_snapshot_ids),
        source_snapshot_set_id=view.source_snapshot_set_id,
        status=view.status,
        feature_set_id=view.feature_set_id,
        feature_version=view.feature_version,
        regime_label=view.regime_label,
        regime_score=view.regime_score,
        drivers=[
            MarketContextDriverResponse(
                name=item.name,
                category=item.category,
                contribution=item.contribution,
                direction=item.direction,
            )
            for item in view.drivers
        ],
        metrics=[
            MarketContextMetricResponse(
                name=item.name,
                category=item.category,
                value=item.value,
                unit=item.unit,
                trend=item.trend,
                freshness=item.freshness,
                evidence_ref=item.evidence_ref,
            )
            for item in view.metrics
        ],
        impacts=[
            MarketContextImpactResponse(
                target_domain=item.target_domain,
                target=item.target,
                direction=item.direction,
                rationale_driver=item.rationale_driver,
            )
            for item in view.impacts
        ],
        missing_inputs=list(view.missing_inputs),
        data_conflicts=list(view.data_conflicts),
        uncertainties=list(view.uncertainties),
        evidence_refs=list(view.evidence_refs),
    )


@router.get(
    "/context",
    response_model=APIResponse[MarketContextResponse],
    operation_id="markets_get_context",
)
@inject
async def get_market_context(
    facade: Annotated[MarketContextFacade, FromComponent()],
    as_of_date: Annotated[date, Query(description="PIT 观察截止日期 (YYYY-MM-DD)")],
    phase: Annotated[QueryPhase, Query(description="日内时相")] = "POST_CLOSE",
    source_snapshot_id: Annotated[list[str] | None, Query()] = None,
) -> APIResponse[MarketContextResponse]:
    """Read one market context from explicit or Lake v2 server-resolved snapshots."""
    resolved_clock = QueryClock(as_of_date=as_of_date, phase=phase)
    cutoff = clock_to_shanghai_cutoff(as_of_date, phase)
    resolved = tuple(source_snapshot_id or ())
    try:
        view = await asyncio.to_thread(
            facade.get_context,
            MarketContextRequest(
                as_of=cutoff,
                knowledge_cutoff=cutoff,
                publication_cutoff=cutoff,
                source_snapshot_ids=resolved,
                clock=resolved_clock,
            ),
        )
    except (AppQueryError, ValueError) as exc:
        raise UnprocessableEntityError(
            str(exc),
            error_code="MARKET_CONTEXT_INVALID",
        ) from exc
    return APIResponse(
        data=_market_context_response(view),
        read_semantics="pit_asof",
    )


_MAX_MA_WINDOW_COUNT = 16
_MAX_MA_WINDOW_LENGTH = 500


class _IndicatorSeriesQueryParams(BaseModel):
    start_date: date | None = Field(default=None, description="开始日期")
    end_date: date | None = Field(default=None, description="结束日期")
    adjustment: Adjustment = Field(
        default=Adjustment.NONE, description="复权类型 (none/qfq/hfq)"
    )
    allow_experimental_data: bool = Field(
        default=False, description="显式允许 experimental 数据集"
    )
    ma_windows: list[int] | None = Field(
        default=None, description="MA 窗口列表, 默认 [5, 20, 60]"
    )
    indicators: list[str] | None = Field(
        default=None, description="叠加类别列表 (ma/donchian/macd/rsi/atr)"
    )
    as_of_date: date | None = Field(
        default=None, description="PIT 观察截止日期 (YYYY-MM-DD)"
    )
    phase: QueryPhase = Field(default="POST_CLOSE", description="日内时相")


@instruments_router.get(
    "/{instrument_id}/indicator-series",
    response_model=APIResponse[IndicatorSeriesResponse],
    operation_id="instruments_get_indicator_series",
)
@inject
async def get_instrument_indicator_series(
    instrument_id: Annotated[int, Path(gt=0, description="标的 ID")],
    params: Annotated[_IndicatorSeriesQueryParams, Query()],
    facade: Annotated[MarketQueryFacade, FromComponent()],
) -> APIResponse[IndicatorSeriesResponse]:
    """查询叠加指标全序列（technical-analysis registry 既有公式）."""
    start_date = params.start_date
    end_date = params.end_date
    adjustment = params.adjustment
    allow_experimental_data = params.allow_experimental_data
    ma_windows = params.ma_windows
    indicators = params.indicators
    as_of_date = params.as_of_date
    phase = params.phase
    if start_date is not None and end_date is not None and start_date > end_date:
        raise UnprocessableEntityError(
            "start_date must not exceed end_date",
            error_code="INDICATOR_SERIES_INVALID",
        )
    resolved_indicators = list(indicators) if indicators is not None else []
    if ma_windows is not None:
        resolved_windows = list(ma_windows)
    elif indicators is None or "ma" in resolved_indicators:
        resolved_windows = list(_DEFAULT_MA_WINDOWS)
    else:
        resolved_windows = []
    if len(resolved_windows) > _MAX_MA_WINDOW_COUNT or any(
        w < 1 or w > _MAX_MA_WINDOW_LENGTH for w in resolved_windows
    ):
        raise UnprocessableEntityError(
            "ma_windows must contain at most 16 integers in [1, 500]",
            error_code="INDICATOR_SERIES_INVALID",
        )
    effective_end = (
        clock_daily_end_bound(as_of_date, phase, end_date)
        if as_of_date is not None
        else end_date
    )
    df = await asyncio.to_thread(
        facade.indicator_series,
        instrument_id=instrument_id,
        start=start_date.isoformat() if start_date else None,
        end=effective_end.isoformat() if effective_end else None,
        adj=adjustment.value,
        allow_experimental_data=allow_experimental_data,
        ma_windows=resolved_windows,
        include=frozenset(resolved_indicators),
    )
    trade_dates = (
        df.get_column("trade_date").cast(str).to_list() if not df.is_empty() else []
    )
    window_by_name = {f"ma_{window}": window for window in resolved_windows}
    series = [
        IndicatorSeriesColumn(
            name=name,
            window=window_by_name.get(name),
            values=df.get_column(name).to_list(),
        )
        for name in df.columns
        if name != "trade_date"
    ]
    return APIResponse(
        data=IndicatorSeriesResponse(
            instrument_id=instrument_id,
            adjustment=adjustment,
            registry_version="technical-indicator-registry.v1",
            trade_dates=trade_dates,
            series=series,
        ),
        read_semantics="pit_asof" if as_of_date is not None else "latest_available",
    )


@instruments_router.get(
    "/{instrument_id}/etf-nav",
    response_model=APIResponse[EtfNavResponse],
    operation_id="instruments_get_etf_nav",
)
@inject
async def get_instrument_etf_nav(
    instrument_id: Annotated[int, Path(gt=0, description="标的 ID")],
    facade: Annotated[MarketQueryFacade, FromComponent()],
    start_date: Annotated[date | None, Query(description="开始日期")] = None,
    end_date: Annotated[date | None, Query(description="结束日期")] = None,
    as_of_date: Annotated[
        date | None, Query(description="PIT 观察截止日期 (YYYY-MM-DD)")
    ] = None,
    phase: Annotated[QueryPhase, Query(description="日内时相")] = "POST_CLOSE",
) -> APIResponse[EtfNavResponse]:
    """查询同一标准发布的最新可见 ETF 单位净值和实际覆盖范围。"""
    if start_date is not None and end_date is not None and start_date > end_date:
        raise UnprocessableEntityError(
            "start_date must not exceed end_date",
            error_code="ETF_NAV_INVALID",
        )
    effective_end = end_date
    clock_cutoff: datetime | None = None
    has_clock = as_of_date is not None
    if as_of_date is not None:
        effective_end = clock_daily_end_bound(as_of_date, phase, end_date)
        clock_cutoff = clock_to_shanghai_cutoff(as_of_date, phase)
    view = await asyncio.to_thread(
        facade.get_etf_nav_display,
        instrument_id=instrument_id,
        start=start_date.isoformat() if start_date else None,
        end=effective_end.isoformat() if effective_end else None,
        cutoff=clock_cutoff,
    )
    points = [
        EtfNavPoint(nav_date=str(row["trade_date"]), nav=float(row["unit_nav"]))
        for row in view.rows.to_dicts()
        if row.get("unit_nav") is not None
    ]
    semantics: Literal["pit_asof", "latest_available"] = (
        "pit_asof" if has_clock else "latest_available"
    )
    return APIResponse(
        read_semantics=semantics,
        data=EtfNavResponse(
            instrument_id=instrument_id,
            points=points,
            read_semantics=semantics,
            data_version_id=view.data_version_id,
            data_coverage=DataCoverageInfo.from_view(view.coverage),
        ),
    )


@router.post(
    "/watchlist/quotes",
    response_model=APIResponse[WatchlistQuotesResponse],
    operation_id="markets_query_watchlist_quotes",
)
@inject
async def post_watchlist_quotes(
    query: WatchlistQuotesRequest,
    service: Annotated[WatchlistQuotesQueryService, FromComponent()],
) -> APIResponse[WatchlistQuotesResponse]:
    """Query Watchlist quotes in mixed-date ``latest`` or exact ``common_date`` mode."""
    clock = (
        QueryClock(as_of_date=query.as_of_date, phase=query.phase)
        if query.as_of_date is not None and query.phase is not None
        else None
    )
    view = await asyncio.to_thread(
        service.get_quotes,
        instrument_ids=query.instrument_ids,
        mode=query.mode,
        target_date=query.target_date,
        clock=clock,
    )
    return APIResponse(
        read_semantics="pit_asof" if clock is not None else "latest_available",
        data=WatchlistQuotesResponse(
            mode=view.mode,
            common_trade_date=(
                view.common_trade_date.isoformat() if view.common_trade_date else None
            ),
            asset_class_latest_dates={
                ac: (day.isoformat() if day else None)
                for ac, day in view.asset_class_latest_dates.items()
            },
            items=[
                WatchlistQuoteItemResponse(
                    instrument_id=item.instrument_id,
                    ticker=item.ticker,
                    name=item.name,
                    asset_class=item.asset_class,
                    quote_date=item.quote_date.isoformat() if item.quote_date else None,
                    close=item.close,
                    prev_close=item.prev_close,
                    change=item.change,
                    change_rate=item.change_pct,
                    waiting_update=item.waiting_update,
                    missing_reason=item.missing_reason,
                )
                for item in view.items
            ],
        ),
    )


@router.post(
    "/next-day-plans",
    response_model=APIResponse[NextDayPlanResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="markets_create_next_day_plan",
)
@inject
async def record_next_day_plan(
    body: CreateNextDayPlanRequest,
    process: Annotated[RecordNextDayPlan, FromComponent()],
) -> APIResponse[NextDayPlanResponse]:
    """Append one immutable post-market record of candidate reasons and plan."""
    try:
        view = await asyncio.to_thread(
            process.record,
            RecordNextDayPlanRequest(
                observation_date=body.observation_date.isoformat(),
                candidate_notes=tuple(
                    (note.instrument_id, note.reason) for note in body.candidate_notes
                ),
                next_day_plan=body.next_day_plan,
                source_judgment_id=body.source_judgment_id,
                source_review_id=body.source_review_id,
                account_id=body.account_id,
                screener_sources=tuple(
                    NextDayPlanScreenerSourceInput(
                        screener_id=src.screener_id,
                        screener_name=src.screener_name,
                        observation_date=src.observation_date.isoformat(),
                        comparison_date=(
                            src.comparison_date.isoformat()
                            if src.comparison_date is not None
                            else None
                        ),
                        change_kind=src.change_kind,
                        hit_value=src.hit_value,
                        threshold=src.threshold,
                    )
                    for src in (body.screener_sources or ())
                ),
                structured_condition=body.structured_condition,
                planned_entry=body.planned_entry,
                planned_stop=body.planned_stop,
                planned_target=body.planned_target,
                risk_1r=body.risk_1r,
                tags=body.tags or (),
                signal_id=body.signal_id,
            ),
        )
    except AppCommandError as exc:
        raise UnprocessableEntityError(
            str(exc),
            error_code=str(exc.details.get("code", "NEXT_DAY_PLAN_INVALID")),
        ) from exc
    return APIResponse(data=NextDayPlanResponse.model_validate(view))


@router.get(
    "/next-day-plans",
    response_model=APIResponse[list[NextDayPlanSummaryResponse]],
    operation_id="markets_list_next_day_plans",
)
@inject
async def list_next_day_plans(
    query: Annotated[NextDayPlanQueryService, FromComponent()],
    observation_date: Annotated[str | None, Query(min_length=10, max_length=10)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> APIResponse[list[NextDayPlanSummaryResponse]]:
    """Reopen saved post-market plans by their original observation date."""
    try:
        summaries = (
            await asyncio.to_thread(
                query.list_by_observation, observation_date, limit=limit
            )
            if observation_date is not None
            else await asyncio.to_thread(query.list_recent, limit=limit)
        )
    except AppQueryError as exc:
        _raise_plan_query_error(exc)
    return APIResponse(
        data=[NextDayPlanSummaryResponse.model_validate(item) for item in summaries],
        read_semantics="latest_available",
    )


@router.get(
    "/next-day-plans/{plan_id}",
    response_model=APIResponse[NextDayPlanResponse],
    operation_id="markets_get_next_day_plan",
)
@inject
async def get_next_day_plan(
    plan_id: Annotated[str, Path(min_length=1)],
    query: Annotated[NextDayPlanQueryService, FromComponent()],
) -> APIResponse[NextDayPlanResponse]:
    """Reopen one exact plan; a fixed record never moves under a later date."""
    try:
        view = await asyncio.to_thread(query.get, plan_id)
    except AppQueryError as exc:
        _raise_plan_query_error(exc)
    return APIResponse(
        data=NextDayPlanResponse.model_validate(view),
        read_semantics="latest_available",
    )


def _raise_plan_query_error(exc: AppQueryError) -> Never:
    reason = str(exc.details.get("reason", "NEXT_DAY_PLAN_INVALID"))
    if reason == "next_day_plan_not_found":
        raise NotFoundError(str(exc)) from exc
    raise UnprocessableEntityError(str(exc), error_code=reason) from exc
