"""Markets v2 HTTP routes: Macro Quadrants, Industry Heatmap, and ETF Rotation."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.markets_v2 import (
    ETFRotationView,
    IndustryHeatmapView,
    MacroQuadrantsView,
    MarketsV2QueryService,
)
from fastapi import APIRouter, Query

from ditto_apps.api.errors import UnprocessableEntityError
from ditto_apps.models.common import APIResponse
from ditto_apps.models.markets_v2 import (
    AlfredVintageAnnotationResponse,
    CnUsSpreadPointResponse,
    CnUsSpreadQuadrantResponse,
    ErpBandPointResponse,
    ErpBandQuadrantResponse,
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
    LimitSentimentPointResponse,
    MacroQuadrantsQueryParams,
    MacroQuadrantsResponse,
    MarketsClockQueryParams,
)
from ditto_apps.models.system_v2 import QueryClockBoundaryResponse

__all__ = ["router"]

router = APIRouter(prefix="/markets", tags=["markets"])


def _iso_opt(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _to_macro_quadrants_response(
    view: MacroQuadrantsView,
) -> MacroQuadrantsResponse:
    q1 = view.q1_erp_bands
    q2 = view.q2_cn_us_spread
    q3 = view.q3_fed_liquidity
    q4 = view.q4_futures_sentiment
    return MacroQuadrantsResponse(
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
        q1_erp_bands=ErpBandQuadrantResponse(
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
        ),
        q2_cn_us_spread=CnUsSpreadQuadrantResponse(
            latest_date=_iso_opt(q2.latest_date),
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
                    ts_code=b.ts_code,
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
) -> IndustryHeatmapResponse:
    return IndustryHeatmapResponse(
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
                weighted_pct_change=g.weighted_pct_change,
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
                        ts_code=c.ts_code,
                        name=c.name,
                        industry_code=c.industry_code,
                        industry_name=c.industry_name,
                        status=c.status,
                        close=c.close,
                        pre_close=c.pre_close,
                        pct_change=c.pct_change,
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
    )


def _to_etf_rotation_response(view: ETFRotationView) -> ETFRotationResponse:
    return ETFRotationResponse(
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
        groups=[
            ETFRotationGroupResponse(
                asset_class_group=grp.asset_class_group,
                count=grp.count,
                items=[
                    ETFRotationItemResponse(
                        instrument_id=it.instrument_id,
                        ts_code=it.ts_code,
                        name=it.name,
                        asset_class_group=it.asset_class_group,
                        raw_etf_category=it.raw_etf_category,
                        trade_date=_iso_opt(it.trade_date),
                        close=it.close,
                        pct_change=it.pct_change,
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
                        limit_pct=it.limit_pct,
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
    response_model=APIResponse[MacroQuadrantsResponse],
    operation_id="get_markets_macro_quadrants",
)
@inject
async def get_markets_macro_quadrants(
    service: Annotated[MarketsV2QueryService, FromComponent()],
    query: Annotated[MacroQuadrantsQueryParams, Query()],
) -> APIResponse[MacroQuadrantsResponse]:
    """Read PIT-truncated global macro four-quadrant view + ALFRED vintages."""
    try:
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
    operation_id="get_markets_industry_heatmap",
)
@inject
async def get_markets_industry_heatmap(
    service: Annotated[MarketsV2QueryService, FromComponent()],
    query: Annotated[MarketsClockQueryParams, Query()],
) -> APIResponse[IndustryHeatmapResponse]:
    """Read PIT-truncated SW L1 industry heatmap with explicit status classification."""
    view = await asyncio.to_thread(
        service.get_industry_heatmap,
        clock=query.to_query_clock(),
    )
    return APIResponse(
        data=_to_industry_heatmap_response(view),
        read_semantics="pit_asof",
    )


@router.get(
    "/etf-rotation",
    response_model=APIResponse[ETFRotationResponse],
    operation_id="get_markets_etf_rotation",
)
@inject
async def get_markets_etf_rotation(
    service: Annotated[MarketsV2QueryService, FromComponent()],
    query: Annotated[MarketsClockQueryParams, Query()],
) -> APIResponse[ETFRotationResponse]:
    """Read PIT-truncated 6-bucket ETF asset-class momentum and flow rotation board."""
    view = await asyncio.to_thread(
        service.get_etf_rotation,
        clock=query.to_query_clock(),
    )
    return APIResponse(
        data=_to_etf_rotation_response(view),
        read_semantics="pit_asof",
    )
