"""The disclosed residual value of open delisted positions."""

from dataclasses import dataclass

from ditto_kernel.identity import InstrumentId


@dataclass(frozen=True, slots=True)
class RetainedDelistedPosition:
    """Open shares reconciled to their frozen, pre-exit price."""

    instrument_id: InstrumentId
    ticker: str
    delisted_on: str
    last_quote_date: str
    valuation_date: str
    quantity: int
    mark: float
    market_value: float
    source_snapshot_id: str


@dataclass(frozen=True, slots=True)
class DelistingValuation:
    """Period-end disclosure and zero-residual sensitivity."""

    as_of: str
    holdings: tuple[RetainedDelistedPosition, ...]
    retained_value: float
    nav_at_zero_residual: float
    policy: str = "last_verified_mark"
