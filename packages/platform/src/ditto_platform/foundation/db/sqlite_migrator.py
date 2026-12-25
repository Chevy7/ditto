"""Zero-dependency sequential SQLite migrator backed by ``PRAGMA user_version``."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ditto_platform.exceptions import PlatformError
from ditto_platform.foundation.observability import logger

__all__ = [
    "SQLiteMigration",
    "SQLiteMigrationError",
    "SQLiteMigrationResult",
    "UnsupportedHistoricalSchemaVersionError",
    "read_sqlite_user_version",
    "run_sqlite_migrations",
    "split_sql_statements",
    "validate_sqlite_schema_version_for_open",
    "validate_sqlite_version_bounds",
    "verify_sqlite_schema_version",
]

_NON_TX_PRAGMA = re.compile(
    r"^\s*PRAGMA\s+(?:foreign_keys|journal_mode|synchronous)\b",
    re.IGNORECASE,
)


class SQLiteMigrationError(PlatformError):
    """Raised when sequential SQLite schema migration fails or is unsafe."""


class UnsupportedHistoricalSchemaVersionError(SQLiteMigrationError):
    """Raised when a SQLite DB is at a retired pre-baseline ``PRAGMA user_version``."""

    def __init__(
        self,
        *,
        current_version: int,
        required_version: int,
    ) -> None:
        self.current_version = current_version
        self.required_version = required_version
        msg = (
            f"Unsupported historical SQLite PRAGMA user_version ({current_version}); "
            f"required baseline version is v{required_version} "
            "(only fresh v0 or active baseline/supported versions may open)"
        )
        super().__init__(
            msg,
            code="UNSUPPORTED_HISTORICAL_SCHEMA_VERSION",
            details={
                "current_version": current_version,
                "required_version": required_version,
            },
        )


@dataclass(frozen=True, slots=True)
class SQLiteMigration:
    """
    One numbered, transactional SQLite schema migration step.

    Set ``disable_foreign_keys=True`` for v2+ table-rebuild migrations that drop
    or rename a referenced table. SQLite ignores ``PRAGMA foreign_keys`` inside
    an active transaction, so ``run_sqlite_migrations`` toggles it outside
    ``BEGIN IMMEDIATE``, runs ``PRAGMA foreign_key_check`` before ``COMMIT``,
    and unconditionally restores ``PRAGMA foreign_keys = ON`` in ``finally``.
    """

    version: int
    name: str
    sql: str | None = None
    apply: Callable[[sqlite3.Connection], None] | None = None
    disable_foreign_keys: bool = False

    def __post_init__(self) -> None:
        """Validate migration version, name, and single execution body."""
        if self.version < 1:
            msg = f"SQLite migration version must be >= 1, got {self.version}"
            raise ValueError(msg)
        if not self.name.strip():
            msg = "SQLite migration name must be non-empty"
            raise ValueError(msg)
        if (self.sql is None) == (self.apply is None):
            msg = f"Migration v{self.version} must specify exactly one of sql or apply"
            raise ValueError(msg)


@dataclass(frozen=True, slots=True)
class SQLiteMigrationResult:
    """Immutable receipt returned after verifying or applying SQLite migrations."""

    previous_version: int
    current_version: int
    applied_versions: tuple[int, ...]
    integrity_ok: bool


def read_sqlite_user_version(target: sqlite3.Connection | Path) -> int:
    """Read ``PRAGMA user_version`` from an open connection or database file."""
    if isinstance(target, sqlite3.Connection):
        row = target.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row is not None else 0
    uri = f"{target.expanduser().resolve(strict=True).as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    try:
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row is not None else 0
    finally:
        conn.close()


def _strip_leading_ws_and_comments(text: str) -> str:
    idx = 0
    length = len(text)
    while idx < length:
        ch = text[idx]
        if ch.isspace():
            idx += 1
            continue
        if ch == "-" and text[idx : idx + 2] == "--":
            nl = text.find("\n", idx)
            idx = length if nl == -1 else nl + 1
            continue
        if ch == "/" and text[idx : idx + 2] == "/*":
            end = text.find("*/", idx + 2)
            idx = length if end == -1 else end + 2
            continue
        break
    return text[idx:]


def _scan_quoted(script: str, idx: int, quote: str) -> int:
    length = len(script)
    idx += 1
    while idx < length:
        if script[idx] == quote:
            if idx + 1 < length and script[idx + 1] == quote:
                idx += 2
                continue
            return idx + 1
        idx += 1
    return length


def _scan_comment(script: str, idx: int) -> int | None:
    pair = script[idx : idx + 2]
    if pair == "--":
        nl = script.find("\n", idx + 2)
        return len(script) if nl == -1 else nl + 1
    if pair == "/*":
        end = script.find("*/", idx + 2)
        return len(script) if end == -1 else end + 2
    return None


def _flush_statement(buf: list[str], statements: list[str], *, force: bool) -> None:
    candidate = _strip_leading_ws_and_comments("".join(buf)).strip()
    if not candidate:
        if force:
            buf.clear()
        return
    if not force and not sqlite3.complete_statement(candidate):
        return
    if not _NON_TX_PRAGMA.match(candidate):
        statements.append(candidate)
    buf.clear()


def split_sql_statements(script: str) -> tuple[str, ...]:
    """
    Split a multi-statement SQLite script into transactional statements.

    Connection-level PRAGMAs (``foreign_keys``, ``journal_mode``,
    ``synchronous``) are stripped because SQLite treats them as silent no-ops
    or errors inside ``BEGIN IMMEDIATE``. Migrations that need foreign keys
    disabled for table rebuilds must set ``SQLiteMigration(disable_foreign_keys=True)``.
    """
    statements: list[str] = []
    buf: list[str] = []
    idx = 0
    length = len(script)

    while idx < length:
        comment_end = _scan_comment(script, idx)
        if comment_end is not None:
            buf.append(script[idx:comment_end])
            idx = comment_end
            continue

        ch = script[idx]
        if ch in {"'", '"', "`"}:
            quote_end = _scan_quoted(script, idx, ch)
            buf.append(script[idx:quote_end])
            idx = quote_end
            continue

        buf.append(ch)
        if ch == ";":
            _flush_statement(buf, statements, force=False)
        idx += 1

    _flush_statement(buf, statements, force=True)
    return tuple(statements)


def _validate_migration_sequence(
    migrations: Sequence[SQLiteMigration],
) -> tuple[SQLiteMigration, ...]:
    if not migrations:
        raise SQLiteMigrationError("SQLite migration list must not be empty")
    ordered = tuple(migrations)
    baseline_version = ordered[0].version
    expected = tuple(range(baseline_version, baseline_version + len(ordered)))
    actual = tuple(item.version for item in ordered)
    if actual != expected:
        msg = (
            f"SQLite migrations must be strictly contiguous starting at "
            f"v{baseline_version}: expected {expected}, got {actual}"
        )
        raise SQLiteMigrationError(msg)
    return ordered


def _verify_quick_check(conn: sqlite3.Connection) -> bool:
    rows = conn.execute("PRAGMA quick_check").fetchall()
    return [str(row[0]) for row in rows] == ["ok"]


def _execute_migration_body(
    conn: sqlite3.Connection,
    migration: SQLiteMigration,
) -> None:
    if migration.sql is not None:
        for statement in split_sql_statements(migration.sql):
            conn.execute(statement)
    elif migration.apply is not None:
        migration.apply(conn)
    if migration.disable_foreign_keys:
        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_violations:
            msg = (
                f"SQLite migration v{migration.version} ({migration.name}) "
                f"failed PRAGMA foreign_key_check ({len(fk_violations)} "
                "violation(s)) and rolled back"
            )
            raise SQLiteMigrationError(msg)


def _check_schema_version_bounds(
    current_version: int,
    *,
    baseline_version: int,
    target_version: int,
) -> None:
    if current_version > target_version:
        msg = (
            f"Database PRAGMA user_version ({current_version}) is newer than "
            f"supported schema version ({target_version}); refusing to start"
        )
        raise SQLiteMigrationError(msg)
    if current_version < 0 or (0 < current_version < baseline_version):
        raise UnsupportedHistoricalSchemaVersionError(
            current_version=current_version,
            required_version=baseline_version,
        )


def _check_unversioned_db_is_empty(
    conn: sqlite3.Connection,
    *,
    baseline_version: int,
    allowed_tables: frozenset[str] = frozenset(),
) -> None:
    if baseline_version <= 1:
        return
    existing = [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "ORDER BY name"
        ).fetchall()
        if str(row[0]) not in allowed_tables
    ]
    if existing:
        sample = ", ".join(existing[:5])
        msg = (
            f"Refusing to apply baseline v{baseline_version} onto non-empty "
            f"unversioned database (user_version=0 with {len(existing)} "
            f"existing table(s): {sample})"
        )
        raise SQLiteMigrationError(msg)


def _check_snapshot_version_bounds(
    conn: sqlite3.Connection,
    *,
    baseline_version: int,
    target_version: int,
    mode: Literal["read_only", "migrator_open", "writer_no_migrate"],
    allowed_v0_tables: frozenset[str],
) -> int:
    current_version = read_sqlite_user_version(conn)
    _check_schema_version_bounds(
        current_version,
        baseline_version=baseline_version,
        target_version=target_version,
    )
    if mode == "read_only":
        if current_version == 0:
            msg = (
                "Database PRAGMA user_version (0) is uninitialized; "
                f"required v{target_version} for read-only access"
            )
            raise SQLiteMigrationError(msg)
        if current_version < target_version:
            msg = (
                f"Database PRAGMA user_version ({current_version}) requires "
                f"upgrade to v{target_version} and cannot open read-only"
            )
            raise SQLiteMigrationError(msg)
        return current_version
    if mode == "writer_no_migrate" and 0 < current_version < target_version:
        msg = (
            f"Database PRAGMA user_version ({current_version}) requires "
            f"upgrade to v{target_version} before opening"
        )
        raise SQLiteMigrationError(msg)
    if current_version == 0 and baseline_version > 1:
        _check_unversioned_db_is_empty(
            conn,
            baseline_version=baseline_version,
            allowed_tables=allowed_v0_tables,
        )
    return current_version


def validate_sqlite_version_bounds(
    target: sqlite3.Connection | Path,
    *,
    baseline_version: int,
    target_version: int,
    mode: Literal["read_only", "migrator_open", "writer_no_migrate"] = "migrator_open",
    allowed_v0_tables: frozenset[str] = frozenset(),
) -> int:
    """Validate ``PRAGMA user_version`` and ``v0`` emptiness in one read snapshot."""
    if isinstance(target, sqlite3.Connection):
        if target.in_transaction:
            return _check_snapshot_version_bounds(
                target,
                baseline_version=baseline_version,
                target_version=target_version,
                mode=mode,
                allowed_v0_tables=allowed_v0_tables,
            )
        prior_iso = target.isolation_level
        try:
            target.isolation_level = None
            target.execute("BEGIN DEFERRED")
            try:
                return _check_snapshot_version_bounds(
                    target,
                    baseline_version=baseline_version,
                    target_version=target_version,
                    mode=mode,
                    allowed_v0_tables=allowed_v0_tables,
                )
            finally:
                if target.in_transaction:
                    target.execute("ROLLBACK")
        finally:
            target.isolation_level = prior_iso

    uri = f"{target.expanduser().resolve(strict=True).as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0, isolation_level=None)
    try:
        conn.execute("BEGIN DEFERRED")
        try:
            return _check_snapshot_version_bounds(
                conn,
                baseline_version=baseline_version,
                target_version=target_version,
                mode=mode,
                allowed_v0_tables=allowed_v0_tables,
            )
        finally:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
    finally:
        conn.close()


def verify_sqlite_schema_version(
    target: sqlite3.Connection | Path,
    migrations: Sequence[SQLiteMigration],
) -> int:
    """Fail-closed ``PRAGMA user_version`` check for read-only database opens."""
    ordered = _validate_migration_sequence(migrations)
    return validate_sqlite_version_bounds(
        target,
        baseline_version=ordered[0].version,
        target_version=ordered[-1].version,
        mode="read_only",
    )


def validate_sqlite_schema_version_for_open(
    target: sqlite3.Connection | Path,
    migrations: Sequence[SQLiteMigration],
) -> int:
    """Read-only pre-open version bound check before opening a DB read-write."""
    ordered = _validate_migration_sequence(migrations)
    return validate_sqlite_version_bounds(
        target,
        baseline_version=ordered[0].version,
        target_version=ordered[-1].version,
        mode="migrator_open",
    )


def _apply_one_migration(
    conn: sqlite3.Connection,
    migration: SQLiteMigration,
    *,
    baseline_version: int,
    target_version: int,
) -> bool:
    """Apply one migration inside ``BEGIN IMMEDIATE``, re-checking ``user_version``."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        current_version = read_sqlite_user_version(conn)
        _check_schema_version_bounds(
            current_version,
            baseline_version=baseline_version,
            target_version=target_version,
        )
        if current_version == 0:
            _check_unversioned_db_is_empty(conn, baseline_version=baseline_version)
        if current_version >= migration.version:
            conn.execute("COMMIT")
            return False

        logger.info(
            "Applying SQLite schema migration",
            event="sqlite_migration_start",
            version=migration.version,
            name=migration.name,
        )
        _execute_migration_body(conn, migration)
        conn.execute(f"PRAGMA user_version = {migration.version}")
        conn.execute("COMMIT")
    except SQLiteMigrationError:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    except Exception as exc:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        logger.error(
            "SQLite schema migration failed and rolled back",
            event="sqlite_migration_failed",
            version=migration.version,
            name=migration.name,
            error=str(exc),
        )
        msg = (
            f"SQLite migration v{migration.version} ({migration.name}) "
            f"failed and rolled back: {exc}"
        )
        raise SQLiteMigrationError(msg) from exc

    logger.info(
        "Applied SQLite schema migration",
        event="sqlite_migration_complete",
        version=migration.version,
        name=migration.name,
    )
    return True


def run_sqlite_migrations(
    conn: sqlite3.Connection,
    migrations: Sequence[SQLiteMigration],
    *,
    verify_integrity: bool = True,
    fresh_baseline_migration: SQLiteMigration | None = None,
) -> SQLiteMigrationResult:
    """Apply pending numbered SQLite migrations transactionally via ``user_version``."""
    ordered = _validate_migration_sequence(migrations)
    baseline_version = ordered[0].version
    target_version = ordered[-1].version
    if (
        fresh_baseline_migration is not None
        and fresh_baseline_migration.version != target_version
    ):
        msg = (
            f"fresh_baseline_migration version ({fresh_baseline_migration.version}) "
            f"must match target_version ({target_version})"
        )
        raise SQLiteMigrationError(msg)
    previous_version = read_sqlite_user_version(conn)

    _check_schema_version_bounds(
        previous_version,
        baseline_version=baseline_version,
        target_version=target_version,
    )

    if previous_version == target_version:
        return SQLiteMigrationResult(
            previous_version=previous_version,
            current_version=previous_version,
            applied_versions=(),
            integrity_ok=True,
        )

    if conn.in_transaction:
        raise SQLiteMigrationError(
            "Cannot apply SQLite migrations while a transaction is already active"
        )

    if previous_version == 0 and fresh_baseline_migration is not None:
        pending = [fresh_baseline_migration]
    else:
        pending = [item for item in ordered if item.version > previous_version]
    applied: list[int] = []
    prior_isolation = conn.isolation_level
    try:
        conn.isolation_level = None
        for migration in pending:
            conn.execute(
                "PRAGMA foreign_keys = OFF"
                if migration.disable_foreign_keys
                else "PRAGMA foreign_keys = ON"
            )
            if _apply_one_migration(
                conn,
                migration,
                baseline_version=baseline_version,
                target_version=target_version,
            ):
                applied.append(migration.version)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.isolation_level = prior_isolation

    integrity_ok = _verify_quick_check(conn) if verify_integrity else True
    if not integrity_ok:
        raise SQLiteMigrationError(
            "Post-migration SQLite PRAGMA quick_check failed; refusing to start"
        )

    return SQLiteMigrationResult(
        previous_version=previous_version,
        current_version=read_sqlite_user_version(conn),
        applied_versions=tuple(applied),
        integrity_ok=integrity_ok,
    )
