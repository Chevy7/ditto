"""Domain contracts and port for user signal vetoes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol, runtime_checkable

__all__ = [
    "SignalVetoInput",
    "SignalVetoRow",
    "SignalVetoStorePort",
]


@dataclass(frozen=True, slots=True)
class SignalVetoInput:
    """Input payload for persisting one user PA/ICT/Wyckoff signal veto."""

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
    veto_id: str | None = None


@dataclass(frozen=True, slots=True)
class SignalVetoRow:
    """Persisted signal veto record used by the 4-leg Execution Alpha Waterfall."""

    veto_id: str
    signal_id: str
    strategy_id: str
    signal_date: date
    instrument_id: int
    ticker: str
    direction: Literal["buy", "sell"]
    signal_weight: float
    reference_price: float
    veto_reason_code: str
    veto_tags: tuple[str, ...]
    note: str
    account_id: str | None
    created_at: str


@runtime_checkable
class SignalVetoStorePort(Protocol):
    """Port for persisting and querying user signal vetoes."""

    def record_signal_veto(self, veto: SignalVetoInput) -> SignalVetoRow:
        """Persist or update one user signal veto with PA/ICT/Wyckoff reason."""
        ...

    def list_signal_vetoes(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        strategy_id: str | None = None,
        account_id: str | None = None,
        include_unscoped: bool = False,
        limit: int = 200,
    ) -> list[SignalVetoRow]:
        """List persisted signal vetoes filtered by optional date/strategy/account."""
        ...

    def delete_signal_vetoes(
        self,
        *,
        signal_date: date,
        instrument_id: int,
        account_id: str | None = None,
        signal_id: str | None = None,
        strategy_id: str | None = None,
    ) -> int:
        """Delete recorded signal vetoes matching exact scope."""
        ...
