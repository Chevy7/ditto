"""
Archive-then-strip compaction of retired v1 tables from a legacy ``metadata.sqlite``.

Workstations upgraded from before ADR 0021 still carry the v1 market and
fundamental series in ``metadata.sqlite``. Nothing reads or writes those tables
any more (the lake reads Parquet), yet the nightly ``core`` hot backup has to
carry them and trips its free-space breaker. Two-phase reversible model:

1. ``inventory_legacy_metadata`` is read-only: it lists the whitelisted tables
   that are present with row counts and on-disk size.
2. ``compact_legacy_metadata`` first takes a verified online-backup archive
   (SHA-256 sidecar), proves under an exclusive lock that the archive is an
   exact copy of the database it is about to change, drops the tables in one
   transaction, then runs ``VACUUM`` and ``PRAGMA integrity_check``.

Tables outside ``RETIRED_V1_TABLES`` are never touched.
"""

from __future__ import annotations

import fcntl
import shutil
import sqlite3
from collections.abc import Generator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from ditto_platform.foundation.observability import logger
from ditto_platform.foundation.storage.sqlite_backup import (
    SQLiteBackupError,
    SQLiteDatabaseReport,
    _integrity_and_row_counts,
    _read_only_connection,
    _sha256,
    _validated_source,
    backup_database,
)
from ditto_platform.foundation.storage.workstation_backup import (
    server_runtime_lock_path,
)

__all__ = [
    "RETIRED_V1_TABLES",
    "LegacyMetadataActiveLockError",
    "LegacyMetadataCompactionError",
    "LegacyMetadataCompactionReport",
    "LegacyTableInventory",
    "compact_legacy_metadata",
    "inventory_legacy_metadata",
]

# v1 series moved to the Lake v2 Parquet tables by ADR 0021. Every name here has
# no SQL reference left in production code; tables still referenced (strategies,
# backtest runs, risk snapshots, lineage, the legacy ``instrument`` master, ...)
# stay out. ``industry_basic`` also stays out: the retained ``industry_mapping``
# still declares a foreign key onto it.
RETIRED_V1_TABLES: Final[tuple[str, ...]] = (
    "valuation_metrics",  # -> equity_daily_basic
    "margin_trading",  # -> smart_pledge_margin
    "pledge_ratio",  # -> smart_pledge_margin
    "index_weight",  # -> index_weights
    "balance_sheet",  # -> equity_financial_raw
    "income_statement",  # -> equity_financial_raw
    "cash_flow",  # -> equity_financial_raw
    "income_statement_receipts",
    "corporate_actions",  # -> ref_dividend
    "dividend",  # -> ref_dividend
    "fund_holder",
    "fund_report_evidence",  # report PDF blobs, retired with FundPortfolio
    "etf_reference_observation",  # -> fixture_meta/etf_reference.parquet
    "macro_indicators",  # -> macro_cn_macro / macro_us_fred / macro_fx_commodity
    "macro_indicator_data",
    "st_change_history",
)


class LegacyMetadataCompactionError(RuntimeError):
    """Raised when a legacy ``metadata.sqlite`` cannot be compacted safely."""


class LegacyMetadataActiveLockError(LegacyMetadataCompactionError):
    """Raised while the Ditto server or another connection still holds the database."""


@dataclass(frozen=True, slots=True)
class LegacyTableInventory:
    """One retired table as found in the database."""

    name: str
    row_count: int
    size_bytes: int


@dataclass(frozen=True, slots=True)
class LegacyMetadataCompactionReport:
    """Inventory and outcome of one legacy metadata compaction run."""

    mode: str
    database: str
    database_size_bytes: int
    table_count: int
    retired_tables: tuple[LegacyTableInventory, ...]
    # ``None`` when the SQLite build has no ``dbstat`` to measure with.
    reclaimable_bytes: int | None
    # ``retained->retired`` pairs; non-empty blocks compaction.
    retained_foreign_keys: tuple[str, ...]
    archive_path: str | None = None
    archive_sha256: str | None = None
    dropped_tables: tuple[str, ...] = ()
    database_size_bytes_after: int | None = None
    integrity_check: str | None = None

    def to_dict(self) -> dict[str, object]:
        """Serialize the report into a JSON-compatible dictionary."""
        return asdict(self)


def inventory_legacy_metadata(database: Path) -> LegacyMetadataCompactionReport:
    """Read-only inventory of retired v1 tables present in ``database``."""
    path = _validated_source(database)
    with closing(_read_only_connection(path)) as connection:
        return _inventory(connection, path)


def compact_legacy_metadata(
    database: Path,
    *,
    archive_dir: Path,
    state_root: Path | None = None,
) -> LegacyMetadataCompactionReport:
    """
    Archive ``database``, then drop its retired v1 tables and ``VACUUM``.

    Fails closed while the Ditto server holds its runtime lock under
    ``state_root`` or any other connection keeps the database open.
    """
    path = _validated_source(database)
    resolved_archive_dir = archive_dir.expanduser().resolve(strict=False)
    with _server_stopped(state_root):
        with closing(_read_only_connection(path)) as connection:
            inventory = _inventory(connection, path)
        if inventory.retained_foreign_keys:
            raise LegacyMetadataCompactionError(
                "retained tables reference retired tables: "
                + ", ".join(inventory.retained_foreign_keys)
            )
        dropping = tuple(item.name for item in inventory.retired_tables)
        if not dropping:
            return replace(inventory, mode="nothing_to_compact")
        resolved_archive_dir.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(resolved_archive_dir).free < _database_family_bytes(path):
            raise LegacyMetadataCompactionError(
                "insufficient free space to archive the database before compacting: "
                f"{path}"
            )

        archive, archived = _archive(path, resolved_archive_dir)
        digest = _sha256(archive)
        # ``backup_database`` hashed the completed snapshot; a second read proves
        # the bytes now at rest are the ones it verified.
        if digest != archived.sha256:
            _discard_archive(archive)
            raise LegacyMetadataCompactionError(f"archive checksum mismatch: {archive}")
        archive.with_name(f"{archive.name}.sha256").write_text(
            f"{digest.removeprefix('sha256:')}  {archive.name}\n", encoding="utf-8"
        )

        try:
            connection = _acquire_exclusive(path)
        except LegacyMetadataCompactionError:
            _discard_archive(archive)
            raise
        try:
            integrity, live_counts = _integrity_and_row_counts(connection)
            if integrity != "ok" or live_counts != archived.table_row_counts:
                _discard_archive(archive)
                raise LegacyMetadataCompactionError(
                    "integrity check failed; archive discarded"
                    if integrity != "ok"
                    else "database changed while it was archived; "
                    "archive discarded, rerun the command"
                )
            connection.execute("BEGIN IMMEDIATE")
            for name in dropping:
                # Identifier from the RETIRED_V1_TABLES constant, never user input.
                connection.execute(f'DROP TABLE "{name}"')
            connection.execute("COMMIT")
            try:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                connection.execute("VACUUM")
                integrity_after, after_counts = _integrity_and_row_counts(connection)
            except sqlite3.Error as exc:
                raise LegacyMetadataCompactionError(
                    f"retired tables are dropped but compaction failed: {exc}; "
                    f"the pre-compaction archive is {archive}"
                ) from exc
            survivors = {
                name: count
                for name, count in live_counts.items()
                if name not in dropping
            }
            if integrity_after != "ok" or after_counts != survivors:
                raise LegacyMetadataCompactionError(
                    f"post-compaction verification failed; "
                    f"the pre-compaction archive is {archive}"
                )
        finally:
            connection.close()

    logger.info(
        "Legacy metadata compaction completed",
        event="legacy_metadata_compaction_completed",
        database=str(path),
        dropped=list(dropping),
        archive=str(archive),
    )
    return replace(
        inventory,
        mode="compacted",
        archive_path=str(archive),
        archive_sha256=digest,
        dropped_tables=dropping,
        database_size_bytes_after=path.stat().st_size,
        integrity_check=integrity_after,
    )


def _inventory(
    connection: sqlite3.Connection, path: Path
) -> LegacyMetadataCompactionReport:
    present = {
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table'"
        )
    }
    sizes = _table_bytes(connection)
    retired = tuple(
        LegacyTableInventory(
            name=name,
            # Identifier from the RETIRED_V1_TABLES constant, never user input.
            row_count=int(
                connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]  # noqa: S608
            ),
            size_bytes=sizes.get(name, 0),
        )
        for name in RETIRED_V1_TABLES
        if name in present
    )
    return LegacyMetadataCompactionReport(
        mode="dry_run",
        database=str(path),
        database_size_bytes=path.stat().st_size,
        table_count=len(present),
        retired_tables=retired,
        reclaimable_bytes=sum(item.size_bytes for item in retired) if sizes else None,
        retained_foreign_keys=_retained_foreign_keys(
            connection, {item.name for item in retired}
        ),
    )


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
    except sqlite3.OperationalError:  # dbstat virtual table not compiled in
        return {}
    return {str(owner): int(total) for owner, total in rows if owner is not None}


def _retained_foreign_keys(
    connection: sqlite3.Connection, dropping: set[str]
) -> tuple[str, ...]:
    """``retained->retired`` pairs that would dangle once ``dropping`` is gone."""
    blocked: list[str] = []
    tables = [
        str(row[0])
        for row in connection.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table'"
        )
    ]
    for table in tables:
        if table in dropping or table.startswith("sqlite_"):
            continue
        for foreign_key in connection.execute(
            f'PRAGMA foreign_key_list("{table.replace('"', '""')}")'
        ):
            if str(foreign_key[2]) in dropping:
                blocked.append(f"{table}->{foreign_key[2]}")
    return tuple(sorted(blocked))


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
    archive = archive_dir / f"{path.stem}-legacy-{stamp}.sqlite"
    try:
        return archive, backup_database(path, archive)
    except SQLiteBackupError as exc:
        raise LegacyMetadataCompactionError(
            f"archive failed for {path}: {exc}"
        ) from exc


def _discard_archive(archive: Path) -> None:
    for residue in (archive, archive.with_name(f"{archive.name}.sha256")):
        residue.unlink(missing_ok=True)


@contextmanager
def _server_stopped(state_root: Path | None) -> Generator[None]:
    """Hold the runtime lock exclusively so no server starts mid-compaction."""
    if state_root is None:
        yield
        return
    lock_path = server_runtime_lock_path(state_root)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LegacyMetadataActiveLockError(
                f"Ditto server is running; stop it before compacting ({lock_path})"
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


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
        raise LegacyMetadataActiveLockError(
            f"another connection holds the database; stop it before compacting ({path})"
        ) from exc
    except sqlite3.Error as exc:
        connection.close()
        raise LegacyMetadataCompactionError(
            f"cannot open {path} for compaction: {exc}"
        ) from exc
    return connection
