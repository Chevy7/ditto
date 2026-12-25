"""Signal veto recording and deletion command handler."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from ditto_execution.signal_vetoes import (
    SignalVetoInput,
    SignalVetoRow,
    SignalVetoStorePort,
)
from ditto_portfolio.account_projection import is_consolidated_manual_account_id

from ditto_application.exceptions import AppCommandError

__all__ = [
    "DeleteSignalVetoCommand",
    "RecordSignalVetoCommand",
    "SignalVetoCommandHandler",
]


@dataclass(frozen=True, slots=True)
class RecordSignalVetoCommand:
    """User PA/ICT/Wyckoff veto command for an active strategy signal."""

    signal_id: str
    strategy_id: str
    signal_date: date
    instrument_id: int
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    veto_reason_code: str
    ticker: str = ""
    veto_tags: tuple[str, ...] = ()
    note: str = ""
    account_id: str | None = None


@dataclass(frozen=True, slots=True)
class DeleteSignalVetoCommand:
    """Exact-scope deletion command for a standalone or plan-linked signal veto."""

    signal_date: date
    instrument_id: int
    signal_id: str
    strategy_id: str
    account_id: str | None = None


class SignalVetoCommandHandler:
    """Persist and delete PA/ICT/Wyckoff signal vetoes in ``workstation.sqlite``."""

    def __init__(
        self,
        *,
        veto_store: SignalVetoStorePort,
    ) -> None:
        self._store = veto_store

    def record(self, command: RecordSignalVetoCommand) -> SignalVetoRow:
        """Validate and persist one signal veto."""
        if is_consolidated_manual_account_id(command.account_id):
            raise AppCommandError(
                "ALL_MANUAL is a virtual consolidated read-only view and "
                "cannot be mutated",
                details={
                    "code": "CONSOLIDATED_ACCOUNT_READ_ONLY",
                    "account_id": command.account_id,
                },
            )
        try:
            return self._store.record_signal_veto(
                SignalVetoInput(
                    signal_id=command.signal_id,
                    strategy_id=command.strategy_id,
                    signal_date=command.signal_date,
                    instrument_id=command.instrument_id,
                    ticker=command.ticker,
                    direction=command.direction,
                    signal_weight=command.signal_weight,
                    reference_price=command.reference_price,
                    veto_reason_code=command.veto_reason_code,
                    veto_tags=command.veto_tags,
                    note=command.note,
                    account_id=command.account_id,
                )
            )
        except ValueError as exc:
            raise AppCommandError(str(exc)) from exc

    def delete(self, command: DeleteSignalVetoCommand) -> int:
        """Delete one exact-scope signal veto without wiping sibling strategies."""
        if is_consolidated_manual_account_id(command.account_id):
            raise AppCommandError(
                "ALL_MANUAL is a virtual consolidated read-only view and "
                "cannot be mutated",
                details={
                    "code": "CONSOLIDATED_ACCOUNT_READ_ONLY",
                    "account_id": command.account_id,
                },
            )
        return self._store.delete_signal_vetoes(
            signal_date=command.signal_date,
            instrument_id=command.instrument_id,
            account_id=command.account_id,
            signal_id=command.signal_id,
            strategy_id=command.strategy_id,
        )
