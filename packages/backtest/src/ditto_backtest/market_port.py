"""
Consumer-owned read-only market & calendar input port for ``ditto_backtest``.

Inverts the backtest-to-data dependency (DIP): ``ditto_backtest`` owns the
minimal ``BacktestMarketPort`` protocol and query value objects (``BarQuery``,
``InstrumentQuery``), while data-lake or in-memory test adapters implement them
from the outer layer without ``ditto_backtest`` importing ``ditto_data``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import polars as pl

__all__ = [
    "BacktestMarketPort",
    "BarQuery",
    "InstrumentQuery",
]


@dataclass(frozen=True, kw_only=True)
class BarQuery:
    """Read-only bar slice query contract consumed by ``BacktestMarketPort``."""

    instruments: list[str] | tuple[str, ...]
    start: str
    end: str
    frequency: str = "daily"
    adj: str = "none"
    asof: str | None = None
    dataset_id: str | None = None
    with_execution_state: bool = False

    def __post_init__(self) -> None:
        """Freeze caller-owned instrument lists into an immutable tuple."""
        object.__setattr__(self, "instruments", tuple(self.instruments))


@dataclass(frozen=True)
class InstrumentQuery:
    """Optional roster filter contract for market adapters."""

    asset_class: str | None = None
    exchange: str | None = None
    universe: str | None = None


@runtime_checkable
class BacktestMarketPort(Protocol):
    """Minimal consumer-owned read-only market & schedule port for backtesting."""

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        """Return historical bar rows matching ``query``."""
        ...

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """Return trading calendar rows over ``[start, end]``."""
        ...
