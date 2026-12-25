"""
Consumer-owned read-only market, calendar & corporate-action port for backtests.

Inverts the backtest-to-data dependency (DIP): ``ditto_backtest`` owns the
minimal ``BacktestMarketPort`` protocol and query value objects (``BarQuery``,
``CorporateActionQuery``), while data-lake or in-memory test adapters implement
them from the outer layer without ``ditto_backtest`` importing ``ditto_data``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

import polars as pl
from ditto_portfolio.accounting.dividends import Distribution

__all__ = [
    "BacktestMarketPort",
    "BarQuery",
    "CorporateActionQuery",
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


@dataclass(frozen=True, kw_only=True)
class CorporateActionQuery:
    """Read-only PIT corporate-action (dividend/bonus/transfer) query contract."""

    instruments: list[str] | tuple[str, ...]
    start: str
    end: str
    asof: str | None = None

    def __post_init__(self) -> None:
        """Freeze caller-owned instrument lists into an immutable tuple."""
        object.__setattr__(self, "instruments", tuple(self.instruments))


@runtime_checkable
class BacktestMarketPort(Protocol):
    """Minimal consumer-owned read-only market, schedule & corporate-action port."""

    def get_bars(self, query: BarQuery) -> pl.DataFrame:
        """Return historical bar rows matching ``query``."""
        ...

    def get_schedule(self, start: str, end: str) -> pl.DataFrame:
        """Return trading calendar rows over ``[start, end]``."""
        ...

    def get_corporate_actions(
        self, query: CorporateActionQuery
    ) -> tuple[Distribution, ...]:
        """Return PIT-visible cash and share distributions matching ``query``."""
        ...
