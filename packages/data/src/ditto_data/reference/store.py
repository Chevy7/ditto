"""RPO=0 Security Master & Trading Calendar SQLite store (``reference.sqlite``)."""

from __future__ import annotations

import json
import sqlite3
import threading
from bisect import bisect_left, bisect_right
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime
from importlib.resources import files
from pathlib import Path
from typing import Final, Literal

from ditto_kernel.reference import InstrumentMasterRow
from ditto_platform.foundation.db.sqlite_handle import (
    DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    SQLiteDbHandle,
    SQLiteSizeBudgetStatus,
    open_sqlite_path,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    run_sqlite_migrations,
    split_sql_statements,
)
from ditto_platform.foundation.db.workstation import format_utc_iso, utc_iso_now
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

__all__ = [
    "REFERENCE_TABLE_NAMES",
    "ReferenceStore",
    "reference_store_migrations",
]

REFERENCE_TABLE_NAMES: Final[tuple[str, ...]] = (
    "instrument_master",
    "instrument_alias",
    "trading_calendar",
)

_CN_SHARED_CALENDAR_EXCHANGES: Final[frozenset[str]] = frozenset({"SZSE", "BSE"})


def _now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _parse_optional_date(raw: object) -> date | None:
    if raw is None or raw == "":
        return None
    return date.fromisoformat(str(raw))


def _load_reference_sql(filename: str) -> str:
    return files("ditto_data.reference").joinpath(filename).read_text(encoding="utf-8")


def _apply_reference_v2_migration(conn: sqlite3.Connection) -> None:
    """Apply reference.sqlite v2 STRICT migration with proper UTC normalization."""

    def _to_utc_z(raw: object) -> str:
        if raw is None:
            return utc_iso_now()
        return format_utc_iso(str(raw))

    conn.create_function("_ref_v2_to_utc_z", 1, _to_utc_z)
    try:
        for statement in split_sql_statements(
            _load_reference_sql("reference_v2_schema.sql")
        ):
            conn.execute(statement)
    finally:
        conn.create_function("_ref_v2_to_utc_z", 1, None)


def reference_store_migrations() -> tuple[SQLiteMigration, ...]:
    """Return ordered PRAGMA user_version migrations for ``reference.sqlite``."""
    return (
        SQLiteMigration(
            version=1,
            name="initial_reference_master_v1",
            sql=_load_reference_sql("reference_schema.sql"),
        ),
        SQLiteMigration(
            version=2,
            name="strict_reference_and_price_limit_rate_v2",
            apply=_apply_reference_v2_migration,
            disable_foreign_keys=True,
        ),
    )


class ReferenceStore:
    """
    Focused RPO=0 store for ``<state_root>/reference/reference.sqlite``.

    Owns ``instrument_master``, ``instrument_alias``, and ``trading_calendar``,
    and implements ``ditto_kernel.reference.ReferenceReaderPort``.
    """

    def __init__(
        self,
        state_root: Path,
        *,
        db_path: Path | None = None,
    ) -> None:
        resolved = state_root.expanduser()
        if not resolved.is_absolute():
            msg = f"state_root must be an absolute path, got {state_root!r}"
            raise ValueError(msg)
        self._state_root = resolved
        self._state_root.mkdir(parents=True, exist_ok=True)
        self._db_path = (
            db_path.expanduser()
            if db_path is not None
            else self._state_root / "reference" / "reference.sqlite"
        )
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = SQLiteDbHandle(self._db_path)
        self._calendar_lock = threading.Lock()
        self._calendar_local_writes = 0
        self._calendar_cache_sig: (
            tuple[tuple[tuple[int, int] | None, tuple[int, int] | None], int] | None
        ) = None
        self._calendar_all_by_exchange: dict[str, dict[date, bool]] = {}
        self._calendar_open_by_exchange: dict[str, tuple[date, ...]] = {}
        self._ensure_initialized()

    @property
    def state_root(self) -> Path:
        """Return the workstation root directory (``DITTO_STATE_ROOT``)."""
        return self._state_root

    @property
    def db_path(self) -> Path:
        """Return the RPO=0 ``reference/reference.sqlite`` path."""
        return self._db_path

    @property
    def db(self) -> SQLiteDbHandle:
        """Return read-only probe handle for ``reference.sqlite``."""
        return self._db

    @contextmanager
    def _connect(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        with open_sqlite_path(self._db_path, readonly=readonly) as conn:
            yield conn

    def _ensure_initialized(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            run_sqlite_migrations(conn, reference_store_migrations())

    def ping(self) -> bool:
        """Return whether ``reference.sqlite`` is reachable."""
        return self._db.ping()

    def user_version(self) -> int:
        """Return active ``PRAGMA user_version`` of ``reference.sqlite``."""
        return self._db.user_version()

    def journal_mode(self) -> str:
        """Return active SQLite journal mode of ``reference.sqlite``."""
        return self._db.journal_mode()

    def table_names(self) -> frozenset[str]:
        """Return user table names in ``reference.sqlite``."""
        return self._db.table_names()

    def integrity_check(self) -> str:
        """Execute read-only SQLite ``PRAGMA integrity_check``."""
        return self._db.integrity_check()

    def check_size_budget(
        self,
        *,
        budget_bytes: int = DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    ) -> SQLiteSizeBudgetStatus:
        """Verify ``reference.sqlite`` + WAL/SHM stay under ``budget_bytes``."""
        return self._db.check_size_budget(budget_bytes=budget_bytes)

    # ------------------------------------------------------------------
    # Trading Calendar (with precomputed session_ordinal / prev / next)
    # ------------------------------------------------------------------

    def upsert_trading_calendar(
        self,
        exchange: str,
        days: Iterable[tuple[date, bool]],
    ) -> int:
        """Upsert calendar days and recompute ordinal/prev_open/next_open."""
        incoming = {day.isoformat(): 1 if is_open else 0 for day, is_open in days}
        if not incoming:
            return 0
        with self._connect() as conn:
            existing = {
                str(row["trade_date"]): int(row["is_open"])
                for row in conn.execute(
                    """
                    SELECT trade_date, is_open
                    FROM trading_calendar
                    WHERE exchange = ?
                    """,
                    (exchange,),
                ).fetchall()
            }
            merged = {**existing, **incoming}
            sorted_dates = sorted(merged)
            open_dates = [d for d in sorted_dates if merged[d] == 1]

            ordinal_map = {d: idx + 1 for idx, d in enumerate(open_dates)}
            payload: list[tuple[str, str, int, int | None, str | None, str | None]] = []
            for day_str in sorted_dates:
                is_open_flag = merged[day_str]
                left_idx = bisect_left(open_dates, day_str)
                right_idx = bisect_right(open_dates, day_str)
                prev_open = open_dates[left_idx - 1] if left_idx > 0 else None
                next_open = (
                    open_dates[right_idx] if right_idx < len(open_dates) else None
                )
                payload.append(
                    (
                        exchange,
                        day_str,
                        is_open_flag,
                        ordinal_map.get(day_str),
                        prev_open,
                        next_open,
                    )
                )

            with conn:
                conn.executemany(
                    """
                    INSERT INTO trading_calendar (
                        exchange, trade_date, is_open,
                        session_ordinal, prev_open_date, next_open_date
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(exchange, trade_date) DO UPDATE SET
                        is_open = excluded.is_open,
                        session_ordinal = excluded.session_ordinal,
                        prev_open_date = excluded.prev_open_date,
                        next_open_date = excluded.next_open_date
                    """,
                    payload,
                )
        with self._calendar_lock:
            self._calendar_local_writes += 1
            self._calendar_cache_sig = None
        return len(incoming)

    def _calendar_file_signature(
        self,
    ) -> tuple[tuple[int, int] | None, tuple[int, int] | None]:
        """Return lightweight ``(mtime_ns, size)`` signature for DB + WAL files."""
        try:
            db_st = self._db_path.stat()
            db_sig: tuple[int, int] | None = (db_st.st_mtime_ns, db_st.st_size)
        except OSError:
            db_sig = None
        wal_path = Path(f"{self._db_path}-wal")
        try:
            wal_st = wal_path.stat()
            wal_sig: tuple[int, int] | None = (
                (wal_st.st_mtime_ns, wal_st.st_size) if wal_st.st_size > 0 else None
            )
        except OSError:
            wal_sig = None
        return (db_sig, wal_sig)

    def _get_calendar_snapshot(
        self,
    ) -> tuple[dict[str, dict[date, bool]], dict[str, tuple[date, ...]]]:
        """Return an mtime-validated in-memory snapshot of ``trading_calendar``."""
        with self._calendar_lock:
            sig_before = (self._calendar_file_signature(), self._calendar_local_writes)
            if self._calendar_cache_sig == sig_before:
                return (
                    self._calendar_all_by_exchange,
                    self._calendar_open_by_exchange,
                )
            with self._connect(readonly=True) as conn:
                rows = conn.execute(
                    """
                    SELECT exchange, trade_date, is_open
                    FROM trading_calendar
                    ORDER BY exchange ASC, trade_date ASC
                    """
                ).fetchall()
            all_by_ex: dict[str, dict[date, bool]] = {}
            open_lists: dict[str, list[date]] = {}
            for row in rows:
                ex = str(row["exchange"])
                d = date.fromisoformat(str(row["trade_date"]))
                is_open = bool(row["is_open"])
                all_by_ex.setdefault(ex, {})[d] = is_open
                if is_open:
                    open_lists.setdefault(ex, []).append(d)
            open_by_ex = {ex: tuple(days) for ex, days in open_lists.items()}
            sig_after = (self._calendar_file_signature(), self._calendar_local_writes)
            self._calendar_all_by_exchange = all_by_ex
            self._calendar_open_by_exchange = open_by_ex
            self._calendar_cache_sig = sig_before if sig_after == sig_before else None
            return all_by_ex, open_by_ex

    @staticmethod
    def _resolve_cached_exchange(
        all_by_ex: Mapping[str, Mapping[date, bool]],
        exchange: str,
    ) -> str:
        if exchange not in _CN_SHARED_CALENDAR_EXCHANGES:
            return exchange
        return exchange if all_by_ex.get(exchange) else "SSE"

    @staticmethod
    def _resolve_calendar_exchange(conn: sqlite3.Connection, exchange: str) -> str:
        """Resolve effective calendar exchange key (SZSE/BSE fall back to SSE)."""
        if exchange not in _CN_SHARED_CALENDAR_EXCHANGES:
            return exchange
        row = conn.execute(
            "SELECT 1 FROM trading_calendar WHERE exchange = ? LIMIT 1",
            (exchange,),
        ).fetchone()
        return exchange if row is not None else "SSE"

    def _load_open_days(self, exchange: str = "SSE") -> list[date]:
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        return list(open_by_ex.get(effective_exchange, ()))

    def is_trading_day(self, day: date, *, exchange: str = "SSE") -> bool:
        """Return whether ``day`` is open (fail-closed if unrecorded)."""
        all_by_ex, _ = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        exchange_days = all_by_ex.get(effective_exchange)
        if exchange_days is None or day not in exchange_days:
            msg = (
                f"Trading calendar has no record for {day.isoformat()} "
                f"(exchange={exchange})"
            )
            raise LookupError(msg)
        return exchange_days[day]

    def next_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return the first open trading day strictly after ``day``."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        idx = bisect_right(open_days, day)
        if idx >= len(open_days):
            msg = (
                f"No open trading day strictly after {day.isoformat()} "
                f"(exchange={exchange})"
            )
            raise LookupError(msg)
        return open_days[idx]

    def on_or_next_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return ``day`` if open, else the first open trading day after ``day``."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        idx = bisect_left(open_days, day)
        if idx >= len(open_days):
            msg = (
                f"No open trading day on or after {day.isoformat()} "
                f"(exchange={exchange})"
            )
            raise LookupError(msg)
        return open_days[idx]

    def prev_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return the latest open trading day strictly before ``day``."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        idx = bisect_left(open_days, day) - 1
        if idx < 0:
            msg = (
                f"No open trading day strictly before {day.isoformat()} "
                f"(exchange={exchange})"
            )
            raise LookupError(msg)
        return open_days[idx]

    def offset_trading_days(
        self,
        day: date,
        offset: int,
        *,
        exchange: str = "SSE",
    ) -> date:
        """Advance or step back by ``offset`` open trading sessions from ``day``."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        if not open_days:
            msg = f"Trading calendar is empty for exchange={exchange}"
            raise LookupError(msg)
        if offset == 0:
            idx = bisect_left(open_days, day)
            if idx >= len(open_days):
                msg = (
                    f"No open trading day on or after {day.isoformat()} "
                    f"(exchange={exchange})"
                )
                raise LookupError(msg)
            return open_days[idx]
        if offset > 0:
            idx = bisect_left(open_days, day)
            target_idx = (
                idx + offset
                if idx < len(open_days) and open_days[idx] == day
                else idx + offset - 1
            )
        else:
            idx = bisect_left(open_days, day)
            target_idx = idx + offset
        if target_idx < 0 or target_idx >= len(open_days):
            msg = (
                f"Trading calendar cannot offset {day.isoformat()} by {offset} "
                f"sessions (exchange={exchange})"
            )
            raise LookupError(msg)
        return open_days[target_idx]

    def calendar_bounds(
        self, *, exchange: str = "SSE"
    ) -> tuple[date | None, date | None]:
        """Return ``(min_open_date, max_open_date)`` recorded in the calendar."""
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        if not open_days:
            return None, None
        return open_days[0], open_days[-1]

    def list_trading_days(
        self,
        start: date | str,
        end: date | str,
        *,
        exchange: str = "SSE",
    ) -> list[date]:
        """Return all open trading dates in ``[start, end]`` sorted ascending."""
        start_d = start if isinstance(start, date) else date.fromisoformat(str(start))
        end_d = end if isinstance(end, date) else date.fromisoformat(str(end))
        if end_d < start_d:
            return []
        all_by_ex, open_by_ex = self._get_calendar_snapshot()
        effective_exchange = self._resolve_cached_exchange(all_by_ex, exchange)
        open_days = open_by_ex.get(effective_exchange, ())
        lo = bisect_left(open_days, start_d)
        hi = bisect_right(open_days, end_d)
        return list(open_days[lo:hi])

    def list_calendar_range(
        self,
        start: date | str,
        end: date | str,
        *,
        exchange: str = "SSE",
    ) -> list[dict[str, object]]:
        """Return all calendar rows (open & closed) in ``[start, end]``."""
        start_s = start.isoformat() if isinstance(start, date) else str(start)
        end_s = end.isoformat() if isinstance(end, date) else str(end)
        with self._connect(readonly=True) as conn:
            effective_exchange = self._resolve_calendar_exchange(conn, exchange)
            rows = conn.execute(
                """
                SELECT exchange, trade_date, is_open, session_ordinal,
                       prev_open_date, next_open_date
                FROM trading_calendar
                WHERE exchange = ? AND trade_date >= ? AND trade_date <= ?
                ORDER BY trade_date ASC
                """,
                (effective_exchange, start_s, end_s),
            ).fetchall()
        return [
            {
                "exchange": str(row["exchange"]),
                "trade_date": str(row["trade_date"]),
                "is_open": bool(row["is_open"]),
                "session_ordinal": row["session_ordinal"],
                "prev_open_date": row["prev_open_date"],
                "next_open_date": row["next_open_date"],
            }
            for row in rows
        ]

    # ------------------------------------------------------------------
    # Instruments & Aliases
    # ------------------------------------------------------------------

    def upsert_instruments(self, rows: Iterable[InstrumentMasterRow]) -> int:
        """Upsert instrument master rows."""
        now = _now_iso()
        items = [
            (
                row.instrument_id,
                row.ts_code,
                row.ticker,
                row.name,
                row.asset_class,
                row.exchange,
                row.board,
                row.list_date.isoformat() if row.list_date else None,
                row.delist_date.isoformat() if row.delist_date else None,
                1 if row.is_active else 0,
                row.etf_category,
                row.settlement_cycle,
                row.price_limit_rate,
                row.nav_lag_days,
                now,
            )
            for row in rows
        ]
        if not items:
            return 0
        with self._connect() as conn, conn:
            conn.executemany(
                """
                INSERT INTO instrument_master (
                    instrument_id, ts_code, ticker, name, asset_class, exchange, board,
                    list_date, delist_date, is_active, etf_category, settlement_cycle,
                    price_limit_rate, nav_lag_days, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(instrument_id) DO UPDATE SET
                    ts_code = excluded.ts_code,
                    ticker = excluded.ticker,
                    name = excluded.name,
                    asset_class = excluded.asset_class,
                    exchange = excluded.exchange,
                    board = excluded.board,
                    list_date = excluded.list_date,
                    delist_date = excluded.delist_date,
                    is_active = excluded.is_active,
                    etf_category = excluded.etf_category,
                    settlement_cycle = excluded.settlement_cycle,
                    price_limit_rate = excluded.price_limit_rate,
                    nav_lag_days = excluded.nav_lag_days,
                    updated_at = excluded.updated_at
                """,
                items,
            )
        return len(items)

    def upsert_alias(
        self,
        *,
        instrument_id: int,
        source: str,
        alias_code: str,
        effective_from: date,
        effective_to: date | None = None,
    ) -> None:
        """Record a half-open ``[effective_from, effective_to)`` ticker alias."""
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO instrument_alias (
                    instrument_id, source, alias_code, effective_from, effective_to
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source, alias_code, effective_from) DO UPDATE SET
                    instrument_id = excluded.instrument_id,
                    effective_to = excluded.effective_to
                """,
                (
                    instrument_id,
                    source,
                    alias_code,
                    effective_from.isoformat(),
                    effective_to.isoformat() if effective_to else None,
                ),
            )

    def list_alias_map(self, *, source: str = "tushare") -> dict[str, str]:
        """Return ``{alias_code: canonical_ts_code}`` for ``source``."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT a.alias_code, m.ts_code
                FROM instrument_alias AS a
                INNER JOIN instrument_master AS m
                    ON m.instrument_id = a.instrument_id
                WHERE a.source = ?
                ORDER BY a.effective_from ASC
                """,
                (source,),
            ).fetchall()
        return {str(row["alias_code"]): str(row["ts_code"]) for row in rows}

    def resolve_instrument_id(
        self,
        code: str,
        *,
        as_of_date: date | None = None,
        source: str = "tushare",
    ) -> int | None:
        """Resolve canonical ``ts_code`` or PIT alias to stable ``instrument_id``."""
        with self._connect(readonly=True) as conn:
            if as_of_date is not None:
                day_str = as_of_date.isoformat()
                alias_row = conn.execute(
                    """
                    SELECT instrument_id FROM instrument_alias
                    WHERE source = ? AND alias_code = ?
                      AND effective_from <= ?
                      AND (effective_to IS NULL OR effective_to > ?)
                    ORDER BY effective_from DESC LIMIT 1
                    """,
                    (source, code, day_str, day_str),
                ).fetchone()
                if alias_row is not None:
                    return int(alias_row["instrument_id"])
            direct = conn.execute(
                "SELECT instrument_id FROM instrument_master WHERE ts_code = ?",
                (code,),
            ).fetchone()
            if direct is not None:
                return int(direct["instrument_id"])
            if as_of_date is None:
                alias_row = conn.execute(
                    """
                    SELECT instrument_id FROM instrument_alias
                    WHERE source = ? AND alias_code = ?
                    ORDER BY effective_from DESC LIMIT 1
                    """,
                    (source, code),
                ).fetchone()
                if alias_row is not None:
                    return int(alias_row["instrument_id"])
        return None

    def exchange_counts(
        self,
        *,
        asset_class: str | None = None,
        is_active: bool | None = None,
        search: str | None = None,
    ) -> dict[str, int]:
        """Return server-side aggregated instrument counts grouped by exchange."""
        active_flag = None if is_active is None else (1 if is_active else 0)
        like_val = f"%{search}%" if search else None
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT exchange, COUNT(*) AS cnt
                FROM instrument_master
                WHERE (? IS NULL OR asset_class = ?)
                  AND (? IS NULL OR is_active = ?)
                  AND (
                      ? IS NULL
                      OR ticker LIKE ?
                      OR name LIKE ?
                      OR ts_code LIKE ?
                  )
                GROUP BY exchange
                ORDER BY exchange ASC
                """,
                (
                    asset_class,
                    asset_class,
                    active_flag,
                    active_flag,
                    like_val,
                    like_val,
                    like_val,
                    like_val,
                ),
            ).fetchall()
        return {str(row["exchange"]): int(row["cnt"]) for row in rows}

    def get_instrument(self, instrument_id: int) -> InstrumentMasterRow | None:
        """Read one instrument master row by ``instrument_id``."""
        if isinstance(instrument_id, bool):
            return None
        iid = int(instrument_id)
        if not is_sqlite_int64(iid):
            return None
        with self._connect(readonly=True) as conn:
            row = conn.execute(
                "SELECT * FROM instrument_master WHERE instrument_id = ?",
                (iid,),
            ).fetchone()
        return self._row_to_instrument(row) if row is not None else None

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
        if limit is None:
            limit_val = -1
            offset_val = 0
        else:
            if isinstance(limit, bool) or isinstance(offset, bool):
                return []
            limit_val = int(limit)
            offset_val = int(offset)
            if not is_sqlite_int64(limit_val) or not is_sqlite_int64(offset_val):
                return []
        ids_json: str | None = None
        if instrument_ids is not None:
            id_list = [
                int(i)
                for i in instrument_ids
                if not isinstance(i, bool) and is_sqlite_int64(int(i))
            ]
            if not id_list:
                return []
            ids_json = json.dumps(id_list)
        active_flag = None if is_active is None else (1 if is_active else 0)
        like_val = f"%{search}%" if search else None
        sql = """
            SELECT * FROM instrument_master
            WHERE (? IS NULL OR asset_class = ?)
              AND (? IS NULL OR exchange = ?)
              AND (? IS NULL OR is_active = ?)
              AND (
                  ? IS NULL
                  OR ticker LIKE ?
                  OR name LIKE ?
                  OR ts_code LIKE ?
              )
              AND (
                  ? IS NULL
                  OR instrument_id IN (SELECT value FROM json_each(?))
              )
            ORDER BY instrument_id ASC
            LIMIT ? OFFSET ?
        """
        params: tuple[object, ...] = (
            asset_class,
            asset_class,
            exchange,
            exchange,
            active_flag,
            active_flag,
            like_val,
            like_val,
            like_val,
            like_val,
            ids_json,
            ids_json,
            limit_val,
            offset_val,
        )
        with self._connect(readonly=True) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_instrument(row) for row in rows]

    def get_ts_codes_by_ids(self, instrument_ids: Iterable[int]) -> dict[int, str]:
        """Map ``instrument_id -> ts_code`` for a batch of instruments."""
        id_list = [
            int(i)
            for i in instrument_ids
            if not isinstance(i, bool) and is_sqlite_int64(int(i))
        ]
        if not id_list:
            return {}
        ids_json = json.dumps(id_list)
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT instrument_id, ts_code
                FROM instrument_master
                WHERE instrument_id IN (SELECT value FROM json_each(?))
                """,
                (ids_json,),
            ).fetchall()
        return {int(row["instrument_id"]): str(row["ts_code"]) for row in rows}

    @staticmethod
    def _coerce_asset_class(
        raw: object,
    ) -> Literal["stock", "etf", "cb", "index", "futures", "repo"]:
        value = str(raw)
        if value == "stock":
            return "stock"
        if value == "etf":
            return "etf"
        if value == "cb":
            return "cb"
        if value == "index":
            return "index"
        if value == "futures":
            return "futures"
        if value == "repo":
            return "repo"
        msg = f"Unexpected asset_class in instrument_master: {value!r}"
        raise ValueError(msg)

    @staticmethod
    def _row_to_instrument(row: sqlite3.Row) -> InstrumentMasterRow:
        return InstrumentMasterRow(
            instrument_id=int(row["instrument_id"]),
            ts_code=str(row["ts_code"]),
            ticker=str(row["ticker"]),
            name=str(row["name"]),
            asset_class=ReferenceStore._coerce_asset_class(row["asset_class"]),
            exchange=str(row["exchange"]),
            board=str(row["board"]) if row["board"] is not None else None,
            list_date=_parse_optional_date(row["list_date"]),
            delist_date=_parse_optional_date(row["delist_date"]),
            is_active=bool(row["is_active"]),
            etf_category=str(row["etf_category"])
            if row["etf_category"] is not None
            else None,
            settlement_cycle=int(row["settlement_cycle"])
            if row["settlement_cycle"] is not None
            else None,
            price_limit_rate=float(row["price_limit_rate"])
            if row["price_limit_rate"] is not None
            else None,
            nav_lag_days=int(row["nav_lag_days"])
            if row["nav_lag_days"] is not None
            else None,
        )
