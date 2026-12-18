"""
Archive-then-strip compaction of named tables from a SQLite database.

A two-phase reversible way to shrink a database whose retired tables nobody
reads any more:

1. ``inventory_tables`` is read-only. It reports the row counts and on-disk size
   of the given tables that exist, plus the retained tables, triggers and views
   that reference them and would dangle once they are gone.
2. ``compact_tables`` first takes a verified online-backup archive of the whole
   database and writes its SHA-256 sidecar. It then holds an exclusive lock,
   proves the archive's row counts match the live database, drops the tables in
   one transaction, and runs ``VACUUM`` plus ``PRAGMA integrity_check``.

A rerun after a failed ``VACUUM`` finishes the vacuum instead of reporting that
there is nothing to do. Tables the caller does not name are never touched.
"""

from __future__ import annotations

import re
import shutil
import sqlite3
from collections.abc import Generator, Sequence
from contextlib import ExitStack, closing, contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from ditto_platform.foundation.observability import logger
from ditto_platform.foundation.storage.sqlite_backup import (
    SQLiteBackupError,
    SQLiteDatabaseReport,
    _integrity_and_row_counts,
    _read_only_connection,
    _remove_database_artifacts,
    _validated_source,
    backup_database,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationRestoreLockError,
    _acquire_nonblocking_exclusive_lock,
    server_runtime_lock_path,
)

__all__ = [
    "SqliteTableCompactionError",
    "SqliteTableCompactionLockError",
    "SqliteTableCompactionReport",
    "TableInventory",
    "compact_tables",
    "inventory_tables",
]


class SqliteTableCompactionError(RuntimeError):
    """Raised when a database cannot be compacted safely."""


class SqliteTableCompactionLockError(SqliteTableCompactionError):
    """Raised while the Ditto server or another connection still holds the database."""


@dataclass(frozen=True, slots=True)
class TableInventory:
    """One table to strip as found in the database."""

    name: str
    row_count: int
    size_bytes: int


@dataclass(frozen=True, slots=True)
class SqliteTableCompactionReport:
    """Inventory and outcome of one compaction run."""

    mode: Literal["dry_run", "nothing_to_compact", "vacuumed", "compacted"]
    database: str
    database_size_bytes: int
    table_count: int
    tables: tuple[TableInventory, ...]
    # ``None`` when the SQLite build has no ``dbstat`` to measure with.
    reclaimable_bytes: int | None
    # ``(retained, stripped)`` pairs; non-empty blocks compaction.
    dangling_references: tuple[tuple[str, str], ...]
    archive_path: str | None = None
    archive_sha256: str | None = None
    dropped_tables: tuple[str, ...] = ()
    database_size_bytes_after: int | None = None
    integrity_check: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize the report into a JSON-compatible dictionary."""
        return asdict(self)


def inventory_tables(
    database: Path, tables: Sequence[str]
) -> SqliteTableCompactionReport:
    """Read-only inventory of the given ``tables`` present in ``database``."""
    path = _validated_source(database)
    with closing(_read_only_connection(path)) as connection:
        return _inventory(connection, path, tables)


def compact_tables(
    database: Path,
    tables: Sequence[str],
    *,
    archive_dir: Path,
    state_root: Path,
) -> SqliteTableCompactionReport:
    """
    Archive ``database``, strip ``tables`` from it and ``VACUUM``.

    Fails closed while the Ditto server holds its runtime lock under
    ``state_root`` or any other connection keeps the database open.
    """
    path = _validated_source(database)
    names = tuple(dict.fromkeys(tables))
    resolved_archive_dir = archive_dir.expanduser().resolve(strict=False)
    with _server_stopped(state_root):
        with closing(_read_only_connection(path)) as connection:
            inventory = _inventory(connection, path, names)
        if inventory.dangling_references:
            raise SqliteTableCompactionError(
                "retained tables, triggers or views reference tables to strip: "
                + ", ".join(
                    f"{kept}->{gone}" for kept, gone in inventory.dangling_references
                )
            )
        dropping = tuple(item.name for item in inventory.tables)
        if not dropping:
            return _finish_vacuum(path, inventory)

        # The archive is a full copy; VACUUM then needs room for what is left.
        family_bytes = _database_family_bytes(path)
        reclaimable = inventory.reclaimable_bytes
        vacuum_bytes = (
            family_bytes - reclaimable if reclaimable is not None else family_bytes
        )
        resolved_archive_dir.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(resolved_archive_dir).free < family_bytes + max(
            vacuum_bytes, 0
        ):
            raise SqliteTableCompactionError(
                "insufficient free space for the archive and the VACUUM: "
                f"{family_bytes + max(vacuum_bytes, 0)} bytes needed, {path}"
            )
        archive, archived = _archive(path, resolved_archive_dir)
        archive.with_name(f"{archive.name}.sha256").write_text(
            f"{archived.sha256.removeprefix('sha256:')}  {archive.name}\n",
            encoding="utf-8",
        )

        try:
            connection = _acquire_exclusive(path)
        except SqliteTableCompactionError:
            _discard_archive(archive)
            raise
        try:
            integrity, live_counts = _integrity_and_row_counts(connection)
            if integrity != "ok" or live_counts != archived.table_row_counts:
                _discard_archive(archive)
                raise SqliteTableCompactionError(
                    "integrity check failed; archive discarded"
                    if integrity != "ok"
                    else "database changed while it was archived; "
                    "archive discarded, rerun the command"
                )
            try:
                connection.execute("BEGIN IMMEDIATE")
                for name in dropping:
                    connection.execute(f'DROP TABLE "{name}"')
                connection.execute("COMMIT")
            except sqlite3.Error as exc:
                with suppress(sqlite3.Error):
                    connection.execute("ROLLBACK")
                _discard_archive(archive)
                raise SqliteTableCompactionError(
                    f"dropping tables failed, database unchanged: {exc}"
                ) from exc
            _vacuum(
                connection,
                note=(
                    "the tables are stripped and the archive is "
                    f"{archive}; rerun the command to finish"
                ),
            )
            integrity_after, after_counts = _integrity_and_row_counts(connection)
            survivors = {
                name: count
                for name, count in live_counts.items()
                if name not in dropping
            }
            if integrity_after != "ok" or after_counts != survivors:
                raise SqliteTableCompactionError(
                    f"post-compaction verification failed; the archive is {archive}"
                )
        finally:
            connection.close()

    logger.info(
        "SQLite table compaction completed",
        event="sqlite_table_compaction_completed",
        database=str(path),
        dropped=list(dropping),
        archive=str(archive),
    )
    return replace(
        inventory,
        mode="compacted",
        archive_path=str(archive),
        archive_sha256=archived.sha256,
        dropped_tables=dropping,
        database_size_bytes_after=path.stat().st_size,
        integrity_check=integrity_after,
    )


def _inventory(
    connection: sqlite3.Connection, path: Path, tables: Sequence[str]
) -> SqliteTableCompactionReport:
    present = set(_table_names(connection))
    sizes = _table_bytes(connection)
    found = tuple(
        TableInventory(
            name=name,
            # Identifier supplied by the caller's own table list, never user input.
            row_count=int(
                connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]  # noqa: S608
            ),
            size_bytes=sizes.get(name, 0),
        )
        for name in tables
        if name in present
    )
    return SqliteTableCompactionReport(
        mode="dry_run",
        database=str(path),
        database_size_bytes=path.stat().st_size,
        table_count=len(present),
        tables=found,
        reclaimable_bytes=(sum(item.size_bytes for item in found) if sizes else None),
        dangling_references=_retained_references(
            connection, {item.name for item in found}
        ),
    )


def _table_names(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")
    return [str(row[0]) for row in rows]


def _table_bytes(connection: sqlite3.Connection) -> dict[str, int]:
    """Bytes per table including its indexes, or ``{}`` without ``dbstat``."""
    try:
        rows = connection.execute(
            """
            SELECT COALESCE(s.tbl_name, d.name) AS owner, SUM(d.pgsize)
            FROM dbstat AS d
            LEFT JOIN sqlite_schema AS s ON s.name = d.name
            GROUP BY owner
            """
        ).fetchall()
    except sqlite3.OperationalError as exc:
        if "dbstat" not in str(exc):
            raise
        return {}
    return {str(owner): int(total) for owner, total in rows if owner is not None}


def _retained_references(
    connection: sqlite3.Connection, dropping: set[str]
) -> tuple[tuple[str, str], ...]:
    """``(retained, stripped)`` pairs that would dangle once ``dropping`` is gone."""
    blocked: list[tuple[str, str]] = []
    for table in _table_names(connection):
        if table in dropping or table.startswith("sqlite_"):
            continue
        for foreign_key in connection.execute(
            f'PRAGMA foreign_key_list("{table.replace('"', '""')}")'
        ):
            if str(foreign_key[2]) in dropping:
                blocked.append((table, str(foreign_key[2])))
    # A trigger or view outlives the table it reads and only fails when used.
    # Triggers attached to a stripped table go with it; SQLite drops them.
    for kind, name, owner, sql in connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema "
        "WHERE type IN ('trigger', 'view')"
    ):
        if owner in dropping:
            continue
        for gone in dropping:
            if re.search(rf"(?<!\w){re.escape(gone)}(?!\w)", sql or "", re.IGNORECASE):
                blocked.append((f"{kind} {name}", gone))
    return tuple(sorted(blocked))


def _finish_vacuum(
    path: Path, inventory: SqliteTableCompactionReport
) -> SqliteTableCompactionReport:
    """Vacuum free pages left by an earlier run whose ``VACUUM`` failed."""
    with closing(_read_only_connection(path)) as connection:
        free_pages = int(connection.execute("PRAGMA freelist_count").fetchone()[0])
    if free_pages == 0:
        return replace(inventory, mode="nothing_to_compact")
    connection = _acquire_exclusive(path)
    try:
        _vacuum(connection, note="the tables are already stripped")
        integrity, _ = _integrity_and_row_counts(connection)
        if integrity != "ok":
            raise SqliteTableCompactionError(
                f"integrity check failed after VACUUM: {path}"
            )
    finally:
        connection.close()
    return replace(
        inventory,
        mode="vacuumed",
        database_size_bytes_after=path.stat().st_size,
        integrity_check=integrity,
    )


def _vacuum(connection: sqlite3.Connection, *, note: str) -> None:
    try:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        connection.execute("VACUUM")
    except sqlite3.Error as exc:
        raise SqliteTableCompactionError(f"VACUUM failed, {note}: {exc}") from exc


def _database_family_bytes(path: Path) -> int:
    return sum(
        candidate.stat().st_size
        for candidate in (
            path,
            path.with_name(f"{path.name}-wal"),
            path.with_name(f"{path.name}-shm"),
        )
        if candidate.is_file()
    )


def _archive(path: Path, archive_dir: Path) -> tuple[Path, SQLiteDatabaseReport]:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    archive = archive_dir / f"{path.stem}-{stamp}.pre-compaction.sqlite"
    try:
        return archive, backup_database(path, archive)
    except SQLiteBackupError as exc:
        raise SqliteTableCompactionError(f"archive failed for {path}: {exc}") from exc


def _discard_archive(archive: Path) -> None:
    _remove_database_artifacts(archive)
    archive.with_name(f"{archive.name}.sha256").unlink(missing_ok=True)


@contextmanager
def _server_stopped(state_root: Path) -> Generator[None]:
    """Hold the runtime lock exclusively so no server starts mid-compaction."""
    lock_path = server_runtime_lock_path(state_root)
    with ExitStack() as stack:
        try:
            _acquire_nonblocking_exclusive_lock(
                stack, lock_path, error_message="server runtime lock is held"
            )
        except WorkstationRestoreLockError as exc:
            raise SqliteTableCompactionLockError(
                f"Ditto server is running; stop it before compacting ({lock_path})"
            ) from exc
        yield


def _acquire_exclusive(path: Path) -> sqlite3.Connection:
    """Open ``path`` holding an exclusive SQLite lock until the connection closes."""
    connection = sqlite3.connect(str(path), timeout=0.0, isolation_level=None)
    try:
        connection.execute("PRAGMA busy_timeout = 0")
        connection.execute("PRAGMA locking_mode = EXCLUSIVE")
        connection.execute("BEGIN EXCLUSIVE")
        connection.execute("COMMIT")
    except sqlite3.OperationalError as exc:
        connection.close()
        raise SqliteTableCompactionLockError(
            f"another connection holds the database; stop it before compacting ({path})"
        ) from exc
    except sqlite3.Error as exc:
        connection.close()
        raise SqliteTableCompactionError(
            f"cannot open {path} for compaction: {exc}"
        ) from exc
    return connection
