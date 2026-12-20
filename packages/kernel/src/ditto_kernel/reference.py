"""Read-only security master and trading calendar reference contracts."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal, Protocol, runtime_checkable

__all__ = [
    "InstrumentMasterRow",
    "ReferenceReaderPort",
]


@dataclass(frozen=True, slots=True)
class InstrumentMasterRow:
    """Stable instrument identity row in ``reference.sqlite``."""

    instrument_id: int
    ts_code: str
    ticker: str
    name: str
    asset_class: Literal["stock", "etf", "cb", "index", "futures", "repo"]
    exchange: str
    board: str | None = None
    list_date: date | None = None
    delist_date: date | None = None
    is_active: bool = True
    etf_category: str | None = None
    settlement_cycle: int | None = None
    price_limit_rate: float | None = None
    nav_lag_days: int | None = None


@runtime_checkable
class ReferenceReaderPort(Protocol):
    """Narrow read-only port for security master, alias resolution, and calendar."""

    def is_trading_day(self, day: date, *, exchange: str = "SSE") -> bool:
        """Return whether ``day`` is open (fail-closed if unrecorded)."""
        ...

    def next_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return the first open trading day strictly after ``day``."""
        ...

    def on_or_next_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return ``day`` if open, else the first open trading day after ``day``."""
        ...

    def prev_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return the latest open trading day strictly before ``day``."""
        ...

    def offset_trading_days(
        self,
        day: date,
        offset: int,
        *,
        exchange: str = "SSE",
    ) -> date:
        """Advance or step back by ``offset`` open trading sessions from ``day``."""
        ...

    def calendar_bounds(
        self, *, exchange: str = "SSE"
    ) -> tuple[date | None, date | None]:
        """Return ``(min_open_date, max_open_date)`` recorded in the calendar."""
        ...

    def list_trading_days(
        self,
        start: date | str,
        end: date | str,
        *,
        exchange: str = "SSE",
    ) -> list[date]:
        """Return all open trading dates in ``[start, end]`` sorted ascending."""
        ...

    def list_calendar_range(
        self,
        start: date | str,
        end: date | str,
        *,
        exchange: str = "SSE",
    ) -> list[dict[str, object]]:
        """Return all calendar rows (open & closed) in ``[start, end]``."""
        ...

    def list_alias_map(self, *, source: str = "tushare") -> dict[str, str]:
        """Return ``{alias_code: canonical_ts_code}`` for ``source``."""
        ...

    def resolve_instrument_id(
        self,
        code: str,
        *,
        as_of_date: date | None = None,
        source: str = "tushare",
    ) -> int | None:
        """Resolve canonical ``ts_code`` or PIT alias to stable ``instrument_id``."""
        ...

    def exchange_counts(
        self,
        *,
        asset_class: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
    ) -> dict[str, int]:
        """Return server-side aggregated instrument counts grouped by exchange."""
        ...

    def get_instrument(self, instrument_id: int) -> InstrumentMasterRow | None:
        """Read one instrument master row by ``instrument_id``."""
        ...

    def list_instruments(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
        instrument_ids: Iterable[int] | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[InstrumentMasterRow]:
        """Query ``instrument_master`` with optional filters and pagination."""
        ...

    def get_ts_codes_by_ids(self, instrument_ids: Iterable[int]) -> dict[int, str]:
        """Map ``instrument_id -> ts_code`` for a batch of instruments."""
        ...
