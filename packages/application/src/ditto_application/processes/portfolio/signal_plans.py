"""Application orchestration for multi-fill signal plans & batch simulation."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol
from uuid import uuid4

from ditto_data.lake.query_service import LakeQueryService
from ditto_data.state.control_store import (
    StateControlStore,
    WorkstationResearchStatePort,
    workstation_research_state_for_root,
)
from ditto_execution.contracts import (
    ConfirmedPendingLegRecord,
    OrderDraftBatchRecord,
    SignalExecutionPlanRecord,
    SignalExecutionPlanStorePort,
    SignalPlanFillLegRecord,
)
from ditto_execution.errors import SignalPlanConflictError
from ditto_portfolio.account_ledger import AccountEventJournalPort
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    is_consolidated_manual_account_id,
)
from ditto_portfolio.signal_execution_plan import (
    ConfirmedPendingLeg,
    CreateSignalPlanSpec,
    ResizeSignalPlanSpec,
    RestoredLegDraft,
    SignalExecutionPlan,
    SignalExecutionPlanError,
    SignalPlanFillLeg,
    SignalPlanProgress,
    SignalPlanSide,
    book_confirmed_pending_leg,
    compute_plan_progress,
    confirm_pending_leg,
    create_signal_execution_plan,
    resize_signal_execution_plan,
    undo_last_active_leg,
    unveto_signal_execution_plan,
    veto_signal_execution_plan,
    withdraw_pending_confirmation,
)
from ditto_risk.signal_batch_simulation import (
    BatchHoldingInput,
    BatchSignalItemInput,
    BatchSimulateInput,
    BatchSimulateResult,
    VetoPreviewInput,
    VetoPreviewMode,
    VetoPreviewResult,
    preview_signal_veto,
    simulate_signal_batch,
)

from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
    AppQueryError,
)
from ditto_application.lake_market_lookup import (
    load_close_prices_on,
    load_industry_map,
)

__all__ = [
    "BatchHoldingRequest",
    "BatchSimulateAppRequest",
    "BatchSimulateItemRequest",
    "BookConfirmedLegCommand",
    "BookConfirmedLegResult",
    "BookedTradeReceipt",
    "ConfirmLegCommand",
    "ManualBookTradeRequest",
    "ManualLedgerMutationPort",
    "ManualReverseTradeRequest",
    "ReversedTradeReceipt",
    "SaveOrderDraftBatchCommand",
    "SignalBatchSimulationService",
    "SignalExecutionPlanService",
    "SignalPlanView",
    "UndoLastBookedLegCommand",
    "UndoLastBookedLegResult",
    "UpsertSignalPlanCommand",
    "VetoPreviewAppRequest",
    "WithdrawConfirmationResult",
]

_CONFLICT_CODES: frozenset[str] = frozenset(
    {
        "CONFIRMATION_ISOLATION_VIOLATION",
        "CONFIRMED_PENDING_ALREADY_EXISTS",
        "NO_CONFIRMED_PENDING",
        "NO_ACTIVE_BOOKED_LEG",
        "PLAN_STATUS_CONFLICT",
        "PLAN_HAS_BOOKED_LEGS",
    }
)


@dataclass(frozen=True, slots=True)
class ManualBookTradeRequest:
    """Parameters to append one immutable BUY or SELL Manual ledger event."""

    account_id: str
    side: SignalPlanSide
    instrument_id: int
    shares: int
    price: Decimal
    executed_at: str
    trade_date: str
    settlement_date: str
    idempotency_key: str
    actor: str
    fees: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")
    note: str = ""
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None


@dataclass(frozen=True, slots=True)
class ManualReverseTradeRequest:
    """Parameters to append one immutable Manual ``REVERSAL`` ledger event."""

    account_id: str
    reverses_event_id: str
    trade_date: str | None
    settlement_date: str | None
    idempotency_key: str
    actor: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class BookedTradeReceipt:
    """Narrow receipt returned after appending one Manual trade event."""

    event_id: str
    status: Literal["created", "replayed"]


@dataclass(frozen=True, slots=True)
class ReversedTradeReceipt:
    """Narrow receipt returned after appending one Manual REVERSAL event."""

    event_id: str
    status: Literal["created", "replayed"]


class ManualLedgerMutationPort(Protocol):
    """Narrow application port delegating Manual trade & reversal writes."""

    def book_trade(self, request: ManualBookTradeRequest) -> BookedTradeReceipt:
        """Append one immutable BUY or SELL Manual ledger event."""
        ...

    def reverse_trade(self, request: ManualReverseTradeRequest) -> ReversedTradeReceipt:
        """Append one immutable AccountEventType.REVERSAL Manual ledger event."""
        ...


@dataclass(frozen=True, slots=True)
class UpsertSignalPlanCommand:
    """Create or resize a signal execution plan."""

    account_id: str
    signal_date: str
    basis_close_date: str
    earliest_executable_date: str
    instrument_id: int
    side: SignalPlanSide
    planned_shares: int
    plan_price: Decimal
    plan_id: str | None = None
    stop_price: Decimal | None = None
    target_price: Decimal | None = None
    risk_1r: Decimal | None = None
    status: Literal["pending", "blocked"] = "pending"


@dataclass(frozen=True, slots=True)
class ConfirmLegCommand:
    """Confirm one executed leg into ``confirmed_pending`` (zero ledger writes)."""

    plan_id: str
    shares: int
    price: Decimal
    executed_at: str


@dataclass(frozen=True, slots=True)
class BookConfirmedLegCommand:
    """Book the current ``confirmed_pending`` leg into the Manual ledger."""

    plan_id: str
    actor: str = "trader"
    trade_date: str | None = None
    settlement_date: str | None = None
    fees: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")
    note: str = ""
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    idempotency_key: str | None = None
    executed_at: str | None = None


@dataclass(frozen=True, slots=True)
class UndoLastBookedLegCommand:
    """Reverse the last active booked leg via immutable Manual ``REVERSAL`` event."""

    plan_id: str
    actor: str = "trader"
    trade_date: str | None = None
    settlement_date: str | None = None
    note: str = ""
    idempotency_key: str | None = None


@dataclass(frozen=True, slots=True)
class SaveOrderDraftBatchCommand:
    """Persist one non-ledger batch draft receipt."""

    account_id: str
    signal_date: str
    items: tuple[dict[str, object], ...]
    cash_summary: dict[str, object]
    batch_id: str | None = None


@dataclass(frozen=True, slots=True)
class SignalPlanView:
    """Domain plan paired with computed canonical share progress summary."""

    plan: SignalExecutionPlan
    progress: SignalPlanProgress


@dataclass(frozen=True, slots=True)
class WithdrawConfirmationResult:
    """Outcome of withdrawing ``confirmed_pending`` (zero ledger writes)."""

    plan: SignalExecutionPlan
    progress: SignalPlanProgress
    cleared_shares: int
    cleared_price: Decimal
    cleared_executed_at: str


@dataclass(frozen=True, slots=True)
class BookConfirmedLegResult:
    """Outcome of booking ``confirmed_pending`` into the Manual ledger."""

    plan: SignalExecutionPlan
    progress: SignalPlanProgress
    booked_leg: SignalPlanFillLeg


@dataclass(frozen=True, slots=True)
class UndoLastBookedLegResult:
    """Outcome of reversing the last active booked leg & restoring its draft."""

    plan: SignalExecutionPlan
    progress: SignalPlanProgress
    reversed_leg: SignalPlanFillLeg
    restored_draft: RestoredLegDraft


def _record_to_domain(record: SignalExecutionPlanRecord) -> SignalExecutionPlan:
    pending = (
        ConfirmedPendingLeg(
            shares=record.confirmed_pending.shares,
            price=record.confirmed_pending.price,
            executed_at=record.confirmed_pending.executed_at,
            confirmed_at=record.confirmed_pending.confirmed_at,
        )
        if record.confirmed_pending is not None
        else None
    )
    legs = tuple(
        SignalPlanFillLeg(
            leg_id=leg.leg_id,
            plan_id=leg.plan_id,
            leg_seq=leg.leg_seq,
            manual_entry_id=leg.manual_entry_id,
            shares=leg.shares,
            price=leg.price,
            executed_at=leg.executed_at,
            status=leg.status,
            reversal_entry_id=leg.reversal_entry_id,
            created_at=leg.created_at,
        )
        for leg in record.legs
    )
    return SignalExecutionPlan(
        plan_id=record.plan_id,
        account_id=record.account_id,
        signal_date=record.signal_date,
        basis_close_date=record.basis_close_date,
        earliest_executable_date=record.earliest_executable_date,
        instrument_id=record.instrument_id,
        side=record.side,
        planned_shares=record.planned_shares,
        plan_price=record.plan_price,
        stop_price=record.stop_price,
        target_price=record.target_price,
        risk_1r=record.risk_1r,
        plan_version=record.plan_version,
        status=record.status,
        confirmed_pending=pending,
        legs=legs,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _domain_to_record(plan: SignalExecutionPlan) -> SignalExecutionPlanRecord:
    pending = (
        ConfirmedPendingLegRecord(
            shares=plan.confirmed_pending.shares,
            price=plan.confirmed_pending.price,
            executed_at=plan.confirmed_pending.executed_at,
            confirmed_at=plan.confirmed_pending.confirmed_at,
        )
        if plan.confirmed_pending is not None
        else None
    )
    legs = tuple(
        SignalPlanFillLegRecord(
            leg_id=leg.leg_id,
            plan_id=leg.plan_id,
            leg_seq=leg.leg_seq,
            manual_entry_id=leg.manual_entry_id,
            shares=leg.shares,
            price=leg.price,
            executed_at=leg.executed_at,
            status=leg.status,
            reversal_entry_id=leg.reversal_entry_id,
            created_at=leg.created_at,
        )
        for leg in plan.legs
    )
    return SignalExecutionPlanRecord(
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
        confirmed_pending=pending,
        legs=legs,
        created_at=plan.created_at,
        updated_at=plan.updated_at,
    )


def _raise_plan_error(exc: SignalExecutionPlanError) -> None:
    code = str(exc.details.get("code", "SIGNAL_PLAN_INVALID"))
    if code in _CONFLICT_CODES:
        raise AppConflictError(str(exc), code=code) from exc
    raise AppCommandError(str(exc), code=code) from exc


def _reject_consolidated_account(account_id: str) -> None:
    if is_consolidated_manual_account_id(account_id):
        raise AppCommandError(
            "ALL_MANUAL is a virtual consolidated read-only view and cannot be mutated",
            details={
                "code": "CONSOLIDATED_ACCOUNT_READ_ONLY",
                "account_id": account_id,
            },
        )


class SignalExecutionPlanService:
    """Application orchestrator for multi-fill execution plans & draft batches."""

    def __init__(
        self,
        *,
        store: SignalExecutionPlanStorePort,
        manual_ledger: ManualLedgerMutationPort,
        clock: Callable[[], datetime],
        control_store: StateControlStore | None = None,
        workstation_state: WorkstationResearchStatePort | None = None,
    ) -> None:
        self._store = store
        self._manual_ledger = manual_ledger
        self._clock = clock
        self._control_store = control_store
        self._workstation_state: WorkstationResearchStatePort | None = (
            workstation_state
            if workstation_state is not None
            else workstation_research_state_for_root(control_store.state_root)
            if control_store is not None
            else None
        )

    def _load_plan(self, plan_id: str) -> SignalExecutionPlan:
        rec = self._store.get_plan(plan_id)
        if rec is None:
            raise AppNotFoundError(
                f"signal execution plan not found: {plan_id}",
                code="SIGNAL_PLAN_NOT_FOUND",
            )
        return _record_to_domain(rec)

    def _atomic_tx(self) -> AbstractContextManager[None]:
        atomic_fn = getattr(self._store, "atomic", None)
        if callable(atomic_fn):
            ctx = atomic_fn()
            if isinstance(ctx, AbstractContextManager):
                return ctx
        return nullcontext()

    def _save_and_view(
        self,
        plan: SignalExecutionPlan,
        *,
        expected_version: int,
    ) -> SignalPlanView:
        try:
            self._store.save_plan(
                _domain_to_record(plan),
                expected_version=expected_version,
            )
        except SignalPlanConflictError as exc:
            raise AppConflictError(
                str(exc),
                code="SIGNAL_PLAN_VERSION_CONFLICT",
            ) from exc
        return SignalPlanView(plan=plan, progress=compute_plan_progress(plan))

    def get_plan(self, plan_id: str) -> SignalPlanView:
        """Return one execution plan with computed progress summary."""
        plan = self._load_plan(plan_id)
        return SignalPlanView(plan=plan, progress=compute_plan_progress(plan))

    def list_plans(
        self,
        *,
        account_id: str | None = None,
        signal_date: str | None = None,
        instrument_id: int | None = None,
        status: str | None = None,
    ) -> tuple[SignalPlanView, ...]:
        """List execution plans paired with canonical progress summaries."""
        records = self._store.list_plans(
            account_id=account_id,
            signal_date=signal_date,
            instrument_id=instrument_id,
            status=status,
        )
        views: list[SignalPlanView] = []
        for rec in records:
            plan = _record_to_domain(rec)
            views.append(
                SignalPlanView(plan=plan, progress=compute_plan_progress(plan))
            )
        return tuple(views)

    def upsert_plan(self, command: UpsertSignalPlanCommand) -> SignalPlanView:
        """Create a new plan or resize an unconfirmed existing plan."""
        _reject_consolidated_account(command.account_id)
        now = self._clock()
        resolved_id = (
            command.plan_id.strip()
            if command.plan_id is not None and command.plan_id.strip()
            else f"plan-{uuid4().hex[:16]}"
        )
        existing_rec = self._store.get_plan(resolved_id)
        try:
            if existing_rec is None:
                plan = create_signal_execution_plan(
                    CreateSignalPlanSpec(
                        plan_id=resolved_id,
                        account_id=command.account_id,
                        signal_date=command.signal_date,
                        basis_close_date=command.basis_close_date,
                        earliest_executable_date=command.earliest_executable_date,
                        instrument_id=command.instrument_id,
                        side=command.side,
                        planned_shares=command.planned_shares,
                        plan_price=command.plan_price,
                        stop_price=command.stop_price,
                        target_price=command.target_price,
                        risk_1r=command.risk_1r,
                        status=command.status,
                    ),
                    now=now,
                )
                return self._save_and_view(plan, expected_version=0)

            existing = _record_to_domain(existing_rec)
            _reject_consolidated_account(existing.account_id)
            if (
                existing.account_id != command.account_id
                or existing.instrument_id != command.instrument_id
                or existing.side != command.side
                or existing.signal_date != command.signal_date
            ):
                raise AppConflictError(
                    f"immutable plan identity mismatch for {resolved_id}",
                    code="SIGNAL_PLAN_IDENTITY_CONFLICT",
                )
            updated = resize_signal_execution_plan(
                existing,
                ResizeSignalPlanSpec(
                    planned_shares=command.planned_shares,
                    plan_price=command.plan_price,
                    stop_price=command.stop_price,
                    target_price=command.target_price,
                    risk_1r=command.risk_1r,
                ),
                updated_at=now,
            )
            return self._save_and_view(updated, expected_version=existing.plan_version)
        except SignalExecutionPlanError as exc:
            _raise_plan_error(exc)
            raise  # unreachable

    def confirm_leg(self, command: ConfirmLegCommand) -> SignalPlanView:
        """Confirm one leg into ``confirmed_pending`` without ledger writes."""
        plan = self._load_plan(command.plan_id)
        _reject_consolidated_account(plan.account_id)
        try:
            updated = confirm_pending_leg(
                plan,
                shares=command.shares,
                price=command.price,
                executed_at=command.executed_at,
                confirmed_at=self._clock(),
            )
        except SignalExecutionPlanError as exc:
            _raise_plan_error(exc)
            raise
        return self._save_and_view(updated, expected_version=plan.plan_version)

    def withdraw_confirmation(self, plan_id: str) -> WithdrawConfirmationResult:
        """Clear ``confirmed_pending`` ONLY; zero Manual ledger mutations."""
        plan = self._load_plan(plan_id)
        _reject_consolidated_account(plan.account_id)
        try:
            updated, cleared = withdraw_pending_confirmation(
                plan,
                updated_at=self._clock(),
            )
        except SignalExecutionPlanError as exc:
            _raise_plan_error(exc)
            raise
        view = self._save_and_view(updated, expected_version=plan.plan_version)
        return WithdrawConfirmationResult(
            plan=view.plan,
            progress=view.progress,
            cleared_shares=cleared.shares,
            cleared_price=cleared.price,
            cleared_executed_at=cleared.executed_at,
        )

    def book_confirmed_leg(
        self, command: BookConfirmedLegCommand
    ) -> BookConfirmedLegResult:
        """Book ``confirmed_pending`` to Manual ledger and append an active leg."""
        plan = self._load_plan(command.plan_id)
        _reject_consolidated_account(plan.account_id)
        if plan.confirmed_pending is None:
            raise AppConflictError(
                "no confirmed_pending leg exists to book",
                code="NO_CONFIRMED_PENDING",
            )
        pending = plan.confirmed_pending
        if command.executed_at is not None and command.executed_at.strip():
            edited_ts = command.executed_at.strip()
            try:
                pending = ConfirmedPendingLeg(
                    shares=pending.shares,
                    price=pending.price,
                    executed_at=edited_ts,
                    confirmed_at=pending.confirmed_at,
                )
            except SignalExecutionPlanError as exc:
                _raise_plan_error(exc)
                raise
            plan = replace(plan, confirmed_pending=pending)
        next_seq = max((leg.leg_seq for leg in plan.legs), default=0) + 1
        leg_id = f"{plan.plan_id}:leg:{next_seq}"
        idem_key = (
            command.idempotency_key.strip()
            if command.idempotency_key is not None and command.idempotency_key.strip()
            else f"signal-plan:{plan.plan_id}:leg:{next_seq}:book"
        )
        trade_day = command.trade_date or plan.earliest_executable_date
        settle_day = command.settlement_date or trade_day

        with self._atomic_tx():
            receipt = self._manual_ledger.book_trade(
                ManualBookTradeRequest(
                    account_id=plan.account_id,
                    side=plan.side,
                    instrument_id=plan.instrument_id,
                    shares=pending.shares,
                    price=pending.price,
                    executed_at=pending.executed_at,
                    trade_date=trade_day,
                    settlement_date=settle_day,
                    idempotency_key=idem_key,
                    actor=command.actor,
                    fees=command.fees,
                    tax=command.tax,
                    note=command.note,
                    planned_entry=plan.plan_price,
                    planned_stop=plan.stop_price,
                    planned_target=plan.target_price,
                    risk_1r=plan.risk_1r,
                    tags=command.tags,
                    signal_id=command.signal_id or plan.plan_id,
                )
            )

            try:
                updated, booked_leg = book_confirmed_pending_leg(
                    plan,
                    leg_id=leg_id,
                    manual_entry_id=receipt.event_id,
                    booked_at=self._clock(),
                )
            except SignalExecutionPlanError as exc:
                _raise_plan_error(exc)
                raise

            view = self._save_and_view(updated, expected_version=plan.plan_version)
        return BookConfirmedLegResult(
            plan=view.plan,
            progress=view.progress,
            booked_leg=booked_leg,
        )

    def undo_last_booked_leg(
        self, command: UndoLastBookedLegCommand
    ) -> UndoLastBookedLegResult:
        """
        Reverse the last active booked leg via immutable Manual ``REVERSAL`` event.

        Refused when ``confirmed_pending`` is non-None (confirmation isolation).
        """
        plan = self._load_plan(command.plan_id)
        _reject_consolidated_account(plan.account_id)
        if plan.confirmed_pending is not None:
            raise AppConflictError(
                "cannot undo last booked leg while confirmed_pending awaits booking",
                code="CONFIRMATION_ISOLATION_VIOLATION",
            )
        active_legs = [leg for leg in plan.legs if leg.status == "active"]
        if not active_legs:
            raise AppConflictError(
                "no active booked leg exists to undo",
                code="NO_ACTIVE_BOOKED_LEG",
            )
        target_leg = active_legs[-1]
        idem_key = (
            command.idempotency_key.strip()
            if command.idempotency_key is not None and command.idempotency_key.strip()
            else f"signal-plan:{plan.plan_id}:leg:{target_leg.leg_seq}:reverse"
        )
        with self._atomic_tx():
            rev_receipt = self._manual_ledger.reverse_trade(
                ManualReverseTradeRequest(
                    account_id=plan.account_id,
                    reverses_event_id=target_leg.manual_entry_id,
                    trade_date=command.trade_date,
                    settlement_date=command.settlement_date,
                    idempotency_key=idem_key,
                    actor=command.actor,
                    note=command.note or f"undo signal plan leg {target_leg.leg_seq}",
                )
            )
            try:
                updated, reversed_leg, restored = undo_last_active_leg(
                    plan,
                    reversal_entry_id=rev_receipt.event_id,
                    updated_at=self._clock(),
                )
            except SignalExecutionPlanError as exc:
                _raise_plan_error(exc)
                raise

            view = self._save_and_view(updated, expected_version=plan.plan_version)
        return UndoLastBookedLegResult(
            plan=view.plan,
            progress=view.progress,
            reversed_leg=reversed_leg,
            restored_draft=restored,
        )

    def veto_plan(self, plan_id: str) -> SignalPlanView:
        """Whole-plan veto (blocked if confirmed_pending or booked legs exist)."""
        plan = self._load_plan(plan_id)
        _reject_consolidated_account(plan.account_id)
        try:
            updated = veto_signal_execution_plan(plan, updated_at=self._clock())
        except SignalExecutionPlanError as exc:
            _raise_plan_error(exc)
            raise
        return self._save_and_view(updated, expected_version=plan.plan_version)

    def unveto_plan(self, plan_id: str) -> SignalPlanView:
        """Restore a vetoed plan to ``pending`` and clear matching signal vetoes."""
        plan = self._load_plan(plan_id)
        _reject_consolidated_account(plan.account_id)
        try:
            updated = unveto_signal_execution_plan(plan, updated_at=self._clock())
        except SignalExecutionPlanError as exc:
            _raise_plan_error(exc)
            raise
        view = self._save_and_view(updated, expected_version=plan.plan_version)
        if self._workstation_state is not None:
            self._workstation_state.delete_signal_vetoes(
                signal_date=date.fromisoformat(plan.signal_date),
                instrument_id=plan.instrument_id,
                account_id=plan.account_id,
            )
        return view

    def delete_plan(self, plan_id: str) -> bool:
        """Delete an unbooked signal execution plan; refuse plans with booked legs."""
        plan = self._load_plan(plan_id)
        _reject_consolidated_account(plan.account_id)
        if plan.legs:
            raise AppConflictError(
                f"cannot delete signal plan {plan_id} with booked fill legs",
                code="PLAN_HAS_BOOKED_LEGS",
            )
        deleter = getattr(self._store, "delete_plan", None)
        if not callable(deleter):
            raise AppCommandError(
                "configured signal plan store does not support plan deletion"
            )
        try:
            deleted = bool(deleter(plan_id))
        except SignalPlanConflictError as exc:
            raise AppConflictError(str(exc), code="PLAN_HAS_BOOKED_LEGS") from exc
        if not deleted:
            raise AppNotFoundError(f"signal execution plan not found: {plan_id}")
        return True

    def list_draft_batches(
        self,
        *,
        account_id: str | None = None,
        signal_date: str | None = None,
        limit: int = 50,
    ) -> tuple[OrderDraftBatchRecord, ...]:
        """List saved non-ledger order draft batches newest first."""
        return self._store.list_draft_batches(
            account_id=account_id,
            signal_date=signal_date,
            limit=limit,
        )

    def save_draft_batch(
        self, command: SaveOrderDraftBatchCommand
    ) -> OrderDraftBatchRecord:
        """Persist a non-ledger order draft batch snapshot."""
        _reject_consolidated_account(command.account_id)
        now = self._clock()
        account_id = command.account_id.strip()
        if not account_id:
            raise AppCommandError(
                "account_id must be non-empty", code="DRAFT_BATCH_INVALID"
            )
        try:
            normalized_date = date.fromisoformat(
                command.signal_date.strip()
            ).isoformat()
        except ValueError as exc:
            raise AppCommandError(
                "signal_date must be YYYY-MM-DD", code="DRAFT_BATCH_INVALID"
            ) from exc
        batch_id = (
            command.batch_id.strip()
            if command.batch_id is not None and command.batch_id.strip()
            else f"draft-batch-{uuid4().hex[:16]}"
        )
        existing = self._store.get_draft_batch(batch_id)
        record = OrderDraftBatchRecord(
            batch_id=batch_id,
            account_id=account_id,
            signal_date=normalized_date,
            items=command.items,
            cash_summary=dict(command.cash_summary),
            created_at=existing.created_at if existing is not None else now,
            updated_at=now,
        )
        return self._store.save_draft_batch(record)


@dataclass(frozen=True, slots=True)
class BatchHoldingRequest:
    """Application-plane holding market value & SW L1 industry input."""

    instrument_id: int
    market_value: float
    industry: str = "Unclassified"


@dataclass(frozen=True, slots=True)
class BatchSimulateItemRequest:
    """One simulation item referencing a persisted ``plan_id`` or custom draft."""

    plan_id: str | None = None
    instrument_id: int | None = None
    ts_code: str = ""
    name: str = ""
    side: SignalPlanSide | None = None
    planned_shares: int | None = None
    booked_shares: int | None = None
    confirmed_pending_shares: int | None = None
    confirmed_pending_price: float | None = None
    remaining_unconfirmed_shares: int | None = None
    plan_price: float | None = None
    stop_price: float | None = None
    industry: str | None = None
    draft_leg_shares: int | None = None
    draft_leg_price: float | None = None


@dataclass(frozen=True, slots=True)
class BatchSimulateAppRequest:
    """Application request for deterministic batch what-if simulation."""

    items: tuple[BatchSimulateItemRequest, ...]
    account_id: str | None = None
    as_of_date: date | None = None
    starting_cash: float | None = None
    total_equity: float | None = None
    holdings: tuple[BatchHoldingRequest, ...] | None = None
    focus_plan_id: str | None = None
    focus_instrument_id: int | None = None
    single_risk_1r_budget_pct: float = 0.01
    max_industry_weight: float = 0.30
    starting_cash_includes_booked: bool | None = None


@dataclass(frozen=True, slots=True)
class VetoPreviewAppRequest:
    """Application request for 3-mode veto impact preview."""

    mode: VetoPreviewMode
    target: BatchSimulateItemRequest
    batch_items: tuple[BatchSimulateItemRequest, ...] = ()
    account_id: str | None = None
    as_of_date: date | None = None
    starting_cash: float | None = None
    total_equity: float | None = None
    holdings: tuple[BatchHoldingRequest, ...] | None = None
    single_risk_1r_budget_pct: float = 0.01
    max_industry_weight: float = 0.30


class SignalBatchSimulationService:
    """Hydrate holdings/plans and run deterministic batch & veto simulation."""

    def __init__(
        self,
        *,
        plan_store: SignalExecutionPlanStorePort,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        control_store: StateControlStore,
    ) -> None:
        self._plan_store = plan_store
        self._journal = account_journal
        self._lake_query = lake_query
        self._control_store = control_store
        self._rebuilder = AccountLedgerRebuilder()

    def _hydrate_account_snapshot(
        self,
        *,
        account_id: str,
        as_of_date: date | None,
        ind_map: dict[int, str],
    ) -> tuple[float, float, tuple[BatchHoldingInput, ...]]:
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(
                f"account not found: {account_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        events = self._journal.list_events(account_id)
        if not events:
            return 0.0, 0.0, ()
        effective_as_of = (
            as_of_date.isoformat()
            if as_of_date is not None
            else max(evt.trade_date for evt in events)
        )
        val_prices = (
            load_close_prices_on(self._lake_query, as_of_date)
            if as_of_date is not None
            else {}
        )
        snap = self._rebuilder.rebuild(
            account=account,
            events=events,
            as_of=effective_as_of,
            valuation_prices=val_prices,
        )
        snap_holdings = tuple(
            BatchHoldingInput(
                instrument_id=int(pos.instrument_id),
                market_value=float(pos.market_value),
                industry=ind_map.get(int(pos.instrument_id), "Unclassified"),
            )
            for pos in snap.positions
        )
        return float(snap.cash.available), float(snap.total_value), snap_holdings

    def _resolve_portfolio_base(
        self,
        *,
        account_id: str | None,
        as_of_date: date | None,
        starting_cash: float | None,
        total_equity: float | None,
        holdings: tuple[BatchHoldingRequest, ...] | None,
    ) -> tuple[float, float, tuple[BatchHoldingInput, ...], dict[int, str]]:
        ind_map = (
            load_industry_map(self._lake_query, as_of_date)
            if as_of_date is not None
            else {}
        )
        resolved_cash = starting_cash
        resolved_equity = total_equity
        resolved_holdings: tuple[BatchHoldingInput, ...] | None = (
            tuple(
                BatchHoldingInput(
                    instrument_id=h.instrument_id,
                    market_value=h.market_value,
                    industry=h.industry,
                )
                for h in holdings
            )
            if holdings is not None
            else None
        )

        if account_id is not None and (
            resolved_cash is None
            or resolved_equity is None
            or resolved_holdings is None
        ):
            snap_cash, snap_equity, snap_holdings = self._hydrate_account_snapshot(
                account_id=account_id,
                as_of_date=as_of_date,
                ind_map=ind_map,
            )
            resolved_cash = snap_cash if resolved_cash is None else resolved_cash
            resolved_equity = (
                snap_equity if resolved_equity is None else resolved_equity
            )
            resolved_holdings = (
                snap_holdings if resolved_holdings is None else resolved_holdings
            )

        if resolved_cash is None:
            raise AppQueryError(
                "starting_cash or account_id is required",
                code="BATCH_SIMULATE_INVALID",
            )
        final_holdings = () if resolved_holdings is None else resolved_holdings
        final_equity = (
            resolved_equity
            if resolved_equity is not None
            else resolved_cash + sum(h.market_value for h in final_holdings)
        )
        if final_equity <= 0.0:
            raise AppQueryError(
                "total_equity must be positive",
                code="BATCH_SIMULATE_INVALID",
            )
        return resolved_cash, final_equity, final_holdings, ind_map

    def _hydrate_item(
        self,
        item: BatchSimulateItemRequest,
        *,
        ind_map: dict[int, str],
        inst_meta: dict[int, tuple[str, str]],
    ) -> BatchSignalItemInput:
        if item.plan_id is not None:
            rec = self._plan_store.get_plan(item.plan_id)
            if rec is not None:
                plan = _record_to_domain(rec)
                progress = compute_plan_progress(plan)
                ts_code, name = inst_meta.get(plan.instrument_id, ("", ""))
                confirmed_px = (
                    float(plan.confirmed_pending.price)
                    if plan.confirmed_pending is not None
                    else None
                )
                return BatchSignalItemInput(
                    plan_id=plan.plan_id,
                    instrument_id=plan.instrument_id,
                    ts_code=item.ts_code or ts_code,
                    name=item.name or name,
                    side=plan.side,
                    planned_shares=plan.planned_shares,
                    booked_shares=progress.booked_shares,
                    confirmed_pending_shares=progress.confirmed_pending_shares,
                    confirmed_pending_price=confirmed_px,
                    remaining_unconfirmed_shares=progress.remaining_shares,
                    plan_price=(
                        item.plan_price
                        if item.plan_price is not None
                        else float(plan.plan_price)
                    ),
                    stop_price=(
                        item.stop_price
                        if item.stop_price is not None
                        else (
                            float(plan.stop_price)
                            if plan.stop_price is not None
                            else None
                        )
                    ),
                    industry=(
                        item.industry
                        if item.industry is not None
                        else ind_map.get(plan.instrument_id, "Unclassified")
                    ),
                    draft_leg_shares=item.draft_leg_shares,
                    draft_leg_price=item.draft_leg_price,
                )

        if (
            item.instrument_id is None
            or item.side is None
            or item.planned_shares is None
            or item.plan_price is None
        ):
            raise AppQueryError(
                "non-persisted item requires instrument_id, side, "
                "planned_shares, and plan_price",
                code="BATCH_SIMULATE_INVALID",
            )
        booked = item.booked_shares or 0
        confirmed = item.confirmed_pending_shares or 0
        remaining = (
            item.remaining_unconfirmed_shares
            if item.remaining_unconfirmed_shares is not None
            else item.planned_shares - booked - confirmed
        )
        ts_code, name = inst_meta.get(item.instrument_id, ("", ""))
        return BatchSignalItemInput(
            plan_id=item.plan_id,
            instrument_id=item.instrument_id,
            ts_code=item.ts_code or ts_code,
            name=item.name or name,
            side=item.side,
            planned_shares=item.planned_shares,
            booked_shares=booked,
            confirmed_pending_shares=confirmed,
            confirmed_pending_price=item.confirmed_pending_price,
            remaining_unconfirmed_shares=remaining,
            plan_price=item.plan_price,
            stop_price=item.stop_price,
            industry=(
                item.industry
                if item.industry is not None
                else ind_map.get(item.instrument_id, "Unclassified")
            ),
            draft_leg_shares=item.draft_leg_shares,
            draft_leg_price=item.draft_leg_price,
        )

    def _instrument_meta_map(self) -> dict[int, tuple[str, str]]:
        return {
            row.instrument_id: (row.ts_code, row.name)
            for row in self._control_store.list_instruments()
        }

    def simulate(self, request: BatchSimulateAppRequest) -> BatchSimulateResult:
        """Run deterministic batch cash, leave-one-out, 1R, and SW L1 simulation."""
        cash, equity, holdings, ind_map = self._resolve_portfolio_base(
            account_id=request.account_id,
            as_of_date=request.as_of_date,
            starting_cash=request.starting_cash,
            total_equity=request.total_equity,
            holdings=request.holdings,
        )
        inst_meta = self._instrument_meta_map()
        hydrated_items = tuple(
            self._hydrate_item(item, ind_map=ind_map, inst_meta=inst_meta)
            for item in request.items
        )
        try:
            return simulate_signal_batch(
                BatchSimulateInput(
                    starting_cash=cash,
                    total_equity=equity,
                    holdings=holdings,
                    items=hydrated_items,
                    focus_plan_id=request.focus_plan_id,
                    focus_instrument_id=request.focus_instrument_id,
                    single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
                    max_industry_weight=request.max_industry_weight,
                    starting_cash_includes_booked=request.starting_cash_includes_booked,
                )
            )
        except ValueError as exc:
            raise AppQueryError(str(exc), code="BATCH_SIMULATE_INVALID") from exc

    def preview_veto(self, request: VetoPreviewAppRequest) -> VetoPreviewResult:
        """Preview veto impact in single_view, in_batch, or not_in_batch mode."""
        cash, equity, holdings, ind_map = self._resolve_portfolio_base(
            account_id=request.account_id,
            as_of_date=request.as_of_date,
            starting_cash=request.starting_cash,
            total_equity=request.total_equity,
            holdings=request.holdings,
        )
        inst_meta = self._instrument_meta_map()
        hydrated_target = self._hydrate_item(
            request.target, ind_map=ind_map, inst_meta=inst_meta
        )
        hydrated_batch = tuple(
            self._hydrate_item(item, ind_map=ind_map, inst_meta=inst_meta)
            for item in request.batch_items
        )
        try:
            return preview_signal_veto(
                VetoPreviewInput(
                    mode=request.mode,
                    target=hydrated_target,
                    starting_cash=cash,
                    total_equity=equity,
                    holdings=holdings,
                    batch_items=hydrated_batch,
                    single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
                    max_industry_weight=request.max_industry_weight,
                )
            )
        except ValueError as exc:
            raise AppQueryError(str(exc), code="VETO_PREVIEW_INVALID") from exc
