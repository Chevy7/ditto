"""
Append-only account ledger contracts and canonical event construction.

The three account kinds are deliberately distinct facts:

* ``MODEL`` is a versioned target portfolio and never accepts ledger events.
* ``PAPER`` is driven by the system's simulated execution facts.
* ``MANUAL`` is driven by user-recorded external-account facts.

Persistence belongs to execution. This module owns immutable event contracts,
validation, hashing, and the journal port; projections live in account_projection.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from enum import StrEnum
from hashlib import sha256
from typing import Final, Protocol, cast, runtime_checkable

from ditto_kernel.identity import InstrumentId
from ditto_kernel.trade_tags import normalize_trade_tags

from ditto_portfolio.errors import PortfolioError

__all__ = [
    "DIVIDEND_TAX_IDEMPOTENCY_PREFIX",
    "AccountDefinition",
    "AccountEvent",
    "AccountEventDraft",
    "AccountEventJournalPort",
    "AccountEventSource",
    "AccountEventType",
    "AccountKind",
    "AccountLedgerChronologyConflict",
    "AccountLedgerError",
    "AccountLedgerRevisionConflict",
    "FlowPosition",
    "ManualAccountEvent",
    "ManualCorrectionEvent",
    "ManualLedgerEvent",
    "ManualReversalEvent",
    "create_account_event",
    "ledger_hash",
    "ledger_hash_from_event_hashes",
    "verify_account_event_hash",
]


_MONEY_QUANTUM = Decimal("0.01")
_PRICE_QUANTUM = Decimal("0.0001")
_QUANTITY_QUANTUM = Decimal("0.0001")
_ZERO = Decimal("0")


class AccountLedgerError(PortfolioError):
    """The immutable account-ledger contract was violated."""


class AccountLedgerRevisionConflict(AccountLedgerError):
    """The account stream moved past the revision one append was validated against."""


class AccountLedgerChronologyConflict(AccountLedgerError):
    """An append would trail events dated after it in the account stream."""


class AccountKind(StrEnum):
    """Permanent semantic identity of a portfolio/account."""

    MODEL = "model"
    PAPER = "paper"
    MANUAL = "manual"


class AccountEventSource(StrEnum):
    """Authority that produced an account event."""

    MANUAL_ENTRY = "manual_entry"
    FILE_IMPORT = "file_import"
    PAPER_ENGINE = "paper_engine"


class FlowPosition(StrEnum):
    """
    Declared position of an external cash flow relative to the day close.

    Legacy events carry ``None``; their timing is unknown and return
    calculations must fail that sub-period closed instead of guessing.
    """

    START_OF_DAY = "start_of_day"
    END_OF_DAY = "end_of_day"
    INTRADAY = "intraday"


class AccountEventType(StrEnum):
    """Append-only v1 account event vocabulary."""

    OPENING_CASH = "opening_cash"
    OPENING_POSITION = "opening_position"
    BUY = "buy"
    SELL = "sell"
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    FEE = "fee"
    TAX = "tax"
    INTEREST = "interest"
    DIVIDEND = "dividend"
    TRANSFER_IN = "transfer_in"
    TRANSFER_OUT = "transfer_out"
    SPLIT = "split"
    MERGE = "merge"
    OTHER_CORPORATE_ACTION = "other_corporate_action"
    REVERSAL = "reversal"
    CORRECTION = "correction"


_TRADE_TYPES = frozenset({AccountEventType.BUY, AccountEventType.SELL})
_EXTERNAL_FLOW_TYPES = frozenset(
    {AccountEventType.DEPOSIT, AccountEventType.WITHDRAWAL}
)
_POSITION_IN_TYPES = frozenset(
    {AccountEventType.OPENING_POSITION, AccountEventType.TRANSFER_IN}
)
_POSITION_OUT_TYPES = frozenset({AccountEventType.TRANSFER_OUT})
_CASH_IN_TYPES = frozenset(
    {
        AccountEventType.OPENING_CASH,
        AccountEventType.DEPOSIT,
        AccountEventType.INTEREST,
        AccountEventType.DIVIDEND,
    }
)
_CASH_OUT_TYPES = frozenset(
    {AccountEventType.WITHDRAWAL, AccountEventType.FEE, AccountEventType.TAX}
)
_CORPORATE_ACTION_TYPES = frozenset(
    {
        AccountEventType.SPLIT,
        AccountEventType.MERGE,
        AccountEventType.OTHER_CORPORATE_ACTION,
    }
)
_BUSINESS_TYPES = (
    _TRADE_TYPES
    | _POSITION_IN_TYPES
    | _POSITION_OUT_TYPES
    | _CASH_IN_TYPES
    | _CASH_OUT_TYPES
    | _CORPORATE_ACTION_TYPES
)

# Cross-module implementation support for ``account_projection``.  These names
# intentionally stay out of ``__all__``: they are stable inside the portfolio
# package without becoming part of the account-ledger public contract.
LEDGER_ZERO = _ZERO
LEDGER_TRADE_TYPES = _TRADE_TYPES
LEDGER_POSITION_IN_TYPES = _POSITION_IN_TYPES
LEDGER_POSITION_OUT_TYPES = _POSITION_OUT_TYPES
LEDGER_CASH_IN_TYPES = _CASH_IN_TYPES
LEDGER_CASH_OUT_TYPES = _CASH_OUT_TYPES
LEDGER_CORPORATE_ACTION_TYPES = _CORPORATE_ACTION_TYPES
LEDGER_BUSINESS_TYPES = _BUSINESS_TYPES


@dataclass(frozen=True, kw_only=True)
class AccountDefinition:
    """Immutable account identity; changing kind means creating another account."""

    account_id: str
    kind: AccountKind
    name: str
    opened_at: datetime
    currency: str = "CNY"

    def __post_init__(self) -> None:
        """Validate immutable account identity fields."""
        if not self.account_id.strip():
            raise AccountLedgerError("account_id must be non-empty")
        if not self.name.strip():
            raise AccountLedgerError("account name must be non-empty")
        if self.opened_at.tzinfo is None:
            raise AccountLedgerError("opened_at must be timezone-aware")
        if self.currency != "CNY":
            raise AccountLedgerError("v1 account currency must be CNY")

    def assert_accepts(self, event: AccountEvent) -> None:
        """Reject implicit account conversion or cross-account event mixing."""
        if event.account_id != self.account_id:
            raise AccountLedgerError("account_id mismatch")
        if event.account_kind is not self.kind:
            raise AccountLedgerError("account kind mismatch")
        if self.kind is AccountKind.MODEL:
            raise AccountLedgerError("MODEL portfolios do not accept ledger events")
        expected_source = (
            AccountEventSource.PAPER_ENGINE if self.kind is AccountKind.PAPER else None
        )
        if expected_source is not None and event.source is not expected_source:
            raise AccountLedgerError("PAPER events must come from paper_engine")
        if (
            self.kind is AccountKind.MANUAL
            and event.source is AccountEventSource.PAPER_ENGINE
        ):
            raise AccountLedgerError("MANUAL events cannot come from paper_engine")


@dataclass(frozen=True, kw_only=True)
class AccountEventDraft:
    """Unhashed event payload accepted by :func:`create_account_event`."""

    event_type: AccountEventType
    event_id: str
    trade_date: str
    settlement_date: str
    recorded_at: datetime
    idempotency_key: str
    actor: str
    source: AccountEventSource
    instrument_id: InstrumentId | None = None
    ticker: str | None = None
    currency: str = "CNY"
    quantity: Decimal = _ZERO
    price: Decimal = _ZERO
    gross_amount: Decimal = _ZERO
    fees: Decimal = _ZERO
    tax: Decimal = _ZERO
    net_cash: Decimal | None = None
    flow_position: FlowPosition | None = None
    note: str = ""
    attachment_refs: tuple[str, ...] = ()
    external_reference: str | None = None
    reverses_event_id: str | None = None
    corrects_event_id: str | None = None
    replacement_event_type: AccountEventType | None = None
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    executed_at: str | None = None
    acquired_date: str | None = None
    holding_period_tier: str | None = None
    holding_tier_as_of_date: str | None = None
    cum_taxable_div_per_share: Decimal | None = None
    dividend_basis_status: str | None = None


@dataclass(frozen=True, kw_only=True)
class AccountEvent:
    """Canonical immutable ledger event shared by PAPER and MANUAL accounts."""

    event_id: str
    account_id: str
    account_kind: AccountKind
    event_type: AccountEventType
    trade_date: str
    settlement_date: str
    recorded_at: datetime
    idempotency_key: str
    actor: str
    source: AccountEventSource
    instrument_id: InstrumentId | None
    ticker: str | None = None
    currency: str
    quantity: Decimal
    price: Decimal
    gross_amount: Decimal
    fees: Decimal
    tax: Decimal
    net_cash: Decimal
    flow_position: FlowPosition | None = None
    note: str
    attachment_refs: tuple[str, ...]
    external_reference: str | None
    reverses_event_id: str | None
    corrects_event_id: str | None
    replacement_event_type: AccountEventType | None
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    executed_at: str | None = None
    acquired_date: str | None = None
    holding_period_tier: str | None = None
    holding_tier_as_of_date: str | None = None
    cum_taxable_div_per_share: Decimal | None = None
    dividend_basis_status: str | None = None
    event_hash: str

    @property
    def security_transfer_value(self) -> Decimal:
        """Value an in-kind transfer without changing the signed journal payload."""
        return security_value(
            gross=self.gross_amount, quantity=self.quantity, price=self.price
        )

    @property
    def position_inflow_cost(self) -> Decimal:
        """Cost contributed by a purchase or in-kind acquisition, including buy fees."""
        if (self.replacement_event_type or self.event_type) is AccountEventType.BUY:
            return ledger_money(self.gross_amount + self.fees + self.tax)
        return self.security_transfer_value


def security_value(*, gross: Decimal, quantity: Decimal, price: Decimal) -> Decimal:
    """Value a security transfer with optional gross in the ledger's money scale."""
    return gross or ledger_money(quantity * price)


@dataclass(frozen=True, kw_only=True)
class ManualLedgerEvent(AccountEvent):
    """A normal MANUAL account business event."""


@dataclass(frozen=True, kw_only=True)
class ManualReversalEvent(AccountEvent):
    """An append-only reversal referencing a prior event."""


@dataclass(frozen=True, kw_only=True)
class ManualCorrectionEvent(AccountEvent):
    """An append-only replacement for a prior business event."""


type ManualAccountEvent = (
    ManualLedgerEvent | ManualReversalEvent | ManualCorrectionEvent
)


@runtime_checkable
class AccountEventJournalPort(Protocol):
    """Persistence-neutral append-only account journal contract."""

    def create_account(self, account: AccountDefinition) -> AccountDefinition:
        """Create an immutable account identity, or return the exact existing one."""
        ...

    def get_account(self, account_id: str) -> AccountDefinition | None:
        """Read one exact account identity."""
        ...

    def list_accounts(self) -> tuple[AccountDefinition, ...]:
        """Read every account identity in deterministic id order."""
        ...

    def append(self, event: AccountEvent) -> AccountEvent:
        """Append one event atomically; existing rows may never be overwritten."""
        ...

    def append_manual_if_revision(
        self, events: tuple[AccountEvent, ...], *, expected_ledger_hash: str
    ) -> None:
        """Atomically append one validated MANUAL batch, including legal backfills."""
        ...

    def append_if_revision(
        self,
        event: AccountEvent,
        *,
        expected_ledger_hash: str,
    ) -> AccountEvent:
        """
        Append only when the account stream still hashes to ``expected_ledger_hash``.

        The revision check and the insert must commit in one transaction so a
        concurrent append invalidates this one instead of racing past it.
        """
        ...

    def get_event(self, account_id: str, event_id: str) -> AccountEvent | None:
        """Read one exact immutable event."""
        ...

    def find_by_idempotency_key(
        self,
        account_id: str,
        idempotency_key: str,
    ) -> AccountEvent | None:
        """Resolve an idempotent command receipt."""
        ...

    def list_events(self, account_id: str) -> tuple[AccountEvent, ...]:
        """Read the complete event stream in append order."""
        ...


def _attach_optional_phase3_fields(
    values: dict[str, object],
    draft: AccountEventDraft,
) -> tuple[
    Decimal | None,
    Decimal | None,
    Decimal | None,
    Decimal | None,
    tuple[str, ...],
    str | None,
    str | None,
]:
    normalized_planned_entry = (
        _price(draft.planned_entry) if draft.planned_entry is not None else None
    )
    normalized_planned_stop = (
        _price(draft.planned_stop) if draft.planned_stop is not None else None
    )
    normalized_planned_target = (
        _price(draft.planned_target) if draft.planned_target is not None else None
    )
    normalized_risk_1r = _money(draft.risk_1r) if draft.risk_1r is not None else None
    normalized_tags = _normalize_tags(draft.tags)
    normalized_signal_id = _normalize_optional_id(draft.signal_id, "signal_id")
    normalized_executed_at = _normalize_executed_at(draft.executed_at)
    # Absent-when-unset keeps all pre-Phase-3/4/C3 event hashes byte-stable.
    for key, val in (
        ("planned_entry", normalized_planned_entry),
        ("planned_stop", normalized_planned_stop),
        ("planned_target", normalized_planned_target),
        ("risk_1r", normalized_risk_1r),
        ("signal_id", normalized_signal_id),
        ("executed_at", normalized_executed_at),
    ):
        if val is not None:
            values[key] = val
    if normalized_tags:
        values["tags"] = normalized_tags
    normalized_cum_div = (
        _price(draft.cum_taxable_div_per_share)
        if draft.cum_taxable_div_per_share is not None
        else None
    )
    for opt_key, opt_val in (
        ("acquired_date", draft.acquired_date),
        ("holding_period_tier", draft.holding_period_tier),
        ("holding_tier_as_of_date", draft.holding_tier_as_of_date),
        ("cum_taxable_div_per_share", normalized_cum_div),
        ("dividend_basis_status", draft.dividend_basis_status),
    ):
        if opt_val is not None:
            values[opt_key] = opt_val
    if draft.acquired_date is not None:
        acq_dt = _parse_date(draft.acquired_date, "acquired_date")
        trd_dt = _parse_date(draft.trade_date, "trade_date")
        if acq_dt > trd_dt:
            raise AccountLedgerError(
                f"acquired_date {draft.acquired_date} cannot exceed "
                f"trade_date {draft.trade_date}"
            )
    if draft.holding_tier_as_of_date is not None:
        _parse_date(draft.holding_tier_as_of_date, "holding_tier_as_of_date")
    if draft.holding_period_tier is not None and draft.holding_period_tier not in {
        "lte_1m",
        "gt_1m_lte_1y",
        "gt_1y",
    }:
        raise AccountLedgerError(
            f"invalid holding_period_tier: {draft.holding_period_tier!r}"
        )
    if draft.dividend_basis_status is not None and draft.dividend_basis_status not in {
        "verified",
        "tier_only",
        "unknown",
    }:
        raise AccountLedgerError(
            f"invalid dividend_basis_status: {draft.dividend_basis_status!r}"
        )
    if (
        draft.cum_taxable_div_per_share is not None
        and draft.cum_taxable_div_per_share < _ZERO
    ):
        raise AccountLedgerError("cum_taxable_div_per_share must be non-negative")
    return (
        normalized_planned_entry,
        normalized_planned_stop,
        normalized_planned_target,
        normalized_risk_1r,
        normalized_tags,
        normalized_signal_id,
        normalized_executed_at,
    )


def _resolve_event_class(
    account_kind: AccountKind, event_type: AccountEventType
) -> type[AccountEvent]:
    if account_kind is not AccountKind.MANUAL:
        return AccountEvent
    if event_type is AccountEventType.REVERSAL:
        return ManualReversalEvent
    if event_type is AccountEventType.CORRECTION:
        return ManualCorrectionEvent
    return ManualLedgerEvent


def create_account_event(
    *,
    account: AccountDefinition,
    draft: AccountEventDraft,
    ticker_hash_key: str = "ticker",
) -> AccountEvent:
    """Validate, normalize, and hash an account event."""
    normalized_quantity = _quantity(draft.quantity)
    normalized_price = _price(draft.price)
    normalized_fees = _money(draft.fees)
    normalized_tax = _money(draft.tax)
    normalized_gross = _money(draft.gross_amount)
    effective_type = draft.replacement_event_type or draft.event_type
    if (
        effective_type in _TRADE_TYPES
        and normalized_gross == _ZERO
        and normalized_quantity > _ZERO
        and normalized_price > _ZERO
    ):
        normalized_gross = _money(normalized_quantity * normalized_price)
    normalized_net_cash = (
        _derived_net_cash(
            effective_type,
            gross_amount=normalized_gross,
            fees=normalized_fees,
            tax=normalized_tax,
        )
        if draft.net_cash is None
        else _money(draft.net_cash)
    )
    values: dict[str, object] = {
        "event_id": draft.event_id,
        "account_id": account.account_id,
        "account_kind": account.kind,
        "event_type": draft.event_type,
        "trade_date": draft.trade_date,
        "settlement_date": draft.settlement_date,
        "recorded_at": draft.recorded_at,
        "idempotency_key": draft.idempotency_key,
        "actor": draft.actor,
        "source": draft.source,
        "instrument_id": draft.instrument_id,
        "currency": draft.currency,
        "quantity": normalized_quantity,
        "price": normalized_price,
        "gross_amount": normalized_gross,
        "fees": normalized_fees,
        "tax": normalized_tax,
        "net_cash": normalized_net_cash,
        "note": draft.note,
        "attachment_refs": tuple(draft.attachment_refs),
        "external_reference": draft.external_reference,
        "reverses_event_id": draft.reverses_event_id,
        "corrects_event_id": draft.corrects_event_id,
        "replacement_event_type": draft.replacement_event_type,
    }
    normalized_ticker = _normalize_optional_ticker(draft.ticker)
    if normalized_ticker is not None:
        # Absent-when-unset keeps pre-ADR-0024 event hashes byte-stable.
        values[ticker_hash_key] = normalized_ticker
    if draft.flow_position is not None:
        # Absent-when-unset keeps pre-#260 event hashes byte-stable.
        values["flow_position"] = draft.flow_position
    (
        normalized_planned_entry,
        normalized_planned_stop,
        normalized_planned_target,
        normalized_risk_1r,
        normalized_tags,
        normalized_signal_id,
        normalized_executed_at,
    ) = _attach_optional_phase3_fields(values, draft)
    _validate_event_values(values, has_ticker=normalized_ticker is not None)
    event_hash = _event_hash(values)
    event_class = _resolve_event_class(account.kind, draft.event_type)
    event = event_class(
        event_id=draft.event_id,
        account_id=account.account_id,
        account_kind=account.kind,
        event_type=draft.event_type,
        trade_date=draft.trade_date,
        settlement_date=draft.settlement_date,
        recorded_at=draft.recorded_at,
        idempotency_key=draft.idempotency_key,
        actor=draft.actor,
        source=draft.source,
        instrument_id=draft.instrument_id,
        ticker=normalized_ticker,
        currency=draft.currency,
        quantity=normalized_quantity,
        price=normalized_price,
        gross_amount=normalized_gross,
        fees=normalized_fees,
        tax=normalized_tax,
        net_cash=normalized_net_cash,
        flow_position=draft.flow_position,
        note=draft.note,
        attachment_refs=tuple(draft.attachment_refs),
        external_reference=draft.external_reference,
        reverses_event_id=draft.reverses_event_id,
        corrects_event_id=draft.corrects_event_id,
        replacement_event_type=draft.replacement_event_type,
        planned_entry=normalized_planned_entry,
        planned_stop=normalized_planned_stop,
        planned_target=normalized_planned_target,
        risk_1r=normalized_risk_1r,
        tags=normalized_tags,
        signal_id=normalized_signal_id,
        executed_at=normalized_executed_at,
        acquired_date=draft.acquired_date,
        holding_period_tier=draft.holding_period_tier,
        holding_tier_as_of_date=draft.holding_tier_as_of_date,
        cum_taxable_div_per_share=(
            _price(draft.cum_taxable_div_per_share)
            if draft.cum_taxable_div_per_share is not None
            else None
        ),
        dividend_basis_status=draft.dividend_basis_status,
        event_hash=event_hash,
    )
    account.assert_accepts(event)
    return event


def _validate_event_values(
    values: Mapping[str, object],
    *,
    has_ticker: bool = False,
) -> None:
    _validate_common_event_fields(values)
    event_type = values["event_type"]
    if not isinstance(event_type, AccountEventType):
        raise AccountLedgerError("event_type is invalid")
    if event_type is AccountEventType.REVERSAL:
        _validate_reversal(values, has_ticker=has_ticker)
        return
    effective_type = values["replacement_event_type"] or event_type
    if not isinstance(effective_type, AccountEventType):
        raise AccountLedgerError("replacement_event_type is invalid")
    flow_position = values.get("flow_position")
    if flow_position is not None and effective_type not in _EXTERNAL_FLOW_TYPES:
        raise AccountLedgerError(
            "flow_position is only valid on deposit or withdrawal events"
        )
    if event_type is AccountEventType.CORRECTION:
        _validate_correction(values, has_ticker=has_ticker)
        return
    _validate_plain_business_event(event_type, values, has_ticker=has_ticker)


def _validate_common_event_fields(values: Mapping[str, object]) -> None:
    event_id = str(values["event_id"])
    if not event_id.strip():
        raise AccountLedgerError("event_id must be non-empty")
    if not str(values["idempotency_key"]).strip():
        raise AccountLedgerError("idempotency_key must be non-empty")
    if not str(values["actor"]).strip():
        raise AccountLedgerError("actor must be non-empty")
    trade_date = _parse_date(str(values["trade_date"]), "trade_date")
    settlement_date = _parse_date(
        str(values["settlement_date"]),
        "settlement_date",
    )
    if settlement_date < trade_date:
        raise AccountLedgerError("settlement_date cannot precede trade_date")
    recorded_at = values["recorded_at"]
    if not isinstance(recorded_at, datetime) or recorded_at.tzinfo is None:
        raise AccountLedgerError("recorded_at must be timezone-aware")
    if values["currency"] != "CNY":
        raise AccountLedgerError("v1 account event currency must be CNY")


def _validate_reversal(
    values: Mapping[str, object],
    *,
    has_ticker: bool = False,
) -> None:
    replacement_type = values["replacement_event_type"]
    if not values["reverses_event_id"]:
        raise AccountLedgerError("reverses_event_id is required")
    if values["corrects_event_id"] or replacement_type is not None:
        raise AccountLedgerError("reversal cannot carry correction fields")
    if has_ticker:
        raise AccountLedgerError("reversal cannot carry ticker")
    for field_name in (
        "planned_entry",
        "planned_stop",
        "planned_target",
        "risk_1r",
        "executed_at",
    ):
        if values.get(field_name) is not None:
            raise AccountLedgerError(f"reversal cannot carry {field_name}")
    _require_zero_business_fields(values)


def _validate_correction(
    values: Mapping[str, object],
    *,
    has_ticker: bool = False,
) -> None:
    replacement_type = values["replacement_event_type"]
    if not values["corrects_event_id"]:
        raise AccountLedgerError("corrects_event_id is required")
    if values["reverses_event_id"]:
        raise AccountLedgerError("correction cannot carry reverses_event_id")
    if replacement_type is None:
        raise AccountLedgerError("replacement_event_type is required")
    if not isinstance(replacement_type, AccountEventType):
        raise AccountLedgerError("replacement_event_type is invalid")
    if replacement_type not in _BUSINESS_TYPES:
        raise AccountLedgerError("replacement_event_type must be a business event")
    _validate_business_fields(replacement_type, values, has_ticker=has_ticker)


def _validate_plain_business_event(
    event_type: AccountEventType,
    values: Mapping[str, object],
    *,
    has_ticker: bool = False,
) -> None:
    if values["reverses_event_id"] or values["corrects_event_id"]:
        raise AccountLedgerError("business event cannot carry correction references")
    if values["replacement_event_type"] is not None:
        raise AccountLedgerError("business event cannot carry replacement_event_type")
    _validate_business_fields(event_type, values, has_ticker=has_ticker)


def _validate_business_fields(
    event_type: AccountEventType,
    values: Mapping[str, object],
    *,
    has_ticker: bool = False,
) -> None:
    quantity = _as_decimal(values["quantity"], "quantity")
    price = _as_decimal(values["price"], "price")
    gross = _as_decimal(values["gross_amount"], "gross_amount")
    fees = _as_decimal(values["fees"], "fees")
    tax = _as_decimal(values["tax"], "tax")
    if any(value < _ZERO for value in (quantity, price, gross, fees, tax)):
        raise AccountLedgerError(
            "quantity, price, gross_amount, fees, and tax must be non-negative"
        )
    _validate_instrument_requirement(event_type, values, has_ticker=has_ticker)
    _validate_positive_business_amounts(
        event_type,
        quantity=quantity,
        price=price,
        gross=gross,
        idempotency_key=str(values.get("idempotency_key", "")),
    )
    for field_name in ("planned_entry", "planned_stop", "planned_target", "risk_1r"):
        raw = values.get(field_name)
        if raw is not None and _as_decimal(raw, field_name) <= _ZERO:
            raise AccountLedgerError(f"{field_name} must be positive when set")


def _validate_instrument_requirement(
    event_type: AccountEventType,
    values: Mapping[str, object],
    *,
    has_ticker: bool = False,
) -> None:
    requires_instrument = (
        event_type
        in (
            _TRADE_TYPES
            | _POSITION_IN_TYPES
            | _POSITION_OUT_TYPES
            | _CORPORATE_ACTION_TYPES
        )
        or event_type is AccountEventType.DIVIDEND
    )
    if requires_instrument and values["instrument_id"] is None:
        raise AccountLedgerError(f"{event_type.value} requires instrument_id")
    if has_ticker and values["instrument_id"] is None:
        raise AccountLedgerError("ticker requires instrument_id")


DIVIDEND_TAX_IDEMPOTENCY_PREFIX: Final[str] = "manual-ca:divtax:"


def _validate_positive_business_amounts(
    event_type: AccountEventType,
    *,
    quantity: Decimal,
    price: Decimal,
    gross: Decimal,
    idempotency_key: str = "",
) -> None:
    if event_type in _TRADE_TYPES | _POSITION_IN_TYPES | _POSITION_OUT_TYPES:
        if quantity <= _ZERO:
            raise AccountLedgerError(f"{event_type.value} quantity must be positive")
        if price <= _ZERO:
            raise AccountLedgerError(f"{event_type.value} price must be positive")
    allow_zero_divtax_closeout = event_type is AccountEventType.TAX and (
        idempotency_key.startswith(DIVIDEND_TAX_IDEMPOTENCY_PREFIX)
    )
    if (
        event_type in _CASH_IN_TYPES | _CASH_OUT_TYPES
        and gross <= _ZERO
        and not allow_zero_divtax_closeout
    ):
        raise AccountLedgerError(f"{event_type.value} gross_amount must be positive")
    if event_type in _CORPORATE_ACTION_TYPES and quantity <= _ZERO:
        raise AccountLedgerError(f"{event_type.value} quantity must be positive")


def _require_zero_business_fields(values: Mapping[str, object]) -> None:
    for field_name in ("quantity", "price", "gross_amount", "fees", "tax", "net_cash"):
        if _as_decimal(values[field_name], field_name) != _ZERO:
            raise AccountLedgerError(f"reversal {field_name} must be zero")
    if values["instrument_id"] is not None:
        raise AccountLedgerError("reversal instrument_id must be empty")


def _derived_net_cash(
    event_type: AccountEventType,
    *,
    gross_amount: Decimal,
    fees: Decimal,
    tax: Decimal,
) -> Decimal:
    if event_type in {
        AccountEventType.OPENING_CASH,
        AccountEventType.DEPOSIT,
        AccountEventType.INTEREST,
        AccountEventType.DIVIDEND,
        AccountEventType.SELL,
    }:
        return _money(gross_amount - fees - tax)
    if event_type in {
        AccountEventType.WITHDRAWAL,
        AccountEventType.FEE,
        AccountEventType.TAX,
    }:
        return _money(-gross_amount - fees - tax)
    if event_type is AccountEventType.BUY:
        return _money(-gross_amount - fees - tax)
    return _money(_ZERO)


def _event_values(
    event: AccountEvent,
    *,
    ticker_hash_key: str = "ticker",
) -> dict[str, object]:
    values: dict[str, object] = {
        "event_id": event.event_id,
        "account_id": event.account_id,
        "account_kind": event.account_kind,
        "event_type": event.event_type,
        "trade_date": event.trade_date,
        "settlement_date": event.settlement_date,
        "recorded_at": event.recorded_at,
        "idempotency_key": event.idempotency_key,
        "actor": event.actor,
        "source": event.source,
        "instrument_id": event.instrument_id,
        "currency": event.currency,
        "quantity": event.quantity,
        "price": event.price,
        "gross_amount": event.gross_amount,
        "fees": event.fees,
        "tax": event.tax,
        "net_cash": event.net_cash,
        "note": event.note,
        "attachment_refs": event.attachment_refs,
        "external_reference": event.external_reference,
        "reverses_event_id": event.reverses_event_id,
        "corrects_event_id": event.corrects_event_id,
        "replacement_event_type": event.replacement_event_type,
    }
    for key, val in (
        (ticker_hash_key, event.ticker),
        ("flow_position", event.flow_position),
        ("planned_entry", event.planned_entry),
        ("planned_stop", event.planned_stop),
        ("planned_target", event.planned_target),
        ("risk_1r", event.risk_1r),
        ("signal_id", event.signal_id),
        ("executed_at", event.executed_at),
        ("acquired_date", event.acquired_date),
        ("holding_period_tier", event.holding_period_tier),
        ("holding_tier_as_of_date", event.holding_tier_as_of_date),
        ("cum_taxable_div_per_share", event.cum_taxable_div_per_share),
        ("dividend_basis_status", event.dividend_basis_status),
    ):
        if val is not None:
            values[key] = val
    if event.tags:
        values["tags"] = event.tags
    return values


def verify_account_event_hash(event: AccountEvent) -> bool:
    """Verify event digest against canonical ``ticker`` or historical pre-Z4 key."""
    if event.event_hash == _event_hash(_event_values(event)):
        return True
    if event.ticker is not None:
        legacy_key = "ts" + "_code"
        return event.event_hash == _event_hash(
            _event_values(event, ticker_hash_key=legacy_key)
        )
    return False


def _event_hash(values: Mapping[str, object]) -> str:
    canonical = {
        key: _canonical_value(value)
        for key, value in sorted(values.items(), key=lambda item: item[0])
    }
    digest = sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return f"account-event:sha256:{digest}"


def ledger_hash_from_event_hashes(event_hashes: Iterable[str]) -> str:
    """Chain event hashes in append order into one stream identity."""
    digest = sha256()
    digest.update(b"account-ledger:v1")
    for event_hash in event_hashes:
        digest.update(b"\x00")
        digest.update(event_hash.encode())
    return f"account-ledger:sha256:{digest.hexdigest()}"


def _ledger_hash(events: tuple[AccountEvent, ...]) -> str:
    return ledger_hash_from_event_hashes(event.event_hash for event in events)


def _canonical_value(value: object) -> object:
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, StrEnum):
        return value.value
    if isinstance(value, tuple):
        return [_canonical_value(item) for item in cast("tuple[object, ...]", value)]
    if isinstance(value, int):
        return int(value)
    return value


def _money(value: Decimal) -> Decimal:
    return _as_decimal(value, "money").quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _price(value: Decimal) -> Decimal:
    return _as_decimal(value, "price").quantize(_PRICE_QUANTUM, rounding=ROUND_HALF_UP)


def _quantity(value: Decimal) -> Decimal:
    return (
        _as_decimal(value, "quantity")
        .quantize(
            _QUANTITY_QUANTUM,
            rounding=ROUND_HALF_UP,
        )
        .normalize()
    )


def _as_decimal(value: object, field_name: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise AccountLedgerError(f"{field_name} must be Decimal")
    try:
        if not value.is_finite():
            raise AccountLedgerError(f"{field_name} must be finite")
    except InvalidOperation as exc:
        raise AccountLedgerError(f"{field_name} must be finite") from exc
    return value


def _parse_date(value: str, field_name: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise AccountLedgerError(f"{field_name} must be YYYY-MM-DD") from exc


def _normalize_tags(raw: Iterable[str]) -> tuple[str, ...]:
    try:
        return normalize_trade_tags(raw)
    except ValueError as exc:
        raise AccountLedgerError(str(exc)) from exc


_EXECUTED_AT_RE: Final = re.compile(r"^\d{2}:\d{2}:\d{2}$")


def _normalize_optional_ticker(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().upper()
    if not cleaned:
        raise AccountLedgerError("ticker must be non-empty when set")
    return cleaned


def _normalize_optional_id(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise AccountLedgerError(f"{field_name} must be non-empty when set")
    return cleaned


def _normalize_executed_at(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not _EXECUTED_AT_RE.fullmatch(cleaned):
        raise AccountLedgerError("executed_at must be HH:MM:SS")
    try:
        parsed = time.fromisoformat(cleaned)
    except ValueError as exc:
        raise AccountLedgerError("executed_at must be a valid HH:MM:SS time") from exc
    return parsed.strftime("%H:%M:%S")


# See the constant aliases above.  Keeping projection mechanics out of
# ``account_ledger`` avoids one oversized domain module while retaining a
# single canonical implementation for event hashing and decimal normalization.
ledger_event_values = _event_values
ledger_event_hash = _event_hash
ledger_hash = _ledger_hash
ledger_money = _money
ledger_price = _price
ledger_quantity = _quantity
ledger_parse_date = _parse_date
