"""Lightweight read-only probe handle and connection helper for SQLite files."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from ditto_platform.foundation.db.sqlite_migrator import read_sqlite_user_version

__all__ = [
    "DEFAULT_STATE_SQLITE_BUDGET_BYTES",
    "VALID_SYNCHRONOUS_MODES",
    "SQLiteDbHandle",
    "SQLiteSizeBudgetStatus",
    "SQLiteSynchronousMode",
    "open_sqlite_path",
    "sqlite_sidecar_bytes",
]

type SQLiteSynchronousMode = Literal["NORMAL", "FULL"]
VALID_SYNCHRONOUS_MODES: Final[frozenset[str]] = frozenset({"NORMAL", "FULL"})
DEFAULT_STATE_SQLITE_BUDGET_BYTES: Final[int] = 50 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class SQLiteSizeBudgetStatus:
    """Result of checking a SQLite database (+ WAL/SHM sidecars) size budget."""

    total_bytes: int
    budget_bytes: int
    within_budget: bool


@contextmanager
def open_sqlite_path(
    db_path: Path,
    *,
    readonly: bool = False,
    synchronous: SQLiteSynchronousMode = "NORMAL",
) -> Generator[sqlite3.Connection]:
    """Open one SQLite database path with standard busy_timeout, FK & sync pragmas."""
    if synchronous not in VALID_SYNCHRONOUS_MODES:
        msg = f"Invalid SQLite synchronous mode: {synchronous!r}"
        raise ValueError(msg)
    if readonly:
        uri = f"{db_path.expanduser().resolve(strict=False).as_uri()}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    else:
        conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout = 15000")
        if readonly:
            conn.execute("PRAGMA query_only = ON")
        else:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(f"PRAGMA synchronous = {synchronous}")
        yield conn
    finally:
        conn.close()


def sqlite_sidecar_bytes(db_path: Path) -> int:
    """Sum byte size of a SQLite database file and its ``-wal``/``-shm`` sidecars."""
    total = 0
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{db_path}{suffix}")
        if candidate.exists():
            total += candidate.stat().st_size
    return total


class SQLiteDbHandle:
    """Lightweight read-only probe handle for one ADR 0024 SQLite database."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path.expanduser()

    @property
    def db_path(self) -> Path:
        """Return filesystem path of this SQLite database."""
        return self._db_path

    def ping(self) -> bool:
        """Return whether the database is reachable and responds to ``SELECT 1``."""
        try:
            with open_sqlite_path(self._db_path, readonly=True) as conn:
                conn.execute("SELECT 1")
            return True
        except (OSError, sqlite3.Error):
            return False

    def user_version(self) -> int:
        """Return active ``PRAGMA user_version``."""
        with open_sqlite_path(self._db_path, readonly=True) as conn:
            return read_sqlite_user_version(conn)

    def journal_mode(self) -> str:
        """Return active SQLite journal mode."""
        with open_sqlite_path(self._db_path, readonly=True) as conn:
            row = conn.execute("PRAGMA journal_mode").fetchone()
            return str(row[0]) if row is not None else ""

    def table_names(self) -> frozenset[str]:
        """Return user table names present in this SQLite database."""
        with open_sqlite_path(self._db_path, readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name NOT LIKE 'sqlite_%'
                """
            ).fetchall()
            return frozenset(str(row["name"]) for row in rows)

    def integrity_check(self) -> str:
        """Execute read-only SQLite ``PRAGMA integrity_check``."""
        with open_sqlite_path(self._db_path, readonly=True) as conn:
            rows = conn.execute("PRAGMA integrity_check").fetchall()
            messages = [str(row[0]) for row in rows]
            return "ok" if messages == ["ok"] else "; ".join(messages)

    def check_size_budget(
        self,
        *,
        budget_bytes: int = DEFAULT_STATE_SQLITE_BUDGET_BYTES,
    ) -> SQLiteSizeBudgetStatus:
        """Verify this SQLite file + WAL/SHM sidecars stay under ``budget_bytes``."""
        total = sqlite_sidecar_bytes(self._db_path)
        return SQLiteSizeBudgetStatus(
            total_bytes=total,
            budget_bytes=budget_bytes,
            within_budget=total < budget_bytes,
        )
