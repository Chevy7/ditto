"""Receipt of a paid equity allocation."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from ditto_kernel.identity import InstrumentId


@dataclass(frozen=True, slots=True)
class PaidShareAllocation:
    """Whole shares and their subscription cost with a resale boundary."""

    issue_id: str
    instrument_id: InstrumentId
    quantity: int
    price: Decimal
    acquired_on: date
    sellable_on: date

    @property
    def cost(self) -> float:
        """Return the exact decimal payment expressed in ledger currency."""
        return float(self.quantity * self.price)
