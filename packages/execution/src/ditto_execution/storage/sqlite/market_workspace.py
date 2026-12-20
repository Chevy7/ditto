"""SQLite store for watchlist items, observations, and personal calendar events."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from ditto_platform.foundation import SQLiteClient, format_utc_iso
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_execution.contracts import (
    CalendarCustomEventRecord,
    InstrumentObservationRecord,
    WatchlistItemRecord,
)
from ditto_execution.errors import ExecutionError
from ditto_execution.storage.sqlite.schema import MARKET_WORKSPACE_DDL

__all__ = [
    "MARKET_WORKSPACE_DDL",
    "MarketWorkspaceStorageError",
    "SqliteMarketWorkspaceStore",
]


class MarketWorkspaceStorageError(ExecutionError):
    """Raised when market workspace SQLite persistence fails."""


def _opt_decimal_text(value: float | None) -> str | None:
    if value is None:
        return None
    return format(Decimal(str(value)), "f")


def _opt_null_text(value: str) -> str | None:
    return value if value != "" else None


def _resolve_ticker(instrument_id: int, ticker: str) -> str:
    cleaned = ticker.strip()
    return cleaned if cleaned else f"UNKNOWN:{instrument_id}"


def _decode_ticker(raw: object) -> str:
    text = str(raw) if raw is not None else ""
    return "" if text.startswith("UNKNOWN:") else text


def _opt_float(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return float(Decimal(str(value)))


def _req_int(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return int(str(value))


def _row_to_watchlist(row: Mapping[str, object]) -> WatchlistItemRecord:
    return WatchlistItemRecord(
        instrument_id=_req_int(row["instrument_id"]),
        ticker=_decode_ticker(row["ticker"]),
        sort_order=_req_int(row["sort_order"]),
        planned_entry=_opt_float(row["planned_entry"]),
        planned_stop=_opt_float(row["planned_stop"]),
        planned_target=_opt_float(row["planned_target"]),
        thesis=str(row["thesis"]) if row["thesis"] is not None else "",
        invalidation_condition=(
            str(row["invalidation_condition"])
            if row["invalidation_condition"] is not None
            else ""
        ),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


def _row_to_observation(row: Mapping[str, object]) -> InstrumentObservationRecord:
    return InstrumentObservationRecord(
        observation_id=str(row["observation_id"]),
        instrument_id=_req_int(row["instrument_id"]),
        ticker=_decode_ticker(row["ticker"]),
        observation_ts=datetime.fromisoformat(str(row["observation_ts"])),
        basis_close_date=str(row["basis_close_date"]),
        earliest_executable_date=str(row["earliest_executable_date"]),
        source_view=str(row["source_view"]),
        thesis=str(row["thesis"]) if row["thesis"] is not None else "",
        invalidation_condition=(
            str(row["invalidation_condition"])
            if row["invalidation_condition"] is not None
            else ""
        ),
    )


def _row_to_calendar_event(row: Mapping[str, object]) -> CalendarCustomEventRecord:
    raw_iid = row["instrument_id"]
    raw_ticker = row["ticker"]
    ticker: str | None = None
    if raw_ticker is not None:
        decoded = _decode_ticker(raw_ticker)
        ticker = decoded if decoded else None
    return CalendarCustomEventRecord(
        event_id=str(row["event_id"]),
        event_date=str(row["event_date"]),
        title=str(row["title"]),
        category=str(row["category"]),
        instrument_id=_req_int(raw_iid) if raw_iid is not None else None,
        ticker=ticker,
        notes=str(row["notes"]) if row["notes"] is not None else "",
        created_at=datetime.fromisoformat(str(row["created_at"])),
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


class SqliteMarketWorkspaceStore:
    """SQLite persistence for N3B user-authored market workspace tables."""

    def __init__(
        self,
        sqlite_client: SQLiteClient,
        *,
        ensure_schema: bool = True,
    ) -> None:
        self._client = sqlite_client
        if ensure_schema:
            self._client.executescript(MARKET_WORKSPACE_DDL)
            self._client.commit()

    def list_watchlist_items(self) -> tuple[WatchlistItemRecord, ...]:
        """List all watchlist items ordered by ``sort_order ASC, instrument_id ASC``."""
        rows = self._client.fetchall(
            """
            SELECT instrument_id, ticker, sort_order, planned_entry, planned_stop,
                   planned_target, thesis, invalidation_condition,
                   created_at, updated_at
            FROM watchlist_items
            ORDER BY sort_order ASC, instrument_id ASC
            """
        )
        return tuple(_row_to_watchlist(r) for r in rows)

    def get_watchlist_item(self, instrument_id: int) -> WatchlistItemRecord | None:
        """Return one watchlist item by ``instrument_id``."""
        if not is_sqlite_int64(instrument_id):
            return None
        row = self._client.fetchone(
            """
            SELECT instrument_id, ticker, sort_order, planned_entry, planned_stop,
                   planned_target, thesis, invalidation_condition,
                   created_at, updated_at
            FROM watchlist_items
            WHERE instrument_id = ?
            """,
            (instrument_id,),
        )
        return _row_to_watchlist(row) if row is not None else None

    def upsert_watchlist_item(self, item: WatchlistItemRecord) -> WatchlistItemRecord:
        """Insert or update one watchlist item preserving original ``created_at``."""
        try:
            self._client.execute(
                """
                INSERT INTO watchlist_items (
                    instrument_id, ticker, sort_order, planned_entry, planned_stop,
                    planned_target, thesis, invalidation_condition,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(instrument_id) DO UPDATE SET
                    ticker = excluded.ticker,
                    sort_order = excluded.sort_order,
                    planned_entry = excluded.planned_entry,
                    planned_stop = excluded.planned_stop,
                    planned_target = excluded.planned_target,
                    thesis = excluded.thesis,
                    invalidation_condition = excluded.invalidation_condition,
                    updated_at = excluded.updated_at
                """,
                (
                    item.instrument_id,
                    _resolve_ticker(item.instrument_id, item.ticker),
                    item.sort_order,
                    _opt_decimal_text(item.planned_entry),
                    _opt_decimal_text(item.planned_stop),
                    _opt_decimal_text(item.planned_target),
                    _opt_null_text(item.thesis),
                    _opt_null_text(item.invalidation_condition),
                    format_utc_iso(item.created_at),
                    format_utc_iso(item.updated_at),
                ),
            )
            self._client.commit()
        except sqlite3.Error as exc:
            self._client.rollback()
            raise MarketWorkspaceStorageError(
                f"failed to upsert watchlist item {item.instrument_id}: {exc}"
            ) from exc
        saved = self.get_watchlist_item(item.instrument_id)
        if saved is None:
            raise MarketWorkspaceStorageError(
                f"watchlist item {item.instrument_id} missing after upsert"
            )
        return saved

    def batch_upsert_watchlist_items(
        self,
        items: tuple[WatchlistItemRecord, ...],
    ) -> tuple[WatchlistItemRecord, ...]:
        """Atomically insert or update multiple watchlist items in one transaction."""
        if not items:
            return self.list_watchlist_items()
        conn = self._client.conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            for item in items:
                conn.execute(
                    """
                    INSERT INTO watchlist_items (
                        instrument_id, ticker, sort_order, planned_entry, planned_stop,
                        planned_target, thesis, invalidation_condition,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(instrument_id) DO UPDATE SET
                        ticker = excluded.ticker,
                        sort_order = excluded.sort_order,
                        planned_entry = excluded.planned_entry,
                        planned_stop = excluded.planned_stop,
                        planned_target = excluded.planned_target,
                        thesis = excluded.thesis,
                        invalidation_condition = excluded.invalidation_condition,
                        updated_at = excluded.updated_at
                    """,
                    (
                        item.instrument_id,
                        _resolve_ticker(item.instrument_id, item.ticker),
                        item.sort_order,
                        _opt_decimal_text(item.planned_entry),
                        _opt_decimal_text(item.planned_stop),
                        _opt_decimal_text(item.planned_target),
                        _opt_null_text(item.thesis),
                        _opt_null_text(item.invalidation_condition),
                        format_utc_iso(item.created_at),
                        format_utc_iso(item.updated_at),
                    ),
                )
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            raise MarketWorkspaceStorageError(
                f"failed to batch upsert watchlist items: {exc}"
            ) from exc
        return self.list_watchlist_items()

    def delete_watchlist_item(self, instrument_id: int) -> bool:
        """Delete one watchlist item; return True if a row was removed."""
        if not is_sqlite_int64(instrument_id):
            return False
        cursor = self._client.execute(
            "DELETE FROM watchlist_items WHERE instrument_id = ?",
            (instrument_id,),
        )
        self._client.commit()
        return cursor.rowcount > 0

    def import_legacy_watchlist_items(
        self,
        items: tuple[WatchlistItemRecord, ...],
    ) -> tuple[int, int, tuple[WatchlistItemRecord, ...]]:
        """Idempotently import legacy watchlist items without overwrites."""
        imported = 0
        skipped = 0
        seen_in_batch: set[int] = set()
        conn = self._client.conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            for item in items:
                if item.instrument_id in seen_in_batch:
                    skipped += 1
                    continue
                seen_in_batch.add(item.instrument_id)
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO watchlist_items (
                        instrument_id, ticker, sort_order, planned_entry, planned_stop,
                        planned_target, thesis, invalidation_condition,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item.instrument_id,
                        _resolve_ticker(item.instrument_id, item.ticker),
                        item.sort_order,
                        _opt_decimal_text(item.planned_entry),
                        _opt_decimal_text(item.planned_stop),
                        _opt_decimal_text(item.planned_target),
                        _opt_null_text(item.thesis),
                        _opt_null_text(item.invalidation_condition),
                        format_utc_iso(item.created_at),
                        format_utc_iso(item.updated_at),
                    ),
                )
                if cur.rowcount > 0:
                    imported += 1
                else:
                    skipped += 1
            conn.commit()
        except sqlite3.Error as exc:
            conn.rollback()
            raise MarketWorkspaceStorageError(
                f"failed to import legacy watchlist items: {exc}"
            ) from exc
        return imported, skipped, self.list_watchlist_items()

    def list_observations(
        self,
        *,
        instrument_id: int | None = None,
        limit: int = 100,
    ) -> tuple[InstrumentObservationRecord, ...]:
        """List saved instrument observations newest first."""
        if not is_sqlite_int64(limit):
            return ()
        if instrument_id is not None:
            if not is_sqlite_int64(instrument_id):
                return ()
            rows = self._client.fetchall(
                """
                SELECT observation_id, instrument_id, ticker, observation_ts,
                       basis_close_date, earliest_executable_date,
                       source_view, thesis, invalidation_condition
                FROM instrument_observations
                WHERE instrument_id = ?
                ORDER BY observation_ts DESC, observation_id ASC
                LIMIT ?
                """,
                (instrument_id, max(1, limit)),
            )
        else:
            rows = self._client.fetchall(
                """
                SELECT observation_id, instrument_id, ticker, observation_ts,
                       basis_close_date, earliest_executable_date,
                       source_view, thesis, invalidation_condition
                FROM instrument_observations
                ORDER BY observation_ts DESC, observation_id ASC
                LIMIT ?
                """,
                (max(1, limit),),
            )
        return tuple(_row_to_observation(r) for r in rows)

    def get_observation(
        self, observation_id: str
    ) -> InstrumentObservationRecord | None:
        """Return one observation by ``observation_id``."""
        row = self._client.fetchone(
            """
            SELECT observation_id, instrument_id, ticker, observation_ts,
                   basis_close_date, earliest_executable_date,
                   source_view, thesis, invalidation_condition
            FROM instrument_observations
            WHERE observation_id = ?
            """,
            (observation_id,),
        )
        return _row_to_observation(row) if row is not None else None

    def save_observation(
        self, record: InstrumentObservationRecord
    ) -> InstrumentObservationRecord:
        """Persist one instrument observation."""
        try:
            self._client.execute(
                """
                INSERT INTO instrument_observations (
                    observation_id, instrument_id, ticker, observation_ts,
                    basis_close_date, earliest_executable_date,
                    source_view, thesis, invalidation_condition
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(observation_id) DO UPDATE SET
                    ticker = excluded.ticker,
                    observation_ts = excluded.observation_ts,
                    basis_close_date = excluded.basis_close_date,
                    earliest_executable_date = excluded.earliest_executable_date,
                    source_view = excluded.source_view,
                    thesis = excluded.thesis,
                    invalidation_condition = excluded.invalidation_condition
                """,
                (
                    record.observation_id,
                    record.instrument_id,
                    _resolve_ticker(record.instrument_id, record.ticker),
                    format_utc_iso(record.observation_ts),
                    record.basis_close_date,
                    record.earliest_executable_date,
                    record.source_view,
                    _opt_null_text(record.thesis),
                    _opt_null_text(record.invalidation_condition),
                ),
            )
            self._client.commit()
        except sqlite3.Error as exc:
            self._client.rollback()
            raise MarketWorkspaceStorageError(
                f"failed to save observation {record.observation_id}: {exc}"
            ) from exc
        return record

    def delete_observation(self, observation_id: str) -> bool:
        """Delete one observation; return True if a row was removed."""
        cursor = self._client.execute(
            "DELETE FROM instrument_observations WHERE observation_id = ?",
            (observation_id,),
        )
        self._client.commit()
        return cursor.rowcount > 0

    def list_calendar_custom_events(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        instrument_id: int | None = None,
    ) -> tuple[CalendarCustomEventRecord, ...]:
        """List custom calendar events ordered by ``event_date ASC, event_id ASC``."""
        if instrument_id is not None and not is_sqlite_int64(instrument_id):
            return ()
        rows = self._client.fetchall(
            """
            SELECT event_id, event_date, title, category, instrument_id, ticker,
                   notes, created_at, updated_at
            FROM calendar_custom_events
            WHERE (? IS NULL OR event_date >= ?)
              AND (? IS NULL OR event_date <= ?)
              AND (? IS NULL OR instrument_id = ?)
            ORDER BY event_date ASC, event_id ASC
            """,
            (
                start_date,
                start_date,
                end_date,
                end_date,
                instrument_id,
                instrument_id,
            ),
        )
        return tuple(_row_to_calendar_event(r) for r in rows)

    def get_calendar_custom_event(
        self, event_id: str
    ) -> CalendarCustomEventRecord | None:
        """Return one custom calendar event by ``event_id``."""
        row = self._client.fetchone(
            """
            SELECT event_id, event_date, title, category, instrument_id, ticker,
                   notes, created_at, updated_at
            FROM calendar_custom_events
            WHERE event_id = ?
            """,
            (event_id,),
        )
        return _row_to_calendar_event(row) if row is not None else None

    def upsert_calendar_custom_event(
        self, record: CalendarCustomEventRecord
    ) -> CalendarCustomEventRecord:
        """Insert or update one custom calendar event preserving ``created_at``."""
        ticker = (
            _resolve_ticker(record.instrument_id, record.ticker or "")
            if record.instrument_id is not None
            else (record.ticker.strip() if record.ticker else None)
        )
        try:
            self._client.execute(
                """
                INSERT INTO calendar_custom_events (
                    event_id, event_date, title, category, instrument_id, ticker,
                    notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(event_id) DO UPDATE SET
                    event_date = excluded.event_date,
                    title = excluded.title,
                    category = excluded.category,
                    instrument_id = excluded.instrument_id,
                    ticker = excluded.ticker,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at
                """,
                (
                    record.event_id,
                    record.event_date,
                    record.title,
                    record.category,
                    record.instrument_id,
                    ticker,
                    _opt_null_text(record.notes),
                    format_utc_iso(record.created_at),
                    format_utc_iso(record.updated_at),
                ),
            )
            self._client.commit()
        except sqlite3.Error as exc:
            self._client.rollback()
            raise MarketWorkspaceStorageError(
                f"failed to upsert calendar event {record.event_id}: {exc}"
            ) from exc
        saved = self.get_calendar_custom_event(record.event_id)
        if saved is None:
            raise MarketWorkspaceStorageError(
                f"calendar event {record.event_id} missing after upsert"
            )
        return saved

    def delete_calendar_custom_event(self, event_id: str) -> bool:
        """Delete one custom calendar event; return True if a row was removed."""
        cursor = self._client.execute(
            "DELETE FROM calendar_custom_events WHERE event_id = ?",
            (event_id,),
        )
        self._client.commit()
        return cursor.rowcount > 0
