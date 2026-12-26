"""Today's active strategy signals, pre-trade 1R sizing & veto routes."""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.commands.signals import (
    DeleteSignalVetoCommand,
    RecordSignalVetoCommand,
    SignalVetoCommandHandler,
)
from ditto_application.processes.execution.strategy_generation_diff import (
    ActiveStrategyGenerationDiffService,
)
from ditto_application.queries.lot_diagnostics import (
    LotBasketItemInput,
    LotSizeDiagnosticsQueryService,
)
from ditto_application.queries.signals import (
    SignalsQueryFacade,
    Size1RQueryRequest,
)
from ditto_kernel.query_clock import QueryClock, QueryPhase
from fastapi import APIRouter, Query, status

from ditto_apps.api.query_clock import clock_daily_end_bound
from ditto_apps.errors import UnprocessableEntityError
from ditto_apps.models.envelope import APIResponse, DeleteReceipt
from ditto_apps.models.signals import (
    LotDiagnosticsRequest,
    LotDiscretizationDiagnosticsResponse,
    PreTrade1RRequest,
    PreTrade1RResponse,
    RecordSignalVetoRequest,
    SignalVetoListResponse,
    SignalVetoResponse,
    StrategyGenerationDiffResponse,
    TodaySignalsResponse,
)

router = APIRouter(prefix="/portfolio/signals", tags=["portfolio"])


@router.get(
    "/today",
    response_model=APIResponse[TodaySignalsResponse],
    operation_id="portfolio_signals_get_today",
)
@inject
async def get_today_signals(
    signal_date: Annotated[date, Query(description="信号生成交易日 (YYYY-MM-DD)")],
    query: Annotated[SignalsQueryFacade, FromComponent()],
    phase: Annotated[QueryPhase, Query(description="日内时相")] = "POST_CLOSE",
    as_of_date: Annotated[
        date | None, Query(description="估值日 (显式指定时保留原信号日)")
    ] = None,
    is_latest_visible: Annotated[
        bool, Query(description="无可见信号包时回到最近有包的交易日")
    ] = False,
    manual_account_id: Annotated[str | None, Query(min_length=1)] = None,
    paper_account_id: Annotated[str | None, Query(min_length=1)] = None,
    strategy_id: Annotated[str | None, Query(min_length=1)] = None,
) -> APIResponse[TodaySignalsResponse]:
    """Return Active strategy target signals vs Paper/Manual holdings & minefields."""
    effective_signal_date = (
        signal_date if as_of_date else clock_daily_end_bound(signal_date, phase)
    )
    view = await asyncio.to_thread(
        query.get_today_signals,
        signal_date=effective_signal_date,
        is_latest_visible=is_latest_visible,
        valuation_clock=QueryClock(as_of_date or signal_date, phase),
        manual_account_id=manual_account_id,
        paper_account_id=paper_account_id,
        strategy_id=strategy_id,
    )
    return APIResponse(
        data=TodaySignalsResponse.model_validate(view),
        read_semantics="pit_asof",
    )


@router.get(
    "/generation-diff",
    response_model=APIResponse[StrategyGenerationDiffResponse],
    operation_id="portfolio_signals_get_generation_diff",
)
@inject
async def get_strategy_generation_diff(
    strategy_id: Annotated[str, Query(min_length=1, max_length=128)],
    service: Annotated[ActiveStrategyGenerationDiffService, FromComponent()],
    signal_date: Annotated[
        date | None,
        Query(description="可选指定原信号生成交易日 (YYYY-MM-DD), 默认取最近一期"),
    ] = None,
) -> APIResponse[StrategyGenerationDiffResponse]:
    """Read-only generation recompute diff for an Active strategy EOD snapshot."""
    view = await asyncio.to_thread(
        service.compute_diff,
        strategy_id,
        signal_date=signal_date,
    )
    return APIResponse(
        data=StrategyGenerationDiffResponse.model_validate(view),
        read_semantics="pit_asof",
    )


@router.post(
    "/lot-diagnostics",
    response_model=APIResponse[LotDiscretizationDiagnosticsResponse],
    operation_id="portfolio_signals_diagnose_lots",
)
@inject
async def diagnose_signal_basket_lots(
    body: LotDiagnosticsRequest,
    service: Annotated[LotSizeDiagnosticsQueryService, FromComponent()],
) -> APIResponse[LotDiscretizationDiagnosticsResponse]:
    """Diagnose real-account NAV lot-size truncation error & idle cash drag."""
    effective_date = clock_daily_end_bound(body.as_of_date, body.phase)
    result = await asyncio.to_thread(
        service.diagnose_basket,
        as_of_date=effective_date,
        account_id=body.account_id,
        account_nav_cny=body.account_nav_cny,
        max_single_weight=body.max_single_weight,
        items=[
            LotBasketItemInput(
                instrument_id=it.instrument_id,
                target_weight=it.target_weight,
                price=it.price,
            )
            for it in body.items
        ],
    )
    return APIResponse(
        data=LotDiscretizationDiagnosticsResponse.model_validate(result),
        read_semantics="pit_asof",
    )


@router.post(
    "/size-1r",
    response_model=APIResponse[PreTrade1RResponse],
    operation_id="portfolio_signals_size_1r",
)
@inject
async def size_pre_trade_1r(
    body: PreTrade1RRequest,
    query: Annotated[SignalsQueryFacade, FromComponent()],
) -> APIResponse[PreTrade1RResponse]:
    """Compute pre-trade 1R position size with 100/200 lot floor & SW L1 weight."""
    result = await asyncio.to_thread(
        query.size_pre_trade_1r,
        Size1RQueryRequest(
            total_capital=body.total_capital,
            risk_pct=body.risk_rate,
            entry_price=body.entry_price,
            stop_price=body.stop_price,
            instrument_id=body.instrument_id,
            instrument_code=body.ticker,
            board=body.board,
            target_price=body.target_price,
            available_cash=body.available_cash,
            max_position_weight=body.max_position_weight,
            account_id=body.account_id,
            as_of_date=body.as_of_date,
            phase=body.phase,
        ),
    )
    return APIResponse(data=PreTrade1RResponse.model_validate(result))


@router.post(
    "/veto",
    response_model=APIResponse[SignalVetoResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_signals_record_veto",
)
@inject
async def record_signal_veto(
    body: RecordSignalVetoRequest,
    handler: Annotated[SignalVetoCommandHandler, FromComponent()],
) -> APIResponse[SignalVetoResponse]:
    """Persist user PA/ICT/Wyckoff signal veto for Review Cockpit Veto Alpha."""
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
            ticker=body.ticker,
            veto_tags=tuple(body.veto_tags),
            note=body.note,
            account_id=body.account_id,
        ),
    )
    return APIResponse(data=SignalVetoResponse.model_validate(row))


@router.get(
    "/vetoes",
    response_model=APIResponse[SignalVetoListResponse],
    operation_id="portfolio_signals_list_vetoes",
)
@inject
async def list_signal_vetoes(
    query: Annotated[SignalsQueryFacade, FromComponent()],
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
            error_code="SIGNALS_INVALID",
        )
    rows = await asyncio.to_thread(
        query.list_vetoes,
        start_date=start_date,
        end_date=end_date,
        strategy_id=strategy_id,
        account_id=account_id,
        limit=limit,
    )
    return APIResponse(
        read_semantics="latest_available",
        data=SignalVetoListResponse(
            vetoes=tuple(SignalVetoResponse.model_validate(r) for r in rows)
        ),
    )


@router.delete(
    "/veto",
    response_model=APIResponse[DeleteReceipt],
    operation_id="portfolio_signals_delete_veto",
)
@inject
async def delete_signal_veto(
    signal_date: Annotated[date, Query(description="信号日期 (YYYY-MM-DD)")],
    instrument_id: Annotated[int, Query(gt=0)],
    signal_id: Annotated[str, Query(min_length=1, max_length=256)],
    strategy_id: Annotated[str, Query(min_length=1, max_length=128)],
    handler: Annotated[SignalVetoCommandHandler, FromComponent()],
    account_id: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
) -> APIResponse[DeleteReceipt]:
    """Delete one exact-scope signal veto (never wipes sibling strategies/accounts)."""
    await asyncio.to_thread(
        handler.delete,
        DeleteSignalVetoCommand(
            signal_date=signal_date,
            instrument_id=instrument_id,
            signal_id=signal_id,
            strategy_id=strategy_id,
            account_id=account_id,
        ),
    )
    return APIResponse(data=DeleteReceipt(deleted_id=f"{signal_id}:{instrument_id}"))
