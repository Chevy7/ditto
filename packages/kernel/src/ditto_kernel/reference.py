"""Read-only security master, profile dictionaries, and trading calendar contracts."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal, Protocol, runtime_checkable

__all__ = [
    "CN_NON_UNIT_STOCK_PAR_VALUES",
    "CBProfileRow",
    "ETFProfileRow",
    "FuturesProductRow",
    "InstrumentMasterRow",
    "InstrumentSummary",
    "MarketRegion",
    "ReferenceAssetClass",
    "ReferenceReaderPort",
    "TaxonomySectorRow",
    "default_cn_equity_par_value",
]

type ReferenceAssetClass = Literal[
    "stock",
    "etf",
    "index",
    "futures",
    "cb",
    "repo",
    "fx",
    "commodity",
    "crypto",
    "rate",
]

type MarketRegion = Literal["CN", "HK", "US", "GLOBAL"]

CN_NON_UNIT_STOCK_PAR_VALUES: Final[dict[tuple[str, str], float]] = {
    ("SSE", "601899"): 0.1,
    ("SSE", "603993"): 0.2,
}

_PAR_EXCHANGE_ALIASES: Final[dict[str, str]] = {
    "SSE": "SSE",
    "SH": "SSE",
    "XSHG": "SSE",
    "SZSE": "SZSE",
    "SZ": "SZSE",
    "XSHE": "SZSE",
    "BSE": "BSE",
    "BJ": "BSE",
    "XBSE": "BSE",
}


def default_cn_equity_par_value(
    *,
    ticker: str,
    exchange: str = "SSE",
    asset_class: str = "stock",
) -> float:
    """Resolve statutory A-share stock par value (CNY), defaulting to 1.0."""
    if asset_class.strip().lower() != "stock":
        return 1.0
    raw_ticker = ticker.strip().upper()
    code, _, suffix = raw_ticker.partition(".")
    raw_exch = exchange.strip().upper()
    norm_exch = _PAR_EXCHANGE_ALIASES.get(raw_exch) or _PAR_EXCHANGE_ALIASES.get(
        suffix, raw_exch
    )
    return CN_NON_UNIT_STOCK_PAR_VALUES.get((norm_exch, code), 1.0)


class _DefaultParValue(float):
    """Sentinel float distinguishing omitted ``par_value`` from explicit ``1.0``."""


_DEFAULT_PAR_VALUE: Final[float] = _DefaultParValue(1.0)


@dataclass(frozen=True, slots=True)
class InstrumentMasterRow:
    """Stable instrument identity row in ``reference.sqlite`` (``instrument``)."""

    instrument_id: int
    vendor_code: str
    ticker: str
    name: str
    asset_class: ReferenceAssetClass
    exchange: str
    board: str | None = None
    list_date: date | None = None
    delist_date: date | None = None
    is_active: bool = True
    etf_category: str | None = None
    settlement_cycle: int | None = None
    price_limit_rate: float | None = None
    nav_lag_days: int | None = None
    market_region: MarketRegion = "CN"
    currency: str = "CNY"
    par_value: float = _DEFAULT_PAR_VALUE

    def __post_init__(self) -> None:
        """Resolve statutory par value when omitted and enforce positive value."""
        if type(self.par_value) is _DefaultParValue:
            resolved = default_cn_equity_par_value(
                ticker=self.ticker or self.vendor_code,
                exchange=self.exchange,
                asset_class=self.asset_class,
            )
            object.__setattr__(self, "par_value", resolved)
        else:
            numeric = float(self.par_value)
            if not math.isfinite(numeric) or numeric <= 0.0:
                msg = (
                    f"par_value must be a positive finite float, got {self.par_value!r}"
                )
                raise ValueError(msg)
            object.__setattr__(self, "par_value", numeric)


@dataclass(frozen=True, slots=True)
class InstrumentSummary:
    """Compact O(1) display & identity projection for an instrument."""

    instrument_id: int
    vendor_code: str
    ticker: str
    name: str
    asset_class: ReferenceAssetClass
    exchange: str
    board: str | None = None
    market_region: MarketRegion = "CN"
    currency: str = "CNY"


@dataclass(frozen=True, slots=True)
class ETFProfileRow:
    """Orthogonal ETF static profile row in ``reference.etf_profile``."""

    instrument_id: int
    etf_category: str
    settlement_days: int
    price_limit_rate: float
    nav_lag_days: int = 0
    underlying_index_id: int | None = None


@dataclass(frozen=True, slots=True)
class CBProfileRow:
    """Convertible bond static terms row in ``reference.cb_profile``."""

    instrument_id: int
    underlying_instrument_id: int
    par_value: float = 100.0
    issue_size_cny: float | None = None
    maturity_date: date | None = None
    convert_start_date: date | None = None
    convert_end_date: date | None = None
    initial_convert_price: float | None = None
    redeem_trigger_ratio: float = 1.30
    put_trigger_ratio: float = 0.70


@dataclass(frozen=True, slots=True)
class FuturesProductRow:
    """Futures product specification row in ``reference.futures_product``."""

    product_code: str
    instrument_id: int
    spot_instrument_id: int | None
    exchange: str
    contract_multiplier: float
    default_margin_ratio: float


@dataclass(frozen=True, slots=True)
class TaxonomySectorRow:
    """Multi-taxonomy sector dictionary row in ``reference.taxonomy_sector``."""

    taxonomy: str
    sector_code: str
    sector_name: str
    level: int
    parent_code: str | None = None
    is_active: bool = True


@runtime_checkable
class ReferenceReaderPort(Protocol):
    """Narrow read-only port for security master, profile dicts, aliases & calendar."""

    def is_trading_day(self, day: date, *, exchange: str = "SSE") -> bool:
        """Return whether ``day`` is open (fail-closed if unrecorded)."""
        ...

    def first_trading_day_strictly_after(
        self,
        day: date,
        *,
        exchange: str = "SSE",
    ) -> date:
        """Return the first open trading day strictly after ``day`` (fail-closed)."""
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
        """Return ``{alias_code: canonical_vendor_code}`` for ``source``."""
        ...

    def resolve_instrument_id(
        self,
        code: str,
        *,
        as_of_date: date | None = None,
        source: str = "tushare",
    ) -> int | None:
        """Resolve canonical ``vendor_code`` or PIT alias to ``instrument_id``."""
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

    def get_instrument_summary(self, instrument_id: int) -> InstrumentSummary | None:
        """Return O(1) cached compact summary for one ``instrument_id``."""
        ...

    def get_instrument_summaries(
        self, instrument_ids: Iterable[int]
    ) -> dict[int, InstrumentSummary]:
        """Return O(1) cached compact summaries for a batch of instruments."""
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
        """Query ``instrument`` with optional filters and pagination."""
        ...

    def get_tickers_by_ids(self, instrument_ids: Iterable[int]) -> dict[int, str]:
        """Map ``instrument_id -> vendor_code`` for a batch of instruments."""
        ...

    def get_etf_profile(self, instrument_id: int) -> ETFProfileRow | None:
        """Return O(1) cached ETF static profile by ``instrument_id``."""
        ...

    def list_etf_profiles(self) -> dict[int, ETFProfileRow]:
        """Return O(1) cached mapping of all ``etf_profile`` rows."""
        ...

    def get_cb_profile(self, instrument_id: int) -> CBProfileRow | None:
        """Return O(1) cached convertible bond profile by ``instrument_id``."""
        ...

    def list_cb_profiles(self) -> dict[int, CBProfileRow]:
        """Return O(1) cached mapping of all ``cb_profile`` rows."""
        ...

    def get_futures_product(self, product_code: str) -> FuturesProductRow | None:
        """Return O(1) cached futures product specification by ``product_code``."""
        ...

    def list_futures_products(self) -> dict[str, FuturesProductRow]:
        """Return O(1) cached mapping of all ``futures_product`` rows."""
        ...

    def get_taxonomy_sector(
        self,
        taxonomy: str,
        sector_code: str,
    ) -> TaxonomySectorRow | None:
        """Return O(1) cached taxonomy sector dictionary row."""
        ...

    def list_taxonomy_sectors(
        self,
        *,
        taxonomy: str | None = None,
    ) -> list[TaxonomySectorRow]:
        """Return O(1) cached taxonomy sector rows optionally filtered by taxonomy."""
        ...
