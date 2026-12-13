"""Account-ledger commands and idempotent MANUAL event orchestration."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Literal

from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventJournalPort,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    FlowPosition,
    create_account_event,
)
from ditto_portfolio.account_projection import (
    AccountLedgerRebuilder,
    PortfolioSnapshot,
    resolve_control_state,
)

from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
)

__all__ = [
    "AccountCommandReceipt",
    "CorrectManualEventCommand",
    "CreateAccountCommand",
    "CreateAccountHandler",
    "CsvImportErrorRow",
    "CsvImportResult",
    "ManualAccountCommandHandler",
    "ManualEventInput",
    "RecordManualEventCommand",
    "ReversalPositionDelta",
    "ReversalPreviewResult",
    "ReverseManualEventCommand",
    "TradeEventTerms",
]


@dataclass(frozen=True, kw_only=True)
class CreateAccountCommand:
    """Create one permanently typed portfolio/account identity."""

    account_id: str
    kind: AccountKind
    name: str
    opened_at: datetime
    currency: str = "CNY"

    @classmethod
    def manual(
        cls,
        *,
        account_id: str,
        name: str,
        opened_at: datetime,
        currency: str = "CNY",
    ) -> CreateAccountCommand:
        """Build the application-owned MANUAL account creation contract."""
        return cls(
            account_id=account_id,
            kind=AccountKind.MANUAL,
            name=name,
            opened_at=opened_at,
            currency=currency,
        )

    @classmethod
    def paper(
        cls,
        *,
        account_id: str,
        name: str,
        opened_at: datetime,
        currency: str = "CNY",
    ) -> CreateAccountCommand:
        """Build the application-owned PAPER account creation contract."""
        return cls(
            account_id=account_id,
            kind=AccountKind.PAPER,
            name=name,
            opened_at=opened_at,
            currency=currency,
        )


@dataclass(frozen=True, kw_only=True)
class TradeEventTerms:
    """Money-precise terms for one manually recorded trade."""

    quantity: Decimal
    price: Decimal
    fees: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")


@dataclass(frozen=True, kw_only=True)
class ManualEventInput:
    """User-authored business payload; immutable identity is host-derived."""

    event_type: AccountEventType
    trade_date: str
    settlement_date: str
    idempotency_key: str
    actor: str
    instrument_id: InstrumentId | None = None
    quantity: Decimal = Decimal("0")
    price: Decimal = Decimal("0")
    gross_amount: Decimal = Decimal("0")
    fees: Decimal = Decimal("0")
    tax: Decimal = Decimal("0")
    net_cash: Decimal | None = None
    flow_position: FlowPosition | None = None
    note: str = ""
    attachment_refs: tuple[str, ...] = ()
    external_reference: str | None = None
    planned_entry: Decimal | None = None
    planned_stop: Decimal | None = None
    planned_target: Decimal | None = None
    risk_1r: Decimal | None = None
    tags: tuple[str, ...] = ()
    signal_id: str | None = None
    source: AccountEventSource = AccountEventSource.MANUAL_ENTRY

    @staticmethod
    def parse_business_event_type(event_type: str) -> AccountEventType:
        """Parse one named business event without host capability imports."""
        try:
            resolved_type = AccountEventType(event_type)
        except ValueError as exc:
            raise AppCommandError(f"unknown account event type: {event_type}") from exc
        if resolved_type in {AccountEventType.CORRECTION, AccountEventType.REVERSAL}:
            raise AppCommandError("business event cannot be a control event")
        return resolved_type

    @staticmethod
    def parse_flow_position(value: str) -> FlowPosition:
        """Parse one declared external-flow position for hosts."""
        try:
            return FlowPosition(value)
        except ValueError as exc:
            raise AppCommandError(f"unknown flow position: {value}") from exc

    @classmethod
    def buy_or_sell(
        cls,
        *,
        side: Literal["buy", "sell"],
        trade_date: str,
        settlement_date: str,
        idempotency_key: str,
        actor: str,
        instrument_id: InstrumentId,
        terms: TradeEventTerms,
    ) -> ManualEventInput:
        """Build an explicit BUY or SELL input."""
        return cls(
            event_type=(
                AccountEventType.BUY if side == "buy" else AccountEventType.SELL
            ),
            trade_date=trade_date,
            settlement_date=settlement_date,
            idempotency_key=idempotency_key,
            actor=actor,
            instrument_id=instrument_id,
            quantity=terms.quantity,
            price=terms.price,
            fees=terms.fees,
            tax=terms.tax,
        )

    @classmethod
    def cash(
        cls,
        *,
        event_type: Literal[
            "opening_cash",
            "deposit",
            "withdrawal",
            "fee",
            "tax",
            "interest",
        ],
        trade_date: str,
        settlement_date: str,
        idempotency_key: str,
        actor: str,
        amount: Decimal,
        flow_position: FlowPosition | None = None,
    ) -> ManualEventInput:
        """Build a cash-only manual event with an optional flow position."""
        return cls(
            event_type=AccountEventType(event_type),
            trade_date=trade_date,
            settlement_date=settlement_date,
            idempotency_key=idempotency_key,
            actor=actor,
            gross_amount=amount,
            flow_position=flow_position,
        )


@dataclass(frozen=True, kw_only=True)
class RecordManualEventCommand:
    """Append one MANUAL business event."""

    account_id: str
    event: ManualEventInput


@dataclass(frozen=True, kw_only=True)
class CorrectManualEventCommand:
    """Append a correction that replaces one prior business event."""

    account_id: str
    corrects_event_id: str
    replacement: ManualEventInput


@dataclass(frozen=True, kw_only=True)
class ReverseManualEventCommand:
    """Append a reversal of one prior event."""

    account_id: str
    reverses_event_id: str
    trade_date: str
    settlement_date: str
    idempotency_key: str
    actor: str
    note: str = ""


@dataclass(frozen=True, kw_only=True)
class AccountCommandReceipt:
    """Immutable command receipt."""

    account: AccountDefinition
    status: Literal["created", "replayed"]
    event: AccountEvent | None = None


@dataclass(frozen=True, slots=True)
class ReversalPositionDelta:
    """Per-instrument holding comparison before vs after reversing an event."""

    instrument_id: int
    before_quantity: Decimal
    after_quantity: Decimal
    delta_quantity: Decimal


@dataclass(frozen=True, slots=True)
class ReversalPreviewResult:
    """Dry-run cash and position impact preview for reversing one manual event."""

    account_id: str
    reverses_event_id: str
    as_of: str
    can_reverse: bool
    reason: str | None
    before_cash_available: Decimal
    after_cash_available: Decimal
    cash_delta: Decimal
    position_deltas: tuple[ReversalPositionDelta, ...]


@dataclass(frozen=True, slots=True)
class CsvImportErrorRow:
    """One rejected CSV statement row with 1-based line number and reason."""

    row_number: int
    reason: str


@dataclass(frozen=True, slots=True)
class CsvImportResult:
    """Summary of an idempotent broker statement CSV import."""

    account_id: str
    imported_count: int
    replayed_count: int
    failed_count: int
    event_ids: tuple[str, ...]
    errors: tuple[CsvImportErrorRow, ...]


class CreateAccountHandler:
    """Idempotently create immutable account identities."""

    def __init__(self, *, journal: AccountEventJournalPort) -> None:
        self._journal = journal

    def handle(self, command: CreateAccountCommand) -> AccountCommandReceipt:
        """Create an identity or return an exact replay receipt."""
        try:
            requested = AccountDefinition(
                account_id=command.account_id,
                kind=command.kind,
                name=command.name,
                opened_at=command.opened_at,
                currency=command.currency,
            )
        except AccountLedgerError as exc:
            raise AppCommandError(str(exc)) from exc
        existing = self._journal.get_account(command.account_id)
        if existing is not None:
            if existing != requested:
                raise AppConflictError(
                    f"account immutable identity conflict: {command.account_id}"
                )
            return AccountCommandReceipt(account=existing, status="replayed")
        created = self._journal.create_account(requested)
        return AccountCommandReceipt(account=created, status="created")


class ManualAccountCommandHandler:
    """Record, correct, and reverse MANUAL events through the journal port."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        clock: Callable[[], datetime],
        rebuilder: AccountLedgerRebuilder | None = None,
    ) -> None:
        self._journal = journal
        self._clock = clock
        self._rebuilder = rebuilder or AccountLedgerRebuilder()

    def record(self, command: RecordManualEventCommand) -> AccountCommandReceipt:
        """Append one normal business event with exact idempotency."""
        if command.event.event_type in {
            AccountEventType.CORRECTION,
            AccountEventType.REVERSAL,
        }:
            raise AppCommandError("record command accepts business events only")
        account = self._manual_account(command.account_id)
        return self._append(
            account=account,
            input_=command.event,
            event_type=command.event.event_type,
        )

    def correct(self, command: CorrectManualEventCommand) -> AccountCommandReceipt:
        """Append a correction while retaining the superseded event."""
        account = self._manual_account(command.account_id)
        target = self._journal.get_event(
            command.account_id,
            command.corrects_event_id,
        )
        if target is None:
            raise AppNotFoundError(f"event not found: {command.corrects_event_id}")
        if target.event_type in {
            AccountEventType.CORRECTION,
            AccountEventType.REVERSAL,
        }:
            raise AppConflictError("correction target must be a business event")
        suppressed, _replaced = self._control_state(command.account_id)
        if (
            target.event_id in suppressed
            and self._journal.find_by_idempotency_key(
                command.account_id,
                command.replacement.idempotency_key,
            )
            is None
        ):
            # A retry of an already-recorded control replays below; only a
            # fresh control on a suppressed target fails loudly.
            raise AppConflictError(
                f"correction target is already corrected or reversed: {target.event_id}"
            )
        return self._append(
            account=account,
            input_=command.replacement,
            event_type=AccountEventType.CORRECTION,
            corrects_event_id=target.event_id,
            replacement_event_type=command.replacement.event_type,
        )

    def reverse(self, command: ReverseManualEventCommand) -> AccountCommandReceipt:
        """Append a reversal while retaining the referenced event."""
        account = self._manual_account(command.account_id)
        target = self._journal.get_event(
            command.account_id,
            command.reverses_event_id,
        )
        if target is None:
            raise AppNotFoundError(f"event not found: {command.reverses_event_id}")
        suppressed, replaced = self._control_state(command.account_id)
        if (
            target.event_id in suppressed
            and target.event_id not in replaced
            and self._journal.find_by_idempotency_key(
                command.account_id,
                command.idempotency_key,
            )
            is None
        ):
            # A corrected target is still reversible (kills its whole chain);
            # an already-reversed target is dead and must fail loudly, while
            # a retry of a recorded reversal replays below.
            raise AppConflictError(
                f"reversal target is already reversed: {target.event_id}"
            )
        input_ = ManualEventInput(
            event_type=AccountEventType.REVERSAL,
            trade_date=command.trade_date,
            settlement_date=command.settlement_date,
            idempotency_key=command.idempotency_key,
            actor=command.actor,
            note=command.note,
        )
        return self._append(
            account=account,
            input_=input_,
            event_type=AccountEventType.REVERSAL,
            reverses_event_id=target.event_id,
        )

    def preview_reversal(
        self,
        *,
        account_id: str,
        reverses_event_id: str,
        trade_date: str,
        settlement_date: str,
        actor: str = "preview",
    ) -> ReversalPreviewResult:
        """Dry-run reversing an event and return before/after cash & holdings diff."""
        account = self._manual_account(account_id)
        target = self._journal.get_event(account_id, reverses_event_id)
        if target is None:
            raise AppNotFoundError(f"event not found: {reverses_event_id}")
        existing_events = tuple(self._journal.list_events(account_id))
        as_of = max([trade_date, *(e.trade_date for e in existing_events)])
        before_snap: PortfolioSnapshot = self._rebuilder.rebuild(
            account=account, events=existing_events, as_of=as_of
        )
        suppressed, replaced = resolve_control_state(existing_events)
        if target.event_id in suppressed and target.event_id not in replaced:
            return ReversalPreviewResult(
                account_id=account_id,
                reverses_event_id=reverses_event_id,
                as_of=as_of,
                can_reverse=False,
                reason=f"reversal target is already reversed: {target.event_id}",
                before_cash_available=before_snap.cash.available,
                after_cash_available=before_snap.cash.available,
                cash_delta=Decimal("0.00"),
                position_deltas=(),
            )
        preview_event = create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.REVERSAL,
                event_id=f"preview-rev-{reverses_event_id}",
                trade_date=trade_date,
                settlement_date=settlement_date,
                recorded_at=self._clock(),
                idempotency_key=f"preview-rev:{reverses_event_id}",
                actor=actor,
                source=AccountEventSource.MANUAL_ENTRY,
                reverses_event_id=reverses_event_id,
            ),
        )
        try:
            after_snap = self._rebuilder.rebuild(
                account=account,
                events=(*existing_events, preview_event),
                as_of=as_of,
            )
        except AccountLedgerError as exc:
            return ReversalPreviewResult(
                account_id=account_id,
                reverses_event_id=reverses_event_id,
                as_of=as_of,
                can_reverse=False,
                reason=str(exc),
                before_cash_available=before_snap.cash.available,
                after_cash_available=before_snap.cash.available,
                cash_delta=Decimal("0.00"),
                position_deltas=(),
            )
        before_pos = {int(p.instrument_id): p.quantity for p in before_snap.positions}
        after_pos = {int(p.instrument_id): p.quantity for p in after_snap.positions}
        deltas: list[ReversalPositionDelta] = []
        for iid in sorted(set(before_pos) | set(after_pos)):
            b_qty = before_pos.get(iid, Decimal("0"))
            a_qty = after_pos.get(iid, Decimal("0"))
            if b_qty != a_qty:
                deltas.append(
                    ReversalPositionDelta(
                        instrument_id=iid,
                        before_quantity=b_qty,
                        after_quantity=a_qty,
                        delta_quantity=a_qty - b_qty,
                    )
                )
        return ReversalPreviewResult(
            account_id=account_id,
            reverses_event_id=reverses_event_id,
            as_of=as_of,
            can_reverse=True,
            reason=None,
            before_cash_available=before_snap.cash.available,
            after_cash_available=after_snap.cash.available,
            cash_delta=after_snap.cash.available - before_snap.cash.available,
            position_deltas=tuple(deltas),
        )

    def import_csv(
        self,
        *,
        account_id: str,
        csv_text: str,
        actor: str,
        batch_idempotency_key: str,
    ) -> CsvImportResult:
        """Import broker statement CSV rows into the MANUAL journal idempotently."""
        self._manual_account(account_id)
        if not csv_text.strip():
            raise AppCommandError("csv_text must be non-empty")
        reader = csv.DictReader(io.StringIO(csv_text.strip()))
        if not reader.fieldnames:
            raise AppCommandError("CSV header row is required")

        imported = 0
        replayed = 0
        event_ids: list[str] = []
        errors: list[CsvImportErrorRow] = []
        for idx, row in enumerate(reader, start=2):
            try:
                event_input = _parse_csv_event_row(
                    row=row,
                    row_index=idx,
                    actor=actor,
                    batch_key=batch_idempotency_key,
                )
                receipt = self.record(
                    RecordManualEventCommand(account_id=account_id, event=event_input)
                )
                if receipt.status == "created":
                    imported += 1
                else:
                    replayed += 1
                if receipt.event is not None:
                    event_ids.append(receipt.event.event_id)
            except (
                AppCommandError,
                AppConflictError,
                ValueError,
                InvalidOperation,
            ) as exc:
                errors.append(CsvImportErrorRow(row_number=idx, reason=str(exc)))
        return CsvImportResult(
            account_id=account_id,
            imported_count=imported,
            replayed_count=replayed,
            failed_count=len(errors),
            event_ids=tuple(event_ids),
            errors=tuple(errors),
        )

    def _manual_account(self, account_id: str) -> AccountDefinition:
        account = self._journal.get_account(account_id)
        if account is None:
            raise AppNotFoundError(f"account not found: {account_id}")
        if account.kind is not AccountKind.MANUAL:
            raise AppConflictError(f"account is not a MANUAL account: {account_id}")
        return account

    def _control_state(self, account_id: str) -> tuple[set[str], set[str]]:
        return resolve_control_state(self._journal.list_events(account_id))

    def _append(
        self,
        *,
        account: AccountDefinition,
        input_: ManualEventInput,
        event_type: AccountEventType,
        reverses_event_id: str | None = None,
        corrects_event_id: str | None = None,
        replacement_event_type: AccountEventType | None = None,
    ) -> AccountCommandReceipt:
        existing = self._journal.find_by_idempotency_key(
            account.account_id,
            input_.idempotency_key,
        )
        recorded_at = existing.recorded_at if existing is not None else self._clock()
        event_id = (
            existing.event_id
            if existing is not None
            else _event_id(account.account_id, input_.idempotency_key)
        )
        try:
            event = create_account_event(
                account=account,
                draft=_event_draft(
                    input_=input_,
                    event_type=event_type,
                    event_id=event_id,
                    recorded_at=recorded_at,
                    reverses_event_id=reverses_event_id,
                    corrects_event_id=corrects_event_id,
                    replacement_event_type=replacement_event_type,
                ),
            )
            if existing is not None:
                if existing.event_hash != event.event_hash:
                    raise AppConflictError(
                        f"idempotency_key payload conflict: {input_.idempotency_key}"
                    )
                return AccountCommandReceipt(
                    account=account,
                    event=existing,
                    status="replayed",
                )
            events = (*self._journal.list_events(account.account_id), event)
            as_of = max(item.trade_date for item in events)
            self._rebuilder.rebuild(account=account, events=events, as_of=as_of)
        except AccountLedgerError as exc:
            raise AppCommandError(str(exc)) from exc
        created = self._journal.append(event)
        return AccountCommandReceipt(
            account=account,
            event=created,
            status="created",
        )


def _event_draft(
    *,
    input_: ManualEventInput,
    event_type: AccountEventType,
    event_id: str,
    recorded_at: datetime,
    reverses_event_id: str | None,
    corrects_event_id: str | None,
    replacement_event_type: AccountEventType | None,
) -> AccountEventDraft:
    return AccountEventDraft(
        event_type=event_type,
        event_id=event_id,
        trade_date=input_.trade_date,
        settlement_date=input_.settlement_date,
        recorded_at=recorded_at,
        idempotency_key=input_.idempotency_key,
        actor=input_.actor,
        source=input_.source,
        instrument_id=input_.instrument_id,
        quantity=input_.quantity,
        price=input_.price,
        gross_amount=input_.gross_amount,
        fees=input_.fees,
        tax=input_.tax,
        net_cash=input_.net_cash,
        flow_position=input_.flow_position,
        note=input_.note,
        attachment_refs=input_.attachment_refs,
        external_reference=input_.external_reference,
        reverses_event_id=reverses_event_id,
        corrects_event_id=corrects_event_id,
        replacement_event_type=replacement_event_type,
        planned_entry=input_.planned_entry,
        planned_stop=input_.planned_stop,
        planned_target=input_.planned_target,
        risk_1r=input_.risk_1r,
        tags=input_.tags,
        signal_id=input_.signal_id,
    )


def _parse_csv_event_row(
    *,
    row: dict[str, str | None],
    row_index: int,
    actor: str,
    batch_key: str,
) -> ManualEventInput:
    def _cell(key: str, default: str = "") -> str:
        val = row.get(key)
        return val.strip() if isinstance(val, str) else default

    raw_type = _cell("event_type").lower()
    if not raw_type:
        raise ValueError("missing event_type")
    event_type = ManualEventInput.parse_business_event_type(raw_type)
    trade_date = _cell("trade_date")
    settlement_date = _cell("settlement_date") or trade_date
    raw_iid = _cell("instrument_id")
    instrument_id = InstrumentId(int(raw_iid)) if raw_iid else None
    raw_tags = _cell("tags")
    tags = (
        tuple(t.strip() for t in raw_tags.replace(";", ",").split(",") if t.strip())
        if raw_tags
        else ()
    )
    raw_flow = _cell("flow_position")
    flow_pos = ManualEventInput.parse_flow_position(raw_flow) if raw_flow else None
    row_idem = _cell("idempotency_key") or f"{batch_key}:row:{row_index}"
    return ManualEventInput(
        event_type=event_type,
        trade_date=trade_date,
        settlement_date=settlement_date,
        idempotency_key=row_idem,
        actor=actor,
        source=AccountEventSource.FILE_IMPORT,
        instrument_id=instrument_id,
        quantity=Decimal(_cell("quantity") or "0"),
        price=Decimal(_cell("price") or "0"),
        gross_amount=Decimal(_cell("gross_amount") or "0"),
        fees=Decimal(_cell("fees") or "0"),
        tax=Decimal(_cell("tax") or "0"),
        flow_position=flow_pos,
        note=_cell("note"),
        external_reference=_cell("external_reference") or None,
        planned_entry=(
            Decimal(_cell("planned_entry")) if _cell("planned_entry") else None
        ),
        planned_stop=Decimal(_cell("planned_stop")) if _cell("planned_stop") else None,
        planned_target=(
            Decimal(_cell("planned_target")) if _cell("planned_target") else None
        ),
        risk_1r=Decimal(_cell("risk_1r")) if _cell("risk_1r") else None,
        tags=tags,
        signal_id=_cell("signal_id") or None,
    )


def _event_id(account_id: str, idempotency_key: str) -> str:
    digest = sha256(f"{account_id}\x00{idempotency_key}".encode()).hexdigest()
    return f"account-event:{digest[:32]}"
