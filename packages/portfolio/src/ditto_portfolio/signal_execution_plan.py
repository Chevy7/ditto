"""Pure multi-fill signal execution plan conservation & state machine."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import Final, Literal

from ditto_portfolio.errors import PortfolioError

__all__ = [
    "ConfirmedPendingLeg",
    "CreateSignalPlanSpec",
    "FillLegStatus",
    "ResizeSignalPlanSpec",
    "RestoredLegDraft",
    "SignalExecutionPlan",
    "SignalExecutionPlanError",
    "SignalPlanFillLeg",
    "SignalPlanProgress",
    "SignalPlanSide",
    "SignalPlanStatus",
    "assert_share_conservation",
    "book_confirmed_pending_leg",
    "compute_plan_progress",
    "confirm_pending_leg",
    "create_signal_execution_plan",
    "preview_draft_remaining",
    "resize_signal_execution_plan",
    "stop_plan_remaining",
    "undo_last_active_leg",
    "unveto_signal_execution_plan",
    "veto_signal_execution_plan",
    "withdraw_pending_confirmation",
]

SignalPlanStatus = Literal[
    "pending",
    "partially_booked",
    "fully_booked",
    "vetoed",
    "blocked",
]
SignalPlanSide = Literal["buy", "sell"]
FillLegStatus = Literal["active", "reversed"]

_VALID_STATUSES: Final[frozenset[str]] = frozenset(
    {"pending", "partially_booked", "fully_booked", "vetoed", "blocked"}
)
_VALID_SIDES: Final[frozenset[str]] = frozenset({"buy", "sell"})
_VALID_LEG_STATUSES: Final[frozenset[str]] = frozenset({"active", "reversed"})
_HMS_RE: Final = re.compile(r"^\d{2}:\d{2}:\d{2}$")
_ZERO: Final = Decimal("0")


class SignalExecutionPlanError(PortfolioError):
    """Raised when a signal execution plan violates conservation or state rules."""


@dataclass(frozen=True, slots=True)
class ConfirmedPendingLeg:
    """User-confirmed fill awaiting manual ledger booking (not yet in ledger)."""

    shares: int
    price: Decimal
    executed_at: str
    confirmed_at: datetime


@dataclass(frozen=True, slots=True)
class SignalPlanFillLeg:
    """One immutable fill leg booked into the Manual ledger (active or reversed)."""

    leg_id: str
    plan_id: str
    leg_seq: int
    manual_entry_id: str
    shares: int
    price: Decimal
    executed_at: str
    status: FillLegStatus
    reversal_entry_id: str | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class SignalExecutionPlan:
    """One signal execution plan supporting multi-leg partial fills & audit trail."""

    plan_id: str
    account_id: str
    signal_date: str
    basis_close_date: str
    earliest_executable_date: str
    instrument_id: int
    side: SignalPlanSide
    planned_shares: int
    plan_price: Decimal
    stop_price: Decimal | None
    target_price: Decimal | None
    risk_1r: Decimal | None
    plan_version: int
    status: SignalPlanStatus
    confirmed_pending: ConfirmedPendingLeg | None
    legs: tuple[SignalPlanFillLeg, ...]
    created_at: datetime
    updated_at: datetime
    signal_id: str | None = None
    strategy_id: str | None = None
    stopped_remaining_shares: int = 0
    stopped_remaining_reason: str | None = None
    stopped_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CreateSignalPlanSpec:
    """Validated creation payload for a new version-1 signal execution plan."""

    plan_id: str
    account_id: str
    signal_date: str
    basis_close_date: str
    earliest_executable_date: str
    instrument_id: int
    side: SignalPlanSide
    planned_shares: int
    plan_price: Decimal
    stop_price: Decimal | None = None
    target_price: Decimal | None = None
    risk_1r: Decimal | None = None
    status: Literal["pending", "blocked"] = "pending"
    signal_id: str | None = None
    strategy_id: str | None = None


@dataclass(frozen=True, slots=True)
class ResizeSignalPlanSpec:
    """Resize parameters for an unconfirmed signal execution plan."""

    planned_shares: int
    plan_price: Decimal | None = None
    stop_price: Decimal | None = None
    target_price: Decimal | None = None
    risk_1r: Decimal | None = None
    update_optional_prices: bool = False


@dataclass(frozen=True, slots=True)
class RestoredLegDraft:
    """Editable draft restored after reversing the last active booked fill leg."""

    shares: int
    price: Decimal
    executed_at: str
    reversed_leg_id: str
    reversal_entry_id: str


@dataclass(frozen=True, slots=True)
class SignalPlanProgress:
    """Compact progress decomposition shared across all 7 workstation views."""

    planned_shares: int
    booked_shares: int
    confirmed_pending_shares: int
    remaining_shares: int
    active_leg_count: int
    total_leg_count: int
    progress_label: str
    status: SignalPlanStatus
    stopped_remaining_shares: int = 0
    stopped_remaining_reason: str | None = None
    actionable_remaining_shares: int = 0


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise SignalExecutionPlanError(
            f"{field_name} must be non-empty",
            code="SIGNAL_PLAN_INVALID",
        )
    return cleaned


def _require_iso_date(value: str, field_name: str) -> str:
    cleaned = _require_non_empty(value, field_name)
    try:
        parsed = date.fromisoformat(cleaned)
    except ValueError as exc:
        raise SignalExecutionPlanError(
            f"{field_name} must be YYYY-MM-DD",
            code="SIGNAL_PLAN_INVALID",
        ) from exc
    return parsed.isoformat()


def _require_hms(value: str, field_name: str = "executed_at") -> str:
    cleaned = value.strip()
    if not _HMS_RE.fullmatch(cleaned):
        raise SignalExecutionPlanError(
            f"{field_name} must be HH:MM:SS",
            code="SIGNAL_PLAN_INVALID",
        )
    try:
        parsed = time.fromisoformat(cleaned)
    except ValueError as exc:
        raise SignalExecutionPlanError(
            f"{field_name} must be a valid HH:MM:SS clock time",
            code="SIGNAL_PLAN_INVALID",
        ) from exc
    return parsed.strftime("%H:%M:%S")


def _require_positive_decimal(value: Decimal, field_name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value <= _ZERO:
        raise SignalExecutionPlanError(
            f"{field_name} must be a finite positive Decimal",
            code="SIGNAL_PLAN_INVALID",
        )
    return value


def _require_optional_positive_decimal(
    value: Decimal | None,
    field_name: str,
) -> Decimal | None:
    if value is None:
        return None
    return _require_positive_decimal(value, field_name)


def _require_aware_datetime(value: datetime, field_name: str) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise SignalExecutionPlanError(
            f"{field_name} must be timezone-aware",
            code="SIGNAL_PLAN_INVALID",
        )
    return value


def _validate_one_leg(
    leg: SignalPlanFillLeg,
    *,
    expected_plan_id: str,
    prev_seq: int,
) -> int:
    if leg.plan_id != expected_plan_id:
        raise SignalExecutionPlanError(
            f"leg {leg.leg_id} belongs to {leg.plan_id}, expected {expected_plan_id}",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    if leg.leg_seq <= prev_seq:
        raise SignalExecutionPlanError(
            f"leg_seq must be strictly increasing positive integers: {leg.leg_seq}",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    if leg.shares <= 0:
        raise SignalExecutionPlanError(
            f"leg {leg.leg_id} shares must be positive",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    _require_positive_decimal(leg.price, "leg.price")
    _require_hms(leg.executed_at, "leg.executed_at")
    if leg.status not in _VALID_LEG_STATUSES:
        raise SignalExecutionPlanError(
            f"invalid leg status: {leg.status!r}",
            code="SIGNAL_PLAN_INVALID",
        )
    if leg.status == "active":
        if leg.reversal_entry_id is not None:
            raise SignalExecutionPlanError(
                f"active leg {leg.leg_id} cannot carry reversal_entry_id",
                code="SHARE_CONSERVATION_VIOLATION",
            )
        return leg.shares
    if not leg.reversal_entry_id or not leg.reversal_entry_id.strip():
        raise SignalExecutionPlanError(
            f"reversed leg {leg.leg_id} must carry reversal_entry_id",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    return 0


def _validate_confirmed_pending(pending: ConfirmedPendingLeg | None) -> int:
    if pending is None:
        return 0
    if pending.shares <= 0:
        raise SignalExecutionPlanError(
            "confirmed_pending shares must be positive",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    _require_positive_decimal(pending.price, "confirmed_pending.price")
    _require_hms(pending.executed_at, "confirmed_pending.executed_at")
    return pending.shares


def assert_share_conservation(plan: SignalExecutionPlan) -> None:
    """Validate strict share conservation and leg integrity invariants."""
    if plan.side not in _VALID_SIDES or plan.status not in _VALID_STATUSES:
        raise SignalExecutionPlanError(
            f"invalid plan side/status: {plan.side!r}/{plan.status!r}",
            code="SIGNAL_PLAN_INVALID",
        )
    if plan.planned_shares <= 0:
        raise SignalExecutionPlanError(
            "planned_shares must be positive",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    if plan.plan_version < 1:
        raise SignalExecutionPlanError(
            "plan_version must be >= 1",
            code="SIGNAL_PLAN_INVALID",
        )

    prev_seq = 0
    booked_shares = 0
    for leg in plan.legs:
        booked_shares += _validate_one_leg(
            leg,
            expected_plan_id=plan.plan_id,
            prev_seq=prev_seq,
        )
        prev_seq = leg.leg_seq

    confirmed_shares = _validate_confirmed_pending(plan.confirmed_pending)
    remaining = plan.planned_shares - booked_shares - confirmed_shares
    if remaining < 0:
        raise SignalExecutionPlanError(
            "booked + confirmed_pending shares exceed planned_shares "
            f"({booked_shares} + {confirmed_shares} > {plan.planned_shares})",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    if plan.status == "vetoed" and (confirmed_shares > 0 or booked_shares > 0):
        raise SignalExecutionPlanError(
            "vetoed plan cannot have confirmed_pending or active booked legs",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    if plan.status == "fully_booked" and (
        booked_shares != plan.planned_shares or confirmed_shares != 0
    ):
        raise SignalExecutionPlanError(
            "fully_booked plan must have booked_shares == planned_shares "
            "and confirmed_pending == None",
            code="SHARE_CONSERVATION_VIOLATION",
        )


def compute_plan_progress(plan: SignalExecutionPlan) -> SignalPlanProgress:
    """Compute share decomposition and canonical progress label for all 7 views."""
    active_legs = [leg for leg in plan.legs if leg.status == "active"]
    booked_shares = sum(leg.shares for leg in active_legs)
    confirmed_pending_shares = (
        plan.confirmed_pending.shares if plan.confirmed_pending is not None else 0
    )
    remaining_shares = plan.planned_shares - booked_shares - confirmed_pending_shares
    stopped_shares = min(max(0, plan.stopped_remaining_shares), remaining_shares)
    actionable_remaining = remaining_shares - stopped_shares

    if plan.status == "vetoed":
        label = "已否决"
    elif plan.status == "blocked":
        label = "已拦截"
    elif confirmed_pending_shares > 0:
        label = f"待登记 {confirmed_pending_shares} 股"
    elif booked_shares > 0 and remaining_shares == 0:
        label = f"已登记 {booked_shares} / {plan.planned_shares} 股 · 已完成"
    elif stopped_shares > 0 and actionable_remaining == 0:
        label = (
            f"已登记 {booked_shares} / {plan.planned_shares} 股 · "
            f"停执余量 {stopped_shares} 股"
        )
    elif booked_shares > 0:
        label = (
            f"已登记 {booked_shares} / {plan.planned_shares} 股 · "
            f"余 {actionable_remaining} 股"
        )
    else:
        label = f"未登记 0 / {plan.planned_shares} 股 · 余 {actionable_remaining} 股"

    return SignalPlanProgress(
        planned_shares=plan.planned_shares,
        booked_shares=booked_shares,
        confirmed_pending_shares=confirmed_pending_shares,
        remaining_shares=remaining_shares,
        active_leg_count=len(active_legs),
        total_leg_count=len(plan.legs),
        progress_label=label,
        status=plan.status,
        stopped_remaining_shares=stopped_shares,
        stopped_remaining_reason=plan.stopped_remaining_reason,
        actionable_remaining_shares=actionable_remaining,
    )


def preview_draft_remaining(
    plan: SignalExecutionPlan,
    *,
    draft_shares: int,
) -> tuple[int, int]:
    """Return ``(actionable_remaining, remaining_after_draft)`` without mutating."""
    progress = compute_plan_progress(plan)
    if draft_shares < 0 or draft_shares > progress.actionable_remaining_shares:
        raise SignalExecutionPlanError(
            f"draft_shares {draft_shares} out of bounds "
            f"[0, {progress.actionable_remaining_shares}]",
            code="DRAFT_SHARES_OUT_OF_RANGE",
        )
    return (
        progress.actionable_remaining_shares,
        progress.actionable_remaining_shares - draft_shares,
    )


def create_signal_execution_plan(
    spec: CreateSignalPlanSpec,
    *,
    now: datetime,
) -> SignalExecutionPlan:
    """Create a validated new signal execution plan at version 1."""
    if spec.instrument_id <= 0:
        raise SignalExecutionPlanError(
            "instrument_id must be positive",
            code="SIGNAL_PLAN_INVALID",
        )
    if spec.status not in {"pending", "blocked"}:
        raise SignalExecutionPlanError(
            "new plan status must be 'pending' or 'blocked'",
            code="SIGNAL_PLAN_INVALID",
        )
    aware_now = _require_aware_datetime(now, "now")
    plan = SignalExecutionPlan(
        plan_id=_require_non_empty(spec.plan_id, "plan_id"),
        account_id=_require_non_empty(spec.account_id, "account_id"),
        signal_date=_require_iso_date(spec.signal_date, "signal_date"),
        basis_close_date=_require_iso_date(spec.basis_close_date, "basis_close_date"),
        earliest_executable_date=_require_iso_date(
            spec.earliest_executable_date, "earliest_executable_date"
        ),
        instrument_id=spec.instrument_id,
        side=spec.side,
        planned_shares=spec.planned_shares,
        plan_price=_require_positive_decimal(spec.plan_price, "plan_price"),
        stop_price=_require_optional_positive_decimal(spec.stop_price, "stop_price"),
        target_price=_require_optional_positive_decimal(
            spec.target_price, "target_price"
        ),
        risk_1r=_require_optional_positive_decimal(spec.risk_1r, "risk_1r"),
        plan_version=1,
        status=spec.status,
        confirmed_pending=None,
        legs=(),
        created_at=aware_now,
        updated_at=aware_now,
        signal_id=spec.signal_id.strip() if spec.signal_id else None,
        strategy_id=spec.strategy_id.strip() if spec.strategy_id else None,
    )
    assert_share_conservation(plan)
    return plan


def resize_signal_execution_plan(
    plan: SignalExecutionPlan,
    spec: ResizeSignalPlanSpec,
    *,
    updated_at: datetime,
) -> SignalExecutionPlan:
    """Resize planned shares/prices; blocked while ``confirmed_pending`` exists."""
    assert_share_conservation(plan)
    if plan.confirmed_pending is not None:
        raise SignalExecutionPlanError(
            "cannot resize plan while a confirmed_pending leg awaits booking",
            code="CONFIRMATION_ISOLATION_VIOLATION",
        )
    if plan.status in {"vetoed", "blocked"}:
        raise SignalExecutionPlanError(
            f"cannot resize plan in status {plan.status!r}",
            code="PLAN_STATUS_CONFLICT",
        )
    progress = compute_plan_progress(plan)
    if spec.planned_shares <= 0 or spec.planned_shares < progress.booked_shares:
        raise SignalExecutionPlanError(
            f"planned_shares ({spec.planned_shares}) must be >= booked_shares "
            f"({progress.booked_shares}) and > 0",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    resolved_price = (
        _require_positive_decimal(spec.plan_price, "plan_price")
        if spec.plan_price is not None
        else plan.plan_price
    )
    resolved_stop = (
        _require_optional_positive_decimal(spec.stop_price, "stop_price")
        if spec.update_optional_prices or spec.stop_price is not None
        else plan.stop_price
    )
    resolved_target = (
        _require_optional_positive_decimal(spec.target_price, "target_price")
        if spec.update_optional_prices or spec.target_price is not None
        else plan.target_price
    )
    resolved_risk_1r = (
        _require_optional_positive_decimal(spec.risk_1r, "risk_1r")
        if spec.update_optional_prices or spec.risk_1r is not None
        else plan.risk_1r
    )
    next_status: SignalPlanStatus
    if progress.booked_shares == spec.planned_shares:
        next_status = "fully_booked"
    elif progress.booked_shares > 0:
        next_status = "partially_booked"
    else:
        next_status = "pending"

    updated = replace(
        plan,
        planned_shares=spec.planned_shares,
        plan_price=resolved_price,
        stop_price=resolved_stop,
        target_price=resolved_target,
        risk_1r=resolved_risk_1r,
        plan_version=plan.plan_version + 1,
        status=next_status,
        updated_at=_require_aware_datetime(updated_at, "updated_at"),
    )
    assert_share_conservation(updated)
    return updated


def confirm_pending_leg(
    plan: SignalExecutionPlan,
    *,
    shares: int,
    price: Decimal,
    executed_at: str,
    confirmed_at: datetime,
) -> SignalExecutionPlan:
    """Confirm one executed leg into ``confirmed_pending`` without ledger writes."""
    assert_share_conservation(plan)
    if plan.status in {"fully_booked", "vetoed", "blocked"}:
        raise SignalExecutionPlanError(
            f"cannot confirm fill leg when plan status is {plan.status!r}",
            code="PLAN_STATUS_CONFLICT",
        )
    if plan.confirmed_pending is not None:
        raise SignalExecutionPlanError(
            "a confirmed_pending leg already awaits booking; book or withdraw it first",
            code="CONFIRMED_PENDING_ALREADY_EXISTS",
        )
    progress = compute_plan_progress(plan)
    if shares <= 0 or shares > progress.actionable_remaining_shares:
        raise SignalExecutionPlanError(
            f"confirmed shares ({shares}) must be in "
            f"[1, {progress.actionable_remaining_shares}]",
            code="SHARE_CONSERVATION_VIOLATION",
        )
    pending = ConfirmedPendingLeg(
        shares=shares,
        price=_require_positive_decimal(price, "price"),
        executed_at=_require_hms(executed_at, "executed_at"),
        confirmed_at=_require_aware_datetime(confirmed_at, "confirmed_at"),
    )
    updated = replace(
        plan,
        plan_version=plan.plan_version + 1,
        confirmed_pending=pending,
        updated_at=pending.confirmed_at,
    )
    assert_share_conservation(updated)
    return updated


def withdraw_pending_confirmation(
    plan: SignalExecutionPlan,
    *,
    updated_at: datetime,
) -> tuple[SignalExecutionPlan, ConfirmedPendingLeg]:
    """Clear ``confirmed_pending`` only; performs zero Manual ledger writes."""
    assert_share_conservation(plan)
    if plan.confirmed_pending is None:
        raise SignalExecutionPlanError(
            "no confirmed_pending leg exists to withdraw",
            code="NO_CONFIRMED_PENDING",
        )
    cleared = plan.confirmed_pending
    updated = replace(
        plan,
        plan_version=plan.plan_version + 1,
        confirmed_pending=None,
        updated_at=_require_aware_datetime(updated_at, "updated_at"),
    )
    assert_share_conservation(updated)
    return updated, cleared


def book_confirmed_pending_leg(
    plan: SignalExecutionPlan,
    *,
    leg_id: str,
    manual_entry_id: str,
    booked_at: datetime,
) -> tuple[SignalExecutionPlan, SignalPlanFillLeg]:
    """Promote ``confirmed_pending`` into an immutable active booked fill leg."""
    assert_share_conservation(plan)
    if plan.confirmed_pending is None:
        raise SignalExecutionPlanError(
            "no confirmed_pending leg exists to book",
            code="NO_CONFIRMED_PENDING",
        )
    aware_booked_at = _require_aware_datetime(booked_at, "booked_at")
    pending = plan.confirmed_pending
    next_seq = max((leg.leg_seq for leg in plan.legs), default=0) + 1
    new_leg = SignalPlanFillLeg(
        leg_id=_require_non_empty(leg_id, "leg_id"),
        plan_id=plan.plan_id,
        leg_seq=next_seq,
        manual_entry_id=_require_non_empty(manual_entry_id, "manual_entry_id"),
        shares=pending.shares,
        price=pending.price,
        executed_at=pending.executed_at,
        status="active",
        reversal_entry_id=None,
        created_at=aware_booked_at,
    )
    next_legs = (*plan.legs, new_leg)
    total_booked = sum(leg.shares for leg in next_legs if leg.status == "active")
    next_status: SignalPlanStatus = (
        "fully_booked" if total_booked == plan.planned_shares else "partially_booked"
    )
    updated = replace(
        plan,
        plan_version=plan.plan_version + 1,
        confirmed_pending=None,
        legs=next_legs,
        status=next_status,
        updated_at=aware_booked_at,
    )
    assert_share_conservation(updated)
    return updated, new_leg


def undo_last_active_leg(
    plan: SignalExecutionPlan,
    *,
    reversal_entry_id: str,
    updated_at: datetime,
    target_leg_id: str | None = None,
) -> tuple[SignalExecutionPlan, SignalPlanFillLeg, RestoredLegDraft]:
    """
    Mark the target tail active fill leg as reversed (never deleting rows).

    Strictly refused while ``confirmed_pending`` is non-None (confirmation isolation).
    When ``target_leg_id`` is supplied, it must match the latest active leg.
    """
    assert_share_conservation(plan)
    if plan.confirmed_pending is not None:
        raise SignalExecutionPlanError(
            "cannot undo last booked leg while a confirmed_pending leg awaits booking",
            code="CONFIRMATION_ISOLATION_VIOLATION",
        )
    rev_id = _require_non_empty(reversal_entry_id, "reversal_entry_id")
    active_indices = [
        idx for idx, leg in enumerate(plan.legs) if leg.status == "active"
    ]
    if not active_indices:
        raise SignalExecutionPlanError(
            "no active booked leg exists to undo",
            code="NO_ACTIVE_BOOKED_LEG",
        )
    target_idx = active_indices[-1]
    target_leg = plan.legs[target_idx]
    if target_leg_id is not None and target_leg.leg_id != target_leg_id:
        matching = next(
            (leg for leg in plan.legs if leg.leg_id == target_leg_id),
            None,
        )
        if matching is None:
            raise SignalExecutionPlanError(
                f"fill leg not found: {target_leg_id}",
                code="FILL_LEG_NOT_FOUND",
            )
        if matching.status == "reversed":
            raise SignalExecutionPlanError(
                f"fill leg already reversed: {target_leg_id}",
                code="FILL_LEG_ALREADY_REVERSED",
            )
        raise SignalExecutionPlanError(
            f"fill leg {target_leg_id} is not the latest active leg "
            f"({target_leg.leg_id})",
            code="NON_TAIL_LEG_REVERSAL",
        )
    reversed_leg = replace(
        target_leg,
        status="reversed",
        reversal_entry_id=rev_id,
    )
    updated_legs = tuple(
        reversed_leg if idx == target_idx else leg for idx, leg in enumerate(plan.legs)
    )
    remaining_active_shares = sum(
        leg.shares for leg in updated_legs if leg.status == "active"
    )
    next_status: SignalPlanStatus = (
        "partially_booked" if remaining_active_shares > 0 else "pending"
    )
    updated = replace(
        plan,
        plan_version=plan.plan_version + 1,
        legs=updated_legs,
        status=next_status,
        updated_at=_require_aware_datetime(updated_at, "updated_at"),
    )
    assert_share_conservation(updated)
    restored = RestoredLegDraft(
        shares=target_leg.shares,
        price=target_leg.price,
        executed_at=target_leg.executed_at,
        reversed_leg_id=target_leg.leg_id,
        reversal_entry_id=rev_id,
    )
    return updated, reversed_leg, restored


def stop_plan_remaining(
    plan: SignalExecutionPlan,
    *,
    reason: str,
    updated_at: datetime,
) -> SignalExecutionPlan:
    """Stop executing unconfirmed remaining shares without changing planned_shares."""
    assert_share_conservation(plan)
    if plan.confirmed_pending is not None:
        raise SignalExecutionPlanError(
            "cannot stop remaining shares while a confirmed_pending leg awaits booking",
            code="CONFIRMATION_ISOLATION_VIOLATION",
        )
    if plan.status in {"vetoed", "blocked", "fully_booked"}:
        raise SignalExecutionPlanError(
            f"cannot stop remaining shares in status {plan.status!r}",
            code="PLAN_STATUS_CONFLICT",
        )
    progress = compute_plan_progress(plan)
    if progress.actionable_remaining_shares <= 0:
        raise SignalExecutionPlanError(
            "no actionable remaining shares to stop",
            code="PLAN_STATUS_CONFLICT",
        )
    cleaned_reason = _require_non_empty(reason, "reason")
    aware_updated_at = _require_aware_datetime(updated_at, "updated_at")
    updated = replace(
        plan,
        plan_version=plan.plan_version + 1,
        stopped_remaining_shares=progress.remaining_shares,
        stopped_remaining_reason=cleaned_reason,
        stopped_at=aware_updated_at,
        updated_at=aware_updated_at,
    )
    assert_share_conservation(updated)
    return updated


def veto_signal_execution_plan(
    plan: SignalExecutionPlan,
    *,
    updated_at: datetime,
) -> SignalExecutionPlan:
    """Whole-plan veto; strictly blocked if confirmed_pending or booked legs exist."""
    assert_share_conservation(plan)
    if plan.confirmed_pending is not None:
        raise SignalExecutionPlanError(
            "cannot veto plan while a confirmed_pending leg awaits booking",
            code="CONFIRMATION_ISOLATION_VIOLATION",
        )
    progress = compute_plan_progress(plan)
    if progress.booked_shares > 0 or plan.status == "fully_booked":
        raise SignalExecutionPlanError(
            "cannot whole-plan veto once fill legs are booked; undo booked legs first",
            code="PLAN_HAS_BOOKED_LEGS",
        )
    if plan.status in {"vetoed", "blocked"}:
        raise SignalExecutionPlanError(
            f"cannot veto plan in status {plan.status!r}",
            code="PLAN_STATUS_CONFLICT",
        )
    updated = replace(
        plan,
        plan_version=plan.plan_version + 1,
        status="vetoed",
        updated_at=_require_aware_datetime(updated_at, "updated_at"),
    )
    assert_share_conservation(updated)
    return updated


def unveto_signal_execution_plan(
    plan: SignalExecutionPlan,
    *,
    updated_at: datetime,
) -> SignalExecutionPlan:
    """Restore a vetoed plan back to ``pending``."""
    assert_share_conservation(plan)
    if plan.status != "vetoed":
        raise SignalExecutionPlanError(
            f"cannot unveto plan in status {plan.status!r}",
            code="PLAN_STATUS_CONFLICT",
        )
    updated = replace(
        plan,
        plan_version=plan.plan_version + 1,
        status="pending",
        updated_at=_require_aware_datetime(updated_at, "updated_at"),
    )
    assert_share_conservation(updated)
    return updated
