"""Strict HTTP DTOs for signal execution plans, draft batches & batch simulation."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.json_schema import SkipJsonSchema


def _coerce_optional_decimal(value: object) -> object:
    if (
        value is not None
        and isinstance(value, (int, float, str))
        and not isinstance(value, bool)
    ):
        return Decimal(str(value))
    return value


__all__ = [
    "BatchHoldingRequest",
    "BatchSignalItemRequest",
    "BatchSimulateRequest",
    "BatchSimulateResponse",
    "BookSignalPlanLegRequest",
    "BookSignalPlanLegResponse",
    "ConfirmSignalPlanLegRequest",
    "ConfirmedPendingLegResponse",
    "IndustryExposureDeltaResponse",
    "LeaveOneOutCashOptionResponse",
    "MutuallyExclusiveScenarioLegResponse",
    "OrderDraftBatchItem",
    "OrderDraftBatchListResponse",
    "OrderDraftBatchResponse",
    "OrderDraftCashSummary",
    "RestoredLegDraftResponse",
    "SameOriginComparisonResponse",
    "SaveOrderDraftBatchRequest",
    "SignalPlanDetailResponse",
    "SignalPlanFillLegResponse",
    "SignalPlanListResponse",
    "SignalPlanProgressResponse",
    "SinglePositionRiskCheckResponse",
    "StopSignalPlanRemainingRequest",
    "UndoLastSignalPlanLegRequest",
    "UndoLastSignalPlanLegResponse",
    "UnvetoSignalPlanRequest",
    "UpsertSignalPlanRequest",
    "VetoPreviewRequest",
    "VetoPreviewResponse",
    "VetoSignalPlanRequest",
    "WithdrawSignalPlanConfirmRequest",
    "WithdrawSignalPlanConfirmResponse",
]

_REQUEST_CONFIG = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_RESPONSE_CONFIG = ConfigDict(strict=True, frozen=True, from_attributes=True)

type SignalPlanSideLiteral = Literal["buy", "sell"]
type SignalPlanStatusLiteral = Literal[
    "pending",
    "partially_booked",
    "fully_booked",
    "vetoed",
    "blocked",
]
type FillLegStatusLiteral = Literal["active", "reversed"]
type VetoPreviewModeLiteral = Literal["single_view", "in_batch", "not_in_batch"]
type CashBasisLiteral = Literal["pre_booking", "includes_booked"]


class ConfirmedPendingLegResponse(BaseModel):
    """Confirmed-but-unbooked fill leg snapshot (zero ledger writes until booked)."""

    model_config = _RESPONSE_CONFIG

    shares: int
    price: Decimal
    executed_at: str
    confirmed_at: datetime = Field(strict=False)


class SignalPlanFillLegResponse(BaseModel):
    """One immutable fill leg booked into the Manual ledger (active or reversed)."""

    model_config = _RESPONSE_CONFIG

    leg_id: str
    plan_id: str
    leg_seq: int
    manual_entry_id: str
    shares: int
    price: Decimal
    executed_at: str
    status: FillLegStatusLiteral
    reversal_entry_id: str | None
    created_at: datetime = Field(strict=False)


class SignalPlanProgressResponse(BaseModel):
    """Canonical share conservation decomposition & label shared across all 7 views."""

    model_config = _RESPONSE_CONFIG

    planned_shares: int
    booked_shares: int
    confirmed_pending_shares: int
    remaining_shares: int
    active_leg_count: int
    total_leg_count: int
    progress_label: str
    status: SignalPlanStatusLiteral
    stopped_remaining_shares: int = 0
    stopped_remaining_reason: str | None = None
    actionable_remaining_shares: int = 0


class SignalPlanDetailResponse(BaseModel):
    """Signal execution plan with fill legs, confirmed pending leg, and progress."""

    model_config = _RESPONSE_CONFIG

    plan_id: str
    account_id: str
    signal_date: str
    basis_close_date: str
    earliest_executable_date: str
    instrument_id: int
    side: SignalPlanSideLiteral
    planned_shares: int
    plan_price: Decimal
    stop_price: Decimal | None
    target_price: Decimal | None
    risk_1r: Decimal | None
    plan_version: int
    status: SignalPlanStatusLiteral
    confirmed_pending: ConfirmedPendingLegResponse | None
    legs: tuple[SignalPlanFillLegResponse, ...]
    progress: SignalPlanProgressResponse
    created_at: datetime = Field(strict=False)
    updated_at: datetime = Field(strict=False)
    signal_id: str | None = None
    strategy_id: str | None = None
    stopped_remaining_shares: int = 0
    stopped_remaining_reason: str | None = None
    stopped_at: datetime | None = Field(default=None, strict=False)


class SignalPlanListResponse(BaseModel):
    """List of signal execution plans."""

    model_config = _RESPONSE_CONFIG

    plans: tuple[SignalPlanDetailResponse, ...]
    ledger_hash: str | None = None


class UpsertSignalPlanRequest(BaseModel):
    """Create a new signal execution plan or resize an existing unconfirmed plan."""

    model_config = _REQUEST_CONFIG

    plan_id: str | None = Field(default=None, min_length=1, max_length=128)
    account_id: str = Field(min_length=1, max_length=128)
    signal_date: date = Field(strict=False)
    basis_close_date: date = Field(strict=False)
    earliest_executable_date: date = Field(strict=False)
    instrument_id: int = Field(gt=0)
    side: SignalPlanSideLiteral
    planned_shares: int = Field(gt=0)
    plan_price: Decimal = Field(gt=0, strict=False)
    stop_price: Decimal | None = Field(default=None, gt=0, strict=False)
    target_price: Decimal | None = Field(default=None, gt=0, strict=False)
    risk_1r: Decimal | None = Field(default=None, gt=0, strict=False)
    status: Literal["pending", "blocked"] = "pending"
    signal_id: str | None = Field(default=None, min_length=1, max_length=256)
    strategy_id: str | None = Field(default=None, min_length=1, max_length=128)


class ConfirmSignalPlanLegRequest(BaseModel):
    """Confirm one executed leg into ``confirmed_pending`` without touching ledger."""

    model_config = _REQUEST_CONFIG

    shares: int = Field(gt=0)
    price: Decimal = Field(gt=0, strict=False)
    executed_at: str = Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$")
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_plan_version: int | None = Field(default=None, ge=1)


class WithdrawSignalPlanConfirmRequest(BaseModel):
    """Required ownership/version guards when withdrawing ``confirmed_pending``."""

    model_config = _REQUEST_CONFIG

    account_id: str = Field(min_length=1, max_length=128, pattern=r"\S")
    expected_plan_version: int = Field(ge=1)


class StopSignalPlanRemainingRequest(BaseModel):
    """Stop executing unconfirmed remaining shares without changing planned_shares."""

    model_config = _REQUEST_CONFIG

    reason: str = Field(min_length=1, max_length=500)
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_plan_version: int | None = Field(default=None, ge=1)


class VetoSignalPlanRequest(BaseModel):
    """Optional ownership/version guards & atomic ``signal_veto`` payload."""

    model_config = _REQUEST_CONFIG

    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_plan_version: int | None = Field(default=None, ge=1)
    signal_id: str | None = Field(default=None, min_length=1, max_length=256)
    strategy_id: str | None = Field(default=None, min_length=1, max_length=128)
    signal_weight: float | None = Field(default=None, ge=0.0, strict=False)
    veto_reason_code: str | None = Field(default=None, min_length=1, max_length=128)
    veto_tags: list[str] = Field(default_factory=list, max_length=16)
    note: str = Field(default="", max_length=2000)
    ticker: str = Field(default="", max_length=32)


class UnvetoSignalPlanRequest(BaseModel):
    """Optional ownership/version guards when unvetoing a signal plan."""

    model_config = _REQUEST_CONFIG

    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_plan_version: int | None = Field(default=None, ge=1)


class WithdrawSignalPlanConfirmResponse(BaseModel):
    """Outcome of clearing ``confirmed_pending`` (zero Manual ledger writes)."""

    model_config = _RESPONSE_CONFIG

    plan: SignalPlanDetailResponse
    cleared_shares: int
    cleared_price: Decimal
    cleared_executed_at: str


class BookSignalPlanLegRequest(BaseModel):
    """Book the currently confirmed pending leg into the immutable Manual ledger."""

    model_config = _REQUEST_CONFIG

    actor: str = Field(default="trader", min_length=1, max_length=128)
    trade_date: date | None = Field(default=None, strict=False)
    settlement_date: date | None = Field(default=None, strict=False)
    fees: Decimal = Field(default=Decimal("0"), ge=0, strict=False)
    tax: Decimal = Field(default=Decimal("0"), ge=0, strict=False)
    note: str = Field(default="", max_length=2000)
    tags: list[str] = Field(default_factory=list, max_length=16)
    signal_id: str | None = Field(default=None, min_length=1, max_length=256)
    executed_at: (
        Annotated[str, Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]$")]
        | SkipJsonSchema[None]
    ) = None
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_plan_version: int | None = Field(default=None, ge=1)
    external_reference: str | None = Field(default=None, min_length=1, max_length=512)

    @field_validator("executed_at")
    @classmethod
    def _require_time_if_supplied(cls, value: str | None) -> str:
        if value is None:
            raise ValueError(
                "Omit executed_at to keep the confirmed time, or provide HH:MM:SS"
            )
        return value


class BookSignalPlanLegResponse(BaseModel):
    """Outcome of booking ``confirmed_pending`` into the Manual ledger."""

    model_config = _RESPONSE_CONFIG

    plan: SignalPlanDetailResponse
    booked_leg: SignalPlanFillLegResponse


class UndoLastSignalPlanLegRequest(BaseModel):
    """Reverse the target active booked leg via immutable Manual ``REVERSAL`` event."""

    model_config = _REQUEST_CONFIG

    actor: str = Field(default="trader", min_length=1, max_length=128)
    trade_date: date | None = Field(default=None, strict=False)
    settlement_date: date | None = Field(default=None, strict=False)
    note: str = Field(default="", max_length=2000)
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_plan_version: int | None = Field(default=None, ge=1)
    target_leg_id: str | None = Field(default=None, min_length=1, max_length=256)


class RestoredLegDraftResponse(BaseModel):
    """Editable fill draft restored after reversing the last active booked leg."""

    model_config = _RESPONSE_CONFIG

    shares: int
    price: Decimal
    executed_at: str
    reversed_leg_id: str
    reversal_entry_id: str


class UndoLastSignalPlanLegResponse(BaseModel):
    """Outcome of reversing the last active booked leg & restoring its draft."""

    model_config = _RESPONSE_CONFIG

    plan: SignalPlanDetailResponse
    reversed_leg: SignalPlanFillLegResponse
    restored_draft: RestoredLegDraftResponse


class OrderDraftBatchItem(BaseModel):
    """Typed non-ledger order draft batch line item."""

    model_config = ConfigDict(extra="ignore", frozen=True, from_attributes=True)

    plan_id: str | None = Field(default=None, min_length=1, max_length=128)
    instrument_id: int | None = Field(default=None, gt=0)
    ticker: str | None = Field(default=None, max_length=32)
    name: str | None = Field(default=None, max_length=128)
    side: SignalPlanSideLiteral | None = None
    shares: int | None = Field(default=None, ge=0)
    planned_shares: int | None = Field(default=None, ge=0)
    booked_shares: int | None = Field(default=None, ge=0)
    confirmed_pending_shares: int | None = Field(default=None, ge=0)
    confirmed_pending_price: Decimal | None = Field(default=None, gt=0)
    remaining_unconfirmed_shares: int | None = Field(default=None, ge=0)
    plan_price: Decimal | None = Field(default=None, gt=0)
    stop_price: Decimal | None = Field(default=None, gt=0)
    industry: str | None = Field(default=None, max_length=128)
    draft_leg_shares: int | None = Field(default=None, ge=0)
    draft_leg_price: Decimal | None = Field(default=None, gt=0)

    @field_validator(
        "confirmed_pending_price",
        "plan_price",
        "stop_price",
        "draft_leg_price",
        mode="before",
    )
    @classmethod
    def _coerce_decimals(cls, value: object) -> object:
        return _coerce_optional_decimal(value)


class OrderDraftCashSummary(BaseModel):
    """Typed non-ledger batch cash simulation summary."""

    model_config = ConfigDict(extra="ignore", frozen=True, from_attributes=True)

    starting_cash: Decimal | None = None
    baseline_confirmed_cash: Decimal | None = None
    full_batch_cash: Decimal | None = None
    full_batch_is_shortfall: bool | None = None
    full_batch_shortfall_amount: Decimal | None = None
    conflict_count: int | None = Field(default=None, ge=0)
    var_status: Literal["uncomputed"] | None = None
    stress_status: Literal["uncomputed"] | None = None

    @field_validator(
        "starting_cash",
        "baseline_confirmed_cash",
        "full_batch_cash",
        "full_batch_shortfall_amount",
        mode="before",
    )
    @classmethod
    def _coerce_decimals(cls, value: object) -> object:
        return _coerce_optional_decimal(value)


class SaveOrderDraftBatchRequest(BaseModel):
    """Persist one non-ledger batch draft receipt in ``workstation.sqlite``."""

    model_config = _REQUEST_CONFIG

    batch_id: str | None = Field(default=None, min_length=1, max_length=128)
    account_id: str = Field(min_length=1, max_length=128)
    signal_date: date = Field(strict=False)
    items: list[OrderDraftBatchItem] = Field(default_factory=list, max_length=500)
    cash_summary: OrderDraftCashSummary = Field(default_factory=OrderDraftCashSummary)


class OrderDraftBatchResponse(BaseModel):
    """One persisted non-ledger order draft batch receipt."""

    model_config = _RESPONSE_CONFIG

    batch_id: str
    account_id: str
    signal_date: str
    items: tuple[OrderDraftBatchItem, ...]
    cash_summary: OrderDraftCashSummary
    created_at: datetime = Field(strict=False)
    updated_at: datetime = Field(strict=False)


class OrderDraftBatchListResponse(BaseModel):
    """List of saved non-ledger order draft batches."""

    model_config = _RESPONSE_CONFIG

    batches: tuple[OrderDraftBatchResponse, ...]


class BatchHoldingRequest(BaseModel):
    """Existing portfolio holding market value and SW L1 industry."""

    model_config = _REQUEST_CONFIG

    instrument_id: int = Field(gt=0)
    market_value: float = Field(ge=0.0, strict=False)
    industry: str = Field(default="Unclassified", max_length=128)


class BatchSignalItemRequest(BaseModel):
    """One persisted plan reference or custom draft signal item for simulation."""

    model_config = _REQUEST_CONFIG

    signal_id: str | None = Field(default=None, min_length=1, max_length=256)
    strategy_id: str | None = Field(default=None, min_length=1, max_length=128)
    expected_stopped_shares: int | None = Field(default=None, ge=0)
    proposed_shares: int | None = Field(default=None, ge=0)
    proposed_stop: Decimal | None = Field(
        default=None, gt=0, strict=False, decimal_places=3, max_digits=16
    )
    plan_id: str | None = Field(default=None, min_length=1, max_length=128)
    instrument_id: int | None = Field(default=None, gt=0)
    ticker: str = Field(default="", max_length=32)
    name: str = Field(default="", max_length=128)
    side: SignalPlanSideLiteral | None = None
    planned_shares: int | None = Field(default=None, gt=0)
    booked_shares: int | None = Field(default=None, ge=0)
    confirmed_pending_shares: int | None = Field(default=None, ge=0)
    confirmed_pending_price: float | None = Field(default=None, gt=0.0, strict=False)
    remaining_unconfirmed_shares: int | None = Field(default=None, ge=0)
    plan_price: float | None = Field(default=None, gt=0.0, strict=False)
    stop_price: float | None = Field(default=None, gt=0.0, strict=False)
    industry: str | None = Field(default=None, max_length=128)
    draft_leg_shares: int | None = Field(default=None, ge=0)
    draft_leg_price: float | None = Field(default=None, gt=0.0, strict=False)
    exclude_unconfirmed_remaining: bool = False
    expected_plan_version: int | None = Field(default=None, ge=1)


class OrderCheckRequest(BaseModel):
    """Explicit request to qualify an offline basket at the stated fee assumption."""

    model_config = _REQUEST_CONFIG
    signal_date: date = Field(strict=False)
    fee_rate: Decimal = Field(
        ge=0, le=1, strict=False, max_digits=12, decimal_places=10
    )


class CheckedOrderResponse(BaseModel):
    """One candidate order. The entire basket must pass before any row is usable."""

    model_config = _RESPONSE_CONFIG
    instrument_id: int
    plan_id: str | None
    ticker: str
    name: str
    side: SignalPlanSideLiteral
    quantity: int
    price: Decimal
    price_increment: Decimal
    estimated_fee: Decimal


class OrderCheckResponse(BaseModel):
    """Cash and declaration diagnostics, separate from hypothetical sale proceeds."""

    model_config = _RESPONSE_CONFIG
    signal_date: date
    fee_rate: Decimal
    rows: tuple[CheckedOrderResponse, ...]
    reasons: tuple[str, ...]
    pending_buy_reserve: Decimal
    required_cash: Decimal
    shortfall: Decimal


class BatchSimulateRequest(BaseModel):
    """Deterministic batch cash, leave-one-out, 4dp 1R, and SW L1 simulation request."""

    model_config = _REQUEST_CONFIG

    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    as_of_date: date | None = Field(default=None, strict=False)
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    lake_generation_id: int | None = Field(default=None, ge=0)
    expected_ledger_hash: str | None = Field(default=None, min_length=1)
    starting_cash: float | None = Field(default=None, strict=False)
    total_equity: float | None = Field(default=None, gt=0.0, strict=False)
    holdings: list[BatchHoldingRequest] | None = Field(default=None, max_length=500)
    items: list[BatchSignalItemRequest] = Field(default_factory=list, max_length=500)
    focus_plan_id: str | None = Field(default=None, min_length=1, max_length=128)
    focus_instrument_id: int | None = Field(default=None, gt=0)
    order_check: OrderCheckRequest | None = None
    single_risk_1r_budget_rate: float = Field(
        default=0.01, gt=0.0, le=1.0, strict=False
    )
    max_industry_weight: float = Field(default=0.30, gt=0.0, le=1.0, strict=False)
    starting_cash_includes_booked: bool | None = None


class LeaveOneOutCashOptionResponse(BaseModel):
    """Leave-one-out cash comparison removing ONLY remaining_unconfirmed_shares."""

    model_config = _RESPONSE_CONFIG

    plan_id: str | None
    instrument_id: int
    ticker: str
    name: str
    side: SignalPlanSideLiteral
    fixed_confirmed_shares: int
    fixed_cash_delta: float
    removable_shares: int
    can_remove: bool
    cash_delta_if_removed: float
    cash_after_removing: float
    is_shortfall: bool
    shortfall_amount: float


class SinglePositionRiskCheckResponse(BaseModel):
    """4-decimal-place 1R risk check + SW L1 industry concentration check."""

    model_config = _RESPONSE_CONFIG

    plan_id: str | None
    instrument_id: int
    ticker: str
    side: SignalPlanSideLiteral
    shares: int
    price: Decimal
    stop_price: Decimal | None
    risk_1r_cny: Decimal | None
    risk_1r_rate: float | None
    risk_1r_budget_cny: Decimal
    risk_1r_excess_cny: Decimal
    exceeds_1r_budget: bool
    industry: str
    industry_weight_after: float
    industry_limit_weight: float
    industry_excess_weight: float
    exceeds_industry_limit: bool

    @field_validator(
        "price",
        "stop_price",
        "risk_1r_cny",
        "risk_1r_budget_cny",
        "risk_1r_excess_cny",
        mode="before",
    )
    @classmethod
    def _coerce_decimals(cls, value: object) -> object:
        return _coerce_optional_decimal(value)


class IndustryExposureDeltaResponse(BaseModel):
    """SW L1 industry weight before batch, confirmed baseline, and post-batch."""

    model_config = _RESPONSE_CONFIG

    industry: str
    pre_batch_value: float
    baseline_confirmed_value: float
    post_batch_value: float
    pre_batch_weight: float
    baseline_confirmed_weight: float
    post_batch_weight: float
    limit_weight: float
    excess_weight: float
    exceeds_limit: bool


class MutuallyExclusiveScenarioLegResponse(BaseModel):
    """One mutually exclusive scenario from the same starting cash."""

    model_config = _RESPONSE_CONFIG

    label: str
    shares: int
    price: float
    cash_delta: float
    ending_cash: float
    industry_weight_after: float


class SameOriginComparisonResponse(BaseModel):
    """Same-starting-point mutually exclusive comparison: this leg vs whole plan."""

    model_config = _RESPONSE_CONFIG

    plan_id: str | None
    instrument_id: int
    starting_cash: float
    cash_basis: CashBasisLiteral
    mutually_exclusive: Literal[True]
    this_leg_scenario: MutuallyExclusiveScenarioLegResponse
    whole_plan_scenario: MutuallyExclusiveScenarioLegResponse


class BatchSimulateResponse(BaseModel):
    """Deterministic batch simulation response with honest uncomputed VaR/stress."""

    model_config = _RESPONSE_CONFIG

    phase: Literal["PRE_OPEN", "POST_CLOSE"]
    as_of_date: date | None
    lake_generation_id: int = Field(ge=0)
    account_id: str | None
    ledger_hash: str | None
    order_check: OrderCheckResponse | None = None
    starting_cash: float
    cash_basis: CashBasisLiteral
    baseline_confirmed_cash: float
    buys_first_cash: float
    full_batch_cash: float
    full_batch_is_shortfall: bool
    full_batch_shortfall_amount: float
    leave_one_out_cash_options: tuple[LeaveOneOutCashOptionResponse, ...]
    single_position_risks: tuple[SinglePositionRiskCheckResponse, ...]
    industry_exposures: tuple[IndustryExposureDeltaResponse, ...]
    conflict_count: int
    same_origin_comparison: SameOriginComparisonResponse | None
    is_valuation_complete: bool | None
    var_status: Literal["uncomputed"]
    stress_status: Literal["uncomputed"]
    var_value: None
    stress_value: None


class VetoPreviewRequest(BaseModel):
    """Request to preview veto cash, industry, and conflict impact across 3 modes."""

    model_config = _REQUEST_CONFIG

    mode: VetoPreviewModeLiteral
    target: BatchSignalItemRequest
    batch_items: list[BatchSignalItemRequest] = Field(
        default_factory=list, max_length=500
    )
    account_id: str | None = Field(default=None, min_length=1, max_length=128)
    as_of_date: date | None = Field(default=None, strict=False)
    phase: Literal["PRE_OPEN", "POST_CLOSE"] = "POST_CLOSE"
    starting_cash: float | None = Field(default=None, strict=False)
    total_equity: float | None = Field(default=None, gt=0.0, strict=False)
    holdings: list[BatchHoldingRequest] | None = Field(default=None, max_length=500)
    single_risk_1r_budget_rate: float = Field(
        default=0.01, gt=0.0, le=1.0, strict=False
    )
    max_industry_weight: float = Field(default=0.30, gt=0.0, le=1.0, strict=False)


class VetoPreviewResponse(BaseModel):
    """Veto preview distinguishing single_view, in_batch, and not_in_batch impact."""

    model_config = _RESPONSE_CONFIG

    mode: VetoPreviewModeLiteral
    plan_id: str | None
    instrument_id: int
    can_veto: bool
    block_reason: str | None
    batch_cash_before: float | None
    batch_cash_after: float | None
    batch_cash_delta: float
    standalone_cash_before: float
    standalone_cash_after: float
    standalone_cash_delta: float
    industry: str
    industry_weight_before: float | None
    industry_weight_after: float | None
    industry_weight_delta: float | None
    standalone_industry_weight_delta: float | None
    conflict_count_before: int | None
    conflict_count_after: int | None
    conflict_count_delta: int | None
    var_status: Literal["uncomputed"]
    stress_status: Literal["uncomputed"]
