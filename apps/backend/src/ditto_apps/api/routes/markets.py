"""Markets HTTP routes: Macro Quadrants, Industry Heatmap, and ETF Rotation."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from typing import Annotated, Literal

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.live_market_overview import (
    LiveMarketOverviewQueryService,
    LiveMarketOverviewView,
)
from ditto_application.queries.markets import (
    ErpBandQuadrantView,
    ETFRotationView,
    IndustryHeatmapView,
    MacroOverviewView,
    MacroQuadrantsView,
    MarketsQueryFacade,
)
from fastapi import APIRouter, Query

from ditto_apps.errors import UnprocessableEntityError
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.market_yields import YieldEvidenceResponse
from ditto_apps.models.markets import (
    AlfredVintageAnnotationResponse,
    CnUsSpreadPointResponse,
    CnUsSpreadQuadrantResponse,
    ErpBandPointResponse,
    ErpBandQuadrantResponse,
    ETFExcludedItemResponse,
    ETFRotationGroupResponse,
    ETFRotationItemResponse,
    ETFRotationResponse,
    FedLiquidityPointResponse,
    FedLiquidityQuadrantResponse,
    FuturesBasisLatestResponse,
    FuturesBasisPointResponse,
    FuturesSentimentQuadrantResponse,
    IndustryHeatmapConstituentResponse,
    IndustryHeatmapGroupResponse,
    IndustryHeatmapResponse,
    IndustryUnclassifiedSummaryResponse,
    LimitSentimentPointResponse,
    LiveMarketGroupResponse,
    LiveMarketOverviewResponse,
    LiveMarketQuoteItemResponse,
    MacroOverviewResponse,
    MacroPricePointResponse,
    MacroQuadrantsQueryParams,
    MacroQuadrantsResponse,
    MarketsClockQueryParams,
)
from ditto_apps.models.system_ops import QueryClockBoundaryResponse

__all__ = ["router"]

router = APIRouter(prefix="/markets", tags=["markets"])


def _iso_opt(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _to_live_overview_response(
    view: LiveMarketOverviewView,
) -> LiveMarketOverviewResponse:
    return LiveMarketOverviewResponse(
        fetched_at=_iso_utc(view.fetched_at),
        degraded_sources=list(view.degraded_sources),
        groups=[
            LiveMarketGroupResponse(
                group_key=group.group_key,
                title=group.title,
                items=[
                    LiveMarketQuoteItemResponse(
                        instrument_id=item.instrument_id,
                        ticker=item.ticker,
                        name=item.name,
                        asset_class=item.asset_class,
                        group_key=item.group_key,
                        last_price=item.last_price,
                        change_amount=item.change_amount,
                        change_rate=item.change_rate,
                        day_high=item.day_high,
                        day_low=item.day_low,
                        quote_time=(
                            _iso_utc(item.quote_time)
                            if item.quote_time is not None
                            else None
                        ),
                        freshness_state=item.freshness_state,
                        source_badge=item.source_badge,
                        currency=item.currency,
                        is_yield_rate=item.is_yield_rate,
                        paired_spread_bps_or_points=item.paired_spread_bps_or_points,
                        paired_spread_unit=item.paired_spread_unit,
                        paired_spread_label=item.paired_spread_label,
                    )
                    for item in group.items
                ],
            )
            for group in view.groups
        ],
    )


def _erp_bands(q1: ErpBandQuadrantView) -> ErpBandQuadrantResponse:
    return ErpBandQuadrantResponse(
        index_code=q1.index_code,
        latest_date=_iso_opt(q1.latest_date),
        latest_pe_ttm=q1.latest_pe_ttm,
        latest_earnings_yield=q1.latest_earnings_yield,
        latest_cn_10y_yield=q1.latest_cn_10y_yield,
        latest_erp=q1.latest_erp,
        p20=q1.p20,
        p50=q1.p50,
        p80=q1.p80,
        current_percentile_rank=q1.current_percentile_rank,
        effective_obs_count=q1.effective_obs_count,
        calendar_obs_count=q1.calendar_obs_count,
        coverage_ratio=q1.coverage_ratio,
        cn_yield_date=_iso_opt(q1.cn_yield_date),
        cn_yield=YieldEvidenceResponse.from_view(q1.cn_yield),
        points=[
            ErpBandPointResponse(
                trade_date=p.trade_date.isoformat(),
                pe_ttm=p.pe_ttm,
                earnings_yield=p.earnings_yield,
                cn_10y_yield=p.cn_10y_yield,
                erp=p.erp,
            )
            for p in q1.points
        ],
    )


def _macro_overview(view: MacroOverviewView) -> MacroOverviewResponse:
    return MacroOverviewResponse(
        projection="overview",
        lake_generation_id=view.lake_generation_id,
        clock=QueryClockBoundaryResponse(
            as_of_date=view.clock.as_of_date.isoformat(),
            phase=view.clock.phase,
        )
        if view.clock
        else None,
        data_available=view.data_available,
        lookback_years=view.lookback_years,
        q1_erp_bands=_erp_bands(view.q1_erp_bands),
        gold_symbol=view.gold_symbol,
        nasdaq_symbol=view.nasdaq_symbol,
        price_points=[
            MacroPricePointResponse(
                obs_date=p.obs_date.isoformat(),
                gold_close=p.gold_close,
                nasdaq_close=p.nasdaq_close,
            )
            for p in view.price_points
        ],
    )


def _to_macro_quadrants_response(
    view: MacroQuadrantsView,
) -> MacroQuadrantsResponse:
    q1 = view.q1_erp_bands
    q2 = view.q2_cn_us_spread
    q3 = view.q3_fed_liquidity
    q4 = view.q4_futures_sentiment
    return MacroQuadrantsResponse(
        lake_generation_id=view.lake_generation_id,
        clock=(
            QueryClockBoundaryResponse(
                as_of_date=view.clock.as_of_date.isoformat(),
                phase=view.clock.phase,
            )
            if view.clock is not None
            else None
        ),
        data_available=view.data_available,
        lookback_years=view.lookback_years,
        q1_erp_bands=_erp_bands(q1),
        q2_cn_us_spread=CnUsSpreadQuadrantResponse(
            latest_date=_iso_opt(q2.latest_date),
            cn_yield=YieldEvidenceResponse.from_view(q2.cn_yield),
            us_yield=YieldEvidenceResponse.from_view(q2.us_yield),
            latest_cn_10y=q2.latest_cn_10y,
            latest_us_10y=q2.latest_us_10y,
            latest_spread=q2.latest_spread,
            latest_usdcny=q2.latest_usdcny,
            fx_symbol=q2.fx_symbol,
            points=[
                CnUsSpreadPointResponse(
                    obs_date=p.obs_date.isoformat(),
                    cn_10y_yield=p.cn_10y_yield,
                    us_10y_yield=p.us_10y_yield,
                    cn_us_10y_spread=p.cn_us_10y_spread,
                    usdcny=p.usdcny,
                )
                for p in q2.points
            ],
        ),
        q3_fed_liquidity=FedLiquidityQuadrantResponse(
            latest_date=_iso_opt(q3.latest_date),
            latest_fed_net_liquidity_bn_usd=q3.latest_fed_net_liquidity_bn_usd,
            latest_walcl_bn_usd=q3.latest_walcl_bn_usd,
            latest_wtregen_bn_usd=q3.latest_wtregen_bn_usd,
            latest_rrp_bn_usd=q3.latest_rrp_bn_usd,
            latest_real_yield_10y=q3.latest_real_yield_10y,
            latest_gold_close=q3.latest_gold_close,
            latest_nasdaq_close=q3.latest_nasdaq_close,
            gold_symbol=q3.gold_symbol,
            nasdaq_symbol=q3.nasdaq_symbol,
            points=[
                FedLiquidityPointResponse(
                    obs_date=p.obs_date.isoformat(),
                    walcl_bn_usd=p.walcl_bn_usd,
                    wtregen_bn_usd=p.wtregen_bn_usd,
                    rrp_bn_usd=p.rrp_bn_usd,
                    fed_net_liquidity_bn_usd=p.fed_net_liquidity_bn_usd,
                    real_yield_10y=p.real_yield_10y,
                    gold_close=p.gold_close,
                    nasdaq_close=p.nasdaq_close,
                )
                for p in q3.points
            ],
        ),
        q4_futures_sentiment=FuturesSentimentQuadrantResponse(
            latest_date=_iso_opt(q4.latest_date),
            latest_basis=[
                FuturesBasisLatestResponse(
                    product=b.product,
                    trade_date=b.trade_date.isoformat(),
                    ticker=b.ticker,
                    spot_index_code=b.spot_index_code,
                    futures_close=b.futures_close,
                    spot_close=b.spot_close,
                    basis=b.basis,
                    basis_rate=b.basis_rate,
                    annualized_basis_rate=b.annualized_basis_rate,
                )
                for b in q4.latest_basis
            ],
            basis_series=[
                FuturesBasisPointResponse(
                    trade_date=p.trade_date.isoformat(),
                    im_annualized_basis=p.im_annualized_basis,
                    ic_annualized_basis=p.ic_annualized_basis,
                    if_annualized_basis=p.if_annualized_basis,
                    ih_annualized_basis=p.ih_annualized_basis,
                )
                for p in q4.basis_series
            ],
            latest_small_cap_turnover_share=q4.latest_small_cap_turnover_share,
            latest_limit_up_count=q4.latest_limit_up_count,
            latest_limit_down_count=q4.latest_limit_down_count,
            latest_broken_limit_count=q4.latest_broken_limit_count,
            sentiment_series=[
                LimitSentimentPointResponse(
                    trade_date=s.trade_date.isoformat(),
                    limit_up_count=s.limit_up_count,
                    limit_down_count=s.limit_down_count,
                    broken_limit_count=s.broken_limit_count,
                    limit_up_ratio=s.limit_up_ratio,
                    small_cap_turnover_share=s.small_cap_turnover_share,
                )
                for s in q4.sentiment_series
            ],
            alfred_vintages=[
                AlfredVintageAnnotationResponse(
                    indicator_code=v.indicator_code,
                    series_id=v.series_id,
                    obs_date=v.obs_date.isoformat(),
                    realtime_start=v.realtime_start.isoformat(),
                    previous_realtime_start=v.previous_realtime_start.isoformat(),
                    previous_value=v.previous_value,
                    revised_value=v.revised_value,
                    revision_delta=v.revision_delta,
                    unit=v.unit,
                )
                for v in q4.alfred_vintages
            ],
        ),
    )


def _to_industry_heatmap_response(
    view: IndustryHeatmapView,
    projection: Literal["full", "overview"],
) -> IndustryHeatmapResponse:
    return IndustryHeatmapResponse(
        projection=projection,
        formal_industry_count=view.formal_industry_count,
        lake_generation_id=view.lake_generation_id,
        clock=(
            QueryClockBoundaryResponse(
                as_of_date=view.clock.as_of_date.isoformat(),
                phase=view.clock.phase,
            )
            if view.clock is not None
            else None
        ),
        data_available=view.data_available,
        trade_date=_iso_opt(view.trade_date),
        total_amount=view.total_amount,
        total_circ_mv=view.total_circ_mv,
        industries=[
            IndustryHeatmapGroupResponse(
                industry_code=g.industry_code,
                industry_name=g.industry_name,
                total_amount=g.total_amount,
                total_circ_mv=g.total_circ_mv,
                weighted_change_rate=g.weighted_pct_change,
                industry_net_flow=g.industry_net_flow,
                up_count=g.up_count,
                down_count=g.down_count,
                flat_count=g.flat_count,
                suspended_count=g.suspended_count,
                missing_quote_count=g.missing_quote_count,
                leader_concentration=g.leader_concentration,
                constituents=[
                    IndustryHeatmapConstituentResponse(
                        instrument_id=c.instrument_id,
                        ticker=c.ticker,
                        name=c.name,
                        industry_code=c.industry_code,
                        industry_name=c.industry_name,
                        status=c.status,
                        close=c.close,
                        pre_close=c.pre_close,
                        change_rate=c.pct_change,
                        amount=c.amount,
                        circ_mv=c.circ_mv,
                        industry_net_flow=c.industry_net_flow,
                        adj_status=c.adj_status,
                    )
                    for c in g.constituents
                ],
            )
            for g in view.industries
        ],
        advancing_formal_count=view.advancing_formal_count,
        effective_formal_count=view.effective_formal_count,
        expected_formal_count=view.expected_formal_count,
        top_formal_industry_code=view.top_formal_industry_code,
        top_formal_industry_name=view.top_formal_industry_name,
        top_formal_change_rate=view.top_formal_pct_change,
        unclassified_summary=(
            IndustryUnclassifiedSummaryResponse(
                stock_count=view.unclassified_summary.stock_count,
                sample_tickers=list(view.unclassified_summary.sample_tickers),
                weighted_change_rate=view.unclassified_summary.weighted_pct_change,
                reason=view.unclassified_summary.reason,
            )
            if view.unclassified_summary is not None
            else None
        ),
    )


def _to_etf_rotation_response(
    view: ETFRotationView, projection: Literal["full", "overview"]
) -> ETFRotationResponse:
    return ETFRotationResponse(
        projection=projection,
        lake_generation_id=view.lake_generation_id,
        clock=(
            QueryClockBoundaryResponse(
                as_of_date=view.clock.as_of_date.isoformat(),
                phase=view.clock.phase,
            )
            if view.clock is not None
            else None
        ),
        data_available=view.data_available,
        current_quote_count=view.current_quote_count,
        trade_date=_iso_opt(view.trade_date),
        target_date=_iso_opt(view.target_date),
        raw_candidate_count=view.raw_candidate_count,
        category_eligible_count=view.category_eligible_count,
        target_date_eligible_count=view.target_date_eligible_count,
        ranked_count=view.ranked_count,
        metric_eligible_counts=dict(view.metric_eligible_counts),
        exclusion_counts=dict(view.exclusion_counts),
        excluded_items=[
            ETFExcludedItemResponse(
                instrument_id=ex.instrument_id,
                ticker=ex.ticker,
                name=ex.name,
                trade_date=_iso_opt(ex.trade_date),
                close=ex.close,
                change_rate=ex.change_rate,
                return_20d=ex.return_20d,
                first_exclusion_reason=ex.first_exclusion_reason,
                exclusion_reasons=list(ex.exclusion_reasons),
            )
            for ex in view.excluded_items
        ],
        groups=[
            ETFRotationGroupResponse(
                asset_class_group=grp.asset_class_group,
                count=grp.count,
                items=[
                    ETFRotationItemResponse(
                        instrument_id=it.instrument_id,
                        ticker=it.ticker,
                        name=it.name,
                        asset_class_group=it.asset_class_group,
                        raw_etf_category=it.raw_etf_category,
                        trade_date=_iso_opt(it.trade_date),
                        close=it.close,
                        change_rate=it.pct_change,
                        amount=it.amount,
                        return_5d=it.return_5d,
                        return_20d=it.return_20d,
                        return_60d=it.return_60d,
                        return_ytd=it.return_ytd,
                        slope_r2_20d=it.slope_r2_20d,
                        vol_20d=it.vol_20d,
                        net_flow_5d_cny=it.net_flow_5d_cny,
                        share_change_5d=it.share_change_5d,
                        nav_premium_rate=it.nav_premium_rate,
                        lagged_premium_rate=it.lagged_premium_rate,
                        nav_lag_days=it.nav_lag_days,
                        nav_as_of_date=_iso_opt(it.nav_as_of_date),
                        settlement_cycle=it.settlement_cycle,
                        price_limit_rate=it.limit_pct,
                        adj_status=it.adj_status,
                    )
                    for it in grp.items
                ],
            )
            for grp in view.groups
        ],
    )


@router.get(
    "/macro-quadrants",
    response_model=APIResponse[MacroQuadrantsResponse | MacroOverviewResponse],
    operation_id="markets_get_macro_quadrants",
)
@inject
async def get_markets_macro_quadrants(
    service: Annotated[MarketsQueryFacade, FromComponent()],
    query: Annotated[MacroQuadrantsQueryParams, Query()],
) -> APIResponse[MacroQuadrantsResponse | MacroOverviewResponse]:
    """Read PIT-truncated global macro four-quadrant view + ALFRED vintages."""
    try:
        if query.projection == "overview":
            overview = await asyncio.to_thread(
                service.get_macro_overview,
                clock=query.to_query_clock(),
                lookback_years=query.lookback_years,
            )
            return APIResponse(
                data=_macro_overview(overview), read_semantics="pit_asof"
            )
        view = await asyncio.to_thread(
            service.get_macro_quadrants,
            clock=query.to_query_clock(),
            lookback_years=query.lookback_years,
        )
    except AppQueryError as exc:
        code = str(exc.details.get("code", "MARKETS_MACRO_INVALID"))
        raise UnprocessableEntityError(str(exc), error_code=code) from exc
    return APIResponse(
        data=_to_macro_quadrants_response(view),
        read_semantics="pit_asof",
    )


@router.get(
    "/industry-heatmap",
    response_model=APIResponse[IndustryHeatmapResponse],
    operation_id="markets_get_industry_heatmap",
)
@inject
async def get_markets_industry_heatmap(
    service: Annotated[MarketsQueryFacade, FromComponent()],
    query: Annotated[MarketsClockQueryParams, Query()],
) -> APIResponse[IndustryHeatmapResponse]:
    """Read PIT-truncated SW L1 industry heatmap with explicit status classification."""
    view = await asyncio.to_thread(
        service.get_industry_heatmap,
        clock=query.to_query_clock(),
        overview=query.projection == "overview",
    )
    return APIResponse(
        data=_to_industry_heatmap_response(view, query.projection),
        read_semantics="pit_asof",
    )


@router.get(
    "/etf-rotation",
    response_model=APIResponse[ETFRotationResponse],
    operation_id="markets_get_etf_rotation",
)
@inject
async def get_markets_etf_rotation(
    service: Annotated[MarketsQueryFacade, FromComponent()],
    query: Annotated[MarketsClockQueryParams, Query()],
) -> APIResponse[ETFRotationResponse]:
    """Read PIT-truncated 6-bucket ETF asset-class momentum and flow rotation board."""
    view = await asyncio.to_thread(
        service.get_etf_rotation,
        clock=query.to_query_clock(),
        overview=query.projection == "overview",
    )
    return APIResponse(
        data=_to_etf_rotation_response(view, query.projection),
        read_semantics="pit_asof",
    )


@router.get(
    "/live-overview",
    response_model=APIResponse[LiveMarketOverviewResponse],
    operation_id="markets_get_live_overview",
)
@inject
async def get_markets_live_overview(
    service: Annotated[LiveMarketOverviewQueryService, FromComponent()],
) -> APIResponse[LiveMarketOverviewResponse]:
    """Read pure in-memory Tier 2 6-group live global market overview (0 lake I/O)."""
    view = await service.get_live_overview()
    return APIResponse(
        data=_to_live_overview_response(view),
        read_semantics="latest_available",
    )
