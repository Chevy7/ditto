"""HTTP routes for signal execution plans, draft batches & batch simulation."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import date
from typing import Annotated

from dishka import FromComponent
from dishka.integrations.fastapi import inject
from ditto_application.exceptions import AppValidationError
from ditto_application.processes.portfolio.signal_plans import (
    BatchHoldingRequest as AppBatchHoldingRequest,
)
from ditto_application.processes.portfolio.signal_plans import (
    BatchSimulateAppRequest,
    BatchSimulateItemRequest,
    BookConfirmedLegCommand,
    ConfirmLegCommand,
    OrderCheckRequest,
    SaveOrderDraftBatchCommand,
    SignalBatchSimulationService,
    SignalExecutionPlanService,
    SignalPlanView,
    StopRemainingCommand,
    UndoLastBookedLegCommand,
    UpsertSignalPlanCommand,
    VetoPlanAudit,
    VetoPreviewAppRequest,
)
from ditto_kernel.query_clock import QueryClock, QueryPhase
from fastapi import APIRouter, Header, Path, Query, status

from ditto_apps.errors import NotFoundError
from ditto_apps.models.envelope import APIResponse, DeleteReceipt
from ditto_apps.models.signal_plans import (
    BatchHoldingRequest,
    BatchSignalItemRequest,
    BatchSimulateRequest,
    BatchSimulateResponse,
    BookSignalPlanLegRequest,
    BookSignalPlanLegResponse,
    ConfirmedPendingLegResponse,
    ConfirmSignalPlanLegRequest,
    OrderDraftBatchListResponse,
    OrderDraftBatchResponse,
    RestoredLegDraftResponse,
    SaveOrderDraftBatchRequest,
    SignalPlanDetailResponse,
    SignalPlanFillLegResponse,
    SignalPlanListResponse,
    SignalPlanProgressResponse,
    StopSignalPlanRemainingRequest,
    UndoLastSignalPlanLegRequest,
    UndoLastSignalPlanLegResponse,
    UnvetoSignalPlanRequest,
    UpsertSignalPlanRequest,
    VetoPreviewRequest,
    VetoPreviewResponse,
    VetoSignalPlanRequest,
    WithdrawSignalPlanConfirmRequest,
    WithdrawSignalPlanConfirmResponse,
)

router = APIRouter(prefix="/portfolio", tags=["portfolio"])


def _serialize_plan_view(view: SignalPlanView) -> SignalPlanDetailResponse:
    plan = view.plan
    return SignalPlanDetailResponse(
        plan_id=plan.plan_id,
        account_id=plan.account_id,
        signal_date=plan.signal_date,
        basis_close_date=plan.basis_close_date,
        earliest_executable_date=plan.earliest_executable_date,
        instrument_id=plan.instrument_id,
        side=plan.side,
        planned_shares=plan.planned_shares,
        plan_price=plan.plan_price,
        stop_price=plan.stop_price,
        target_price=plan.target_price,
        risk_1r=plan.risk_1r,
        plan_version=plan.plan_version,
        status=plan.status,
        confirmed_pending=(
            ConfirmedPendingLegResponse.model_validate(plan.confirmed_pending)
            if plan.confirmed_pending is not None
            else None
        ),
        legs=tuple(SignalPlanFillLegResponse.model_validate(leg) for leg in plan.legs),
        progress=SignalPlanProgressResponse.model_validate(view.progress),
        created_at=plan.created_at,
        updated_at=plan.updated_at,
        signal_id=plan.signal_id,
        strategy_id=plan.strategy_id,
        stopped_remaining_shares=plan.stopped_remaining_shares,
        stopped_remaining_reason=plan.stopped_remaining_reason,
        stopped_at=plan.stopped_at,
    )


def _to_item_request(item: BatchSignalItemRequest) -> BatchSimulateItemRequest:
    return BatchSimulateItemRequest(
        signal_id=item.signal_id,
        strategy_id=item.strategy_id,
        expected_stopped_shares=item.expected_stopped_shares,
        proposed_shares=item.proposed_shares,
        proposed_stop=item.proposed_stop,
        plan_id=item.plan_id,
        instrument_id=item.instrument_id,
        ticker=item.ticker,
        name=item.name,
        side=item.side,
        planned_shares=item.planned_shares,
        booked_shares=item.booked_shares,
        confirmed_pending_shares=item.confirmed_pending_shares,
        confirmed_pending_price=item.confirmed_pending_price,
        remaining_unconfirmed_shares=item.remaining_unconfirmed_shares,
        plan_price=item.plan_price,
        stop_price=item.stop_price,
        industry=item.industry,
        draft_leg_shares=item.draft_leg_shares,
        draft_leg_price=item.draft_leg_price,
        exclude_unconfirmed_remaining=item.exclude_unconfirmed_remaining,
        expected_plan_version=item.expected_plan_version,
    )


def _to_holdings(
    holdings: list[BatchHoldingRequest] | None,
) -> tuple[AppBatchHoldingRequest, ...] | None:
    if holdings is None:
        return None
    return tuple(
        AppBatchHoldingRequest(
            instrument_id=h.instrument_id,
            market_value=h.market_value,
            industry=h.industry,
        )
        for h in holdings
    )


@router.get(
    "/signal-plans",
    response_model=APIResponse[SignalPlanListResponse],
    operation_id="portfolio_list_signal_plans",
)
@inject
async def list_signal_plans(
    projection: Annotated[SignalBatchSimulationService, FromComponent()],
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    account_id: Annotated[str | None, Query(min_length=1)] = None,
    signal_date: Annotated[date | None, Query()] = None,
    instrument_id: Annotated[int | None, Query(gt=0)] = None,
    status_filter: Annotated[str | None, Query(alias="status", min_length=1)] = None,
    as_of_date: Annotated[date | None, Query()] = None,
    phase: Annotated[QueryPhase | None, Query()] = None,
) -> APIResponse[SignalPlanListResponse]:
    """List persisted signal execution plans with canonical progress labels."""
    revision = None
    day = signal_date.isoformat() if signal_date else None
    if as_of_date is not None or phase is not None:
        if not account_id or as_of_date is None or phase is None:
            raise AppValidationError(
                "计划快照须指定账户、日期与时相",
                error_code="SIGNAL_PLAN_CLOCK_REQUIRED",
            )
        views, revision = await asyncio.to_thread(
            projection.plans_at_clock,
            account_id=account_id,
            clock=QueryClock(as_of_date=as_of_date, phase=phase),
            signal_date=day,
            instrument_id=instrument_id,
            status=status_filter,
        )
    else:
        views = await asyncio.to_thread(
            service.list_plans,
            account_id=account_id,
            signal_date=day,
            instrument_id=instrument_id,
            status=status_filter,
        )
    return APIResponse(
        read_semantics="pit_asof" if revision is not None else "latest_available",
        data=SignalPlanListResponse(
            ledger_hash=revision, plans=tuple(_serialize_plan_view(v) for v in views)
        ),
    )


@router.post(
    "/signal-plans",
    response_model=APIResponse[SignalPlanDetailResponse],
    operation_id="portfolio_upsert_signal_plan",
)
@inject
async def upsert_signal_plan(
    body: UpsertSignalPlanRequest,
    service: Annotated[SignalExecutionPlanService, FromComponent()],
) -> APIResponse[SignalPlanDetailResponse]:
    """Create a signal execution plan or resize an unconfirmed plan."""
    view = await asyncio.to_thread(
        service.upsert_plan,
        UpsertSignalPlanCommand(
            plan_id=body.plan_id,
            account_id=body.account_id,
            signal_date=body.signal_date.isoformat(),
            basis_close_date=body.basis_close_date.isoformat(),
            earliest_executable_date=body.earliest_executable_date.isoformat(),
            instrument_id=body.instrument_id,
            side=body.side,
            planned_shares=body.planned_shares,
            plan_price=body.plan_price,
            stop_price=body.stop_price,
            target_price=body.target_price,
            risk_1r=body.risk_1r,
            status=body.status,
            signal_id=body.signal_id,
            strategy_id=body.strategy_id,
        ),
    )
    return APIResponse(data=_serialize_plan_view(view))


@router.post(
    "/signal-plans/{plan_id}/confirm",
    response_model=APIResponse[SignalPlanDetailResponse],
    operation_id="portfolio_confirm_signal_plan_leg",
)
@inject
async def confirm_signal_plan_leg(
    body: ConfirmSignalPlanLegRequest,
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    plan_id: Annotated[str, Path(min_length=1)],
) -> APIResponse[SignalPlanDetailResponse]:
    """Confirm one leg into ``confirmed_pending`` without touching the ledger."""
    view = await asyncio.to_thread(
        service.confirm_leg,
        ConfirmLegCommand(
            plan_id=plan_id,
            shares=body.shares,
            price=body.price,
            executed_at=body.executed_at,
            account_id=body.account_id,
            expected_plan_version=body.expected_plan_version,
        ),
    )
    return APIResponse(data=_serialize_plan_view(view))


@router.post(
    "/signal-plans/{plan_id}/withdraw-confirm",
    response_model=APIResponse[WithdrawSignalPlanConfirmResponse],
    operation_id="portfolio_withdraw_signal_plan_confirm",
)
@inject
async def withdraw_signal_plan_confirm(
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    plan_id: Annotated[str, Path(min_length=1)],
    body: WithdrawSignalPlanConfirmRequest,
) -> APIResponse[WithdrawSignalPlanConfirmResponse]:
    """Clear ``confirmed_pending`` only; performs zero Manual ledger writes."""
    result = await asyncio.to_thread(
        service.withdraw_confirmation,
        plan_id,
        account_id=body.account_id,
        expected_plan_version=body.expected_plan_version,
    )
    return APIResponse(
        data=WithdrawSignalPlanConfirmResponse(
            plan=_serialize_plan_view(
                SignalPlanView(plan=result.plan, progress=result.progress)
            ),
            cleared_shares=result.cleared_shares,
            cleared_price=result.cleared_price,
            cleared_executed_at=result.cleared_executed_at,
        )
    )


@router.post(
    "/signal-plans/{plan_id}/stop-remaining",
    response_model=APIResponse[SignalPlanDetailResponse],
    operation_id="portfolio_stop_signal_plan_remaining",
)
@inject
async def stop_signal_plan_remaining(
    body: StopSignalPlanRemainingRequest,
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    plan_id: Annotated[str, Path(min_length=1)],
) -> APIResponse[SignalPlanDetailResponse]:
    """Stop executing remaining unconfirmed shares without changing planned_shares."""
    view = await asyncio.to_thread(
        service.stop_remaining,
        StopRemainingCommand(
            plan_id=plan_id,
            reason=body.reason,
            account_id=body.account_id,
            expected_plan_version=body.expected_plan_version,
        ),
    )
    return APIResponse(data=_serialize_plan_view(view))


@router.post(
    "/signal-plans/{plan_id}/book",
    response_model=APIResponse[BookSignalPlanLegResponse],
    operation_id="portfolio_book_signal_plan_leg",
)
@inject
async def book_signal_plan_leg(
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    plan_id: Annotated[str, Path(min_length=1)],
    body: BookSignalPlanLegRequest | None = None,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ] = None,
) -> APIResponse[BookSignalPlanLegResponse]:
    """Book ``confirmed_pending`` to the Manual ledger and append a fill leg."""
    payload = body or BookSignalPlanLegRequest()
    result = await asyncio.to_thread(
        service.book_confirmed_leg,
        BookConfirmedLegCommand(
            plan_id=plan_id,
            actor=payload.actor,
            trade_date=(
                payload.trade_date.isoformat()
                if payload.trade_date is not None
                else None
            ),
            settlement_date=(
                payload.settlement_date.isoformat()
                if payload.settlement_date is not None
                else None
            ),
            fees=payload.fees,
            tax=payload.tax,
            note=payload.note,
            tags=tuple(payload.tags),
            signal_id=payload.signal_id,
            idempotency_key=idempotency_key,
            executed_at=payload.executed_at,
            account_id=payload.account_id,
            expected_plan_version=payload.expected_plan_version,
            external_reference=payload.external_reference,
        ),
    )
    return APIResponse(
        data=BookSignalPlanLegResponse(
            plan=_serialize_plan_view(
                SignalPlanView(plan=result.plan, progress=result.progress)
            ),
            booked_leg=SignalPlanFillLegResponse.model_validate(result.booked_leg),
        )
    )


@router.post(
    "/signal-plans/{plan_id}/undo-last-leg",
    response_model=APIResponse[UndoLastSignalPlanLegResponse],
    operation_id="portfolio_undo_last_signal_plan_leg",
)
@inject
async def undo_last_signal_plan_leg(
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    plan_id: Annotated[str, Path(min_length=1)],
    body: UndoLastSignalPlanLegRequest | None = None,
    idempotency_key: Annotated[
        str | None, Header(alias="Idempotency-Key", min_length=1, max_length=256)
    ] = None,
) -> APIResponse[UndoLastSignalPlanLegResponse]:
    """Append an immutable Manual ``REVERSAL`` event for the target booked leg."""
    payload = body or UndoLastSignalPlanLegRequest()
    result = await asyncio.to_thread(
        service.undo_last_booked_leg,
        UndoLastBookedLegCommand(
            plan_id=plan_id,
            actor=payload.actor,
            trade_date=(
                payload.trade_date.isoformat()
                if payload.trade_date is not None
                else None
            ),
            settlement_date=(
                payload.settlement_date.isoformat()
                if payload.settlement_date is not None
                else None
            ),
            note=payload.note,
            idempotency_key=idempotency_key,
            account_id=payload.account_id,
            expected_plan_version=payload.expected_plan_version,
            target_leg_id=payload.target_leg_id,
        ),
    )
    return APIResponse(
        data=UndoLastSignalPlanLegResponse(
            plan=_serialize_plan_view(
                SignalPlanView(plan=result.plan, progress=result.progress)
            ),
            reversed_leg=SignalPlanFillLegResponse.model_validate(result.reversed_leg),
            restored_draft=RestoredLegDraftResponse.model_validate(
                result.restored_draft
            ),
        )
    )


@router.post(
    "/signal-plans/{plan_id}/veto",
    response_model=APIResponse[SignalPlanDetailResponse],
    operation_id="portfolio_veto_signal_plan",
)
@inject
async def veto_signal_plan(
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    plan_id: Annotated[str, Path(min_length=1)],
    body: VetoSignalPlanRequest | None = None,
) -> APIResponse[SignalPlanDetailResponse]:
    """Veto an unconfirmed, unbooked execution plan (atomically records veto row)."""
    payload = body or VetoSignalPlanRequest()
    view = await asyncio.to_thread(
        service.veto_plan,
        plan_id,
        account_id=payload.account_id,
        expected_plan_version=payload.expected_plan_version,
        audit=VetoPlanAudit(
            signal_id=payload.signal_id,
            strategy_id=payload.strategy_id,
            signal_weight=payload.signal_weight,
            veto_reason_code=payload.veto_reason_code,
            veto_tags=tuple(payload.veto_tags),
            note=payload.note,
            ticker=payload.ticker,
        ),
    )
    return APIResponse(data=_serialize_plan_view(view))


@router.post(
    "/signal-plans/{plan_id}/unveto",
    response_model=APIResponse[SignalPlanDetailResponse],
    operation_id="portfolio_unveto_signal_plan",
)
@inject
async def unveto_signal_plan(
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    plan_id: Annotated[str, Path(min_length=1)],
    body: UnvetoSignalPlanRequest | None = None,
) -> APIResponse[SignalPlanDetailResponse]:
    """Restore a vetoed execution plan back to ``pending``."""
    payload = body or UnvetoSignalPlanRequest()
    view = await asyncio.to_thread(
        service.unveto_plan,
        plan_id,
        account_id=payload.account_id,
        expected_plan_version=payload.expected_plan_version,
    )
    return APIResponse(data=_serialize_plan_view(view))


@router.delete(
    "/signal-plans/{plan_id}",
    response_model=APIResponse[DeleteReceipt],
    operation_id="portfolio_delete_signal_plan",
)
@inject
async def delete_signal_plan(
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    plan_id: Annotated[str, Path(min_length=1)],
    account_id: Annotated[str | None, Query(min_length=1)] = None,
    expected_plan_version: Annotated[int | None, Query(ge=1)] = None,
) -> APIResponse[DeleteReceipt]:
    """Delete an unbooked signal execution plan (refuses plans with booked legs)."""
    deleted = await asyncio.to_thread(
        service.delete_plan,
        plan_id,
        account_id=account_id,
        expected_plan_version=expected_plan_version,
    )
    if not deleted:
        raise NotFoundError(f"Signal plan '{plan_id}' not found")
    return APIResponse(data=DeleteReceipt(deleted_id=plan_id))


@router.get(
    "/order-draft-batches",
    response_model=APIResponse[OrderDraftBatchListResponse],
    operation_id="portfolio_list_order_draft_batches",
)
@inject
async def list_order_draft_batches(
    service: Annotated[SignalExecutionPlanService, FromComponent()],
    account_id: Annotated[str | None, Query(min_length=1)] = None,
    signal_date: Annotated[date | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> APIResponse[OrderDraftBatchListResponse]:
    """List persisted non-ledger order draft batches newest first."""
    rows = await asyncio.to_thread(
        service.list_draft_batches,
        account_id=account_id,
        signal_date=signal_date.isoformat() if signal_date is not None else None,
        limit=limit,
    )
    return APIResponse(
        read_semantics="latest_available",
        data=OrderDraftBatchListResponse(
            batches=tuple(OrderDraftBatchResponse.model_validate(r) for r in rows)
        ),
    )


@router.post(
    "/order-draft-batches",
    response_model=APIResponse[OrderDraftBatchResponse],
    status_code=status.HTTP_201_CREATED,
    operation_id="portfolio_save_order_draft_batch",
)
@inject
async def save_order_draft_batch(
    body: SaveOrderDraftBatchRequest,
    service: Annotated[SignalExecutionPlanService, FromComponent()],
) -> APIResponse[OrderDraftBatchResponse]:
    """Persist one non-ledger order draft batch snapshot in ``workstation.sqlite``."""
    saved = await asyncio.to_thread(
        service.save_draft_batch,
        SaveOrderDraftBatchCommand(
            batch_id=body.batch_id,
            account_id=body.account_id,
            signal_date=body.signal_date.isoformat(),
            items=tuple(
                item.model_dump(mode="json", exclude_none=True) for item in body.items
            ),
            cash_summary=body.cash_summary.model_dump(mode="json", exclude_none=True),
        ),
    )
    return APIResponse(data=OrderDraftBatchResponse.model_validate(saved))


@router.post(
    "/signals/batch-simulate",
    response_model=APIResponse[BatchSimulateResponse],
    operation_id="portfolio_signals_batch_simulate",
)
@inject
async def batch_simulate_signals(
    body: BatchSimulateRequest,
    service: Annotated[SignalBatchSimulationService, FromComponent()],
) -> APIResponse[BatchSimulateResponse]:
    """Run batch what-if simulation with fixed confirmed legs & honest VaR."""
    result, generation, revision, order = await asyncio.to_thread(
        service.simulate_at_generation,
        BatchSimulateAppRequest(
            order_check=OrderCheckRequest(
                body.order_check.signal_date, body.order_check.fee_rate
            )
            if body.order_check is not None
            else None,
            items=tuple(_to_item_request(item) for item in body.items),
            account_id=body.account_id,
            as_of_date=body.as_of_date,
            phase=body.phase,
            starting_cash=body.starting_cash,
            total_equity=body.total_equity,
            holdings=_to_holdings(body.holdings),
            focus_plan_id=body.focus_plan_id,
            focus_instrument_id=body.focus_instrument_id,
            single_risk_1r_budget_pct=body.single_risk_1r_budget_rate,
            max_industry_weight=body.max_industry_weight,
            starting_cash_includes_booked=body.starting_cash_includes_booked,
            expected_ledger_hash=body.expected_ledger_hash,
        ),
        body.lake_generation_id,
    )
    return APIResponse(
        read_semantics="pit_asof" if body.as_of_date else "latest_available",
        data=BatchSimulateResponse.model_validate(
            {
                **asdict(result),
                "order_check": asdict(order) if order else None,
                "account_id": body.account_id,
                "ledger_hash": revision,
                "phase": body.phase,
                "as_of_date": body.as_of_date,
                "lake_generation_id": generation,
            }
        ),
    )


@router.post(
    "/signals/veto/preview",
    response_model=APIResponse[VetoPreviewResponse],
    operation_id="portfolio_signals_preview_veto",
)
@inject
async def veto_preview_signal(
    body: VetoPreviewRequest,
    service: Annotated[SignalBatchSimulationService, FromComponent()],
) -> APIResponse[VetoPreviewResponse]:
    """Preview veto cash, SW L1 industry, and conflict impact across 3 modes."""
    result = await asyncio.to_thread(
        service.preview_veto,
        VetoPreviewAppRequest(
            mode=body.mode,
            target=_to_item_request(body.target),
            batch_items=tuple(_to_item_request(item) for item in body.batch_items),
            account_id=body.account_id,
            as_of_date=body.as_of_date,
            phase=body.phase,
            starting_cash=body.starting_cash,
            total_equity=body.total_equity,
            holdings=_to_holdings(body.holdings),
            single_risk_1r_budget_pct=body.single_risk_1r_budget_rate,
            max_industry_weight=body.max_industry_weight,
        ),
    )
    return APIResponse(data=VetoPreviewResponse.model_validate(result))
