"""
SQLite-backed StrategySpec Reader / Writer with lightweight 3-state catalog state.

Implements StrategySpecReaderProtocol and StrategySpecWriterProtocol using
SQLitePool for direct SQL access. Uses orjson for serializing spec_json
(dict) and tags (tuple[str, ...]) to JSON TEXT columns.

strategy_spec is append-only (duplicate (strategy_id, version) raises
IntegrityError). Lightweight catalog state (draft/published/archived) and
active_version pointers live in companion tables without multi-role governance.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Any, Literal, cast

import orjson
from ditto_platform.foundation import SQLitePool, logger, traced
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_strategy.models import StrategySpecRecord

__all__ = [
    "SQLiteStrategySpecReader",
    "SQLiteStrategySpecWriter",
    "StrategyActivePointerRecord",
    "StrategyMutationReceipt",
    "get_spec_payload",
    "insert_spec_payload",
]

type StrategyCatalogState = Literal["draft", "published", "archived"]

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


@dataclass(frozen=True, slots=True)
class StrategyActivePointerRecord:
    """Lightweight active pointer for one strategy_id."""

    strategy_id: str
    active_version: int
    pointer_revision: int
    updated_at: str = ""


@dataclass(frozen=True, slots=True)
class StrategyMutationReceipt:
    """Durable idempotency receipt bound to one strategy mutation."""

    event_id: str
    strategy_id: str
    operation_id: str
    request_hash: str
    version: int
    receipt: dict[str, object]
    created_at: str


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ensure_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA_SCRIPT)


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
    row = conn.execute(_GET_BY_VERSION_SQL, (strategy_id, version)).fetchone()
    return None if row is None else _row_to_record(row)


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------


class SQLiteStrategySpecWriter:
    """SQLite-backed writer implementing StrategySpecWriterProtocol."""

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool

    @traced("store.spec_writer.init_schema")
    def init_schema(self) -> None:
        """Create strategy_spec and companion state tables (idempotent)."""
        conn = self._pool.get_connection()
        _ensure_tables(conn)
        self._pool.commit()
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
        _ensure_tables(conn)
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
        """Mark an existing spec version published and point active pointer to it."""
        conn = self._pool.get_connection()
        _ensure_tables(conn)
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
            msg = f"Cannot activate archived strategy version: {strategy_id} v{version}"
            raise ValueError(msg)
        current_ptr = conn.execute(_GET_ACTIVE_POINTER_SQL, (strategy_id,)).fetchone()
        if (
            current_ptr is not None
            and int(current_ptr["active_version"]) == version
            and current_state_row is not None
            and str(current_state_row["state"]) == "published"
        ):
            return StrategyActivePointerRecord(
                strategy_id=str(current_ptr["strategy_id"]),
                active_version=int(current_ptr["active_version"]),
                pointer_revision=int(current_ptr["pointer_revision"]),
                updated_at=str(current_ptr["updated_at"]),
            )
        try:
            conn.execute(_UPSERT_STATE_SQL, (strategy_id, version, "published"))
            conn.execute(
                _UPSERT_ACTIVE_POINTER_SQL,
                (strategy_id, version, updated_at),
            )
            self._pool.commit()
        except Exception:
            conn.rollback()
            raise
        row = conn.execute(_GET_ACTIVE_POINTER_SQL, (strategy_id,)).fetchone()
        if row is None:
            msg = f"Failed to read active pointer after activation: {strategy_id}"
            raise RuntimeError(msg)
        return StrategyActivePointerRecord(
            strategy_id=str(row["strategy_id"]),
            active_version=int(row["active_version"]),
            pointer_revision=int(row["pointer_revision"]),
            updated_at=str(row["updated_at"]),
        )


# ---------------------------------------------------------------------------
# Reader
# ---------------------------------------------------------------------------


class SQLiteStrategySpecReader:
    """SQLite-backed reader implementing StrategySpecReaderProtocol."""

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool

    def _safe_tables(self, conn: sqlite3.Connection) -> None:
        _ensure_tables(conn)

    @traced("store.spec_reader.get_spec")
    def get_spec(
        self, strategy_id: str, version: int | None = None
    ) -> StrategySpecRecord | None:
        """Get a strategy spec. version=None returns the latest version."""
        conn = self._pool.get_connection()
        self._safe_tables(conn)
        if version is not None:
            return get_spec_payload(conn, strategy_id, version)
        row = conn.execute(_GET_LATEST_SQL, (strategy_id,)).fetchone()
        if row is None:
            return None
        return _row_to_record(row)

    @traced("store.spec_reader.list_specs")
    def list_specs(self) -> list[StrategySpecRecord]:
        """List all strategy specs (latest version per strategy_id)."""
        conn = self._pool.get_connection()
        self._safe_tables(conn)
        rows = conn.execute(_LIST_ALL_LATEST_SQL).fetchall()
        return [_row_to_record(row) for row in rows]

    @traced("store.spec_reader.list_versions")
    def list_versions(self, strategy_id: str) -> list[StrategySpecRecord]:
        """List all versions for a given strategy_id, ordered by version DESC."""
        conn = self._pool.get_connection()
        self._safe_tables(conn)
        rows = conn.execute(_LIST_VERSIONS_SQL, (strategy_id,)).fetchall()
        return [_row_to_record(row) for row in rows]

    def get_version_state(self, strategy_id: str, version: int) -> str | None:
        """Return lightweight version state (draft/published/archived) or None."""
        if not is_sqlite_int64(version):
            return None
        conn = self._pool.get_connection()
        self._safe_tables(conn)
        row = conn.execute(_GET_STATE_SQL, (strategy_id, version)).fetchone()
        if row is not None:
            return str(row["state"])
        if get_spec_payload(conn, strategy_id, version) is not None:
            return "draft"
        return None

    def get_active_pointer(
        self, strategy_id: str
    ) -> StrategyActivePointerRecord | None:
        """Return active pointer record for strategy_id, or None."""
        conn = self._pool.get_connection()
        self._safe_tables(conn)
        row = conn.execute(_GET_ACTIVE_POINTER_SQL, (strategy_id,)).fetchone()
        if row is None:
            return None
        return StrategyActivePointerRecord(
            strategy_id=str(row["strategy_id"]),
            active_version=int(row["active_version"]),
            pointer_revision=int(row["pointer_revision"]),
            updated_at=str(row["updated_at"]),
        )

    def get_mutation_receipt(self, event_id: str) -> StrategyMutationReceipt | None:
        """Return one stored mutation idempotency receipt by event_id, or None."""
        conn = self._pool.get_connection()
        self._safe_tables(conn)
        row = conn.execute(_GET_RECEIPT_SQL, (event_id,)).fetchone()
        if row is None:
            return None
        parsed = orjson.loads(row["receipt_json"])
        if not isinstance(parsed, dict):
            return None
        return StrategyMutationReceipt(
            event_id=str(row["event_id"]),
            strategy_id=str(row["strategy_id"]),
            operation_id=str(row["operation_id"]),
            request_hash=str(row["request_hash"]),
            version=int(row["version"]),
            receipt=cast("dict[str, object]", parsed),
            created_at=str(row["created_at"]),
        )
