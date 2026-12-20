"""SQLite stores for ``custom_factors`` and ``external_alpha_signals``."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final, Literal, cast

from ditto_platform.foundation.db.sqlite_handle import open_sqlite_path
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient

from ditto_features.custom_factors import (
    CustomFactorInput,
    CustomFactorRow,
    ExternalAlphaSignalInput,
    ExternalAlphaSignalRow,
)

__all__ = [
    "CUSTOM_FACTORS_DDL",
    "EXTERNAL_ALPHA_SIGNALS_DDL",
    "SQLiteCustomFactorStore",
    "SQLiteExternalAlphaSignalStore",
]

CUSTOM_FACTORS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS custom_factors (
    factor_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    expression TEXT NOT NULL,
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    category TEXT NOT NULL DEFAULT 'custom',
    description TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    last_ic REAL,
    last_icir REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_custom_factors_updated_at
    ON custom_factors (updated_at DESC);
"""

EXTERNAL_ALPHA_SIGNALS_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS external_alpha_signals (
    signal_name TEXT PRIMARY KEY,
    storage_path TEXT NOT NULL,
    file_format TEXT NOT NULL CHECK (file_format IN ('parquet', 'csv')),
    asset_class TEXT NOT NULL DEFAULT 'stock' CHECK (asset_class IN ('stock', 'etf')),
    description TEXT NOT NULL DEFAULT '',
    row_count INTEGER NOT NULL DEFAULT 0 CHECK (row_count >= 0),
    instrument_count INTEGER NOT NULL DEFAULT 0 CHECK (instrument_count >= 0),
    min_trade_date TEXT,
    max_trade_date TEXT,
    has_available_at INTEGER NOT NULL DEFAULT 0 CHECK (has_available_at IN (0, 1)),
    checksum_sha256 TEXT NOT NULL DEFAULT '',
    registered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _parse_optional_date(raw: object) -> date | None:
    if raw is None or raw == "":
        return None
    return date.fromisoformat(str(raw))


def _row_to_custom_factor(row: sqlite3.Row) -> CustomFactorRow:
    raw_tags = json.loads(str(row["tags_json"] or "[]"))
    return CustomFactorRow(
        factor_id=str(row["factor_id"]),
        name=str(row["name"]),
        expression=str(row["expression"]),
        asset_class=cast(Literal["stock", "etf"], str(row["asset_class"])),
        category=str(row["category"]),
        description=str(row["description"]),
        tags=tuple(str(t) for t in raw_tags),
        last_ic=float(row["last_ic"]) if row["last_ic"] is not None else None,
        last_icir=float(row["last_icir"]) if row["last_icir"] is not None else None,
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def _row_to_external_signal(row: sqlite3.Row) -> ExternalAlphaSignalRow:
    return ExternalAlphaSignalRow(
        signal_name=str(row["signal_name"]),
        storage_path=str(row["storage_path"]),
        file_format=cast(Literal["parquet", "csv"], str(row["file_format"])),
        asset_class=cast(Literal["stock", "etf"], str(row["asset_class"])),
        description=str(row["description"]),
        row_count=int(row["row_count"]),
        instrument_count=int(row["instrument_count"]),
        min_trade_date=_parse_optional_date(row["min_trade_date"]),
        max_trade_date=_parse_optional_date(row["max_trade_date"]),
        has_available_at=bool(row["has_available_at"]),
        checksum_sha256=str(row["checksum_sha256"]),
        registered_at=str(row["registered_at"]),
        updated_at=str(row["updated_at"]),
    )


class _WorkstationSQLiteBase:
    """Shared pool/path connection & transaction helper for workstation tables."""

    def __init__(self, target: SQLitePool | Path) -> None:
        if isinstance(target, Path):
            self._pool: SQLitePool | None = None
            self._db_path: Path | None = target.expanduser()
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self.init_schema()
        else:
            self._pool = target
            self._db_path = None

    def init_schema(self) -> None:
        """Apply table DDL when initialized outside migrations."""
        raise NotImplementedError

    def _apply_ddl(self, ddl: str) -> None:
        if self._pool is not None:
            client = SQLiteClient(self._pool)
            client.executescript(ddl)
            client.commit()
            return
        if self._db_path is None:
            msg = f"{type(self).__name__} missing pool and db_path"
            raise RuntimeError(msg)
        with open_sqlite_path(self._db_path) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(ddl)
            conn.commit()

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if self._pool is not None:
            yield self._pool.get_connection()
            return
        if self._db_path is None:
            msg = f"{type(self).__name__} missing pool and db_path"
            raise RuntimeError(msg)
        with open_sqlite_path(self._db_path, readonly=readonly) as conn:
            yield conn

    @contextmanager
    def _write_transaction(self) -> Generator[sqlite3.Connection]:
        with self._connection(readonly=False) as conn:
            started = False
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
                started = True
            try:
                yield conn
            except BaseException:
                if started and conn.in_transaction:
                    conn.rollback()
                raise
            else:
                if started and conn.in_transaction:
                    conn.commit()


class SQLiteCustomFactorStore(_WorkstationSQLiteBase):
    """RPO=0 SQLite store for ``custom_factors`` in ``workstation.sqlite``."""

    def init_schema(self) -> None:
        """Ensure ``custom_factors`` table exists."""
        self._apply_ddl(CUSTOM_FACTORS_DDL)

    def upsert_custom_factor(self, entry: CustomFactorInput) -> CustomFactorRow:
        """Create or update a persistent custom factor expression."""
        cleaned_name = entry.name.strip()
        cleaned_expr = entry.expression.strip()
        if not cleaned_name:
            raise ValueError("custom factor name must be non-empty")
        if not cleaned_expr:
            raise ValueError("custom factor expression must be non-empty")
        now = _now_iso()
        factor_id = (
            entry.factor_id.strip()
            if entry.factor_id and entry.factor_id.strip()
            else f"cf_{uuid.uuid4().hex[:12]}"
        )
        tags_json = json.dumps([t.strip() for t in entry.tags if t.strip()])
        with self._write_transaction() as conn:
            has_explicit_id = bool(entry.factor_id and entry.factor_id.strip())
            if has_explicit_id:
                existing = conn.execute(
                    "SELECT factor_id, created_at FROM custom_factors "
                    "WHERE factor_id = ?",
                    (factor_id,),
                ).fetchone()
                name_conflict = conn.execute(
                    "SELECT factor_id FROM custom_factors "
                    "WHERE name = ? AND factor_id != ?",
                    (cleaned_name, factor_id),
                ).fetchone()
                if name_conflict is not None:
                    raise ValueError(
                        f"custom factor name already exists: {cleaned_name}"
                    )
            else:
                existing = conn.execute(
                    "SELECT factor_id, created_at FROM custom_factors WHERE name = ?",
                    (cleaned_name,),
                ).fetchone()
            resolved_id = (
                str(existing["factor_id"]) if existing is not None else factor_id
            )
            created_at = str(existing["created_at"]) if existing is not None else now
            conn.execute(
                """
                INSERT INTO custom_factors (
                    factor_id, name, expression, asset_class, category,
                    description, tags_json, last_ic, last_icir, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(factor_id) DO UPDATE SET
                    name = excluded.name,
                    expression = excluded.expression,
                    asset_class = excluded.asset_class,
                    category = excluded.category,
                    description = excluded.description,
                    tags_json = excluded.tags_json,
                    last_ic = COALESCE(excluded.last_ic, custom_factors.last_ic),
                    last_icir = COALESCE(excluded.last_icir, custom_factors.last_icir),
                    updated_at = excluded.updated_at
                """,
                (
                    resolved_id,
                    cleaned_name,
                    cleaned_expr,
                    entry.asset_class,
                    entry.category.strip() or "custom",
                    entry.description.strip(),
                    tags_json,
                    entry.last_ic,
                    entry.last_icir,
                    created_at,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT factor_id, name, expression, asset_class, category,
                       description, tags_json, last_ic, last_icir,
                       created_at, updated_at
                FROM custom_factors
                WHERE factor_id = ?
                """,
                (resolved_id,),
            ).fetchone()
        if row is None:
            raise RuntimeError(f"failed to read persisted custom factor {resolved_id}")
        return _row_to_custom_factor(row)

    def get_custom_factor(self, factor_id: str) -> CustomFactorRow | None:
        """Fetch one persisted custom factor by id."""
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT factor_id, name, expression, asset_class, category,
                       description, tags_json, last_ic, last_icir,
                       created_at, updated_at
                FROM custom_factors
                WHERE factor_id = ?
                """,
                (factor_id.strip(),),
            ).fetchone()
        return _row_to_custom_factor(row) if row is not None else None

    def list_custom_factors(
        self,
        *,
        asset_class: Literal["stock", "etf"] | None = None,
    ) -> list[CustomFactorRow]:
        """List persistent custom factors ordered newest-first."""
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT factor_id, name, expression, asset_class, category,
                       description, tags_json, last_ic, last_icir,
                       created_at, updated_at
                FROM custom_factors
                WHERE (? IS NULL OR asset_class = ?)
                ORDER BY updated_at DESC, name ASC
                """,
                (asset_class, asset_class),
            ).fetchall()
        return [_row_to_custom_factor(row) for row in rows]

    def delete_custom_factor(self, factor_id: str) -> bool:
        """Delete one persisted custom factor by id."""
        with self._write_transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM custom_factors WHERE factor_id = ?",
                (factor_id.strip(),),
            )
            return cursor.rowcount > 0


class SQLiteExternalAlphaSignalStore(_WorkstationSQLiteBase):
    """RPO=0 SQLite store for ``external_alpha_signals`` in ``workstation.sqlite``."""

    def init_schema(self) -> None:
        """Ensure ``external_alpha_signals`` table exists."""
        self._apply_ddl(EXTERNAL_ALPHA_SIGNALS_DDL)

    def upsert_external_signal(
        self,
        entry: ExternalAlphaSignalInput,
    ) -> ExternalAlphaSignalRow:
        """Register or update a PIT-validated external alpha signal table."""
        cleaned_name = entry.signal_name.strip()
        cleaned_path = entry.storage_path.strip()
        if not cleaned_name:
            raise ValueError("external signal_name must be non-empty")
        if not cleaned_path:
            raise ValueError("external storage_path must be non-empty")
        now = _now_iso()
        with self._write_transaction() as conn:
            existing = conn.execute(
                "SELECT registered_at FROM external_alpha_signals "
                "WHERE signal_name = ?",
                (cleaned_name,),
            ).fetchone()
            registered_at = (
                str(existing["registered_at"]) if existing is not None else now
            )
            conn.execute(
                """
                INSERT INTO external_alpha_signals (
                    signal_name, storage_path, file_format, asset_class, description,
                    row_count, instrument_count, min_trade_date, max_trade_date,
                    has_available_at, checksum_sha256, registered_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(signal_name) DO UPDATE SET
                    storage_path = excluded.storage_path,
                    file_format = excluded.file_format,
                    asset_class = excluded.asset_class,
                    description = excluded.description,
                    row_count = excluded.row_count,
                    instrument_count = excluded.instrument_count,
                    min_trade_date = excluded.min_trade_date,
                    max_trade_date = excluded.max_trade_date,
                    has_available_at = excluded.has_available_at,
                    checksum_sha256 = excluded.checksum_sha256,
                    updated_at = excluded.updated_at
                """,
                (
                    cleaned_name,
                    cleaned_path,
                    entry.file_format,
                    entry.asset_class,
                    entry.description.strip(),
                    max(0, int(entry.row_count)),
                    max(0, int(entry.instrument_count)),
                    entry.min_trade_date.isoformat()
                    if entry.min_trade_date is not None
                    else None,
                    entry.max_trade_date.isoformat()
                    if entry.max_trade_date is not None
                    else None,
                    1 if entry.has_available_at else 0,
                    entry.checksum_sha256.strip(),
                    registered_at,
                    now,
                ),
            )
            row = conn.execute(
                """
                SELECT signal_name, storage_path, file_format, asset_class, description,
                       row_count, instrument_count, min_trade_date, max_trade_date,
                       has_available_at, checksum_sha256, registered_at, updated_at
                FROM external_alpha_signals
                WHERE signal_name = ?
                """,
                (cleaned_name,),
            ).fetchone()
        if row is None:
            raise RuntimeError(
                f"failed to read persisted external signal {cleaned_name}"
            )
        return _row_to_external_signal(row)

    def get_external_signal(self, signal_name: str) -> ExternalAlphaSignalRow | None:
        """Fetch one registered external alpha signal by name."""
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT signal_name, storage_path, file_format, asset_class, description,
                       row_count, instrument_count, min_trade_date, max_trade_date,
                       has_available_at, checksum_sha256, registered_at, updated_at
                FROM external_alpha_signals
                WHERE signal_name = ?
                """,
                (signal_name.strip(),),
            ).fetchone()
        return _row_to_external_signal(row) if row is not None else None

    def list_external_signals(self) -> list[ExternalAlphaSignalRow]:
        """List all registered external alpha signals ordered by name."""
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT signal_name, storage_path, file_format, asset_class, description,
                       row_count, instrument_count, min_trade_date, max_trade_date,
                       has_available_at, checksum_sha256, registered_at, updated_at
                FROM external_alpha_signals
                ORDER BY signal_name ASC
                """
            ).fetchall()
        return [_row_to_external_signal(row) for row in rows]

    def delete_external_signal(self, signal_name: str) -> bool:
        """Unregister an external alpha signal without deleting user files on disk."""
        with self._write_transaction() as conn:
            cursor = conn.execute(
                "DELETE FROM external_alpha_signals WHERE signal_name = ?",
                (signal_name.strip(),),
            )
            return cursor.rowcount > 0
