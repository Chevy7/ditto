"""Application orchestration for multi-fill signal plans & batch simulation."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Protocol
from uuid import uuid4

from ditto_data.lake.query_service import LakeQueryService
from ditto_data.services.lake_market_lookup import (
    load_close_prices_on,
    load_industry_map,
)
from ditto_execution.contracts import (
    ConfirmedPendingLegRecord,
    OrderDraftBatchRecord,
    SignalExecutionPlanRecord,
    SignalExecutionPlanStorePort,
    SignalPlanFillLegRecord,
)
from ditto_execution.errors import SignalPlanConflictError
from ditto_execution.signal_vetoes import SignalVetoInput, SignalVetoStorePort
from ditto_kernel.query_clock import PRE_OPEN, QueryClock
from ditto_kernel.reference import ReferenceReaderPort
from ditto_portfolio.account_ledger import AccountEvent, AccountEventJournalPort
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    is_consolidated_manual_account_id,
    resolve_control_state,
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
    stop_plan_remaining,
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

from ditto_application.contracts.lake_generation import require_lake_generation
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
    AppQueryError,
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
    "StopRemainingCommand",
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
        "FILL_LEG_ALREADY_REVERSED",
        "NON_TAIL_LEG_REVERSAL",
        "SIGNAL_PLAN_VERSION_CONFLICT",
        "SIGNAL_PLAN_ACCOUNT_MISMATCH",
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
    external_reference: str | None = None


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

    def find_event_by_key(
        self, account_id: str, idempotency_key: str
    ) -> AccountEvent | None:
        """Return an existing committed event for ``(account_id, idempotency_key)``."""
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
    signal_id: str | None = None
    strategy_id: str | None = None


@dataclass(frozen=True, slots=True)
class ConfirmLegCommand:
    """Confirm one executed leg into ``confirmed_pending`` (zero ledger writes)."""

    plan_id: str
    shares: int
    price: Decimal
    executed_at: str
    account_id: str | None = None
    expected_plan_version: int | None = None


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
    account_id: str | None = None
    expected_plan_version: int | None = None
    external_reference: str | None = None


@dataclass(frozen=True, slots=True)
class UndoLastBookedLegCommand:
    """Reverse the target active booked leg via immutable Manual ``REVERSAL`` event."""

    plan_id: str
    actor: str = "trader"
    trade_date: str | None = None
    settlement_date: str | None = None
    note: str = ""
    idempotency_key: str | None = None
    account_id: str | None = None
    expected_plan_version: int | None = None
    target_leg_id: str | None = None


@dataclass(frozen=True, slots=True)
class StopRemainingCommand:
    """Stop unconfirmed remaining shares without changing planned_shares."""

    plan_id: str
    reason: str
    account_id: str | None = None
    expected_plan_version: int | None = None


@dataclass(frozen=True, slots=True)
class VetoPlanAudit:
    """Optional atomic signal-veto metadata recorded alongside plan veto."""

    signal_id: str | None = None
    strategy_id: str | None = None
    signal_weight: float | None = None
    veto_reason_code: str | None = None
    veto_tags: tuple[str, ...] = ()
    note: str = ""
    ticker: str = ""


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
        signal_id=record.signal_id,
        strategy_id=record.strategy_id,
        stopped_remaining_shares=record.stopped_remaining_shares,
        stopped_remaining_reason=record.stopped_remaining_reason,
        stopped_at=record.stopped_at,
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
        signal_id=plan.signal_id,
        strategy_id=plan.strategy_id,
        stopped_remaining_shares=plan.stopped_remaining_shares,
        stopped_remaining_reason=plan.stopped_remaining_reason,
        stopped_at=plan.stopped_at,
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
        veto_store: SignalVetoStorePort | None = None,
    ) -> None:
        self._store = store
        self._manual_ledger = manual_ledger
        self._clock = clock
        self._veto_store = veto_store

    def _load_plan(self, plan_id: str) -> SignalExecutionPlan:
        rec = self._store.get_plan(plan_id)
        if rec is None:
            raise AppNotFoundError(
                f"signal execution plan not found: {plan_id}",
                code="SIGNAL_PLAN_NOT_FOUND",
            )
        return _record_to_domain(rec)

    @staticmethod
    def _verify_plan_guard(
        plan: SignalExecutionPlan,
        *,
        account_id: str | None = None,
        expected_plan_version: int | None = None,
    ) -> None:
        if account_id is not None and account_id.strip():
            _reject_consolidated_account(account_id.strip())
            if plan.account_id != account_id.strip():
                raise AppConflictError(
                    f"signal plan {plan.plan_id} belongs to account "
                    f"{plan.account_id}, not {account_id.strip()}",
                    code="SIGNAL_PLAN_ACCOUNT_MISMATCH",
                )
        if (
            expected_plan_version is not None
            and plan.plan_version != expected_plan_version
        ):
            raise AppConflictError(
                f"signal plan {plan.plan_id} version conflict: "
                f"expected {expected_plan_version}, current {plan.plan_version}",
                code="SIGNAL_PLAN_VERSION_CONFLICT",
                details={
                    "code": "SIGNAL_PLAN_VERSION_CONFLICT",
                    "plan_id": plan.plan_id,
                    "expected_plan_version": expected_plan_version,
                    "actual_plan_version": plan.plan_version,
                },
            )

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
                        signal_id=command.signal_id,
                        strategy_id=command.strategy_id,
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
        self._verify_plan_guard(
            plan,
            account_id=command.account_id,
            expected_plan_version=command.expected_plan_version,
        )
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

    def withdraw_confirmation(
        self,
        plan_id: str,
        *,
        account_id: str,
        expected_plan_version: int,
    ) -> WithdrawConfirmationResult:
        """Clear ``confirmed_pending`` ONLY; zero Manual ledger mutations."""
        with self._store.atomic():
            plan = self._load_plan(plan_id)
            _reject_consolidated_account(plan.account_id)
            self._verify_plan_guard(
                plan,
                account_id=account_id,
                expected_plan_version=expected_plan_version,
            )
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

    def stop_remaining(self, command: StopRemainingCommand) -> SignalPlanView:
        """Stop unconfirmed remaining shares without changing planned_shares."""
        plan = self._load_plan(command.plan_id)
        _reject_consolidated_account(plan.account_id)
        self._verify_plan_guard(
            plan,
            account_id=command.account_id,
            expected_plan_version=command.expected_plan_version,
        )
        try:
            updated = stop_plan_remaining(
                plan,
                reason=command.reason,
                updated_at=self._clock(),
            )
        except SignalExecutionPlanError as exc:
            _raise_plan_error(exc)
            raise
        return self._save_and_view(updated, expected_version=plan.plan_version)

    def _find_booked_replay_leg(
        self,
        plan: SignalExecutionPlan,
        command: BookConfirmedLegCommand,
    ) -> SignalPlanFillLeg | None:
        raw_key = (command.idempotency_key or "").strip()
        if not raw_key:
            return None
        existing_event = self._manual_ledger.find_event_by_key(plan.account_id, raw_key)
        if not isinstance(existing_event, AccountEvent):
            return None
        matched = next(
            (
                leg
                for leg in plan.legs
                if leg.manual_entry_id == existing_event.event_id
            ),
            None,
        )
        if matched is None:
            raise AppConflictError(
                f"idempotency_key '{raw_key}' already used by another operation",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        if (
            command.executed_at is not None
            and command.executed_at.strip() != matched.executed_at
        ):
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on executed_at",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        if command.fees != existing_event.fees:
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on fees",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        if command.tax != existing_event.tax:
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on tax",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        expected_trade_date = command.trade_date or plan.earliest_executable_date
        if expected_trade_date != existing_event.trade_date:
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on trade_date",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        if (command.note or "") != (existing_event.note or ""):
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on note",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        cmd_ext = (command.external_reference or "").strip() or None
        existing_ext = (existing_event.external_reference or "").strip() or None
        if cmd_ext != existing_ext:
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on external_reference",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        return matched

    def _find_reversal_replay_leg(
        self,
        plan: SignalExecutionPlan,
        command: UndoLastBookedLegCommand,
    ) -> SignalPlanFillLeg | None:
        raw_key = (command.idempotency_key or "").strip()
        if not raw_key:
            return None
        existing_event = self._manual_ledger.find_event_by_key(plan.account_id, raw_key)
        if not isinstance(existing_event, AccountEvent):
            return None
        matched = next(
            (
                leg
                for leg in plan.legs
                if leg.reversal_entry_id == existing_event.event_id
            ),
            None,
        )
        if matched is None:
            raise AppConflictError(
                f"idempotency_key '{raw_key}' already used by another operation",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        if (
            command.target_leg_id is not None
            and command.target_leg_id.strip() != matched.leg_id
        ):
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on target_leg_id",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        if (
            command.trade_date is not None
            and command.trade_date != existing_event.trade_date
        ):
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on trade_date",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        expected_note = command.note or f"undo signal plan leg {matched.leg_seq}"
        if expected_note != (existing_event.note or ""):
            raise AppConflictError(
                f"idempotency_key '{raw_key}' payload mismatch on note",
                code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            )
        return matched

    def book_confirmed_leg(
        self, command: BookConfirmedLegCommand
    ) -> BookConfirmedLegResult:
        """Book ``confirmed_pending`` to Manual ledger and append an active leg."""
        with self._store.atomic():
            plan = self._load_plan(command.plan_id)
            _reject_consolidated_account(plan.account_id)
            if command.account_id is not None and command.account_id.strip():
                self._verify_plan_guard(plan, account_id=command.account_id)
            replayed_leg = self._find_booked_replay_leg(plan, command)
            if replayed_leg is not None:
                return BookConfirmedLegResult(
                    plan=plan,
                    progress=compute_plan_progress(plan),
                    booked_leg=replayed_leg,
                )
            self._verify_plan_guard(
                plan,
                account_id=command.account_id,
                expected_plan_version=command.expected_plan_version,
            )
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
                if command.idempotency_key is not None
                and command.idempotency_key.strip()
                else f"signal-plan:{plan.plan_id}:leg:{next_seq}:book"
            )
            trade_day = command.trade_date or plan.earliest_executable_date
            settle_day = command.settlement_date or trade_day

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
                    signal_id=command.signal_id or plan.signal_id or plan.plan_id,
                    external_reference=command.external_reference,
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
        Reverse the target active booked leg via immutable Manual ``REVERSAL`` event.

        Replays identical idempotency_key safely without reversing an earlier leg (R03).
        Refused when ``confirmed_pending`` is non-None (confirmation isolation).
        """
        with self._store.atomic():
            plan = self._load_plan(command.plan_id)
            _reject_consolidated_account(plan.account_id)
            if command.account_id is not None and command.account_id.strip():
                self._verify_plan_guard(plan, account_id=command.account_id)
            replayed_leg = self._find_reversal_replay_leg(plan, command)
            if replayed_leg is not None:
                rev_id = replayed_leg.reversal_entry_id or ""
                restored = RestoredLegDraft(
                    shares=replayed_leg.shares,
                    price=replayed_leg.price,
                    executed_at=replayed_leg.executed_at,
                    reversed_leg_id=replayed_leg.leg_id,
                    reversal_entry_id=rev_id,
                )
                return UndoLastBookedLegResult(
                    plan=plan,
                    progress=compute_plan_progress(plan),
                    reversed_leg=replayed_leg,
                    restored_draft=restored,
                )
            self._verify_plan_guard(
                plan,
                account_id=command.account_id,
                expected_plan_version=command.expected_plan_version,
            )
            if plan.confirmed_pending is not None:
                raise AppConflictError(
                    "cannot undo last leg while confirmed_pending awaits booking",
                    code="CONFIRMATION_ISOLATION_VIOLATION",
                )
            active_legs = [leg for leg in plan.legs if leg.status == "active"]
            if command.target_leg_id is not None and command.target_leg_id.strip():
                target_id = command.target_leg_id.strip()
                target_candidate = next(
                    (leg for leg in plan.legs if leg.leg_id == target_id),
                    None,
                )
                if target_candidate is None:
                    raise AppNotFoundError(
                        f"fill leg not found: {target_id}",
                        code="FILL_LEG_NOT_FOUND",
                    )
                if target_candidate.status == "reversed":
                    raise AppConflictError(
                        f"fill leg already reversed: {target_id}",
                        code="FILL_LEG_ALREADY_REVERSED",
                    )
                if not active_legs or active_legs[-1].leg_id != target_id:
                    raise AppConflictError(
                        f"fill leg {target_id} is not the latest active leg",
                        code="NON_TAIL_LEG_REVERSAL",
                    )
                target_leg = target_candidate
            else:
                if not active_legs:
                    raise AppConflictError(
                        "no active booked leg exists to undo",
                        code="NO_ACTIVE_BOOKED_LEG",
                    )
                target_leg = active_legs[-1]
            idem_key = (
                command.idempotency_key.strip()
                if command.idempotency_key is not None
                and command.idempotency_key.strip()
                else f"signal-plan:{plan.plan_id}:leg:{target_leg.leg_seq}:reverse"
            )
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
                    target_leg_id=target_leg.leg_id,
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

    def veto_plan(
        self,
        plan_id: str,
        *,
        account_id: str | None = None,
        expected_plan_version: int | None = None,
        audit: VetoPlanAudit | None = None,
    ) -> SignalPlanView:
        """Whole-plan veto atomically persisted with optional ``signal_veto`` row."""
        with self._store.atomic():
            plan = self._load_plan(plan_id)
            _reject_consolidated_account(plan.account_id)
            self._verify_plan_guard(
                plan,
                account_id=account_id,
                expected_plan_version=expected_plan_version,
            )
            try:
                updated = veto_signal_execution_plan(plan, updated_at=self._clock())
            except SignalExecutionPlanError as exc:
                _raise_plan_error(exc)
                raise
            eff_signal_id = (
                plan.signal_id or (audit.signal_id if audit else None) or plan.plan_id
            )
            eff_strategy_id = (
                plan.strategy_id or (audit.strategy_id if audit else None) or "manual"
            )
            updated = replace(
                updated,
                signal_id=eff_signal_id,
                strategy_id=eff_strategy_id,
            )
            view = self._save_and_view(updated, expected_version=plan.plan_version)
            if self._veto_store is not None and audit and audit.veto_reason_code:
                self._veto_store.record_signal_veto(
                    SignalVetoInput(
                        signal_id=eff_signal_id,
                        strategy_id=eff_strategy_id,
                        signal_date=date.fromisoformat(plan.signal_date),
                        instrument_id=plan.instrument_id,
                        ticker=audit.ticker,
                        direction=plan.side,
                        signal_weight=(
                            float(audit.signal_weight)
                            if audit.signal_weight is not None
                            else 0.0
                        ),
                        reference_price=float(plan.plan_price),
                        veto_reason_code=audit.veto_reason_code,
                        veto_tags=audit.veto_tags,
                        note=audit.note,
                        account_id=plan.account_id,
                    )
                )
        return view

    def unveto_plan(
        self,
        plan_id: str,
        *,
        account_id: str | None = None,
        expected_plan_version: int | None = None,
    ) -> SignalPlanView:
        """Atomically restore a vetoed plan and clear its exact scoped signal veto."""
        with self._store.atomic():
            plan = self._load_plan(plan_id)
            _reject_consolidated_account(plan.account_id)
            self._verify_plan_guard(
                plan,
                account_id=account_id,
                expected_plan_version=expected_plan_version,
            )
            try:
                updated = unveto_signal_execution_plan(plan, updated_at=self._clock())
            except SignalExecutionPlanError as exc:
                _raise_plan_error(exc)
                raise
            view = self._save_and_view(updated, expected_version=plan.plan_version)
            if self._veto_store is not None:
                self._veto_store.delete_signal_vetoes(
                    signal_date=date.fromisoformat(plan.signal_date),
                    instrument_id=plan.instrument_id,
                    account_id=plan.account_id,
                    signal_id=plan.signal_id or plan.plan_id,
                    strategy_id=plan.strategy_id or "manual",
                )
        return view

    def delete_plan(
        self,
        plan_id: str,
        *,
        account_id: str | None = None,
        expected_plan_version: int | None = None,
    ) -> bool:
        """Delete an unbooked signal execution plan; refuse plans with booked legs."""
        plan = self._load_plan(plan_id)
        _reject_consolidated_account(plan.account_id)
        self._verify_plan_guard(
            plan,
            account_id=account_id,
            expected_plan_version=expected_plan_version,
        )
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
    total_shares: int | None = None
    sellable_shares: int | None = None


@dataclass(frozen=True, slots=True)
class BatchSimulateItemRequest:
    """One simulation item referencing a persisted ``plan_id`` or custom draft."""

    plan_id: str | None = None
    instrument_id: int | None = None
    ticker: str = ""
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
    exclude_unconfirmed_remaining: bool = False
    expected_plan_version: int | None = None


@dataclass(frozen=True, slots=True)
class BatchSimulateAppRequest:
    """Application request for deterministic batch what-if simulation."""

    items: tuple[BatchSimulateItemRequest, ...]
    account_id: str | None = None
    as_of_date: date | None = None
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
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
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    starting_cash: float | None = None
    total_equity: float | None = None
    holdings: tuple[BatchHoldingRequest, ...] | None = None
    single_risk_1r_budget_pct: float = 0.01
    max_industry_weight: float = 0.30


@dataclass(frozen=True, slots=True)
class _HydratedAccountSnapshot:
    cash: Decimal
    equity: Decimal
    holdings: tuple[BatchHoldingInput, ...]
    visible_active_event_ids: frozenset[str]
    all_account_events_by_id: dict[str, AccountEvent]


@dataclass(frozen=True, slots=True)
class _CutoffPlanShares:
    booked_shares: int
    confirmed_pending_shares: int
    confirmed_pending_price: float | None
    remaining_shares: int
    actionable_remaining_shares: int


@dataclass(frozen=True, slots=True)
class _AccountSnapshotContext:
    """Account snapshot paired with the exact visible event ids used to build it."""

    starting_cash: float
    total_equity: float
    holdings: tuple[BatchHoldingInput, ...]
    ind_map: dict[int, str]
    visible_active_event_ids: frozenset[str] | None
    all_account_events_by_id: dict[str, AccountEvent] | None


class SignalBatchSimulationService:
    """Hydrate holdings/plans and run deterministic batch & veto simulation."""

    def __init__(
        self,
        *,
        plan_store: SignalExecutionPlanStorePort,
        account_journal: AccountEventJournalPort,
        lake_query: LakeQueryService,
        reference_store: ReferenceReaderPort,
    ) -> None:
        self._plan_store = plan_store
        self._journal = account_journal
        self._lake_query = lake_query
        self._reference_store = reference_store
        self._rebuilder = AccountLedgerRebuilder()

    def _hydrate_account_snapshot(
        self,
        *,
        account_id: str,
        as_of_date: date | None,
        phase: Literal["PRE_OPEN", "POST_CLOSE"],
        ind_map: dict[int, str],
    ) -> _HydratedAccountSnapshot:
        _reject_consolidated_account(account_id)
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(
                f"account not found: {account_id}",
                code="ACCOUNT_NOT_FOUND",
            )
        all_events = tuple(self._journal.list_events(account_id))
        all_by_id = {evt.event_id: evt for evt in all_events}
        if not all_events:
            return _HydratedAccountSnapshot(
                Decimal("0.00"), Decimal("0.00"), (), frozenset(), all_by_id
            )
        if as_of_date is not None:
            settlement_as_of = as_of_date.isoformat()
            events = tuple(
                e
                for e in all_events
                if (
                    e.trade_date < settlement_as_of
                    if phase == PRE_OPEN
                    else e.trade_date <= settlement_as_of
                )
            )
            clock = QueryClock(as_of_date=as_of_date, phase=phase)
            val_prices = load_close_prices_on(self._lake_query, clock)
        else:
            events = all_events
            settlement_as_of = max(evt.trade_date for evt in events)
            val_prices = {}
        if not events:
            return _HydratedAccountSnapshot(
                Decimal("0.00"), Decimal("0.00"), (), frozenset(), all_by_id
            )
        snap = self._rebuilder.rebuild(
            account=account,
            events=events,
            as_of=settlement_as_of,
            valuation_prices=val_prices,
        )
        suppressed, _ = resolve_control_state(events)
        visible_active_ids = frozenset(
            e.event_id for e in events if e.event_id not in suppressed
        )
        snap_holdings = tuple(
            BatchHoldingInput(
                instrument_id=int(pos.instrument_id),
                market_value=float(pos.market_value),
                industry=ind_map.get(int(pos.instrument_id), "Unclassified"),
                total_shares=int(pos.quantity),
                sellable_shares=int(pos.available_quantity),
            )
            for pos in snap.positions
        )
        return _HydratedAccountSnapshot(
            snap.cash.available.quantize(Decimal("0.01")),
            snap.total_value.quantize(Decimal("0.01")),
            snap_holdings,
            visible_active_ids,
            all_by_id,
        )

    @staticmethod
    def _validate_account_base_overrides(
        *,
        snap_cash: Decimal,
        snap_equity: Decimal,
        starting_cash: float | None,
        total_equity: float | None,
        holdings: tuple[BatchHoldingRequest, ...] | None,
        starting_cash_includes_booked: bool | None,
    ) -> None:
        if starting_cash is not None:
            client_cash = Decimal(str(starting_cash)).quantize(Decimal("0.01"))
            if client_cash != snap_cash:
                raise AppConflictError(
                    "client starting_cash conflicts with server ledger cash "
                    f"(client={client_cash}, ledger={snap_cash})",
                    code="ACCOUNT_BASE_OVERRIDE_FORBIDDEN",
                )
        if total_equity is not None:
            client_equity = Decimal(str(total_equity)).quantize(Decimal("0.01"))
            if client_equity != snap_equity:
                raise AppConflictError(
                    "client total_equity conflicts with server ledger equity "
                    f"(client={client_equity}, ledger={snap_equity})",
                    code="ACCOUNT_BASE_OVERRIDE_FORBIDDEN",
                )
        if holdings is not None:
            raise AppConflictError(
                "client holdings override is forbidden in account mode",
                code="ACCOUNT_BASE_OVERRIDE_FORBIDDEN",
            )
        if starting_cash_includes_booked is not None:
            raise AppConflictError(
                "starting_cash_includes_booked override forbidden in account mode",
                code="ACCOUNT_BASE_OVERRIDE_FORBIDDEN",
            )

    def _resolve_portfolio_base(
        self,
        *,
        account_id: str | None,
        as_of_date: date | None,
        phase: Literal["PRE_OPEN", "POST_CLOSE"],
        starting_cash: float | None,
        total_equity: float | None,
        holdings: tuple[BatchHoldingRequest, ...] | None,
        starting_cash_includes_booked: bool | None = None,
    ) -> _AccountSnapshotContext:
        ind_map = (
            load_industry_map(
                self._lake_query,
                QueryClock(as_of_date=as_of_date, phase=phase),
            )
            if as_of_date is not None
            else {}
        )
        if account_id is not None and account_id.strip():
            # Account mode (R01/R10): strictly derive base from server ledger;
            # compare with exact 2dp Decimal so even a 0.01 conflict is rejected.
            hydrated = self._hydrate_account_snapshot(
                account_id=account_id.strip(),
                as_of_date=as_of_date,
                phase=phase,
                ind_map=ind_map,
            )
            self._validate_account_base_overrides(
                snap_cash=hydrated.cash,
                snap_equity=hydrated.equity,
                starting_cash=starting_cash,
                total_equity=total_equity,
                holdings=holdings,
                starting_cash_includes_booked=starting_cash_includes_booked,
            )
            if (
                hydrated.equity <= Decimal("0.00")
                and hydrated.cash <= Decimal("0.00")
                and not hydrated.holdings
            ):
                raise AppQueryError(
                    "account has zero equity and cash; fund account before simulating",
                    code="ACCOUNT_UNFUNDED",
                )
            return _AccountSnapshotContext(
                starting_cash=float(hydrated.cash),
                total_equity=float(hydrated.equity),
                holdings=hydrated.holdings,
                ind_map=ind_map,
                visible_active_event_ids=hydrated.visible_active_event_ids,
                all_account_events_by_id=hydrated.all_account_events_by_id,
            )

        resolved_holdings: tuple[BatchHoldingInput, ...] = (
            tuple(
                BatchHoldingInput(
                    instrument_id=h.instrument_id,
                    market_value=h.market_value,
                    industry=h.industry,
                    total_shares=h.total_shares,
                    sellable_shares=h.sellable_shares,
                )
                for h in holdings
            )
            if holdings is not None
            else ()
        )
        if starting_cash is None:
            raise AppQueryError(
                "starting_cash or account_id is required",
                code="BATCH_SIMULATE_INVALID",
            )
        final_equity = (
            total_equity
            if total_equity is not None
            else starting_cash + sum(h.market_value for h in resolved_holdings)
        )
        if final_equity <= 0.0:
            raise AppQueryError(
                "total_equity must be positive",
                code="BATCH_SIMULATE_INVALID",
            )
        return _AccountSnapshotContext(
            starting_cash=starting_cash,
            total_equity=final_equity,
            holdings=resolved_holdings,
            ind_map=ind_map,
            visible_active_event_ids=None,
            all_account_events_by_id=None,
        )

    @staticmethod
    def _validate_plan_item_identity(
        item: BatchSimulateItemRequest,
        rec: SignalExecutionPlanRecord,
        account_id: str | None,
    ) -> None:
        if not (account_id is not None and account_id.strip()):
            raise AppConflictError(
                f"persisted signal plan {rec.plan_id} requires matching account_id",
                code="SIGNAL_PLAN_ACCOUNT_MISMATCH",
            )
        if rec.account_id != account_id.strip():
            raise AppConflictError(
                f"signal plan {rec.plan_id} belongs to account "
                f"{rec.account_id}, not {account_id.strip()}",
                code="SIGNAL_PLAN_ACCOUNT_MISMATCH",
            )
        if (
            item.expected_plan_version is not None
            and rec.plan_version != item.expected_plan_version
        ):
            raise AppConflictError(
                f"signal plan {rec.plan_id} version conflict: "
                f"expected {item.expected_plan_version}, actual {rec.plan_version}",
                code="SIGNAL_PLAN_VERSION_CONFLICT",
            )
        if item.instrument_id is not None and item.instrument_id != rec.instrument_id:
            raise AppConflictError(
                f"signal plan {rec.plan_id} instrument mismatch",
                code="SIGNAL_PLAN_IDENTITY_CONFLICT",
            )
        if item.side is not None and item.side != rec.side:
            raise AppConflictError(
                f"signal plan {rec.plan_id} side mismatch",
                code="SIGNAL_PLAN_IDENTITY_CONFLICT",
            )

    @staticmethod
    def _check_sellable_availability(
        *,
        plan: SignalExecutionPlan,
        eff_unbooked: int,
        account_id: str | None,
        as_of_date: date | None,
        holdings: tuple[BatchHoldingInput, ...],
    ) -> None:
        if plan.side != "sell" or eff_unbooked <= 0:
            return
        holding = next(
            (h for h in holdings if h.instrument_id == plan.instrument_id),
            None,
        )
        # EOD evaluation before earliest_executable_date settles T+1.
        before_exec_date = (
            as_of_date is not None
            and as_of_date.isoformat() < plan.earliest_executable_date
        )
        if holding is None:
            avail: int | None = 0
        elif before_exec_date:
            avail = holding.total_shares
        else:
            avail = holding.sellable_shares
        if avail is not None and eff_unbooked > avail:
            raise AppConflictError(
                f"account {account_id} holds only {avail} sellable shares of "
                f"instrument {plan.instrument_id}, cannot sell {eff_unbooked}",
                code="INSUFFICIENT_SELLABLE_POSITION",
            )

    @staticmethod
    def _compute_cutoff_plan_shares(
        *,
        plan: SignalExecutionPlan,
        progress: SignalPlanProgress,
        as_of_date: date | None,
        phase: Literal["PRE_OPEN", "POST_CLOSE"],
        visible_active_event_ids: frozenset[str] | None,
        all_account_events_by_id: Mapping[str, AccountEvent] | None,
    ) -> _CutoffPlanShares:
        if visible_active_event_ids is None or all_account_events_by_id is None:
            confirmed_px = (
                float(plan.confirmed_pending.price)
                if plan.confirmed_pending is not None
                else None
            )
            return _CutoffPlanShares(
                progress.booked_shares,
                progress.confirmed_pending_shares,
                confirmed_px,
                progress.remaining_shares,
                progress.actionable_remaining_shares,
            )
        cutoff_iso = as_of_date.isoformat() if as_of_date is not None else None
        cutoff_booked = 0
        has_future_leg = False
        for leg in plan.legs:
            ev = all_account_events_by_id.get(leg.manual_entry_id)
            if ev is not None:
                is_booked = leg.manual_entry_id in visible_active_event_ids
                is_future = cutoff_iso is not None and (
                    ev.trade_date >= cutoff_iso
                    if phase == PRE_OPEN
                    else ev.trade_date > cutoff_iso
                )
            else:
                is_future = (
                    cutoff_iso is not None
                    and cutoff_iso < plan.earliest_executable_date
                )
                is_booked = leg.status == "active" and not is_future
            if is_booked:
                cutoff_booked += leg.shares
            if is_future:
                has_future_leg = True
        if has_future_leg:
            cutoff_confirmed = 0
            confirmed_px = None
            raw_stopped = 0
        else:
            cutoff_confirmed = progress.confirmed_pending_shares
            confirmed_px = (
                float(plan.confirmed_pending.price)
                if plan.confirmed_pending is not None
                else None
            )
            raw_stopped = plan.stopped_remaining_shares
        cutoff_remaining = plan.planned_shares - cutoff_booked - cutoff_confirmed
        cutoff_stopped = min(max(0, raw_stopped), cutoff_remaining)
        cutoff_actionable = cutoff_remaining - cutoff_stopped
        return _CutoffPlanShares(
            cutoff_booked,
            cutoff_confirmed,
            confirmed_px,
            cutoff_remaining,
            cutoff_actionable,
        )

    def _hydrate_item(
        self,
        item: BatchSimulateItemRequest,
        *,
        account_id: str | None,
        as_of_date: date | None,
        phase: Literal["PRE_OPEN", "POST_CLOSE"],
        base: _AccountSnapshotContext,
        inst_meta: dict[int, tuple[str, str]],
    ) -> BatchSignalItemInput:
        holdings = base.holdings
        ind_map = base.ind_map
        if item.plan_id is not None:
            rec = self._plan_store.get_plan(item.plan_id)
            if rec is None:
                # R02/R09: NEVER fall back to ad-hoc qty/price on invalid plan_id.
                raise AppNotFoundError(
                    f"signal execution plan not found: {item.plan_id}",
                    code="SIGNAL_PLAN_NOT_FOUND",
                )
            self._validate_plan_item_identity(item, rec, account_id)
            plan = _record_to_domain(rec)
            progress = compute_plan_progress(plan)
            cutoff = self._compute_cutoff_plan_shares(
                plan=plan,
                progress=progress,
                as_of_date=as_of_date,
                phase=phase,
                visible_active_event_ids=base.visible_active_event_ids,
                all_account_events_by_id=base.all_account_events_by_id,
            )
            eff_unbooked = cutoff.confirmed_pending_shares + (
                0
                if item.exclude_unconfirmed_remaining
                else cutoff.actionable_remaining_shares
            )
            self._check_sellable_availability(
                plan=plan,
                eff_unbooked=eff_unbooked,
                account_id=account_id,
                as_of_date=as_of_date,
                holdings=holdings,
            )
            ticker, name = inst_meta.get(plan.instrument_id, ("", ""))
            return BatchSignalItemInput(
                plan_id=plan.plan_id,
                instrument_id=plan.instrument_id,
                ticker=item.ticker or ticker,
                name=item.name or name,
                side=plan.side,
                planned_shares=plan.planned_shares,
                booked_shares=cutoff.booked_shares,
                confirmed_pending_shares=cutoff.confirmed_pending_shares,
                confirmed_pending_price=cutoff.confirmed_pending_price,
                remaining_unconfirmed_shares=cutoff.remaining_shares,
                plan_price=(
                    item.plan_price
                    if item.plan_price is not None
                    else float(plan.plan_price)
                ),
                stop_price=(
                    item.stop_price
                    if item.stop_price is not None
                    else (
                        float(plan.stop_price) if plan.stop_price is not None else None
                    )
                ),
                industry=(
                    item.industry
                    if item.industry is not None
                    else ind_map.get(plan.instrument_id, "Unclassified")
                ),
                draft_leg_shares=item.draft_leg_shares,
                draft_leg_price=item.draft_leg_price,
                exclude_unconfirmed_remaining=(
                    item.exclude_unconfirmed_remaining
                    or cutoff.actionable_remaining_shares == 0
                ),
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
        ticker, name = inst_meta.get(item.instrument_id, ("", ""))
        return BatchSignalItemInput(
            plan_id=None,
            instrument_id=item.instrument_id,
            ticker=item.ticker or ticker,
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
            exclude_unconfirmed_remaining=item.exclude_unconfirmed_remaining,
        )

    def _instrument_meta_map(self) -> dict[int, tuple[str, str]]:
        return {
            row.instrument_id: (row.vendor_code, row.name)
            for row in self._reference_store.list_instruments()
        }

    def simulate_at_generation(
        self, request: BatchSimulateAppRequest, expected: int | None
    ) -> tuple[BatchSimulateResult, int]:
        """Read all holdings, prices and industries within one catalog generation."""
        generation = require_lake_generation(
            self._lake_query.latest_generation_id(), expected
        )
        result = self.simulate(request)
        return result, require_lake_generation(
            self._lake_query.latest_generation_id(), generation
        )

    def simulate(self, request: BatchSimulateAppRequest) -> BatchSimulateResult:
        """Run deterministic batch cash, leave-one-out, 1R, and SW L1 simulation."""
        base = self._resolve_portfolio_base(
            account_id=request.account_id,
            as_of_date=request.as_of_date,
            phase=request.phase,
            starting_cash=request.starting_cash,
            total_equity=request.total_equity,
            holdings=request.holdings,
            starting_cash_includes_booked=request.starting_cash_includes_booked,
        )
        inst_meta = self._instrument_meta_map()
        hydrated_items = tuple(
            self._hydrate_item(
                item,
                account_id=request.account_id,
                as_of_date=request.as_of_date,
                phase=request.phase,
                base=base,
                inst_meta=inst_meta,
            )
            for item in request.items
        )
        try:
            return simulate_signal_batch(
                BatchSimulateInput(
                    starting_cash=base.starting_cash,
                    total_equity=base.total_equity,
                    holdings=base.holdings,
                    items=hydrated_items,
                    focus_plan_id=request.focus_plan_id,
                    focus_instrument_id=request.focus_instrument_id,
                    single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
                    max_industry_weight=request.max_industry_weight,
                    starting_cash_includes_booked=(
                        None
                        if request.account_id is not None
                        else request.starting_cash_includes_booked
                    ),
                )
            )
        except ValueError as exc:
            raise AppQueryError(str(exc), code="BATCH_SIMULATE_INVALID") from exc

    def preview_veto(self, request: VetoPreviewAppRequest) -> VetoPreviewResult:
        """Preview veto impact in single_view, in_batch, or not_in_batch mode."""
        base = self._resolve_portfolio_base(
            account_id=request.account_id,
            as_of_date=request.as_of_date,
            phase=request.phase,
            starting_cash=request.starting_cash,
            total_equity=request.total_equity,
            holdings=request.holdings,
        )
        inst_meta = self._instrument_meta_map()
        hydrated_target = self._hydrate_item(
            request.target,
            account_id=request.account_id,
            as_of_date=request.as_of_date,
            phase=request.phase,
            base=base,
            inst_meta=inst_meta,
        )
        hydrated_batch = tuple(
            self._hydrate_item(
                item,
                account_id=request.account_id,
                as_of_date=request.as_of_date,
                phase=request.phase,
                base=base,
                inst_meta=inst_meta,
            )
            for item in request.batch_items
        )
        try:
            return preview_signal_veto(
                VetoPreviewInput(
                    mode=request.mode,
                    target=hydrated_target,
                    starting_cash=base.starting_cash,
                    total_equity=base.total_equity,
                    holdings=base.holdings,
                    batch_items=hydrated_batch,
                    single_risk_1r_budget_pct=request.single_risk_1r_budget_pct,
                    max_industry_weight=request.max_industry_weight,
                )
            )
        except ValueError as exc:
            raise AppQueryError(str(exc), code="VETO_PREVIEW_INVALID") from exc
