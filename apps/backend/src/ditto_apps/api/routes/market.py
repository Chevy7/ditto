"""行情数据 API 路由."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal, Never
from zoneinfo import ZoneInfo

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import (
    AppCommandError,
    AppProcessError,
    AppQueryError,
)
from ditto_application.processes.experiments.regime_diagnostics_reader import (
    RegimeDiagnosticsReader,
    RegimeDiagnosticsScope,
    RegimeDiagnosticsView,
    RegimeObservation,
)
from ditto_application.processes.markets.record_next_day_plan import (
    RecordNextDayPlan,
    RecordNextDayPlanRequest,
)
from ditto_application.queries.market import MarketQueryFacade
from ditto_application.queries.market_chart import (
    MarketChartQueryFacade,
    MarketChartRequest,
)
from ditto_application.queries.market_context import (
    MarketContextFacade,
    MarketContextRequest,
    MarketContextView,
)
from ditto_application.queries.metadata import MetadataQueryFacade
from ditto_application.queries.next_day_plans import NextDayPlanQueryService
from ditto_application.queries.snapshot_readiness import SnapshotReadinessQuery
from ditto_application.queries.watchlist_quotes import WatchlistQuotesQueryService
from ditto_kernel.query_clock import QueryClock
from fastapi import APIRouter, Depends, Path, Query, status

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.common import APIResponse, DataCoverageInfo
from ditto_apps.models.market import (
    Bar,
    BarsQuery,
    CreateNextDayPlanBody,
    EtfNavPoint,
    EtfNavQuery,
    EtfNavResponse,
    IndicatorSeriesColumn,
    IndicatorSeriesQuery,
    IndicatorSeriesResponse,
    MarketChartQuery,
    MarketChartResponse,
    MarketContextDriverResponse,
    MarketContextImpactResponse,
    MarketContextMetricResponse,
    MarketContextResponse,
    NextDayPlanResponse,
    NextDayPlanSummaryResponse,
    RegimeDiagnosticsResponse,
    RegimeIndicatorResponse,
    RegimeObservationResponse,
    RegimeTransitionResponse,
    WatchlistQuoteItemResponse,
    WatchlistQuotesQuery,
    WatchlistQuotesResponse,
    to_bar_list,
)

router = APIRouter(prefix="/market", tags=["market"])

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _clock_to_shanghai_cutoff(clock: QueryClock) -> datetime:
    """Convert ``QueryClock`` to a timezone-aware Shanghai cutoff timestamp."""
    if clock.phase == "PRE_OPEN":
        return datetime.combine(clock.as_of_date, time(9, 0), tzinfo=_SHANGHAI_TZ)
    return datetime.combine(clock.as_of_date, time(20, 30), tzinfo=_SHANGHAI_TZ)


def _clock_daily_end_bound(clock: QueryClock, requested_end: date | None) -> date:
    """Resolve inclusive daily trade_date upper bound from ``QueryClock``."""
    clock_bound = (
        clock.as_of_date - timedelta(days=1)
        if clock.phase == "PRE_OPEN"
        else clock.as_of_date
    )
    if requested_end is None:
        return clock_bound
    return min(requested_end, clock_bound)


def _resolve_clock_chart_bounds(
    query: MarketChartQuery,
    clock: QueryClock,
    now: datetime,
) -> tuple[date, datetime, bool]:
    """Resolve ``(end_date, effective_now, historical_cutoff)`` for a ``QueryClock``."""
    now_shanghai = now.astimezone(_SHANGHAI_TZ)
    if clock.as_of_date > now_shanghai.date() or (
        clock.as_of_date == now_shanghai.date()
        and clock.phase == "POST_CLOSE"
        and now_shanghai.time() < time(15, 0)
    ):
        raise UnprocessableEntityError(
            "Chart cutoff must not be in the future",
            error_code="MARKET_CHART_UNAVAILABLE",
        )

    clock_end_date = _clock_daily_end_bound(clock, query.end_date)
    clock_cutoff = _clock_to_shanghai_cutoff(clock)

    if query.as_of is not None:
        strict_now = min(query.as_of, clock_cutoff, now)
        strict_end = min(clock_end_date, strict_now.astimezone(_SHANGHAI_TZ).date())
        if strict_end < query.start_date:
            clamp_dt = min(
                strict_now,
                datetime.combine(strict_end, time(20, 30), tzinfo=_SHANGHAI_TZ),
            )
            return query.end_date, clamp_dt, True
        return strict_end, strict_now, True

    if clock_end_date < query.start_date:
        clamp_dt = min(
            datetime.combine(clock_end_date, time(20, 30), tzinfo=_SHANGHAI_TZ),
            now,
        )
        return query.end_date, clamp_dt, True

    if clock.phase == "POST_CLOSE" and clock.as_of_date == now_shanghai.date():
        # Live post-close today (>= 15:00 CST): read published release through today.
        return clock_end_date, now, False

    if clock.phase == "POST_CLOSE":
        # Historical POST_CLOSE(D): expose day D on both canonical (knowledge_date=D+1)
        # and retained-snapshot (_daily_knowledge_at=D+1 15:00) paths while clamping
        # end_date <= D so day D+1 never enters the window.
        post_close_knowledge = min(
            datetime.combine(
                clock_end_date + timedelta(days=1),
                time(15, 0),
                tzinfo=_SHANGHAI_TZ,
            ),
            now,
        )
        return clock_end_date, post_close_knowledge, True

    return clock_end_date, min(clock_cutoff, now), True


def _resolve_chart_request_bounds(
    query: MarketChartQuery,
    now: datetime,
) -> tuple[date, datetime, bool, bool]:
    """Resolve ``(end_date, effective_now, historical_cutoff, has_clock)``."""
    if query.as_of is not None:
        if query.as_of.utcoffset() is None:
            raise UnprocessableEntityError(
                "Chart cutoff must include UTC offset",
                error_code="MARKET_CHART_UNAVAILABLE",
            )
        if query.as_of > now:
            raise UnprocessableEntityError(
                "Chart cutoff must not be in the future",
                error_code="MARKET_CHART_UNAVAILABLE",
            )

    if query.as_of_date is None or query.phase is None:
        return (
            query.end_date,
            query.as_of or now,
            query.as_of is not None,
            False,
        )

    clock = QueryClock(as_of_date=query.as_of_date, phase=query.phase)
    end_date, effective_now, historical_cutoff = _resolve_clock_chart_bounds(
        query, clock, now
    )
    return end_date, effective_now, historical_cutoff, True


@router.post(
    "/chart",
    response_model=APIResponse[MarketChartResponse],
    operation_id="market_post_chart",
)
@inject
async def post_chart(
    query: MarketChartQuery,
    chart: Annotated[MarketChartQueryFacade, FromComponent()],
    metadata: Annotated[MetadataQueryFacade, FromComponent()],
) -> APIResponse[MarketChartResponse]:
    """Read exact retained price and calendar evidence for the chart."""
    now = datetime.now(UTC)
    effective_end_date, effective_now, historical_cutoff, has_clock = (
        _resolve_chart_request_bounds(query, now)
    )
    instrument = await asyncio.to_thread(metadata.get_instrument, query.instrument_id)
    if instrument is None:
        raise NotFoundError("Instrument not found")
    try:
        view = await asyncio.to_thread(
            chart.get_chart,
            MarketChartRequest(
                instrument_id=query.instrument_id,
                asset_class=str(instrument["asset_class"]),
                start_date=query.start_date,
                end_date=effective_end_date,
                period=query.period,
                adjustment=query.adjustment.value,
                allow_experimental_data=query.allow_experimental_data,
                now=effective_now,
                historical_cutoff=historical_cutoff,
                delisted_on=date.fromisoformat(str(instrument["delist_date"]))
                if not historical_cutoff and instrument.get("delist_date")
                else None,
                listed_on=date.fromisoformat(str(instrument["list_date"]))
                if not historical_cutoff and instrument.get("list_date")
                else None,
                # The calendar dataset is keyed by exchange; a non-SSE chart
                # must derive sessions from matching calendar evidence, not
                # from the SSE default registration.
                exchange=str(instrument.get("exchange") or "SSE"),
            ),
        )
    except (AppQueryError, ValueError) as error:
        raise UnprocessableEntityError(
            str(error), error_code="MARKET_CHART_UNAVAILABLE"
        ) from error
    return APIResponse(
        data=MarketChartResponse.model_validate(view),
        read_semantics="pit_asof" if has_clock else None,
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


def _regime_observation(value: RegimeObservation) -> RegimeObservationResponse:
    return RegimeObservationResponse(
        observed_at=value.observed_at,
        score=value.score,
        label=value.label.value,
        position_ratio=value.position_ratio,
        indicators=[
            RegimeIndicatorResponse(
                name=indicator.name,
                normalized_score=indicator.normalized_score,
            )
            for indicator in value.indicators
        ],
    )


def _regime_response(view: RegimeDiagnosticsView) -> RegimeDiagnosticsResponse:
    return RegimeDiagnosticsResponse(
        snapshot_id=view.snapshot_id,
        snapshot_manifest_hash=view.snapshot_manifest_hash,
        dataset_id=view.dataset_id,
        source_snapshot_ids=list(view.source_snapshot_ids),
        builder_version=view.builder_version,
        known_at_policy=view.known_at_policy,
        benchmark_instrument_id=view.benchmark_instrument_id,
        start_date=view.start_date,
        end_date=view.end_date,
        knowledge_cutoff=view.knowledge_cutoff,
        model_id=view.model_id,
        lookback_observations=view.lookback_observations,
        bear_threshold=view.bear_threshold,
        bull_threshold=view.bull_threshold,
        bars_input_id=view.bars_input_id,
        bars_content_hash=view.bars_content_hash,
        bars_schema_hash=view.bars_schema_hash,
        current=_regime_observation(view.current),
        observations=[_regime_observation(item) for item in view.observations],
        transitions=[
            RegimeTransitionResponse(
                observed_at=item.observed_at,
                from_label=item.from_label.value,
                to_label=item.to_label.value,
            )
            for item in view.transitions
        ],
    )


def _optional_query_clock_params(
    as_of_date: date | None = None,
    phase: Literal["PRE_OPEN", "POST_CLOSE"] | None = None,
) -> QueryClock | None:
    """Validate optional paired QueryClock query parameters fail-closed."""
    if (as_of_date is None) != (phase is None):
        raise UnprocessableEntityError(
            "as_of_date and phase must be provided together as a QueryClock pair",
            error_code="MARKET_CONTEXT_INVALID",
        )
    if as_of_date is not None and phase is not None:
        return QueryClock(as_of_date=as_of_date, phase=phase)
    return None


@router.get(
    "/context",
    response_model=APIResponse[MarketContextResponse],
    operation_id="market_get_context",
)
@inject
async def get_market_context(
    facade: Annotated[MarketContextFacade, FromComponent()],
    readiness: Annotated[SnapshotReadinessQuery, FromComponent()],
    as_of: datetime,
    knowledge_cutoff: datetime,
    publication_cutoff: datetime,
    source_snapshot_id: Annotated[list[str] | None, Query()] = None,
    query_clock: QueryClock | None = Depends(_optional_query_clock_params),
) -> APIResponse[MarketContextResponse]:
    """Read one market context from explicit or server-resolved snapshots."""
    resolved_clock = query_clock if isinstance(query_clock, QueryClock) else None
    resolved = tuple(source_snapshot_id or ())
    try:
        if any(
            value.utcoffset() is None
            for value in (as_of, knowledge_cutoff, publication_cutoff)
        ):
            raise ValueError("market context requires timezone-aware cutoffs")
        effective_as_of = as_of
        effective_knowledge_cutoff = knowledge_cutoff
        effective_publication_cutoff = publication_cutoff
        if resolved_clock is not None:
            clock_dt = _clock_to_shanghai_cutoff(resolved_clock)
            effective_as_of = min(as_of, clock_dt)
            effective_knowledge_cutoff = min(knowledge_cutoff, clock_dt)
            effective_publication_cutoff = min(publication_cutoff, clock_dt)
        if not resolved:
            resolved = await asyncio.to_thread(
                readiness.market_context_snapshot_ids,
                as_of=effective_as_of,
                knowledge_cutoff=effective_knowledge_cutoff,
            )
        view = await asyncio.to_thread(
            facade.get_context,
            MarketContextRequest(
                as_of=effective_as_of,
                knowledge_cutoff=effective_knowledge_cutoff,
                publication_cutoff=effective_publication_cutoff,
                source_snapshot_ids=resolved,
            ),
        )
    except (AppQueryError, ValueError) as exc:
        raise UnprocessableEntityError(
            str(exc),
            error_code="MARKET_CONTEXT_INVALID",
        ) from exc
    return APIResponse(data=_market_context_response(view))


@router.get(
    "/regime",
    response_model=APIResponse[RegimeDiagnosticsResponse],
    operation_id="market_get_regime",
)
@inject
async def get_regime_diagnostics(
    reader: Annotated[RegimeDiagnosticsReader, FromComponent()],
    snapshot_id: Annotated[str, Query(min_length=1)],
    snapshot_manifest_hash: Annotated[str, Query(min_length=64, max_length=64)],
    benchmark_instrument_id: Annotated[int, Query(gt=0)],
    start_date: date,
    end_date: date,
    knowledge_cutoff: date,
) -> APIResponse[RegimeDiagnosticsResponse]:
    """Read regime observations only from one immutable PIT research snapshot."""
    try:
        view = await asyncio.to_thread(
            reader.read,
            RegimeDiagnosticsScope(
                snapshot_id=snapshot_id,
                snapshot_manifest_hash=snapshot_manifest_hash,
                benchmark_instrument_id=benchmark_instrument_id,
                start_date=start_date,
                end_date=end_date,
                knowledge_cutoff=knowledge_cutoff,
            ),
        )
    except AppProcessError as exc:
        raw_code = exc.details.get("code")
        error_code = (
            raw_code if isinstance(raw_code, str) else "REGIME_DIAGNOSTICS_INVALID"
        )
        raise UnprocessableEntityError(str(exc), error_code=error_code) from exc
    return APIResponse(data=_regime_response(view))


@router.post(
    "/bars", response_model=APIResponse[list[Bar]], operation_id="market_post_bars"
)
@inject
async def post_bars(
    query: BarsQuery,
    facade: Annotated[MarketQueryFacade, FromComponent()],
) -> APIResponse[list[Bar]]:
    """
    查询 K 线数据（latest_available：库内现存行，无 PIT 过滤，#628 标注）.

    受限研究读取——不作为严格 PIT 依据；覆盖限制按数据集经
    GET /datasets/coverage 查询（stock_daily/etf_daily 等按资产类别）.

    Args:
        query: 查询参数
            - instrument_ids: 标的 ID 列表 (可选)
            - start_date: 开始日期 (可选)
            - end_date: 结束日期 (可选)
            - adjustment: 复权类型 (none/qfq/hfq)
            - asset_class: 资产类别过滤 (可选)
            - allow_experimental_data: 显式允许 experimental 数据集进入研究态查询
            - limit: 返回数量限制 (1-10000)
        facade: MarketQueryFacade 依赖注入

    Returns:
        APIResponse 包含 K 线数据列表

    """
    # 调用 facade（在线程池中执行，避免阻塞事件循环）；limit 下推到查询管道。
    # 若显式传入 QueryClock (as_of_date, phase)，严格收紧截止边界并标注 pit_asof。
    effective_end = query.end_date
    has_clock = query.as_of_date is not None and query.phase is not None
    if query.as_of_date is not None and query.phase is not None:
        effective_end = _clock_daily_end_bound(
            QueryClock(as_of_date=query.as_of_date, phase=query.phase),
            query.end_date,
        )
    df = await asyncio.to_thread(
        facade.find_bars,
        instrument_ids=query.instrument_ids or [],
        start=query.start_date.isoformat() if query.start_date else None,
        end=effective_end.isoformat() if effective_end else None,
        adj=query.adjustment.value,
        asset_class=query.asset_class,
        allow_experimental_data=query.allow_experimental_data,
        limit=query.limit,
        released=True,
    )

    # 转换为模型列表
    bars = to_bar_list(df)

    return APIResponse(
        data=bars,
        read_semantics="pit_asof" if has_clock else "latest_available",
    )


@router.post(
    "/indicator-series",
    response_model=APIResponse[IndicatorSeriesResponse],
    operation_id="market_post_indicator_series",
)
@inject
async def post_indicator_series(
    query: IndicatorSeriesQuery,
    facade: Annotated[MarketQueryFacade, FromComponent()],
) -> APIResponse[IndicatorSeriesResponse]:
    """
    查询叠加指标全序列（technical-analysis registry 既有公式）.

    latest_available 读取（#628 标注）：输入为库内现存 bars，无 PIT 过滤；
    maturity 门控与 /market/bars 一致；warm-up 段输出 null。
    """
    df = await asyncio.to_thread(
        facade.indicator_series,
        instrument_id=query.instrument_id,
        start=query.start_date.isoformat() if query.start_date else None,
        end=query.end_date.isoformat() if query.end_date else None,
        adj=query.adjustment.value,
        allow_experimental_data=query.allow_experimental_data,
        ma_windows=query.ma_windows,
        include=frozenset(query.indicators),
    )
    trade_dates = (
        df.get_column("trade_date").cast(str).to_list() if not df.is_empty() else []
    )
    window_by_name = {f"ma_{window}": window for window in query.ma_windows}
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
            instrument_id=query.instrument_id,
            adjustment=query.adjustment,
            registry_version="technical-indicator-registry.v1",
            trade_dates=trade_dates,
            series=series,
        ),
        read_semantics="latest_available",
    )


@router.post(
    "/etf-nav",
    response_model=APIResponse[EtfNavResponse],
    operation_id="market_post_etf_nav",
)
@inject
async def post_etf_nav(
    query: EtfNavQuery,
    facade: Annotated[MarketQueryFacade, FromComponent()],
) -> APIResponse[EtfNavResponse]:
    """查询同一标准发布的最新可见 ETF 单位净值和实际覆盖范围。"""
    effective_end = query.end_date
    clock_cutoff: datetime | None = None
    has_clock = query.as_of_date is not None and query.phase is not None
    if query.as_of_date is not None and query.phase is not None:
        clock = QueryClock(as_of_date=query.as_of_date, phase=query.phase)
        effective_end = _clock_daily_end_bound(clock, query.end_date)
        clock_cutoff = _clock_to_shanghai_cutoff(clock)
    view = await asyncio.to_thread(
        facade.get_etf_nav_display,
        instrument_id=query.instrument_id,
        start=query.start_date.isoformat() if query.start_date else None,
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
            instrument_id=query.instrument_id,
            points=points,
            read_semantics=semantics,
            data_version_id=view.data_version_id,
            data_coverage=DataCoverageInfo.from_view(view.coverage),
        ),
    )


@router.post(
    "/watchlist-quotes",
    response_model=APIResponse[WatchlistQuotesResponse],
    operation_id="market_post_watchlist_quotes",
)
@inject
async def post_watchlist_quotes(
    query: WatchlistQuotesQuery,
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
                    change_pct=item.change_pct,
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
    operation_id="market_record_next_day_plan",
)
@inject
async def record_next_day_plan(
    body: CreateNextDayPlanBody,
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
    response_model=APIResponse[tuple[NextDayPlanSummaryResponse, ...]],
    operation_id="market_list_next_day_plans",
)
@inject
async def list_next_day_plans(
    query: Annotated[NextDayPlanQueryService, FromComponent()],
    observation_date: Annotated[str | None, Query(min_length=10, max_length=10)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> APIResponse[tuple[NextDayPlanSummaryResponse, ...]]:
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
        data=tuple(
            NextDayPlanSummaryResponse.model_validate(item) for item in summaries
        )
    )


@router.get(
    "/next-day-plans/{plan_id}",
    response_model=APIResponse[NextDayPlanResponse],
    operation_id="market_get_next_day_plan",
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
    return APIResponse(data=NextDayPlanResponse.model_validate(view))


def _raise_plan_query_error(exc: AppQueryError) -> Never:
    reason = str(exc.details.get("reason", "NEXT_DAY_PLAN_INVALID"))
    if reason == "next_day_plan_not_found":
        raise NotFoundError(str(exc)) from exc
    raise UnprocessableEntityError(str(exc), error_code=reason) from exc
