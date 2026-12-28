"""
MetadataService - Data Layer v2 unified metadata facade.

Backed strictly by:
- Tier 2 ``ReferenceStore`` (``reference.sqlite``): ``instrument_master``,
  ``instrument_alias``, ``trading_calendar``
- Tier 1 ``LakeQueryService`` (``data/lake/``): ``ref_industry_member``,
  ``equity_daily`` (for PIT ST flags)
- Business ``UniverseStore`` (``data/metadata/metadata.sqlite``): user-defined
  ``universe*`` tables

Zero ``ditto_data.storage.*`` imports, zero ``etf_reference.json`` white-lists.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, timedelta
from typing import Any, Literal

import polars as pl
from ditto_kernel import AmbiguousTickerError, NoIdentifierProvidedError
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow, ReferenceReaderPort
from ditto_platform.foundation import DataCache, SQLiteClient

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.errors import IdentifierNotFoundError
from ditto_data.lake.query_service import LakeQueryService
from ditto_data.reference.store import ReferenceStore
from ditto_data.services.universe_store import (
    RebalanceReader,
    RebalanceWriter,
    UniverseReader,
    UniverseWriter,
)
from ditto_data.sources.tushare.transformer import TushareExchangeTransformer

__all__ = [
    "CalendarFacade",
    "CalendarSessionQuery",
    "InstrumentFacade",
    "MetadataService",
    "UniverseFacade",
]


_MIN_INSTRUMENT_ID_DIGITS = 7

_CALENDAR_RANGE_SCHEMA: dict[str, type[pl.DataType]] = {
    "exchange": pl.String,
    "trade_date": pl.String,
    "is_open": pl.Boolean,
    "session_ordinal": pl.Int64,
    "prev_open_date": pl.String,
    "next_open_date": pl.String,
}

_INSTRUMENT_FRAME_SCHEMA: dict[str, type[pl.DataType]] = {
    "instrument_id": pl.Int64,
    "vendor_code": pl.String,
    "source_ticker": pl.String,
    "ticker": pl.String,
    "name": pl.String,
    "display_name": pl.String,
    "asset_class": pl.String,
    "exchange": pl.String,
    "board": pl.String,
    "list_date": pl.String,
    "delist_date": pl.String,
    "is_active": pl.Boolean,
    "is_st": pl.Boolean,
    "etf_category": pl.String,
    "settlement_cycle": pl.Int64,
    "limit_pct": pl.Float64,
    "nav_lag_days": pl.Int64,
}


def _instruments_to_frame(rows: Sequence[InstrumentMasterRow]) -> pl.DataFrame:
    """Convert instrument rows with explicit schema (avoids 100-row inference crash)."""
    if not rows:
        return pl.DataFrame()
    return pl.DataFrame(
        [_instrument_row_to_dict(r) for r in rows],
        schema=_INSTRUMENT_FRAME_SCHEMA,
    )


def _parse_date_opt(value: date | str | None) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _standard_to_source_ticker(standard_ticker: str, source: str) -> str:
    if source.lower() == "tushare":
        return TushareExchangeTransformer().from_standard(standard_ticker)
    return standard_ticker


def _instrument_row_to_dict(row: InstrumentMasterRow) -> dict[str, Any]:
    return {
        "instrument_id": row.instrument_id,
        "vendor_code": row.vendor_code,
        "source_ticker": row.vendor_code,
        "ticker": row.ticker,
        "name": row.name,
        "display_name": row.name,
        "asset_class": row.asset_class,
        "exchange": row.exchange,
        "board": row.board,
        "list_date": row.list_date.isoformat() if row.list_date else None,
        "delist_date": row.delist_date.isoformat() if row.delist_date else None,
        "is_active": row.is_active,
        "is_st": "ST" in row.name.upper(),
        "etf_category": row.etf_category,
        "settlement_cycle": row.settlement_cycle,
        "limit_pct": row.price_limit_rate,
        "nav_lag_days": row.nav_lag_days,
    }


class CalendarSessionQuery:
    """Read trading-session evidence from ``ReferenceReaderPort``."""

    def __init__(
        self, reference_store: ReferenceReaderPort, *, exchange: str = "SSE"
    ) -> None:
        self._store = reference_store
        self._exchange = exchange

    def calendar_status(self, day: str | date) -> Literal["open", "closed", "missing"]:
        """Distinguish a recorded closure from a missing calendar row."""
        target = _parse_date_opt(day)
        if target is None:
            return "missing"
        rows = self._store.list_calendar_range(target, target, exchange=self._exchange)
        if not rows:
            return "missing"
        return "open" if bool(rows[0]["is_open"]) else "closed"

    def previous_session_or_gap(self, before: date) -> tuple[date, bool]:
        """Resolve the latest open session strictly before ``before``."""
        try:
            prev_day = self._store.prev_trading_day(before, exchange=self._exchange)
            return prev_day, False
        except LookupError:
            return before - timedelta(days=1), True

    def next_session_or_gap(self, after: date) -> tuple[date, bool]:
        """Resolve the next open session strictly after ``after``."""
        try:
            next_day = self._store.next_trading_day(after, exchange=self._exchange)
            return next_day, False
        except LookupError:
            return after + timedelta(days=1), True


class CalendarFacade:
    """Calendar read facade backed by ``ReferenceReaderPort``."""

    def __init__(self, reference_store: ReferenceReaderPort) -> None:
        self._store = reference_store

    def list_trading_days(
        self,
        start: str | date,
        end: str | date,
        exchange: str = "SSE",
    ) -> list[str]:
        """Return ISO open trading dates in ``[start, end]``."""
        return [
            d.isoformat()
            for d in self._store.list_trading_days(start, end, exchange=exchange)
        ]

    def list_calendar_range(
        self,
        start: str | date,
        end: str | date,
        exchange: str = "SSE",
    ) -> pl.DataFrame:
        """Return full calendar rows (open & closed) in ``[start, end]``."""
        rows = self._store.list_calendar_range(start, end, exchange=exchange)
        return (
            pl.DataFrame(rows, schema=_CALENDAR_RANGE_SCHEMA)
            if rows
            else pl.DataFrame()
        )

    def is_trading_day(self, day: str | date, exchange: str = "SSE") -> bool:
        """Return whether ``day`` is an open trading session."""
        target = _parse_date_opt(day)
        if target is None:
            return False
        return self._store.is_trading_day(target, exchange=exchange)

    def get_last_trading_day(
        self,
        asof: str | date,
        exchange: str = "SSE",
    ) -> str | None:
        """Return latest open trading day ``<= asof``."""
        target = _parse_date_opt(asof)
        if target is None:
            return None
        if self._store.is_trading_day(target, exchange=exchange):
            return target.isoformat()
        try:
            return self._store.prev_trading_day(target, exchange=exchange).isoformat()
        except LookupError:
            return None

    def previous_session_or_gap(
        self, before: date, exchange: str = "SSE"
    ) -> tuple[date, bool]:
        """Return ``(previous_open_day, gap_detected)``."""
        return CalendarSessionQuery(
            self._store, exchange=exchange
        ).previous_session_or_gap(before)


class InstrumentFacade:
    """Instrument & industry lookup facade backed by ``ReferenceStore`` + Lake."""

    def __init__(
        self,
        reference_store: ReferenceStore,
        *,
        catalog_store: LakeCatalogStore | None = None,
        lake_query: LakeQueryService | None = None,
    ) -> None:
        self._store = reference_store
        self._catalog_store = catalog_store
        self._lake_query = lake_query

    def get_instrument(self, instrument_id: int) -> dict[str, Any] | None:
        """Return instrument metadata dict or ``None``."""
        row = self._store.get_instrument(int(instrument_id))
        return _instrument_row_to_dict(row) if row is not None else None

    def search_catalog(
        self,
        *,
        term: str,
        clock: QueryClock,
        asset_class: str | None,
        exchange: str | None,
        is_active: bool | None,
        instrument_ids: Sequence[int] | None,
    ) -> pl.DataFrame:
        """Display lookup only. Trading uses the current instrument identity."""
        former = (
            self._lake_query.visible_instrument_names(clock=clock)
            if self._lake_query is not None
            else []
        )
        rows = self._store.search_catalog(
            term=term,
            former_names=former,
            through=clock.as_of_date,
            asset_class=asset_class,
            exchange=exchange,
            is_active=is_active,
            instrument_ids=None if instrument_ids is None else set(instrument_ids),
        )
        return _instruments_to_frame(rows)

    def find_securities(
        self,
        *,
        source_tickers: Sequence[str] | None = None,
        instrument_ids: Sequence[int] | None = None,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
        asof: str | date | None = None,
        search: str | None = None,
    ) -> pl.DataFrame:
        """Query instruments from Tier 2 ``instrument_master``."""
        ids = list(instrument_ids) if instrument_ids is not None else None
        if source_tickers is not None:
            resolved = self.resolve_instrument_ids_batch(
                list(source_tickers), asof=asof
            )
            matches = set(resolved.values())
            ids = (
                list(matches) if ids is None else [iid for iid in ids if iid in matches]
            )
        rows = self._store.list_instruments(
            asset_class=asset_class,
            exchange=exchange,
            is_active=is_active,
            search=search,
            instrument_ids=ids,
        )
        asof_d = _parse_date_opt(asof)
        if asof_d is not None:
            rows = [
                r
                for r in rows
                if (r.list_date is None or r.list_date <= asof_d)
                and (r.delist_date is None or r.delist_date > asof_d)
            ]
        return _instruments_to_frame(rows)

    def list_instrument_ids(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
    ) -> list[int]:
        """Return matching instrument IDs."""
        return [
            r.instrument_id
            for r in self._store.list_instruments(
                asset_class=asset_class,
                exchange=exchange,
                is_active=is_active,
            )
        ]

    def exchange_counts(
        self,
        *,
        asset_class: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
        excluded_asset_classes: frozenset[str] = frozenset(),
    ) -> dict[str, int]:
        """Return server-side aggregated instrument counts by exchange."""
        return self._store.exchange_counts(
            excluded_asset_classes=excluded_asset_classes,
            asset_class=asset_class,
            is_active=is_active,
            search=search,
        )

    def resolve_instrument_id(
        self,
        code: str,
        *,
        source: str = "tushare",
        asof: str | date | None = None,
    ) -> int | None:
        """Resolve canonical ``ts_code`` or alias to ``instrument_id``."""
        return self._store.resolve_instrument_id(
            code,
            as_of_date=_parse_date_opt(asof),
            source=source,
        )

    def _match_bare_ticker(
        self,
        ticker: str,
        *,
        asset_class: str | None = None,
        asof: str | date | None = None,
    ) -> list[InstrumentMasterRow]:
        rows = self._store.list_instruments(
            asset_class=asset_class,
            is_active=True if asof is None else None,
            search=ticker,
        )
        asof_d = _parse_date_opt(asof)
        matched: list[InstrumentMasterRow] = []
        for row in rows:
            if row.ticker != ticker:
                continue
            if asof_d is not None:
                if row.list_date is not None and row.list_date > asof_d:
                    continue
                if row.delist_date is not None and row.delist_date <= asof_d:
                    continue
            matched.append(row)
        return matched

    def _resolve_positional_identifier(
        self,
        identifier: str | int,
        *,
        asset_class: str | None,
        source: str,
        asof_d: date | None,
    ) -> int | None:
        if isinstance(identifier, int):
            return identifier if self._store.get_instrument(identifier) else None
        raw = str(identifier).strip()
        if raw.isdigit() and len(raw) >= _MIN_INSTRUMENT_ID_DIGITS:
            iid = int(raw)
            return iid if self._store.get_instrument(iid) else None
        for candidate in (raw, _standard_to_source_ticker(raw, source)):
            direct = self._store.resolve_instrument_id(
                candidate, as_of_date=asof_d, source=source
            )
            if direct is not None:
                return direct
        matches = self._store.list_instruments(
            asset_class=asset_class, search=raw, limit=5
        )
        for row in matches:
            if row.ticker == raw or row.vendor_code.upper() == raw.upper():
                return row.instrument_id
        return None

    def _resolve_standard_ticker_id(
        self,
        standard_ticker: str,
        *,
        source: str,
        asof_d: date | None,
    ) -> int | None:
        cleaned = standard_ticker.strip()
        source_ticker = _standard_to_source_ticker(cleaned, source)
        resolved = self._store.resolve_instrument_id(
            source_ticker, as_of_date=asof_d, source=source
        )
        if resolved is None and source_ticker != cleaned:
            resolved = self._store.resolve_instrument_id(
                cleaned, as_of_date=asof_d, source=source
            )
        return resolved

    def _resolve_bare_ticker_id(
        self,
        ticker: str,
        *,
        asset_class: str | None,
        source: str,
        asof: str | date | None,
        asof_d: date | None,
    ) -> int | None:
        cleaned = ticker.strip()
        matched = self._match_bare_ticker(cleaned, asset_class=asset_class, asof=asof)
        if not matched:
            return None
        if len(matched) > 1:
            raise AmbiguousTickerError(
                ticker=cleaned,
                matches=[
                    {
                        "source_ticker": row.vendor_code,
                        "instrument_id": row.instrument_id,
                        "name": row.name,
                    }
                    for row in matched
                ],
            )
        return self._store.resolve_instrument_id(
            matched[0].vendor_code, as_of_date=asof_d, source=source
        )

    def resolve_instrument_identifier(
        self,
        identifier: str | int | None = None,
        *,
        instrument_id: int | None = None,
        standard_ticker: str | None = None,
        ticker: str | None = None,
        asset_class: str | None = None,
        source: str = "tushare",
        asof: str | date | None = None,
    ) -> int | None:
        """
        Resolve an instrument identifier to ``instrument_id``.

        Supports either a single positional ``identifier`` (int ID, ``ts_code``,
        standard ticker, or bare 6-digit ticker) or structured keyword arguments
        with priority ``instrument_id > standard_ticker > ticker``.
        """
        asof_d = _parse_date_opt(asof)
        if identifier is not None:
            return self._resolve_positional_identifier(
                identifier, asset_class=asset_class, source=source, asof_d=asof_d
            )
        if instrument_id is not None:
            return (
                int(instrument_id)
                if self._store.get_instrument(int(instrument_id)) is not None
                else None
            )
        if standard_ticker is not None:
            return self._resolve_standard_ticker_id(
                standard_ticker, source=source, asof_d=asof_d
            )
        if ticker is not None:
            return self._resolve_bare_ticker_id(
                ticker,
                asset_class=asset_class,
                source=source,
                asof=asof,
                asof_d=asof_d,
            )
        raise NoIdentifierProvidedError(
            "未提供任何标识符 (instrument_id / standard_ticker / ticker)"
        )

    def resolve_source_ticker_strict(
        self,
        *,
        instrument_id: int | None = None,
        standard_ticker: str | None = None,
        ticker: str | None = None,
        asset_class: str = "stock",
        source: str = "tushare",
        asof: str | date | None = None,
    ) -> str:
        """
        Resolve any identifier to a canonical source ticker, failing closed.

        Priority: ``instrument_id > standard_ticker > ticker``.
        """
        asof_d = _parse_date_opt(asof)
        if instrument_id is not None:
            row = self._store.get_instrument(int(instrument_id))
            if row is None:
                raise IdentifierNotFoundError(
                    identifier=str(instrument_id),
                    identifier_type="instrument_id",
                )
            return row.vendor_code

        if standard_ticker is not None:
            converted = _standard_to_source_ticker(standard_ticker.strip(), source)
            resolved_id = self._store.resolve_instrument_id(
                converted, as_of_date=asof_d, source=source
            )
            if resolved_id is None:
                raise IdentifierNotFoundError(
                    identifier=standard_ticker,
                    identifier_type="standard_ticker",
                )
            row = self._store.get_instrument(resolved_id)
            return row.vendor_code if row is not None else converted

        if ticker is not None:
            matched = self._match_bare_ticker(
                ticker.strip(), asset_class=asset_class, asof=asof
            )
            if not matched:
                raise IdentifierNotFoundError(
                    identifier=ticker,
                    identifier_type="ticker",
                )
            if len(matched) > 1:
                raise AmbiguousTickerError(
                    ticker=ticker.strip(),
                    matches=[
                        {
                            "source_ticker": row.vendor_code,
                            "instrument_id": row.instrument_id,
                            "name": row.name,
                        }
                        for row in matched
                    ],
                )
            return matched[0].vendor_code

        raise ValueError("必须指定 ticker / standard_ticker / instrument_id 之一")

    def resolve_instrument_ids_batch(
        self,
        codes: Iterable[str],
        *,
        source: str = "tushare",
        asof: str | date | None = None,
    ) -> dict[str, int]:
        """Batch resolve source tickers to ``instrument_id``."""
        asof_d = _parse_date_opt(asof)
        out: dict[str, int] = {}
        for code in codes:
            iid = self._store.resolve_instrument_id(
                code, as_of_date=asof_d, source=source
            )
            if iid is not None:
                out[code] = iid
        return out

    def resolve_source_ticker(
        self,
        instrument_id: int,
        *,
        source: str = "tushare",
    ) -> str | None:
        """Return canonical ``ts_code`` for ``instrument_id``."""
        _ = source
        row = self._store.get_instrument(int(instrument_id))
        return row.vendor_code if row is not None else None

    def get_source_ticker(
        self, instrument_id: int, source: str = "tushare"
    ) -> str | None:
        """Alias for :meth:`resolve_source_ticker`."""
        return self.resolve_source_ticker(instrument_id, source=source)

    def get_source_tickers(
        self,
        instrument_ids: Iterable[int],
        source: str = "tushare",
    ) -> dict[int, str]:
        """Batch map ``instrument_id -> ts_code``."""
        _ = source
        return self._store.get_tickers_by_ids(instrument_ids)

    def get_stock_names(self, instrument_ids: Iterable[int]) -> dict[int, str]:
        """Batch map ``instrument_id -> name``."""
        rows = self._store.list_instruments(instrument_ids=instrument_ids)
        return {r.instrument_id: r.name for r in rows}

    def get_st_status_batch(
        self,
        instrument_ids: Sequence[int],
        *,
        clock: QueryClock | None = None,
    ) -> dict[int, bool]:
        """Return PIT ST status from ``ref_security_status_intervals`` or fallback."""
        if self._lake_query is not None and clock is not None:
            intervals = self._lake_query.query(
                "ref_security_status_intervals",
                clock=clock,
                instrument_ids=list(instrument_ids),
            )
            if not intervals.is_empty() and "is_st" in intervals.columns:
                latest = (
                    intervals.sort("effective_from").group_by("instrument_id").tail(1)
                    if "effective_from" in intervals.columns
                    else intervals
                )
                return {
                    int(r["instrument_id"]): bool(r["is_st"])
                    for r in latest.iter_rows(named=True)
                }
        rows = self._store.list_instruments(instrument_ids=instrument_ids)
        return {r.instrument_id: "ST" in r.name.upper() for r in rows}

    def find_industries(
        self,
        *,
        clock: QueryClock | None = None,
        source: str = "sw",
        level: str | None = None,
    ) -> pl.DataFrame:
        """Return SW taxonomy from ``ref_industry_intervals`` + ``taxonomy_sector``."""
        _ = source
        if self._lake_query is None:
            return pl.DataFrame()
        effective_clock = clock
        if effective_clock is None:
            if self._catalog_store is None:
                return pl.DataFrame()
            wm = self._catalog_store.get_watermark("ref_industry_intervals")
            if wm is None or wm.latest_business_date is None:
                return pl.DataFrame()
            effective_clock = QueryClock.post_close(wm.latest_business_date)
        df = self._lake_query.query("ref_industry_intervals", clock=effective_clock)
        if df.is_empty():
            return df
        if "taxonomy" in df.columns:
            sw_pit = df.filter(pl.col("taxonomy") == "sw_pit")
            df = sw_pit if not sw_pit.is_empty() else df
        code_col = "l1_code"
        if level == "L2" and "l2_code" in df.columns:
            code_col = "l2_code"
        elif level == "L3" and "l3_code" in df.columns:
            code_col = "l3_code"
        if code_col not in df.columns:
            return pl.DataFrame()
        sector_names = {
            row.sector_code: row.sector_name
            for tax in ("sw_2014", "sw_2021", "sw_pit")
            for row in self._store.list_taxonomy_sectors(taxonomy=tax)
        }
        codes_df = (
            df.select(pl.col(code_col).cast(pl.String).alias("industry_id"))
            .drop_nulls()
            .unique()
            .sort("industry_id")
        )
        return codes_df.with_columns(
            (
                pl.col("industry_id").replace(sector_names)
                if sector_names
                else pl.col("industry_id")
            ).alias("industry_name")
        )

    def find_etf_reference(
        self,
        *,
        instrument_ids: Sequence[int] | None = None,
        category: str | None = None,
    ) -> pl.DataFrame:
        """Return auto-derived ETF rules from ``instrument_master``."""
        rows = self._store.list_instruments(
            asset_class="etf",
            instrument_ids=instrument_ids,
        )
        if category is not None:
            rows = [r for r in rows if r.etf_category == category]
        return _instruments_to_frame(rows)

    def list_etf_reference_snapshots(self) -> list[dict[str, Any]]:
        """Expose current Lake ETF rules generation as snapshot summary."""
        wm = (
            self._catalog_store.get_watermark("etf_bar_daily")
            if self._catalog_store is not None
            else None
        )
        etf_count = len(self._store.list_instruments(asset_class="etf"))
        if etf_count == 0 and wm is None:
            return []
        return [
            {
                "snapshot_id": (
                    f"lake:etf_bar_daily:gen-{wm.lake_generation_id if wm else 0}"
                ),
                "as_of_date": (
                    wm.latest_business_date.isoformat()
                    if wm and wm.latest_business_date
                    else None
                ),
                "source": "lake_v2_etf_rules",
                "instrument_count": etf_count,
            }
        ]

    def register_instrument(self, row: InstrumentMasterRow) -> int:
        """Upsert a single instrument master record into Tier 2 ``ditto.sqlite``."""
        self._store.upsert_instruments([row])
        return row.instrument_id


class UniverseFacade:
    """User-defined universe management facade over business ``metadata.sqlite``."""

    def __init__(
        self, sqlite_client: SQLiteClient, cache: DataCache[Any] | None = None
    ) -> None:
        resolved_cache: DataCache[Any] = (
            cache if cache is not None else DataCache[Any](max_size=256)
        )
        self._reader = UniverseReader(sqlite_client, resolved_cache)
        self._writer = UniverseWriter(sqlite_client, resolved_cache)
        self._rebalance_reader = RebalanceReader(sqlite_client, resolved_cache)
        self._rebalance_writer = RebalanceWriter(sqlite_client, resolved_cache)

    def get_universe_detail(self, universe_id: str) -> dict[str, Any] | None:
        """Return universe metadata dict or ``None``."""
        return self._reader.get_universe(universe_id)

    def list_universes_df(self, universe_type: str | None = None) -> pl.DataFrame:
        """Return all user-defined universes as a Polars DataFrame."""
        return self._reader.list_universes(universe_type=universe_type)

    def get_members_at(self, universe_id: str, asof: str | None = None) -> pl.DataFrame:
        """Return constituent membership rows at ``asof`` (or currently open)."""
        return self._reader.get_constituents(universe_id, asof=asof)

    def get_constituent_instrument_ids(
        self, universe_id: str, asof: str | None = None
    ) -> list[int]:
        """Return constituent instrument IDs at ``asof``."""
        return self._reader.get_constituent_instrument_ids(universe_id, asof=asof)

    def get_constituent_history(self, universe_id: str) -> list[dict[str, Any]]:
        """Return all membership intervals with observation audit metadata."""
        return self._reader.get_constituent_history(universe_id)

    def create_universe(
        self,
        universe_id: str,
        name: str,
        description: str | None = None,
        universe_type: str = "custom",
        source_ref: str | None = None,
    ) -> None:
        """Create a new user-defined universe."""
        self._writer.create_universe(
            universe_id=universe_id,
            name=name,
            description=description,
            universe_type=universe_type,
            source_ref=source_ref,
        )

    def update_universe(
        self, universe_id: str, name: str, description: str | None = None
    ) -> bool:
        """Update universe display metadata."""
        return self._writer.update_metadata(universe_id, name, description)

    def delete_universe(self, universe_id: str) -> None:
        """Delete a user-defined universe and its members."""
        self._writer.delete_universe(universe_id)

    def rebuild_universe(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
        *,
        name: str,
        description: str | None = None,
        universe_type: str = "custom",
        source_ref: str | None = None,
    ) -> None:
        """Atomically rebuild universe metadata and intervals."""
        self._writer.rebuild_universe(
            universe_id,
            records,
            name=name,
            description=description,
            universe_type=universe_type,
            source_ref=source_ref,
        )

    def add_constituents(self, universe_id: str, records: list[dict[str, Any]]) -> int:
        """Add constituent intervals to a universe."""
        return self._writer.add_constituents(universe_id, records)

    def remove_constituent(
        self,
        universe_id: str,
        instrument_id: int,
        effective_date: str,
        *,
        known_at: str | None = None,
        known_at_source: str | None = None,
    ) -> None:
        """Close an open membership interval."""
        self._writer.remove_constituent(
            universe_id,
            instrument_id,
            effective_date,
            known_at=known_at,
            known_at_source=known_at_source,
        )

    def replace_constituents(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
        effective_date: str,
        *,
        observation_source: str = "local:universe",
    ) -> int:
        """Replace current universe roster as of ``effective_date``."""
        return self._writer.replace_constituents(
            universe_id,
            records,
            effective_date,
            observation_source=observation_source,
        )

    def record_rebalance(
        self, universe_id: str, rebalance_date: str, description: str | None = None
    ) -> None:
        """Record a rebalance event."""
        self._rebalance_writer.record_rebalance(
            universe_id, rebalance_date, description
        )

    def get_next_rebalance(
        self, universe_id: str, after_date: str
    ) -> dict[str, Any] | None:
        """Return next scheduled rebalance after ``after_date``."""
        return self._rebalance_reader.get_next_rebalance(universe_id, after_date)

    def list_rebalances(self, universe_id: str) -> list[dict[str, Any]]:
        """List all scheduled rebalances."""
        return self._rebalance_reader.list_rebalances(universe_id)


class MetadataService:
    """Unified Data Layer v2 metadata facade (calendar, instrument, universe)."""

    def __init__(
        self,
        *,
        reference_store: ReferenceStore,
        catalog_store: LakeCatalogStore | None = None,
        lake_query: LakeQueryService | None = None,
        sqlite_client: SQLiteClient | None = None,
        cache: DataCache[Any] | None = None,
    ) -> None:
        self._reference_store = reference_store
        self._catalog_store = catalog_store
        self._calendar = CalendarFacade(reference_store)
        self._instrument = InstrumentFacade(
            reference_store, catalog_store=catalog_store, lake_query=lake_query
        )
        self._universe = (
            UniverseFacade(sqlite_client, cache=cache)
            if sqlite_client is not None
            else None
        )

    @property
    def calendar(self) -> CalendarFacade:
        """Calendar sub-service."""
        return self._calendar

    @property
    def instrument(self) -> InstrumentFacade:
        """Instrument & industry sub-service."""
        return self._instrument

    @property
    def universe(self) -> UniverseFacade:
        """User-defined universe sub-service."""
        if self._universe is None:
            raise RuntimeError("UniverseFacade requires business sqlite_client")
        return self._universe

    def list_trading_days(
        self, start: str | date, end: str | date, exchange: str = "SSE"
    ) -> list[str]:
        """Delegate to :meth:`CalendarFacade.list_trading_days`."""
        return self._calendar.list_trading_days(start, end, exchange=exchange)

    def is_trading_day(self, day: str | date, exchange: str = "SSE") -> bool:
        """Delegate to :meth:`CalendarFacade.is_trading_day`."""
        return self._calendar.is_trading_day(day, exchange=exchange)

    def get_last_trading_day(
        self, asof: str | date, exchange: str = "SSE"
    ) -> str | None:
        """Delegate to :meth:`CalendarFacade.get_last_trading_day`."""
        return self._calendar.get_last_trading_day(asof, exchange=exchange)

    def find_securities(
        self,
        *,
        source_tickers: Sequence[str] | None = None,
        instrument_ids: Sequence[int] | None = None,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
        asof: str | date | None = None,
        search: str | None = None,
    ) -> pl.DataFrame:
        """Delegate to :meth:`InstrumentFacade.find_securities`."""
        return self._instrument.find_securities(
            instrument_ids=instrument_ids,
            source_tickers=source_tickers,
            asset_class=asset_class,
            exchange=exchange,
            is_active=is_active,
            asof=asof,
            search=search,
        )

    def list_instrument_ids(
        self,
        *,
        asset_class: str | None = None,
        exchange: str | None = None,
        is_active: bool | None = None,
    ) -> list[int]:
        """Delegate to :meth:`InstrumentFacade.list_instrument_ids`."""
        return self._instrument.list_instrument_ids(
            asset_class=asset_class,
            exchange=exchange,
            is_active=is_active,
        )

    def register_instrument(self, row: InstrumentMasterRow) -> int:
        """Delegate to :meth:`InstrumentFacade.register_instrument`."""
        return self._instrument.register_instrument(row)

    def resolve_instrument_id(
        self, code: str, *, source: str = "tushare", asof: str | date | None = None
    ) -> int | None:
        """Delegate to :meth:`InstrumentFacade.resolve_instrument_id`."""
        return self._instrument.resolve_instrument_id(code, source=source, asof=asof)

    def resolve_source_ticker(
        self,
        instrument_id: int | None = None,
        *,
        ticker: str | None = None,
        standard_ticker: str | None = None,
        asset_class: str = "stock",
        source: str = "tushare",
        asof: str | date | None = None,
    ) -> str:
        """Delegate to :meth:`InstrumentFacade.resolve_source_ticker_strict`."""
        return self._instrument.resolve_source_ticker_strict(
            instrument_id=instrument_id,
            standard_ticker=standard_ticker,
            ticker=ticker,
            asset_class=asset_class,
            source=source,
            asof=asof,
        )

    def get_universe(self, universe_id: str) -> dict[str, Any] | None:
        """Delegate to :meth:`UniverseFacade.get_universe_detail`."""
        return self.universe.get_universe_detail(universe_id)
