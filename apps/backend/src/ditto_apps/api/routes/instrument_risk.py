"""Instrument Risk-Minefield Profile HTTP route (Data Layer v2)."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppQueryError
from ditto_application.queries.instrument_risk_profile import (
    InstrumentRiskProfileQueryService,
    InstrumentRiskProfileView,
)
from fastapi import APIRouter, Path, Query

from ditto_apps.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.envelope import APIResponse
from ditto_apps.models.markets import (
    EarningsEventResponse,
    HolderTradeEventResponse,
    InstrumentDQAnomalyResponse,
    InstrumentRiskProfileQueryParams,
    InstrumentRiskProfileResponse,
    RepurchaseEventResponse,
    ShareFloatEventResponse,
)
from ditto_apps.models.system_ops import QueryClockBoundaryResponse

__all__ = ["router"]

router = APIRouter(prefix="/instruments", tags=["instruments"])


def _iso_opt(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _to_risk_profile_response(
    view: InstrumentRiskProfileView,
) -> InstrumentRiskProfileResponse:
    return InstrumentRiskProfileResponse(
        clock=(
            QueryClockBoundaryResponse(
                as_of_date=view.clock.as_of_date.isoformat(),
                phase=view.clock.phase,
            )
            if view.clock is not None
            else None
        ),
        data_available=view.data_available,
        window_days=view.window_days,
        instrument_id=view.instrument_id,
        ticker=view.ticker,
        name=view.name,
        asset_class=view.asset_class,
        exchange=view.exchange,
        board=view.board,
        etf_category=view.etf_category,
        settlement_cycle=view.settlement_cycle,
        price_limit_rate=view.limit_pct,
        nav_lag_days=view.nav_lag_days,
        nav_as_of_date=_iso_opt(view.nav_as_of_date),
        nav_premium_rate=view.nav_premium_rate,
        lagged_premium_rate=view.lagged_premium_rate,
        latest_trade_date=_iso_opt(view.latest_trade_date),
        latest_close=view.latest_close,
        is_st=view.is_st,
        is_suspended=view.is_suspended,
        adj_status=view.adj_status,
        is_quarantined=view.is_quarantined,
        quarantine_reasons=list(view.quarantine_reasons),
        risk_level=view.risk_level,
        risk_flags=list(view.risk_flags),
        share_float_events=[
            ShareFloatEventResponse(
                ann_date=ev.ann_date.isoformat(),
                float_date=ev.float_date.isoformat(),
                float_share=ev.float_share,
                float_ratio=ev.float_ratio,
                holder_name=ev.holder_name,
                share_type=ev.share_type,
            )
            for ev in view.share_float_events
        ],
        holder_trade_events=[
            HolderTradeEventResponse(
                ann_date=ev.ann_date.isoformat(),
                holder_name=ev.holder_name,
                holder_type=ev.holder_type,
                in_de=ev.in_de,
                change_vol=ev.change_vol,
                change_ratio=ev.change_ratio,
                after_share=ev.after_share,
                after_ratio=ev.after_ratio,
                avg_price=ev.avg_price,
                begin_date=_iso_opt(ev.begin_date),
                close_date=_iso_opt(ev.close_date),
                trade_stage=ev.trade_stage,
            )
            for ev in view.holder_trade_events
        ],
        repurchase_events=[
            RepurchaseEventResponse(
                ann_date=ev.ann_date.isoformat(),
                end_date=_iso_opt(ev.end_date),
                exp_date=_iso_opt(ev.exp_date),
                proc=ev.proc,
                vol=ev.vol,
                amount=ev.amount,
                event_key=ev.event_key,
                disclosure_status=ev.disclosure_status,
            )
            for ev in view.repurchase_events
        ],
        earnings_events=[
            EarningsEventResponse(
                ann_date=ev.ann_date.isoformat(),
                end_date=_iso_opt(ev.end_date),
                event_type=ev.event_type,
                p_change_min=ev.p_change_min,
                p_change_max=ev.p_change_max,
                net_profit_min=ev.net_profit_min,
                net_profit_max=ev.net_profit_max,
                revenue=ev.revenue,
                n_income=ev.n_income,
                summary=ev.summary,
            )
            for ev in view.earnings_events
        ],
        open_dq_anomalies=[
            InstrumentDQAnomalyResponse(
                anomaly_id=a.anomaly_id,
                dataset_key=a.dataset_key,
                trade_date=_iso_opt(a.trade_date),
                severity=a.severity,
                rule_code=a.rule_code,
                reason=a.reason,
                disposition=a.disposition,
                detected_at=a.detected_at,
            )
            for a in view.open_dq_anomalies
        ],
    )


@router.get(
    "/{instrument_id}/risk-profile",
    response_model=APIResponse[InstrumentRiskProfileResponse],
    operation_id="instruments_get_risk_profile",
)
@inject
async def get_instrument_risk_profile(
    instrument_id: Annotated[int, Path(gt=0)],
    service: Annotated[InstrumentRiskProfileQueryService, FromComponent()],
    query: Annotated[InstrumentRiskProfileQueryParams, Query()],
) -> APIResponse[InstrumentRiskProfileResponse]:
    """Read PIT-safe instrument minefield events, adj quarantine, and QDII NAV lag."""
    try:
        view = await asyncio.to_thread(
            service.get_risk_profile,
            instrument_id,
            clock=query.to_query_clock(),
            window_days=query.window_days,
        )
    except AppQueryError as exc:
        code = str(exc.details.get("code", "RISK_PROFILE_INVALID"))
        if code == "INSTRUMENT_NOT_FOUND":
            raise NotFoundError(str(exc)) from exc
        raise UnprocessableEntityError(str(exc), error_code=code) from exc

    return APIResponse(
        data=_to_risk_profile_response(view),
        read_semantics="pit_asof",
    )
