"""Signal veto recording command handler."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal

from ditto_data.state.control_store import (
    SignalVetoInput,
    SignalVetoRow,
    StateControlStore,
    WorkstationResearchStatePort,
    workstation_research_state_for_root,
)
from ditto_portfolio.account_projection import is_consolidated_manual_account_id

from ditto_application.exceptions import AppCommandError, AppValidationError

__all__ = [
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
    ts_code: str = ""
    veto_tags: tuple[str, ...] = ()
    note: str = ""
    account_id: str | None = None


class SignalVetoCommandHandler:
    """Persist user PA/ICT/Wyckoff signal vetoes into RPO=0 ``workstation.sqlite``."""

    def __init__(
        self,
        *,
        control_store: StateControlStore | None = None,
        workstation_state: WorkstationResearchStatePort | None = None,
    ) -> None:
        if workstation_state is not None:
            self._store: WorkstationResearchStatePort = workstation_state
        elif control_store is not None:
            self._store = workstation_research_state_for_root(control_store.state_root)
        else:
            msg = "SignalVetoCommandHandler requires workstation_state or control_store"
            raise AppValidationError(msg)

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
                    ts_code=command.ts_code,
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
