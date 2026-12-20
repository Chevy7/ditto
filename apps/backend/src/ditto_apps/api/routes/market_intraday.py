"""Non-PIT intraday market endpoints (quotes, bars, volume profile, microstructure)."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Literal, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.intraday import (
    IntradayBarsQueryRequest,
    IntradayMarketQueryService,
)
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, Field

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.models.common import APIResponse
from ditto_apps.models.intraday import (
    DepthLevelResponse,
    FairValueGapResponse,
    IntradayBarItemResponse,
    IntradayBarsResponseModel,
    IntradayStructureEventsResponse,
    IntradayVolumeProfileResponse,
    LiquiditySweepResponse,
    LiveMicrostructureAuctionSummaryResponse,
    LiveMicrostructureItemResponse,
    LiveMicrostructureRequest,
    LiveMicrostructureResponse,
    LiveQuoteItemResponse,
    LiveQuotesRequest,
    LiveQuotesResponse,
    SessionReferenceLevelsResponse,
    SessionVolumeProfileResponse,
    VolumeComparisonPointResponse,
    VolumeProfileBinResponse,
    VwapBandPointResponse,
    WyckoffVolumeEventResponse,
)
from ditto_apps.models.unit_normalization import pct_to_rate

__all__ = ["instruments_router", "router"]

router = APIRouter(prefix="/markets", tags=["markets"])
instruments_router = APIRouter(prefix="/instruments", tags=["instruments"])


def _raise_intraday_error(exc: AppQueryError) -> Never:
    code = str(exc.details.get("code", "INTRADAY_MARKET_QUERY_INVALID"))
    if code == "INSTRUMENT_NOT_FOUND":
        raise NotFoundError(str(exc)) from exc
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


@router.post(
    "/live/quotes",
    response_model=APIResponse[LiveQuotesResponse],
    operation_id="markets_query_live_quotes",
)
@inject
async def post_market_live_quotes(
    body: LiveQuotesRequest,
    service: Annotated[IntradayMarketQueryService, FromComponent()],
) -> APIResponse[LiveQuotesResponse]:
    """Fetch <=120 live quotes; zero-network short-circuit when closed or historical."""
    try:
        view = await asyncio.to_thread(
            service.get_live_quotes,
            instrument_ids=body.instrument_ids,
            symbols=body.symbols,
            clock_mode=body.clock_mode,
            as_of_date=body.as_of_date,
        )
    except AppQueryError as exc:
        _raise_intraday_error(exc)

    return APIResponse(
        data=LiveQuotesResponse(
            freshness_semantics=view.freshness_semantics,
            market_session=view.market_session,
            short_circuited=view.short_circuited,
            short_circuit_reason=view.short_circuit_reason,
            fetched_at=view.fetched_at.isoformat(),
            degraded_reason=view.degraded_reason,
            items=[
                LiveQuoteItemResponse(
                    instrument_id=item.instrument_id,
                    ticker=item.ts_code,
                    name=item.name,
                    last_price=item.last_price,
                    pre_close=item.pre_close,
                    open_price=item.open_price,
                    high_price=item.high_price,
                    low_price=item.low_price,
                    change_rate=pct_to_rate(item.change_pct),
                    volume_shares=item.volume_shares,
                    amount_cny=item.amount_cny,
                    inside_dish_shares=item.inside_dish_shares,
                    outer_disc_shares=item.outer_disc_shares,
                    inside_outer_ratio=item.inside_outer_ratio,
                    is_limit_up=item.is_limit_up,
                    is_limit_down=item.is_limit_down,
                    fetched_at=item.fetched_at.isoformat(),
                )
                for item in view.items
            ],
        )
    )


class _IntradayBarsQueryParams(BaseModel):
    period: Literal["5m", "15m", "30m", "60m", "120m"] = "15m"
    adjustment: Literal["none", "qfq"] = "none"
    as_of_date: date | None = None
    phase: QueryPhase = "POST_CLOSE"
    clock_mode: Literal["live", "historical"] = "live"
    lookback_days: int = Field(default=5, ge=1, le=30)
    overlays: list[Literal["reference_lines", "vwap", "structure_events"]] | None = None
    refresh: bool = False


@instruments_router.get(
    "/{instrument_id}/intraday/bars",
    response_model=APIResponse[IntradayBarsResponseModel],
    operation_id="instruments_get_intraday_bars",
)
@inject
async def get_instrument_intraday_bars(
    instrument_id: Annotated[int, Path(gt=0)],
    params: Annotated[_IntradayBarsQueryParams, Query()],
    service: Annotated[IntradayMarketQueryService, FromComponent()],
) -> APIResponse[IntradayBarsResponseModel]:
    """Read resampled 5m/15m/30m/60m/120m bars with historical truncation & overlays."""
    period = params.period
    adjustment = params.adjustment
    as_of_date = (
        clock_daily_end_bound(params.as_of_date, params.phase)
        if params.as_of_date is not None
        else None
    )
    clock_mode = params.clock_mode
    lookback_days = params.lookback_days
    overlays = params.overlays
    refresh = params.refresh
    try:
        view = await asyncio.to_thread(
            service.get_intraday_bars,
            IntradayBarsQueryRequest(
                instrument_id=instrument_id,
                period=period,
                adjustment=adjustment,
                as_of_date=as_of_date,
                clock_mode=clock_mode,
                lookback_days=lookback_days,
                overlays=tuple(overlays or ()),
                refresh=refresh,
            ),
        )
    except AppQueryError as exc:
        _raise_intraday_error(exc)

    events_resp = (
        IntradayStructureEventsResponse(
            sweeps=[
                LiquiditySweepResponse(
                    event_time=s.event_time.isoformat(),
                    confirmed_time=s.confirmed_time.isoformat(),
                    direction=s.direction,
                    swept_level=s.swept_level,
                    extreme_price=s.extreme_price,
                    close_price=s.close_price,
                    reference_time=s.reference_time.isoformat(),
                )
                for s in view.structure_events.sweeps
            ],
            fvgs=[
                FairValueGapResponse(
                    start_time=f.start_time.isoformat(),
                    confirmed_time=f.confirmed_time.isoformat(),
                    direction=f.direction,
                    low_price=f.low_price,
                    high_price=f.high_price,
                    midpoint=f.midpoint,
                    mitigation_status=f.mitigation_status,
                    mitigated_at=(
                        f.mitigated_at.isoformat()
                        if f.mitigated_at is not None
                        else None
                    ),
                )
                for f in view.structure_events.fvgs
            ],
            wyckoff_events=[
                WyckoffVolumeEventResponse(
                    bar_end=w.bar_end.isoformat(),
                    confirmed_time=w.confirmed_time.isoformat(),
                    kind=w.kind,
                    direction=w.direction,
                    relative_volume=w.relative_volume,
                    spread_ratio=w.spread_ratio,
                    close_position=w.close_position,
                )
                for w in view.structure_events.wyckoff_events
            ],
        )
        if view.structure_events is not None
        else None
    )

    return APIResponse(
        read_semantics="pit_asof" if clock_mode == "historical" else "latest_available",
        data=IntradayBarsResponseModel(
            instrument_id=view.instrument_id,
            ticker=view.ts_code,
            name=view.name,
            period=view.period,
            adjustment=view.adjustment,
            as_of_date=view.as_of_date.isoformat() if view.as_of_date else None,
            freshness_semantics=view.freshness_semantics,
            source=view.source,
            fetched_at=view.fetched_at.isoformat(),
            cache_hit=view.cache_hit,
            degraded_source=view.degraded_source,
            degraded_reason=view.degraded_reason,
            fallback_to_daily=view.fallback_to_daily,
            is_partial_depth=view.is_partial_depth,
            bars=[
                IntradayBarItemResponse(
                    bar_end=b.bar_end.isoformat(),
                    trade_date=b.trade_date.isoformat(),
                    open=b.open,
                    high=b.high,
                    low=b.low,
                    close=b.close,
                    volume=b.volume,
                    amount=b.amount,
                    is_complete=b.is_complete,
                )
                for b in view.bars
            ],
            session_reference_levels=[
                SessionReferenceLevelsResponse(
                    trade_date=lvl.trade_date.isoformat(),
                    pdh=lvl.pdh,
                    pdl=lvl.pdl,
                    pdc=lvl.pdc,
                    orb15_high=lvl.orb15_high,
                    orb15_low=lvl.orb15_low,
                    orb15_confirmed_at=(
                        lvl.orb15_confirmed_at.isoformat()
                        if lvl.orb15_confirmed_at is not None
                        else None
                    ),
                    orb30_high=lvl.orb30_high,
                    orb30_low=lvl.orb30_low,
                    orb30_confirmed_at=(
                        lvl.orb30_confirmed_at.isoformat()
                        if lvl.orb30_confirmed_at is not None
                        else None
                    ),
                )
                for lvl in view.session_reference_levels
            ],
            vwap_bands=[
                VwapBandPointResponse(
                    bar_end=pt.bar_end.isoformat(),
                    trade_date=pt.trade_date.isoformat(),
                    vwap=pt.vwap,
                    std=pt.std,
                    upper_1s=pt.upper_1s,
                    lower_1s=pt.lower_1s,
                    upper_2s=pt.upper_2s,
                    lower_2s=pt.lower_2s,
                    cumulative_volume=pt.cumulative_volume,
                    caliber=pt.caliber,
                )
                for pt in view.vwap_bands
            ],
            structure_events=events_resp,
        ),
    )


@instruments_router.get(
    "/{instrument_id}/intraday/volume-profile",
    response_model=APIResponse[IntradayVolumeProfileResponse],
    operation_id="instruments_get_intraday_volume_profile",
)
@inject
async def get_instrument_intraday_volume_profile(
    instrument_id: Annotated[int, Path(gt=0)],
    trade_date: Annotated[date, Query()],
    service: Annotated[IntradayMarketQueryService, FromComponent()],
    num_bins: Annotated[int, Query(ge=8, le=128)] = 32,
    as_of_date: Annotated[date | None, Query()] = None,
    phase: Annotated[QueryPhase, Query()] = "POST_CLOSE",
) -> APIResponse[IntradayVolumeProfileResponse]:
    """Compute single-day real-tick 32-bin 70% VPOC/VAH/VAL and exact tick VWAP."""
    effective_as_of = (
        clock_daily_end_bound(as_of_date, phase) if as_of_date is not None else None
    )
    try:
        view = await asyncio.to_thread(
            service.get_volume_profile,
            instrument_id=instrument_id,
            trade_date=trade_date,
            num_bins=num_bins,
            as_of_date=effective_as_of,
        )
    except AppQueryError as exc:
        _raise_intraday_error(exc)

    prof = view.profile
    return APIResponse(
        read_semantics="pit_asof" if as_of_date is not None else "latest_available",
        data=IntradayVolumeProfileResponse(
            instrument_id=view.instrument_id,
            ticker=view.ts_code,
            name=view.name,
            trade_date=view.trade_date.isoformat(),
            freshness_semantics=view.freshness_semantics,
            fetched_at=view.fetched_at.isoformat(),
            degraded_reason=view.degraded_reason,
            profile=SessionVolumeProfileResponse(
                trade_date=prof.trade_date.isoformat(),
                num_bins=prof.num_bins,
                total_volume=prof.total_volume,
                total_amount=prof.total_amount,
                tick_vwap=prof.tick_vwap,
                vpoc_price=prof.vpoc_price,
                vah_price=prof.vah_price,
                val_price=prof.val_price,
                value_area_ratio=prof.value_area_pct,
                tick_count=prof.tick_count,
                bins=[
                    VolumeProfileBinResponse(
                        bin_index=b.bin_index,
                        price_low=b.price_low,
                        price_high=b.price_high,
                        price_mid=b.price_mid,
                        total_volume=b.total_volume,
                        buy_volume_est=b.buy_volume_est,
                        sell_volume_est=b.sell_volume_est,
                        volume_share=b.volume_share,
                    )
                    for b in prof.bins
                ],
            ),
        ),
    )


@router.post(
    "/live/microstructure",
    response_model=APIResponse[LiveMicrostructureResponse],
    operation_id="markets_query_live_microstructure",
)
@inject
async def post_market_live_microstructure(
    body: LiveMicrostructureRequest,
    service: Annotated[IntradayMarketQueryService, FromComponent()],
) -> APIResponse[LiveMicrostructureResponse]:
    """Fetch <=30 symbols' 5-level depth, spread bps, OBI_5, vol ratio & auction."""
    planned_map = {int(k): v for k, v in body.planned_order_cny_by_id.items()}
    side_map = {int(k): v for k, v in body.side_by_id.items()}
    try:
        view = await asyncio.to_thread(
            service.get_live_microstructure,
            instrument_ids=body.instrument_ids,
            planned_order_cny_by_id=planned_map,
            side_by_id=side_map,
            clock_mode=body.clock_mode,
            as_of_date=body.as_of_date,
        )
    except AppQueryError as exc:
        _raise_intraday_error(exc)

    return APIResponse(
        data=LiveMicrostructureResponse(
            freshness_semantics=view.freshness_semantics,
            market_session=view.market_session,
            short_circuited=view.short_circuited,
            short_circuit_reason=view.short_circuit_reason,
            fetched_at=view.fetched_at.isoformat(),
            degraded_reason=view.degraded_reason,
            items=[
                LiveMicrostructureItemResponse(
                    instrument_id=item.instrument_id,
                    ticker=item.ts_code,
                    name=item.name,
                    last_price=item.last_price,
                    pre_close=item.pre_close,
                    change_rate=pct_to_rate(item.change_pct),
                    buy_levels=[
                        DepthLevelResponse(
                            price=lvl.price,
                            volume_shares=lvl.volume_shares,
                            amount_cny=lvl.amount_cny,
                        )
                        for lvl in item.buy_levels
                    ],
                    sell_levels=[
                        DepthLevelResponse(
                            price=lvl.price,
                            volume_shares=lvl.volume_shares,
                            amount_cny=lvl.amount_cny,
                        )
                        for lvl in item.sell_levels
                    ],
                    spread_bps=item.spread_bps,
                    obi_5=item.obi_5,
                    bid_depth_5_cny=item.bid_depth_5_cny,
                    ask_depth_5_cny=item.ask_depth_5_cny,
                    same_side_depth_5_cny=item.same_side_depth_5_cny,
                    order_to_depth_ratio=item.order_to_depth_ratio,
                    liquidity_warning=item.liquidity_warning,
                    warning_reasons=list(item.warning_reasons),
                    volume_ratio=item.volume_ratio,
                    volume_comparison_points=[
                        VolumeComparisonPointResponse(
                            time_label=pt[0],
                            prev_cum_volume_shares=pt[1],
                            curr_cum_volume_shares=pt[2],
                        )
                        for pt in item.volume_comparison_points
                    ],
                    auction_summary=(
                        LiveMicrostructureAuctionSummaryResponse(
                            trade_date=item.auction_summary.trade_date.isoformat(),
                            pre_close=item.auction_summary.pre_close,
                            open_price=item.auction_summary.open_price,
                            open_volume_shares=item.auction_summary.open_volume_shares,
                            open_amount_cny=item.auction_summary.open_amount_cny,
                            open_change_rate=pct_to_rate(
                                item.auction_summary.open_change_pct
                            ),
                            scale_normalized=item.auction_summary.scale_normalized,
                            frozen=item.auction_summary.frozen,
                        )
                        if item.auction_summary is not None
                        else None
                    ),
                    fetched_at=item.fetched_at.isoformat(),
                )
                for item in view.items
            ],
        )
    )
