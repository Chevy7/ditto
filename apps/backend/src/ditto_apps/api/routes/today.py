"""Today v2 workstation summary HTTP route (Data Layer v2)."""

from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.today_summary import (
    TodayAccountPnlView,
    TodaySummaryQueryService,
    TodaySummaryView,
)
from fastapi import APIRouter, Query

from ditto_apps.api.query_clock import SHANGHAI_TZ, clock_to_shanghai_cutoff
from ditto_apps.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.account_ledger import PendingCorporateActionResponse
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.market_yields import YieldEvidenceResponse
from ditto_apps.models.signals import DataLineageSummaryResponse
from ditto_apps.models.system_ops import QueryClockBoundaryResponse
from ditto_apps.models.today import (
    CoreIndexQuoteResponse,
    MacroSentimentPulseResponse,
    MarketBreadthResponse,
    TodayAccountPnlResponse,
    TodayHoldingContributionResponse,
    TodayStrategySignalItem,
    TodaySummaryQueryParams,
    TodaySummaryResponse,
    WatchlistAlertResponse,
)

__all__ = ["router"]

router = APIRouter(prefix="/today", tags=["today"])


def _iso_opt(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _iso_str(value: date | str) -> str:
    return value.isoformat() if isinstance(value, date) else value


def _to_account_pnl_response(
    pnl: TodayAccountPnlView | None,
) -> TodayAccountPnlResponse | None:
    if pnl is None:
        return None
    return TodayAccountPnlResponse(
        account_id=pnl.account_id,
        account_name=pnl.account_name,
        account_kind=pnl.account_kind,
        currency=pnl.currency,
        prev_as_of=pnl.prev_as_of,
        as_of=pnl.as_of,
        prev_equity=pnl.prev_equity,
        curr_equity=pnl.curr_equity,
        equity_change=pnl.equity_change,
        gross_holding_pnl=pnl.gross_holding_pnl,
        fees_and_taxes=pnl.fees_and_taxes,
        daily_holding_pnl_after_fees=pnl.daily_holding_pnl_after_fees,
        cash_income=pnl.cash_income,
        net_external_flow=pnl.net_external_flow,
        net_security_transfers=pnl.net_security_transfers,
        reconciles=pnl.reconciles,
        valuation_complete=pnl.valuation_complete,
        missing_price_instruments=list(pnl.missing_price_instruments),
        contributions=[
            TodayHoldingContributionResponse(
                instrument_id=c.instrument_id,
                ticker=c.ticker,
                name=c.name,
                prev_quantity=c.prev_quantity,
                curr_quantity=c.curr_quantity,
                prev_price=c.prev_price,
                curr_price=c.curr_price,
                sold_contribution=c.sold_contribution,
                held_contribution=c.held_contribution,
                pre_fee_pnl=c.pre_fee_pnl,
                fees_and_taxes_for_instrument=c.fees_and_taxes_for_instrument,
            )
            for c in pnl.contributions
        ],
    )


def _to_summary_response(view: TodaySummaryView) -> TodaySummaryResponse:
    clock_resp = (
        QueryClockBoundaryResponse(
            as_of_date=view.clock.as_of_date.isoformat(),
            phase=view.clock.phase,
        )
        if view.clock is not None
        else None
    )
    b = view.market_breadth
    m = view.macro_pulse
    return TodaySummaryResponse(
        clock=clock_resp,
        lake_generation_id=view.lake_generation_id,
        data_available=view.data_available,
        market_breadth=MarketBreadthResponse(
            trade_date=_iso_opt(b.trade_date),
            up_count=b.up_count,
            down_count=b.down_count,
            flat_count=b.flat_count,
            valid_count=b.valid_count,
            suspended_count=b.suspended_count,
            up_ratio=b.up_ratio,
            total_turnover_cny=b.total_turnover_cny,
            limit_up_count=b.limit_up_count,
            limit_down_count=b.limit_down_count,
            broken_limit_count=b.broken_limit_count,
            core_indices=[
                CoreIndexQuoteResponse(
                    index_code=idx.index_code,
                    name=idx.name,
                    trade_date=_iso_opt(idx.trade_date),
                    close=idx.close,
                    pre_close=idx.pre_close,
                    change_rate=idx.pct_change,
                    amount=idx.amount,
                )
                for idx in b.core_indices
            ],
        ),
        account_pnl=_to_account_pnl_response(view.account_pnl),
        macro_pulse=MacroSentimentPulseResponse(
            cn_10y_yield=m.cn_10y_yield,
            cn_10y_date=_iso_opt(m.cn_10y_date),
            erp_yield_date=_iso_opt(m.erp_yield_date),
            cn_yield=YieldEvidenceResponse.from_view(m.cn_yield),
            us_yield=YieldEvidenceResponse.from_view(m.us_yield),
            us_10y_yield=m.us_10y_yield,
            us_10y_date=_iso_opt(m.us_10y_date),
            cn_us_10y_spread=m.cn_us_10y_spread,
            fed_net_liquidity_bn_usd=m.fed_net_liquidity_bn_usd,
            fed_liquidity_date=_iso_opt(m.fed_liquidity_date),
            csi300_pe_ttm=m.csi300_pe_ttm,
            csi300_erp=m.csi300_erp,
            csi300_valuation_date=_iso_opt(m.csi300_valuation_date),
            a_share_turnover_cny=m.a_share_turnover_cny,
            limit_up_count=m.limit_up_count,
            limit_down_count=m.limit_down_count,
        ),
        watchlist_alerts=[
            WatchlistAlertResponse(
                instrument_id=a.instrument_id,
                ticker=a.ticker,
                name=a.name,
                asset_class=a.asset_class,
                trade_date=_iso_opt(a.trade_date),
                close=a.close,
                pre_close=a.pre_close,
                change_rate=a.pct_change,
                amount=a.amount,
                adj_status=a.adj_status,
                is_suspended=a.is_suspended,
                is_limit_up=a.is_limit_up,
                is_limit_down=a.is_limit_down,
                alert_flags=list(a.alert_flags),
            )
            for a in view.watchlist_alerts
        ],
        active_strategy_signals=[
            TodayStrategySignalItem(
                strategy_id=s.strategy_id,
                strategy_name=s.strategy_name,
                run_id=s.run_id,
                signal_date=_iso_str(s.signal_date),
                summary=s.summary,
                target_count=s.target_count,
                status=s.status,
            )
            for s in view.active_strategy_signals
        ],
        data_lineage_summary=(
            DataLineageSummaryResponse.model_validate(view.data_lineage_summary)
            if view.data_lineage_summary is not None
            else None
        ),
        pending_corporate_actions=[
            PendingCorporateActionResponse.model_validate(item)
            for item in getattr(view, "pending_corporate_actions", ())
        ],
    )


@router.get(
    "/summary",
    response_model=APIResponse[TodaySummaryResponse],
    operation_id="today_get_summary",
)
@inject
async def get_today_summary(
    service: Annotated[TodaySummaryQueryService, FromComponent()],
    query: Annotated[TodaySummaryQueryParams, Query()],
) -> APIResponse[TodaySummaryResponse]:
    """Read PIT-safe Today v2 summary: breadth, holding P&L, macro, alerts."""
    clock = query.to_query_clock()
    try:
        view = await asyncio.to_thread(
            service.get_summary,
            clock=clock,
            working_ledger_date=datetime.now(SHANGHAI_TZ).date()
            if clock is None
            else None,
            historical_at=clock_to_shanghai_cutoff(clock.as_of_date, clock.phase)
            if clock
            else None,
            account_id=query.account_id,
            watchlist_ids=query.watchlist_ids,
        )
    except AppQueryError as exc:
        code = str(exc.details.get("code", "TODAY_SUMMARY_INVALID"))
        if code == "ACCOUNT_NOT_FOUND":
            raise NotFoundError(str(exc)) from exc
        raise UnprocessableEntityError(str(exc), error_code=code) from exc

    return APIResponse(
        data=_to_summary_response(view),
        read_semantics="pit_asof" if clock else "latest_available",
    )
