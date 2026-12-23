"""Non-PIT intraday portfolio routes (A-share T+1 intraday TCA & pre-open check)."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Never, Protocol

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.intraday import (
    IntradayTcaQueryService,
    PreOpenCheckItemInput,
    PreOpenCheckQueryService,
)
from ditto_kernel.query_clock import QueryPhase
from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.models.common import APIResponse
from ditto_apps.models.intraday import (
    BootstrapCi95Response,
    IntradayTcaResponse,
    OvernightCrossMarketAlertResponse,
    OvernightMinefieldItemResponse,
    PreOpenCheckItemResponse,
    PreOpenCheckRequest,
    PreOpenCheckResponse,
    SessionTimeBucketStatResponse,
    TradeIntradayTcaResponse,
)

__all__ = ["router"]

router = APIRouter(prefix="/portfolio", tags=["portfolio"])


def _raise_portfolio_intraday_error(exc: AppQueryError) -> Never:
    code = str(exc.details.get("code", "INTRADAY_PORTFOLIO_QUERY_INVALID"))
    if code == "ACCOUNT_NOT_FOUND":
        raise NotFoundError(str(exc)) from exc
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


class _BootstrapCiLike(Protocol):
    @property
    def lower(self) -> float: ...
    @property
    def upper(self) -> float: ...
    @property
    def point_estimate(self) -> float: ...
    @property
    def sample_size(self) -> int: ...
    @property
    def bootstrap_iters(self) -> int: ...
    @property
    def seed(self) -> int: ...


def _to_ci_response(ci: _BootstrapCiLike | None) -> BootstrapCi95Response | None:
    if ci is None:
        return None
    return BootstrapCi95Response(
        lower=ci.lower,
        upper=ci.upper,
        point_estimate=ci.point_estimate,
        sample_size=ci.sample_size,
        bootstrap_iters=ci.bootstrap_iters,
        seed=ci.seed,
    )


class _IntradayTcaQueryParams(BaseModel):
    account_id: str = Field(min_length=1)
    start_date: date
    end_date: date
    as_of_date: date | None = None
    phase: QueryPhase = "POST_CLOSE"
    bootstrap_iters: int = Field(default=1000, ge=100, le=5000)
    seed: int = Field(default=42, ge=0)


@router.get(
    "/reviews/intraday-tca",
    response_model=APIResponse[IntradayTcaResponse],
    operation_id="portfolio_reviews_get_intraday_tca",
)
@inject
async def get_portfolio_review_intraday_tca(
    params: Annotated[_IntradayTcaQueryParams, Query()],
    service: Annotated[IntradayTcaQueryService, FromComponent()],
) -> APIResponse[IntradayTcaResponse]:
    """Compute dual-caliber A-share T+1 intraday TCA, 5 buckets & trade breakdown."""
    account_id = params.account_id
    start_date = params.start_date
    end_date = params.end_date
    as_of_date = (
        clock_daily_end_bound(params.as_of_date, params.phase)
        if params.as_of_date is not None
        else None
    )
    bootstrap_iters = params.bootstrap_iters
    seed = params.seed
    try:
        view = await asyncio.to_thread(
            service.get_period_tca,
            account_id=account_id,
            start_date=start_date,
            end_date=end_date,
            as_of_date=as_of_date,
            bootstrap_iters=bootstrap_iters,
            seed=seed,
        )
    except AppQueryError as exc:
        _raise_portfolio_intraday_error(exc)

    rep = view.report
    return APIResponse(
        read_semantics="pit_asof" if as_of_date is not None else "latest_available",
        data=IntradayTcaResponse(
            account_id=view.account_id,
            start_date=view.start_date.isoformat(),
            end_date=view.end_date.isoformat(),
            as_of_date=view.as_of_date.isoformat() if view.as_of_date else None,
            freshness_semantics=view.freshness_semantics,
            generated_at=view.generated_at.isoformat(),
            degraded_trade_count=view.degraded_trade_count,
            total_trades=rep.total_trades,
            with_executed_at_count=rep.with_executed_at_count,
            missing_executed_at_count=rep.missing_executed_at_count,
            executed_at_coverage_ratio=rep.executed_at_coverage_ratio,
            vwap_sample_count=rep.vwap_sample_count,
            insufficient_sample_warning=rep.insufficient_sample_warning,
            insufficient_sample_message=rep.insufficient_sample_message,
            equal_weighted_vs_vwap_bps=rep.equal_weighted_vs_vwap_bps,
            equal_weighted_net_excess_bps=rep.equal_weighted_net_excess_bps,
            equal_weighted_vs_vwap_ci95=_to_ci_response(
                rep.equal_weighted_vs_vwap_ci95
            ),
            value_weighted_vs_vwap_bps=rep.value_weighted_vs_vwap_bps,
            value_weighted_net_excess_bps=rep.value_weighted_net_excess_bps,
            value_weighted_vs_vwap_ci95=_to_ci_response(
                rep.value_weighted_vs_vwap_ci95
            ),
            median_timing_vs_vwap_bps=rep.median_timing_vs_vwap_bps,
            avg_overnight_gap_bps=rep.avg_overnight_gap_bps,
            avg_timing_vs_open_bps=rep.avg_timing_vs_open_bps,
            total_price_diff_cny=rep.total_price_diff_cny,
            total_fees_cny=rep.total_fees_cny,
            total_net_excess_cny=rep.total_net_excess_cny,
            avg_t0_lockin_mae_rate=rep.avg_t0_lockin_mae_pct,
            avg_t0_lockin_mfe_rate=rep.avg_t0_lockin_mfe_pct,
            avg_t0_lockin_mae_r=rep.avg_t0_lockin_mae_r,
            avg_t0_lockin_mfe_r=rep.avg_t0_lockin_mfe_r,
            t0_lockin_sample_count=rep.t0_lockin_sample_count,
            orthogonality_note=rep.orthogonality_note,
            time_buckets=[
                SessionTimeBucketStatResponse(
                    bucket_key=b.bucket_key,
                    label=b.label,
                    trade_count=b.trade_count,
                    win_rate=b.win_rate,
                    equal_weighted_vs_vwap_bps=b.equal_weighted_vs_vwap_bps,
                    value_weighted_vs_vwap_bps=b.value_weighted_vs_vwap_bps,
                    vs_vwap_ci95=_to_ci_response(b.vs_vwap_ci95),
                    avg_t0_lockin_mae_r=b.avg_t0_lockin_mae_r,
                    expectancy_r=b.expectancy_r,
                    insufficient_sample_warning=b.insufficient_sample_warning,
                )
                for b in rep.time_buckets
            ],
            trades=[
                TradeIntradayTcaResponse(
                    trade_id=t.trade_id,
                    instrument_id=t.instrument_id,
                    ticker=t.ts_code,
                    name=t.name,
                    trade_date=t.trade_date.isoformat(),
                    side=t.side,
                    quantity=t.quantity,
                    fill_price=t.fill_price,
                    notional_cny=t.notional_cny,
                    executed_at=t.executed_at,
                    has_exact_timestamp=t.has_exact_timestamp,
                    session_bucket=t.session_bucket,
                    vwap_caliber=t.vwap_caliber,
                    prev_close=t.prev_close,
                    open_price=t.open_price,
                    day_vwap=t.day_vwap,
                    overnight_gap_bps=t.overnight_gap_bps,
                    timing_vs_open_bps=t.timing_vs_open_bps,
                    timing_vs_vwap_bps=t.timing_vs_vwap_bps,
                    price_diff_cny=t.price_diff_cny,
                    fees_cny=t.fees_cny,
                    net_excess_cny=t.net_excess_cny,
                    price_diff_bps=t.price_diff_bps,
                    fees_bps=t.fees_bps,
                    net_excess_bps=t.net_excess_bps,
                    fill_day_range_ratio=t.fill_day_range_pct,
                    fill_va_position=t.fill_va_position,
                    t0_lockin_mae_rate=t.t0_lockin_mae_pct,
                    t0_lockin_mfe_rate=t.t0_lockin_mfe_pct,
                    t0_lockin_mae_r=t.t0_lockin_mae_r,
                    t0_lockin_mfe_r=t.t0_lockin_mfe_r,
                )
                for t in rep.trades
            ],
        ),
    )


@router.post(
    "/signals/pre-open-check",
    response_model=APIResponse[PreOpenCheckResponse],
    operation_id="portfolio_signals_pre_open_check",
)
@inject
async def post_portfolio_signals_pre_open_check(
    body: PreOpenCheckRequest,
    service: Annotated[PreOpenCheckQueryService, FromComponent()],
) -> APIResponse[PreOpenCheckResponse]:
    """Run <=50 symbols pre-open auction + 5-level depth + 1R impact 4-level check."""
    try:
        view = await asyncio.to_thread(
            service.run_pre_open_check,
            as_of_date=body.as_of_date,
            account_id=body.account_id,
            strategy_id=body.strategy_id,
            clock_mode=body.clock_mode,
            items=[
                PreOpenCheckItemInput(
                    instrument_id=item.instrument_id,
                    side=item.side,
                    planned_order_cny=item.planned_order_cny,
                    stop_loss_price=item.stop_loss_price,
                )
                for item in body.items
            ],
        )
    except AppQueryError as exc:
        _raise_portfolio_intraday_error(exc)

    return APIResponse(
        data=PreOpenCheckResponse(
            as_of_date=view.as_of_date.isoformat(),
            account_id=view.account_id,
            freshness_semantics=view.freshness_semantics,
            market_session=view.market_session,
            short_circuited=view.short_circuited,
            short_circuit_reason=view.short_circuit_reason,
            fetched_at=view.fetched_at.isoformat(),
            degraded_reason=view.degraded_reason,
            wave4_status=view.wave4_status,
            wave4_ready_datasets=list(view.wave4_ready_datasets),
            wave4_pending_datasets=list(view.wave4_pending_datasets),
            signal_package_date=(
                view.signal_package_date.isoformat()
                if view.signal_package_date is not None
                else None
            ),
            signal_package_lake_generation_id=view.signal_package_lake_generation_id,
            current_lake_generation_id=view.current_lake_generation_id,
            cross_market_overnight_alerts=[
                OvernightCrossMarketAlertResponse(
                    dataset_key=a.dataset_key,
                    instrument_id=a.instrument_id,
                    ticker=a.ticker,
                    name=a.name,
                    trade_date=a.trade_date.isoformat(),
                    available_date=a.available_date.isoformat(),
                    change_rate=a.change_rate,
                    summary=a.summary,
                )
                for a in view.cross_market_overnight_alerts
            ],
            executable_count=view.executable_count,
            chase_warning_count=view.chase_warning_count,
            tight_liquidity_count=view.tight_liquidity_count,
            blocked_count=view.blocked_count,
            items=[
                PreOpenCheckItemResponse(
                    instrument_id=row.instrument_id,
                    ticker=row.ts_code,
                    name=row.name,
                    side=row.side,
                    planned_order_cny=row.planned_order_cny,
                    pre_close=row.pre_close,
                    open_price=row.open_price,
                    last_price=row.last_price,
                    atr_20=row.atr_20,
                    adv_20_shares=row.adv_20_shares,
                    verdict=row.assessment.verdict,
                    gap_rate=row.assessment.gap_pct,
                    gap_atr=row.assessment.gap_atr,
                    auction_vol_ratio=row.assessment.auction_vol_ratio,
                    auction_trend_0920_0925=row.assessment.auction_trend_0920_0925,
                    auction_price_change_0920_0925_rate=(
                        row.assessment.auction_price_change_0920_0925_pct
                    ),
                    auction_unmatched_bias=row.assessment.auction_unmatched_bias,
                    spread_bps=row.assessment.spread_bps,
                    obi_5=row.assessment.obi_5,
                    bid_depth_5_cny=row.assessment.bid_depth_5_cny,
                    ask_depth_5_cny=row.assessment.ask_depth_5_cny,
                    same_side_depth_5_cny=row.assessment.same_side_depth_5_cny,
                    order_to_depth_ratio=row.assessment.order_to_depth_ratio,
                    is_suspended=row.assessment.is_suspended,
                    is_st=row.assessment.is_st,
                    is_limit_up_blocked=row.assessment.is_limit_up_blocked,
                    is_limit_down_blocked=row.assessment.is_limit_down_blocked,
                    is_one_word_limit=row.assessment.is_one_word_limit,
                    has_near_up_limit_warning=row.assessment.has_near_up_limit_warning,
                    etf_nav_premium_rate=row.assessment.etf_nav_premium_rate,
                    has_etf_nav_premium_warning=(
                        row.assessment.has_etf_nav_premium_warning
                    ),
                    has_gap_below_stop_loss_warning=(
                        row.assessment.has_gap_below_stop_loss_warning
                    ),
                    overnight_minefields=[
                        OvernightMinefieldItemResponse(
                            instrument_id=m.instrument_id,
                            dataset_key=m.dataset_key,
                            category=m.category,
                            available_date=m.available_date.isoformat(),
                            summary=m.summary,
                        )
                        for m in row.overnight_minefields
                    ],
                    reasons=list(row.assessment.reasons),
                )
                for row in view.items
            ],
        )
    )
