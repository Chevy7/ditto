"""Manual ledger command adapter for multi-fill signal execution plans."""

from __future__ import annotations

from decimal import Decimal

from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountEvent,
    AccountEventJournalPort,
    AccountEventType,
)

from ditto_application.commands.account_ledger import (
    ManualAccountCommandHandler,
    ManualEventInput,
    RecordManualEventCommand,
    ReverseManualEventCommand,
)
from ditto_application.exceptions import AppCommandError, AppNotFoundError
from ditto_application.processes.portfolio.signal_plans import (
    BookedTradeReceipt,
    ManualBookTradeRequest,
    ManualReverseTradeRequest,
    ReversedTradeReceipt,
)

__all__ = ["ManualAccountCommandLedgerAdapter"]


class ManualAccountCommandLedgerAdapter:
    """Adapt ``ManualAccountCommandHandler`` to ``ManualLedgerMutationPort``."""

    def __init__(
        self,
        manual_handler: ManualAccountCommandHandler,
        *,
        journal: AccountEventJournalPort,
    ) -> None:
        self._handler = manual_handler
        self._journal = journal

    def find_event_by_key(
        self, account_id: str, idempotency_key: str
    ) -> AccountEvent | None:
        """Return an existing committed event for ``(account_id, idempotency_key)``."""
        return self._journal.find_by_idempotency_key(account_id, idempotency_key)

    def book_trade(self, request: ManualBookTradeRequest) -> BookedTradeReceipt:
        """Append one immutable BUY or SELL Manual ledger event with plan metadata."""
        event_type = (
            AccountEventType.BUY if request.side == "buy" else AccountEventType.SELL
        )
        receipt = self._handler.record(
            RecordManualEventCommand(
                account_id=request.account_id,
                event=ManualEventInput(
                    event_type=event_type,
                    trade_date=request.trade_date,
                    settlement_date=request.settlement_date,
                    idempotency_key=request.idempotency_key,
                    actor=request.actor,
                    instrument_id=InstrumentId(request.instrument_id),
                    quantity=Decimal(request.shares),
                    price=request.price,
                    fees=request.fees,
                    tax=request.tax,
                    note=request.note,
                    planned_entry=request.planned_entry,
                    planned_stop=request.planned_stop,
                    planned_target=request.planned_target,
                    risk_1r=request.risk_1r,
                    tags=request.tags,
                    signal_id=request.signal_id,
                    executed_at=request.executed_at,
                    external_reference=request.external_reference,
                ),
            )
        )
        if receipt.event is None:
            raise AppCommandError(
                "manual ledger trade booking returned no event",
                code="MANUAL_LEDGER_BOOK_FAILED",
            )
        return BookedTradeReceipt(
            event_id=receipt.event.event_id,
            status=receipt.status,
        )

    def reverse_trade(self, request: ManualReverseTradeRequest) -> ReversedTradeReceipt:
        """Append one immutable AccountEventType.REVERSAL event for a booked leg."""
        target = self._journal.get_event(request.account_id, request.reverses_event_id)
        if target is None:
            raise AppNotFoundError(
                f"manual ledger event not found: {request.reverses_event_id}",
                code="MANUAL_EVENT_NOT_FOUND",
            )
        resolved_trade_date = (
            max(request.trade_date, target.trade_date)
            if request.trade_date is not None
            else target.trade_date
        )
        resolved_settle_date = (
            max(request.settlement_date, resolved_trade_date)
            if request.settlement_date is not None
            else resolved_trade_date
        )
        receipt = self._handler.reverse(
            ReverseManualEventCommand(
                account_id=request.account_id,
                reverses_event_id=request.reverses_event_id,
                trade_date=resolved_trade_date,
                settlement_date=resolved_settle_date,
                idempotency_key=request.idempotency_key,
                actor=request.actor,
                note=request.note,
            )
        )
        if receipt.event is None:
            raise AppCommandError(
                "manual ledger reversal returned no event",
                code="MANUAL_LEDGER_REVERSE_FAILED",
            )
        return ReversedTradeReceipt(
            event_id=receipt.event.event_id,
            status=receipt.status,
        )
