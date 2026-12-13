"""
SQLite-backed StrategySpec Reader / Writer with lightweight 3-state catalog state.

Implements StrategySpecReaderProtocol and StrategySpecWriterProtocol using
SQLitePool for direct SQL access. Uses orjson for serializing spec_json
(dict) and tags (tuple[str, ...]) to JSON TEXT columns.

strategy_spec is append-only (duplicate (strategy_id, version) raises
IntegrityError). Lightweight catalog state (draft/published/archived) and
active_version pointers live in companion tables without multi-role governance.
Readers are strictly read-only: no DDL or implicit commits ever run on reads.
"""

from __future__ import annotations

import sqlite3
from typing import Any, cast

import orjson
from ditto_platform.foundation import SQLitePool, logger, traced
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_strategy.errors import CorruptMutationReceiptError
from ditto_strategy.models import (
    StrategyActivePointerRecord,
    StrategyActiveSnapshot,
    StrategyCatalogState,
    StrategyMutationReceipt,
    StrategySpecRecord,
)

__all__ = [
    "SQLiteStrategySpecReader",
    "SQLiteStrategySpecWriter",
    "get_spec_payload",
    "insert_spec_payload",
]

# ---------------------------------------------------------------------------
# SQL constants
# ---------------------------------------------------------------------------

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS strategy_spec (
    strategy_id    TEXT NOT NULL,
    version        INT  NOT NULL,
    name           TEXT NOT NULL,
    spec_json      TEXT NOT NULL,
    spec_hash      TEXT NOT NULL DEFAULT '',
    parent_version INT,
    tags           TEXT NOT NULL DEFAULT '',
    created_at     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (strategy_id, version)
);
"""

_CREATE_INDEX_HASH = (
    "CREATE INDEX IF NOT EXISTS idx_spec_hash ON strategy_spec(spec_hash);"
)

_CREATE_INDEX_STRATEGY_ID = (
    "CREATE INDEX IF NOT EXISTS idx_spec_strategy_id ON strategy_spec(strategy_id);"
)

_CREATE_STATE_TABLE = """
CREATE TABLE IF NOT EXISTS strategy_spec_state (
    strategy_id TEXT NOT NULL,
    version     INT  NOT NULL,
    state       TEXT NOT NULL DEFAULT 'draft'
        CHECK (state IN ('draft', 'published', 'archived')),
    PRIMARY KEY (strategy_id, version)
);
"""

_CREATE_ACTIVE_POINTER_TABLE = """
CREATE TABLE IF NOT EXISTS strategy_active_pointer (
    strategy_id      TEXT PRIMARY KEY,
    active_version   INT  NOT NULL,
    pointer_revision INT  NOT NULL DEFAULT 1,
    updated_at       TEXT NOT NULL DEFAULT ''
);
"""

_CREATE_RECEIPT_TABLE = """
CREATE TABLE IF NOT EXISTS strategy_mutation_receipt (
    event_id     TEXT PRIMARY KEY,
    strategy_id  TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    version      INT  NOT NULL,
    receipt_json TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT ''
);
"""

_SCHEMA_SCRIPT = (
    _CREATE_TABLE
    + _CREATE_INDEX_STRATEGY_ID
    + _CREATE_INDEX_HASH
    + _CREATE_STATE_TABLE
    + _CREATE_ACTIVE_POINTER_TABLE
    + _CREATE_RECEIPT_TABLE
)

_MIGRATE_ACTIVE_POINTER_SCRIPT = """
CREATE TABLE _strategy_active_pointer_v3c (
    strategy_id      TEXT PRIMARY KEY,
    active_version   INT  NOT NULL,
    pointer_revision INT  NOT NULL DEFAULT 1,
    updated_at       TEXT NOT NULL DEFAULT ''
);
INSERT INTO _strategy_active_pointer_v3c (
    strategy_id, active_version, pointer_revision, updated_at
)
SELECT strategy_id, active_version, pointer_revision, ''
FROM strategy_active_pointer;
DROP TABLE strategy_active_pointer;
ALTER TABLE _strategy_active_pointer_v3c RENAME TO strategy_active_pointer;
"""

_BACKFILL_LEGACY_VERSION_STATE_SQL = """
INSERT OR IGNORE INTO strategy_spec_state (strategy_id, version, state)
SELECT strategy_id,
       version,
       CASE
           WHEN state = 'published' THEN 'published'
           WHEN state IN ('archived', 'deprecated') THEN 'archived'
           ELSE 'draft'
       END
FROM strategy_version_state
"""

_INSERT_SQL = """
INSERT INTO strategy_spec (
    strategy_id, version, name, spec_json, spec_hash, parent_version,
    tags, created_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""

_UPSERT_STATE_SQL = """
INSERT INTO strategy_spec_state (strategy_id, version, state)
VALUES (?, ?, ?)
ON CONFLICT(strategy_id, version) DO UPDATE SET state = excluded.state
"""

_GET_STATE_SQL = """
SELECT state FROM strategy_spec_state
WHERE strategy_id = ? AND version = ?
"""

_GET_LEGACY_STATE_SQL = """
SELECT state FROM strategy_version_state
WHERE strategy_id = ? AND version = ?
"""

_UPSERT_ACTIVE_POINTER_SQL = """
INSERT INTO strategy_active_pointer (
    strategy_id, active_version, pointer_revision, updated_at
) VALUES (?, ?, 1, ?)
ON CONFLICT(strategy_id) DO UPDATE SET
    active_version = excluded.active_version,
    pointer_revision = strategy_active_pointer.pointer_revision + 1,
    updated_at = excluded.updated_at
"""

_GET_ACTIVE_POINTER_SQL = """
SELECT strategy_id, active_version, pointer_revision, updated_at
FROM strategy_active_pointer
WHERE strategy_id = ?
"""

_GET_ACTIVE_POINTER_LEGACY_SQL = """
SELECT strategy_id, active_version, pointer_revision, '' AS updated_at
FROM strategy_active_pointer
WHERE strategy_id = ?
"""

_GET_ACTIVE_SNAPSHOT_SQL = """
SELECT p.strategy_id AS ptr_strategy_id,
       p.active_version AS ptr_active_version,
       p.pointer_revision AS ptr_pointer_revision,
       p.updated_at AS ptr_updated_at,
       s.strategy_id,
       s.version,
       s.name,
       s.spec_json,
       s.spec_hash,
       s.parent_version,
       s.tags,
       s.created_at
FROM strategy_active_pointer p
INNER JOIN strategy_spec s
    ON s.strategy_id = p.strategy_id AND s.version = p.active_version
WHERE p.strategy_id = ?
"""

_GET_ACTIVE_SNAPSHOT_LEGACY_SQL = """
SELECT p.strategy_id AS ptr_strategy_id,
       p.active_version AS ptr_active_version,
       p.pointer_revision AS ptr_pointer_revision,
       '' AS ptr_updated_at,
       s.strategy_id,
       s.version,
       s.name,
       s.spec_json,
       s.spec_hash,
       s.parent_version,
       s.tags,
       s.created_at
FROM strategy_active_pointer p
INNER JOIN strategy_spec s
    ON s.strategy_id = p.strategy_id AND s.version = p.active_version
WHERE p.strategy_id = ?
"""

_INSERT_RECEIPT_SQL = """
INSERT INTO strategy_mutation_receipt (
    event_id, strategy_id, operation_id, request_hash, version,
    receipt_json, created_at
) VALUES (?, ?, ?, ?, ?, ?, ?)
"""

_GET_RECEIPT_SQL = """
SELECT event_id, strategy_id, operation_id, request_hash, version,
       receipt_json, created_at
FROM strategy_mutation_receipt
WHERE event_id = ?
"""

_GET_BY_VERSION_SQL = """
SELECT strategy_id, version, name, spec_json, spec_hash, parent_version,
       tags, created_at
FROM strategy_spec
WHERE strategy_id = ? AND version = ?
"""

_GET_LATEST_SQL = """
SELECT strategy_id, version, name, spec_json, spec_hash, parent_version,
       tags, created_at
FROM strategy_spec
WHERE strategy_id = ?
ORDER BY version DESC
LIMIT 1
"""

_LIST_ALL_LATEST_SQL = """
SELECT s.strategy_id, s.version, s.name, s.spec_json, s.spec_hash,
       s.parent_version, s.tags, s.created_at
FROM strategy_spec s
INNER JOIN (
    SELECT strategy_id, MAX(version) AS max_ver
    FROM strategy_spec
    GROUP BY strategy_id
) latest ON s.strategy_id = latest.strategy_id AND s.version = latest.max_ver
"""

_LIST_VERSIONS_SQL = """
SELECT strategy_id, version, name, spec_json, spec_hash, parent_version,
       tags, created_at
FROM strategy_spec
WHERE strategy_id = ?
ORDER BY version DESC
"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _table_columns(conn: sqlite3.Connection, table_name: str) -> set[str]:
    """Read-only inspection of SQLite table columns (empty if table absent)."""
    rows = conn.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {str(row["name"]) for row in rows}


def _is_missing_table_error(exc: sqlite3.OperationalError) -> bool:
    return "no such table" in str(exc).lower()


def _normalize_legacy_state(raw_state: str) -> StrategyCatalogState:
    if raw_state == "published":
        return "published"
    if raw_state in {"archived", "deprecated"}:
        return "archived"
    return "draft"


def _ensure_tables(conn: sqlite3.Connection) -> None:
    """Create catalog tables and idempotently upgrade pre-3C governance tables."""
    conn.executescript(_SCHEMA_SCRIPT)
    ptr_cols = _table_columns(conn, "strategy_active_pointer")
    if ptr_cols and ("updated_at" not in ptr_cols or "activation_event_id" in ptr_cols):
        conn.executescript(_MIGRATE_ACTIVE_POINTER_SCRIPT)
    if _table_columns(conn, "strategy_version_state"):
        conn.execute(_BACKFILL_LEGACY_VERSION_STATE_SQL)


def _row_to_record(row: sqlite3.Row) -> StrategySpecRecord:
    """Convert a sqlite3.Row-like object to StrategySpecRecord."""
    d: dict[str, Any] = dict(row)
    return StrategySpecRecord(
        strategy_id=str(d["strategy_id"]),
        name=str(d["name"]),
        spec_json=dict(orjson.loads(d["spec_json"])),
        spec_hash=str(d["spec_hash"]),
        version=int(d["version"]),
        parent_version=(
            None if d["parent_version"] is None else int(d["parent_version"])
        ),
        created_at=str(d["created_at"]),
        tags=tuple(orjson.loads(d["tags"])),
    )


def insert_spec_payload(conn: sqlite3.Connection, record: StrategySpecRecord) -> None:
    """INSERT one spec payload on the given connection without committing."""
    conn.execute(
        _INSERT_SQL,
        (
            record.strategy_id,
            record.version,
            record.name,
            orjson.dumps(record.spec_json).decode(),
            record.spec_hash,
            record.parent_version,
            orjson.dumps(record.tags).decode(),
            record.created_at,
        ),
    )


def get_spec_payload(
    conn: sqlite3.Connection,
    strategy_id: str,
    version: int,
) -> StrategySpecRecord | None:
    """Read one immutable payload on a caller-owned connection."""
    if not is_sqlite_int64(version):
        return None
    try:
        row = conn.execute(_GET_BY_VERSION_SQL, (strategy_id, version)).fetchone()
    except sqlite3.OperationalError as exc:
        if _is_missing_table_error(exc):
            return None
        raise
    return None if row is None else _row_to_record(row)


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------


class SQLiteStrategySpecWriter:
    """SQLite-backed writer implementing StrategySpecWriterProtocol."""

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool
        self._schema_ready = False

    def _prepare_schema(self, conn: sqlite3.Connection) -> None:
        if not self._schema_ready:
            _ensure_tables(conn)
            self._pool.commit()
            self._schema_ready = True

    @traced("store.spec_writer.init_schema")
    def init_schema(self) -> None:
        """Create strategy_spec and companion state tables (idempotent)."""
        conn = self._pool.get_connection()
        _ensure_tables(conn)
        self._pool.commit()
        self._schema_ready = True
        logger.debug(
            "strategy_spec schema initialized",
            event="spec_schema_init",
        )

    @traced("store.spec_writer.save")
    def save(
        self,
        record: StrategySpecRecord,
        *,
        state: StrategyCatalogState = "draft",
        receipt: StrategyMutationReceipt | None = None,
    ) -> None:
        """INSERT a StrategySpecRecord + state + optional receipt atomically."""
        conn = self._pool.get_connection()
        self._prepare_schema(conn)
        try:
            insert_spec_payload(conn, record)
            conn.execute(
                _UPSERT_STATE_SQL,
                (record.strategy_id, record.version, state),
            )
            if receipt is not None:
                conn.execute(
                    _INSERT_RECEIPT_SQL,
                    (
                        receipt.event_id,
                        receipt.strategy_id,
                        receipt.operation_id,
                        receipt.request_hash,
                        receipt.version,
                        orjson.dumps(receipt.receipt).decode(),
                        receipt.created_at,
                    ),
                )
            self._pool.commit()
        except Exception:
            conn.rollback()
            raise
        logger.debug(
            "strategy_spec saved",
            event="spec_save",
            strategy_id=record.strategy_id,
            version=record.version,
        )

    @traced("store.spec_writer.activate_version")
    def activate_version(
        self,
        strategy_id: str,
        version: int,
        *,
        updated_at: str = "",
    ) -> StrategyActivePointerRecord:
        """Atomically mark a spec version published and advance the active pointer."""
        conn = self._pool.get_connection()
        self._prepare_schema(conn)
        started_tx = False
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
            started_tx = True
        try:
            existing = get_spec_payload(conn, strategy_id, version)
            if existing is None:
                msg = f"Strategy version not found: {strategy_id} v{version}"
                raise LookupError(msg)
            current_state_row = conn.execute(
                _GET_STATE_SQL, (strategy_id, version)
            ).fetchone()
            if (
                current_state_row is not None
                and str(current_state_row["state"]) == "archived"
            ):
                msg = (
                    f"Cannot activate archived strategy version: "
                    f"{strategy_id} v{version}"
                )
                raise ValueError(msg)
            current_ptr = conn.execute(
                _GET_ACTIVE_POINTER_SQL, (strategy_id,)
            ).fetchone()
            if (
                current_ptr is not None
                and int(current_ptr["active_version"]) == version
                and current_state_row is not None
                and str(current_state_row["state"]) == "published"
            ):
                pointer = StrategyActivePointerRecord(
                    strategy_id=str(current_ptr["strategy_id"]),
                    active_version=int(current_ptr["active_version"]),
                    pointer_revision=int(current_ptr["pointer_revision"]),
                    updated_at=str(current_ptr["updated_at"]),
                )
                if started_tx:
                    conn.rollback()
                return pointer

            conn.execute(_UPSERT_STATE_SQL, (strategy_id, version, "published"))
            conn.execute(
                _UPSERT_ACTIVE_POINTER_SQL,
                (strategy_id, version, updated_at),
            )
            row = conn.execute(_GET_ACTIVE_POINTER_SQL, (strategy_id,)).fetchone()
            if row is None:
                msg = f"Failed to read active pointer after activation: {strategy_id}"
                raise RuntimeError(msg)
            pointer = StrategyActivePointerRecord(
                strategy_id=str(row["strategy_id"]),
                active_version=int(row["active_version"]),
                pointer_revision=int(row["pointer_revision"]),
                updated_at=str(row["updated_at"]),
            )
            if started_tx:
                self._pool.commit()
            return pointer
        except Exception:
            if started_tx:
                conn.rollback()
            raise


# ---------------------------------------------------------------------------
# Reader (strictly read-only — no DDL or commits)
# ---------------------------------------------------------------------------


class SQLiteStrategySpecReader:
    """Strictly read-only SQLite reader implementing StrategySpecReaderProtocol."""

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool

    @traced("store.spec_reader.get_spec")
    def get_spec(
        self, strategy_id: str, version: int | None = None
    ) -> StrategySpecRecord | None:
        """Get a strategy spec. version=None returns the latest version."""
        conn = self._pool.get_connection()
        if version is not None:
            return get_spec_payload(conn, strategy_id, version)
        try:
            row = conn.execute(_GET_LATEST_SQL, (strategy_id,)).fetchone()
        except sqlite3.OperationalError as exc:
            if _is_missing_table_error(exc):
                return None
            raise
        return None if row is None else _row_to_record(row)

    @traced("store.spec_reader.list_specs")
    def list_specs(self) -> list[StrategySpecRecord]:
        """List all strategy specs (latest version per strategy_id)."""
        conn = self._pool.get_connection()
        try:
            rows = conn.execute(_LIST_ALL_LATEST_SQL).fetchall()
        except sqlite3.OperationalError as exc:
            if _is_missing_table_error(exc):
                return []
            raise
        return [_row_to_record(row) for row in rows]

    @traced("store.spec_reader.list_versions")
    def list_versions(self, strategy_id: str) -> list[StrategySpecRecord]:
        """List all versions for a given strategy_id, ordered by version DESC."""
        conn = self._pool.get_connection()
        try:
            rows = conn.execute(_LIST_VERSIONS_SQL, (strategy_id,)).fetchall()
        except sqlite3.OperationalError as exc:
            if _is_missing_table_error(exc):
                return []
            raise
        return [_row_to_record(row) for row in rows]

    def get_version_state(self, strategy_id: str, version: int) -> str | None:
        """Return lightweight version state (draft/published/archived) or None."""
        if not is_sqlite_int64(version):
            return None
        conn = self._pool.get_connection()
        try:
            row = conn.execute(_GET_STATE_SQL, (strategy_id, version)).fetchone()
        except sqlite3.OperationalError as exc:
            if not _is_missing_table_error(exc):
                raise
            row = None
        if row is not None:
            return str(row["state"])
        if _table_columns(conn, "strategy_version_state"):
            legacy_row = conn.execute(
                _GET_LEGACY_STATE_SQL, (strategy_id, version)
            ).fetchone()
            if legacy_row is not None:
                return _normalize_legacy_state(str(legacy_row["state"]))
        if get_spec_payload(conn, strategy_id, version) is not None:
            return "draft"
        return None

    def get_active_pointer(
        self, strategy_id: str
    ) -> StrategyActivePointerRecord | None:
        """Return active pointer record for strategy_id, or None."""
        conn = self._pool.get_connection()
        cols = _table_columns(conn, "strategy_active_pointer")
        if not cols:
            return None
        query = (
            _GET_ACTIVE_POINTER_SQL
            if "updated_at" in cols
            else _GET_ACTIVE_POINTER_LEGACY_SQL
        )
        row = conn.execute(query, (strategy_id,)).fetchone()
        if row is None:
            return None
        return StrategyActivePointerRecord(
            strategy_id=str(row["strategy_id"]),
            active_version=int(row["active_version"]),
            pointer_revision=int(row["pointer_revision"]),
            updated_at=str(row["updated_at"]),
        )

    def get_active_snapshot(self, strategy_id: str) -> StrategyActiveSnapshot | None:
        """Read active pointer and matching spec payload in one atomic SQL join."""
        conn = self._pool.get_connection()
        ptr_cols = _table_columns(conn, "strategy_active_pointer")
        if not ptr_cols or not _table_columns(conn, "strategy_spec"):
            return None
        query = (
            _GET_ACTIVE_SNAPSHOT_SQL
            if "updated_at" in ptr_cols
            else _GET_ACTIVE_SNAPSHOT_LEGACY_SQL
        )
        row = conn.execute(query, (strategy_id,)).fetchone()
        if row is None:
            return None
        pointer = StrategyActivePointerRecord(
            strategy_id=str(row["ptr_strategy_id"]),
            active_version=int(row["ptr_active_version"]),
            pointer_revision=int(row["ptr_pointer_revision"]),
            updated_at=str(row["ptr_updated_at"]),
        )
        return StrategyActiveSnapshot(pointer=pointer, record=_row_to_record(row))

    def get_mutation_receipt(self, event_id: str) -> StrategyMutationReceipt | None:
        """Return stored mutation receipt by event_id; fail closed on corrupt JSON."""
        conn = self._pool.get_connection()
        try:
            row = conn.execute(_GET_RECEIPT_SQL, (event_id,)).fetchone()
        except sqlite3.OperationalError as exc:
            if _is_missing_table_error(exc):
                return None
            raise
        if row is None:
            return None
        try:
            parsed = orjson.loads(row["receipt_json"])
        except (orjson.JSONDecodeError, TypeError, ValueError) as exc:
            msg = f"Corrupt strategy mutation receipt JSON for event_id={event_id}"
            raise CorruptMutationReceiptError(msg) from exc
        if not isinstance(parsed, dict):
            msg = f"Strategy mutation receipt payload must be a JSON object: {event_id}"
            raise CorruptMutationReceiptError(msg)
        return StrategyMutationReceipt(
            event_id=str(row["event_id"]),
            strategy_id=str(row["strategy_id"]),
            operation_id=str(row["operation_id"]),
            request_hash=str(row["request_hash"]),
            version=int(row["version"]),
            receipt=cast("dict[str, object]", parsed),
            created_at=str(row["created_at"]),
        )
