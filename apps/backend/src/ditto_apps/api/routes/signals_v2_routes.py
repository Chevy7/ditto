"""Today's active strategy signals, pre-trade 1R sizing & veto routes."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated, Never

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.signals_v2 import (
    RecordSignalVetoCommand,
    SignalVetoCommandHandler,
)
from ditto_application.exceptions import (
    AppCommandError,
    AppError,
    AppNotFoundError,
    AppQueryError,
)
from ditto_application.queries.signals_v2 import (
    SignalsV2QueryService,
    Size1RQueryRequest,
)
from fastapi import APIRouter, Query, status

from ditto_apps.api.errors import NotFoundError, UnprocessableEntityError
from ditto_apps.models.common import APIResponse
from ditto_apps.models.signals_v2 import (
    PreTrade1RBody,
    PreTrade1RResponse,
    RecordSignalVetoBody,
    SignalVetoListResponse,
    SignalVetoResponse,
    TodaySignalsResponse,
)

router = APIRouter(prefix="/portfolio/signals", tags=["portfolio"])


def _raise_signals_error(exc: Exception) -> Never:
    if isinstance(exc, AppNotFoundError):
        raise NotFoundError(str(exc)) from exc
    code = (
        str(exc.details.get("code", "SIGNALS_V2_INVALID"))
        if isinstance(exc, (AppQueryError, AppCommandError))
        else "SIGNALS_V2_INVALID"
    )
    raise UnprocessableEntityError(str(exc), error_code=code) from exc


@router.get(
    "/today",
    response_model=APIResponse[TodaySignalsResponse],
    operation_id="portfolio_signals_get_today",
)
@inject
async def get_today_signals(
    signal_date: Annotated[date, Query(description="信号生成交易日 (YYYY-MM-DD)")],
    query: Annotated[SignalsV2QueryService, FromComponent()],
    manual_account_id: Annotated[str | None, Query(min_length=1)] = None,
    paper_account_id: Annotated[str | None, Query(min_length=1)] = None,
    strategy_id: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[TodaySignalsResponse]:
    """Return Active strategy target signals vs Paper/Manual holdings & minefields."""
    try:
        view = await asyncio.to_thread(
            query.get_today_signals,
            signal_date=signal_date,
            manual_account_id=manual_account_id,
            paper_account_id=paper_account_id,
            strategy_id=strategy_id,
        )
    except (AppError, ValueError) as exc:
        _raise_signals_error(exc)
    return APIResponse(
        data=TodaySignalsResponse.model_validate(view),
        read_semantics="pit_asof",
    )


@router.post(
    "/size-1r",
    response_model=APIResponse[PreTrade1RResponse],
    operation_id="portfolio_signals_size_1r",
)
@inject
async def size_pre_trade_1r(
    body: PreTrade1RBody,
    query: Annotated[SignalsV2QueryService, FromComponent()],
) -> APIResponse[PreTrade1RResponse]:
    """Compute pre-trade 1R position size with 100/200 lot floor & SW L1 weight."""
    try:
        result = await asyncio.to_thread(
            query.size_pre_trade_1r,
            Size1RQueryRequest(
                total_capital=body.total_capital,
                risk_pct=body.risk_pct,
                entry_price=body.entry_price,
                stop_price=body.stop_price,
                instrument_id=body.instrument_id,
                instrument_code=body.instrument_code,
                board=body.board,
                target_price=body.target_price,
                available_cash=body.available_cash,
                max_position_weight=body.max_position_weight,
                account_id=body.account_id,
                as_of_date=body.as_of_date,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_signals_error(exc)
    return APIResponse(data=PreTrade1RResponse.model_validate(result))


@router.post(
    "/veto",
    response_model=APIResponse[SignalVetoResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_signals_record_veto",
)
@inject
async def record_signal_veto(
    body: RecordSignalVetoBody,
    handler: Annotated[SignalVetoCommandHandler, FromComponent()],
) -> APIResponse[SignalVetoResponse]:
    """Persist user PA/ICT/Wyckoff signal veto for Review Cockpit Veto Alpha."""
    try:
        row = await asyncio.to_thread(
            handler.record,
            RecordSignalVetoCommand(
                signal_id=body.signal_id,
                strategy_id=body.strategy_id,
                signal_date=body.signal_date,
                instrument_id=body.instrument_id,
                direction=body.direction,
                signal_weight=body.signal_weight,
                reference_price=body.reference_price,
                veto_reason_code=body.veto_reason_code,
                ts_code=body.ts_code,
                veto_tags=tuple(body.veto_tags),
                note=body.note,
                account_id=body.account_id,
            ),
        )
    except (AppError, ValueError) as exc:
        _raise_signals_error(exc)
    return APIResponse(data=SignalVetoResponse.model_validate(row))


@router.get(
    "/vetoes",
    response_model=APIResponse[SignalVetoListResponse],
    operation_id="portfolio_signals_list_vetoes",
)
@inject
async def list_signal_vetoes(
    query: Annotated[SignalsV2QueryService, FromComponent()],
    start_date: Annotated[date | None, Query()] = None,
    end_date: Annotated[date | None, Query()] = None,
    strategy_id: Annotated[str | None, Query(min_length=1)] = None,
    account_id: Annotated[str | None, Query(min_length=1)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> APIResponse[SignalVetoListResponse]:
    """List persisted PA/ICT/Wyckoff signal vetoes."""
    if start_date is not None and end_date is not None and end_date < start_date:
        raise UnprocessableEntityError(
            "end_date cannot precede start_date",
            error_code="SIGNALS_V2_INVALID",
        )
    try:
        rows = await asyncio.to_thread(
            query.list_vetoes,
            start_date=start_date,
            end_date=end_date,
            strategy_id=strategy_id,
            account_id=account_id,
            limit=limit,
        )
    except (AppError, ValueError) as exc:
        _raise_signals_error(exc)
    return APIResponse(
        data=SignalVetoListResponse(
            vetoes=tuple(SignalVetoResponse.model_validate(r) for r in rows)
        )
    )
