"""RPO=0 Security Master, Profile Dictionaries & Trading Calendar SQLite store."""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
from bisect import bisect_left, bisect_right
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from datetime import date
from importlib.resources import files
from pathlib import Path
from typing import Final

from ditto_kernel.reference import (
    CN_NON_UNIT_STOCK_PAR_VALUES,
    CBProfileRow,
    ETFProfileRow,
    FuturesProductRow,
    InstrumentMasterRow,
    InstrumentSummary,
    TaxonomySectorRow,
)
from ditto_platform.foundation.db.sqlite_handle import (
    DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    SQLiteDbHandle,
    SQLiteSizeBudgetStatus,
    open_sqlite_path,
)
from ditto_platform.foundation.db.sqlite_migrator import (
    SQLiteMigration,
    run_sqlite_migrations,
    validate_sqlite_schema_version_for_open,
    verify_sqlite_schema_version,
)
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_data.reference._snapshot import (
    ReferenceMasterSnapshot,
    load_master_snapshot,
    row_to_instrument,
)
from ditto_data.reference._writers import (
    InstrumentRegistrationSpec,
    register_instruments_in_conn,
    upsert_cb_profiles_in_conn,
    upsert_etf_profiles_in_conn,
    upsert_futures_products_in_conn,
    upsert_instruments_in_conn,
    upsert_taxonomy_sectors_in_conn,
)

__all__ = [
    "REFERENCE_BASELINE_VERSION",
    "REFERENCE_SCHEMA_VERSION",
    "REFERENCE_TABLE_NAMES",
    "InstrumentRegistrationSpec",
    "ReferenceStore",
    "reference_store_migrations",
]

REFERENCE_BASELINE_VERSION: Final[int] = 3
REFERENCE_SCHEMA_VERSION: Final[int] = 3

REFERENCE_TABLE_NAMES: Final[tuple[str, ...]] = (
    "instrument",
    "etf_profile",
    "cb_profile",
    "futures_product",
    "taxonomy_sector",
    "instrument_alias",
    "trading_calendar",
)

_CN_SHARED_CALENDAR_EXCHANGES: Final[frozenset[str]] = frozenset({"SZSE", "BSE"})

type _FileSig = tuple[tuple[int, int] | None, tuple[int, int] | None]


def _coerce_int64_id(raw_id: int) -> int | None:
    if isinstance(raw_id, bool):
        return None
    iid = int(raw_id)
    return iid if is_sqlite_int64(iid) else None


def _load_reference_sql(filename: str) -> str:
    return files("ditto_data.reference").joinpath(filename).read_text(encoding="utf-8")


def reference_store_migrations() -> tuple[SQLiteMigration, ...]:
    """Return single-step STRICT baseline migration for ``reference.sqlite`` (v3)."""
    return (
        SQLiteMigration(
            version=REFERENCE_BASELINE_VERSION,
            name="reference_strict_baseline_v3",
            sql=_load_reference_sql("reference_schema.sql"),
        ),
    )


class ReferenceStore:
    """
    Focused RPO=0 store for ``<state_root>/reference/reference.sqlite`` (v3).

    Owns all 7 singular STRICT reference tables (``instrument``, ``etf_profile``,
    ``cb_profile``, ``futures_product``, ``taxonomy_sector``, ``instrument_alias``,
    ``trading_calendar``) and implements ``ditto_kernel.reference.ReferenceReaderPort``.
    """

    def __init__(
        self,
        state_root: Path,
        *,
        db_path: Path | None = None,
        read_only: bool = False,
    ) -> None:
        resolved = state_root.expanduser()
        if not resolved.is_absolute():
            msg = f"state_root must be an absolute path, got {state_root!r}"
            raise ValueError(msg)
        self._state_root = resolved
        self._read_only = read_only
        self._db_path = (
            db_path.expanduser()
            if db_path is not None
            else self._state_root / "reference" / "reference.sqlite"
        )
        if read_only:
            if not self._db_path.is_file():
                msg = f"reference.sqlite not found at {self._db_path}"
                raise FileNotFoundError(msg)
        else:
            self._state_root.mkdir(parents=True, exist_ok=True)
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = SQLiteDbHandle(self._db_path)
        self._calendar_lock = threading.Lock()
        self._calendar_local_writes = 0
        self._calendar_cache_sig: tuple[_FileSig, int] | None = None
        self._calendar_all_by_exchange: dict[str, dict[date, bool]] = {}
        self._calendar_open_by_exchange: dict[str, tuple[date, ...]] = {}
        self._master_lock = threading.Lock()
        self._master_local_writes = 0
        self._master_cache_sig: tuple[_FileSig, int] | None = None
        self._master_snapshot: ReferenceMasterSnapshot | None = None
        if read_only:
            verify_sqlite_schema_version(self._db_path, reference_store_migrations())
        else:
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
        if not readonly and self._read_only:
            raise PermissionError("ReferenceStore is open in read-only mode")
        with open_sqlite_path(
            self._db_path, readonly=readonly, synchronous="FULL"
        ) as conn:
            yield conn

    def _ensure_initialized(self) -> None:
        migrations = reference_store_migrations()
        if self._db_path.is_file():
            validate_sqlite_schema_version_for_open(self._db_path, migrations)
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            run_sqlite_migrations(conn, migrations)
            self._ensure_v3_par_value_column_and_backfill(conn)

    def _ensure_v3_par_value_column_and_backfill(
        self,
        conn: sqlite3.Connection,
    ) -> None:
        cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(instrument)").fetchall()
        }
        if "par_value" in cols:
            return
        if self._db_path.is_file() and str(self._db_path) != ":memory:":
            backup_path = self._db_path.with_name(
                f"{self._db_path.name}.pre_par_value.bak"
            )
            if not backup_path.exists():
                shutil.copy2(self._db_path, backup_path)
        prev_isolation = conn.isolation_level
        conn.isolation_level = None
        try:
            conn.execute("BEGIN IMMEDIATE")
            locked_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(instrument)").fetchall()
            }
            if "par_value" not in locked_cols:
                conn.execute(
                    "ALTER TABLE instrument ADD COLUMN par_value REAL "
                    "NOT NULL DEFAULT 1.0 CHECK (par_value > 0.0)"
                )
                for (
                    exch,
                    code_prefix,
                ), par_val in CN_NON_UNIT_STOCK_PAR_VALUES.items():
                    suffix = "SH" if exch == "SSE" else exch
                    conn.execute(
                        """
                        UPDATE instrument SET par_value = ?
                        WHERE asset_class = 'stock'
                          AND (
                              vendor_code = ?
                              OR (exchange = ? AND ticker = ?)
                          )
                          AND par_value != ?
                        """,
                        (
                            par_val,
                            f"{code_prefix}.{suffix}",
                            exch,
                            code_prefix,
                            par_val,
                        ),
                    )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.isolation_level = prev_isolation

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

    def _db_file_signature(self) -> _FileSig:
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

    def _invalidate_master_cache(self) -> None:
        with self._master_lock:
            self._master_local_writes += 1
            self._master_cache_sig = None
            self._master_snapshot = None

    def _get_master_snapshot(self) -> ReferenceMasterSnapshot:
        """Return an mtime/write-counter-validated O(1) in-memory master snapshot."""
        with self._master_lock:
            sig_before = (self._db_file_signature(), self._master_local_writes)
            if (
                self._master_snapshot is not None
                and self._master_cache_sig == sig_before
            ):
                return self._master_snapshot
            sig_before = (self._db_file_signature(), self._master_local_writes)
            with self._connect(readonly=True) as conn:
                snap = load_master_snapshot(conn)
            sig_after = (self._db_file_signature(), self._master_local_writes)
            if sig_after != sig_before:
                sig_before = (self._db_file_signature(), self._master_local_writes)
                with self._connect(readonly=True) as conn:
                    snap = load_master_snapshot(conn)
                sig_after = (self._db_file_signature(), self._master_local_writes)
            self._master_snapshot = snap
            self._master_cache_sig = sig_before if sig_after == sig_before else None
            return snap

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

    def _get_calendar_snapshot(
        self,
    ) -> tuple[dict[str, dict[date, bool]], dict[str, tuple[date, ...]]]:
        """Return an mtime-validated in-memory snapshot of ``trading_calendar``."""
        with self._calendar_lock:
            sig_before = (self._db_file_signature(), self._calendar_local_writes)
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
            sig_after = (self._db_file_signature(), self._calendar_local_writes)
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

    def first_trading_day_strictly_after(
        self,
        day: date,
        *,
        exchange: str = "SSE",
    ) -> date:
        """Return the first open trading day strictly after ``day`` (fail-closed)."""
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

    def next_trading_day(self, day: date, *, exchange: str = "SSE") -> date:
        """Return the first open trading day strictly after ``day``."""
        return self.first_trading_day_strictly_after(day, exchange=exchange)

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
    # Instruments, Deterministic Registration & Orthogonal Profiles
    # ------------------------------------------------------------------

    def upsert_instruments(self, rows: Iterable[InstrumentMasterRow]) -> int:
        """Upsert ``instrument`` rows and sync ETF fields to ``etf_profile``."""
        with self._connect() as conn:
            written = upsert_instruments_in_conn(conn, rows)
        if written:
            self._invalidate_master_cache()
        return written

    def register_instruments(
        self,
        specs: Iterable[InstrumentRegistrationSpec | Mapping[str, object]],
    ) -> dict[str, int]:
        """Deterministically allocate & persist ``instrument_id``."""
        with self._connect() as conn:
            assigned = register_instruments_in_conn(conn, specs)
        if assigned:
            self._invalidate_master_cache()
        return assigned

    def upsert_etf_profiles(self, rows: Iterable[ETFProfileRow]) -> int:
        """Upsert orthogonal ETF static profiles into ``etf_profile``."""
        with self._connect() as conn:
            written = upsert_etf_profiles_in_conn(conn, rows)
        if written:
            self._invalidate_master_cache()
        return written

    def upsert_cb_profiles(self, rows: Iterable[CBProfileRow]) -> int:
        """Upsert convertible bond static terms into ``cb_profile``."""
        with self._connect() as conn:
            written = upsert_cb_profiles_in_conn(conn, rows)
        if written:
            self._invalidate_master_cache()
        return written

    def upsert_futures_products(self, rows: Iterable[FuturesProductRow]) -> int:
        """Upsert futures product specifications into ``futures_product``."""
        with self._connect() as conn:
            written = upsert_futures_products_in_conn(conn, rows)
        if written:
            self._invalidate_master_cache()
        return written

    def upsert_taxonomy_sectors(self, rows: Iterable[TaxonomySectorRow]) -> int:
        """Upsert sector taxonomy dictionary rows into ``taxonomy_sector``."""
        with self._connect() as conn:
            written = upsert_taxonomy_sectors_in_conn(conn, rows)
        if written:
            self._invalidate_master_cache()
        return written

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
        self.upsert_aliases(
            [(instrument_id, source, alias_code, effective_from, effective_to)]
        )

    def upsert_aliases(
        self,
        rows: Iterable[tuple[int, str, str, date, date | None]],
    ) -> int:
        """Batch upsert ``[effective_from, effective_to)`` aliases in one TX."""
        payload = [
            (
                int(instrument_id),
                str(source),
                str(alias_code),
                effective_from.isoformat(),
                effective_to.isoformat() if effective_to is not None else None,
            )
            for instrument_id, source, alias_code, effective_from, effective_to in rows
        ]
        if not payload:
            return 0
        with self._connect() as conn, conn:
            conn.executemany(
                """
                INSERT INTO instrument_alias (
                    instrument_id, source, alias_code, effective_from, effective_to
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(source, alias_code, effective_from) DO UPDATE SET
                    instrument_id = excluded.instrument_id,
                    effective_to = excluded.effective_to
                """,
                payload,
            )
        self._invalidate_master_cache()
        return len(payload)

    def list_alias_map(self, *, source: str = "tushare") -> dict[str, str]:
        """Return ``{alias_code: canonical_vendor_code}`` for ``source``."""
        with self._connect(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT a.alias_code, m.vendor_code
                FROM instrument_alias AS a
                INNER JOIN instrument AS m
                    ON m.instrument_id = a.instrument_id
                WHERE a.source = ?
                ORDER BY a.effective_from ASC
                """,
                (source,),
            ).fetchall()
        return {str(row["alias_code"]): str(row["vendor_code"]) for row in rows}

    def resolve_instrument_id(
        self,
        code: str,
        *,
        as_of_date: date | None = None,
        source: str = "tushare",
    ) -> int | None:
        """Resolve canonical ``vendor_code`` or PIT alias to ``instrument_id``."""
        snap = self._get_master_snapshot()
        if as_of_date is not None:
            entries = snap.aliases_by_source_code.get((source, code))
            if entries:
                for eff_from, eff_to, iid in entries:
                    if eff_from <= as_of_date and (
                        eff_to is None or eff_to > as_of_date
                    ):
                        return iid
        direct = snap.vendor_code_to_id.get(code)
        if direct is not None:
            return direct
        if as_of_date is None:
            entries = snap.aliases_by_source_code.get((source, code))
            if entries:
                return entries[0][2]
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
                FROM instrument
                WHERE (? IS NULL OR asset_class = ?)
                  AND (? IS NULL OR is_active = ?)
                  AND (
                      ? IS NULL
                      OR ticker LIKE ?
                      OR name LIKE ?
                      OR vendor_code LIKE ?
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
        """Read one instrument master row by ``instrument_id`` (O(1) cached)."""
        iid = _coerce_int64_id(instrument_id)
        return None if iid is None else self._get_master_snapshot().instruments.get(iid)

    def get_instrument_summary(self, instrument_id: int) -> InstrumentSummary | None:
        """Return O(1) cached compact summary for one ``instrument_id``."""
        iid = _coerce_int64_id(instrument_id)
        return None if iid is None else self._get_master_snapshot().summaries.get(iid)

    def get_instrument_summaries(
        self, instrument_ids: Iterable[int]
    ) -> dict[int, InstrumentSummary]:
        """Return O(1) cached compact summaries for a batch of instruments."""
        summaries = self._get_master_snapshot().summaries
        out: dict[int, InstrumentSummary] = {}
        for raw_id in instrument_ids:
            iid = _coerce_int64_id(raw_id)
            if iid is not None and (item := summaries.get(iid)) is not None:
                out[iid] = item
        return out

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
        """Query ``instrument`` (joined with ``etf_profile``) with optional filters."""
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
            inst_cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(instrument)").fetchall()
            }
            sql = (
                """
                SELECT i.instrument_id, i.vendor_code, i.ticker, i.name,
                       i.asset_class, i.exchange, i.board, i.market_region,
                       i.currency, i.par_value, i.list_date, i.delist_date,
                       i.is_active, e.etf_category, e.settlement_days,
                       e.price_limit_rate, e.nav_lag_days
                FROM instrument AS i
                LEFT JOIN etf_profile AS e
                    ON e.instrument_id = i.instrument_id
                WHERE (? IS NULL OR i.asset_class = ?)
                  AND (? IS NULL OR i.exchange = ?)
                  AND (? IS NULL OR i.is_active = ?)
                  AND (
                      ? IS NULL
                      OR i.ticker LIKE ?
                      OR i.name LIKE ?
                      OR i.vendor_code LIKE ?
                  )
                  AND (
                      ? IS NULL
                      OR i.instrument_id IN (SELECT value FROM json_each(?))
                  )
                ORDER BY i.instrument_id ASC
                LIMIT ? OFFSET ?
                """
                if "par_value" in inst_cols
                else """
                SELECT i.instrument_id, i.vendor_code, i.ticker, i.name,
                       i.asset_class, i.exchange, i.board, i.market_region,
                       i.currency, NULL AS par_value, i.list_date, i.delist_date,
                       i.is_active, e.etf_category, e.settlement_days,
                       e.price_limit_rate, e.nav_lag_days
                FROM instrument AS i
                LEFT JOIN etf_profile AS e
                    ON e.instrument_id = i.instrument_id
                WHERE (? IS NULL OR i.asset_class = ?)
                  AND (? IS NULL OR i.exchange = ?)
                  AND (? IS NULL OR i.is_active = ?)
                  AND (
                      ? IS NULL
                      OR i.ticker LIKE ?
                      OR i.name LIKE ?
                      OR i.vendor_code LIKE ?
                  )
                  AND (
                      ? IS NULL
                      OR i.instrument_id IN (SELECT value FROM json_each(?))
                  )
                ORDER BY i.instrument_id ASC
                LIMIT ? OFFSET ?
                """
            )
            rows = conn.execute(sql, params).fetchall()
        return [row_to_instrument(row) for row in rows]

    def get_tickers_by_ids(self, instrument_ids: Iterable[int]) -> dict[int, str]:
        """Map ``instrument_id -> vendor_code`` for a batch (O(1) cached)."""
        summaries = self._get_master_snapshot().summaries
        out: dict[int, str] = {}
        for raw_id in instrument_ids:
            iid = _coerce_int64_id(raw_id)
            if iid is not None and (item := summaries.get(iid)) is not None:
                out[iid] = item.vendor_code
        return out

    def get_etf_profile(self, instrument_id: int) -> ETFProfileRow | None:
        """Return O(1) cached ETF static profile by ``instrument_id``."""
        iid = _coerce_int64_id(instrument_id)
        return (
            None if iid is None else self._get_master_snapshot().etf_profiles.get(iid)
        )

    def list_etf_profiles(self) -> dict[int, ETFProfileRow]:
        """Return O(1) cached mapping of all ``etf_profile`` rows."""
        return dict(self._get_master_snapshot().etf_profiles)

    def get_cb_profile(self, instrument_id: int) -> CBProfileRow | None:
        """Return O(1) cached convertible bond profile by ``instrument_id``."""
        iid = _coerce_int64_id(instrument_id)
        return None if iid is None else self._get_master_snapshot().cb_profiles.get(iid)

    def list_cb_profiles(self) -> dict[int, CBProfileRow]:
        """Return O(1) cached mapping of all ``cb_profile`` rows."""
        return dict(self._get_master_snapshot().cb_profiles)

    def get_futures_product(self, product_code: str) -> FuturesProductRow | None:
        """Return O(1) cached futures product specification by ``product_code``."""
        return self._get_master_snapshot().futures_products.get(product_code)

    def list_futures_products(self) -> dict[str, FuturesProductRow]:
        """Return O(1) cached mapping of all ``futures_product`` rows."""
        return dict(self._get_master_snapshot().futures_products)

    def get_taxonomy_sector(
        self,
        taxonomy: str,
        sector_code: str,
    ) -> TaxonomySectorRow | None:
        """Return O(1) cached taxonomy sector dictionary row."""
        return self._get_master_snapshot().taxonomy_sectors.get((taxonomy, sector_code))

    def list_taxonomy_sectors(
        self,
        *,
        taxonomy: str | None = None,
    ) -> list[TaxonomySectorRow]:
        """Return O(1) cached taxonomy sector rows optionally filtered by taxonomy."""
        snap = self._get_master_snapshot()
        if taxonomy is None:
            return list(snap.all_taxonomy_sectors)
        return list(snap.taxonomy_sectors_by_taxonomy.get(taxonomy, ()))
