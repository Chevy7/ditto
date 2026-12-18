"""SQLite 表级归档瘦身工具的单元测试。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import NamedTuple

import pytest
from ditto_platform.foundation.storage import sqlite_table_compaction
from ditto_platform.foundation.storage.sqlite_backup import (
    inspect_database,
    restore_database,
)
from ditto_platform.foundation.storage.sqlite_table_compaction import (
    SqliteTableCompactionError,
    SqliteTableCompactionLockError,
    compact_tables,
    inventory_tables,
)
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupPolicy,
    WorkstationBackupService,
    WorkstationBackupSpaceError,
    acquire_server_runtime_lock,
)

# 91 tables mirrors the real legacy ``metadata.sqlite``; the stripped ones hold
# the bulk so the compaction outcome is unambiguous.
_STRIP = tuple(f"retired_{index:02d}" for index in range(16))
_KEPT = (
    *(f"kept_{index:02d}" for index in range(72)),
    "instrument",
    "industry_basic",
)
_STRIPPED_ROWS = 300
_BULK = "x" * 2048  # per stripped row


def _seed_database(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, autocommit=True)) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        for name in _KEPT:
            rows = [
                (index, "v")
                for index in range(
                    1,
                    (_STRIPPED_ROWS if name in {"instrument", "industry_basic"} else 3)
                    + 1,
                )
            ]
            connection.execute(
                f'CREATE TABLE "{name}" (id INTEGER PRIMARY KEY, value TEXT NOT NULL)'
            )
            connection.executemany(f'INSERT INTO "{name}" VALUES (?, ?)', rows)
        for name in _STRIP:
            connection.execute(
                f'CREATE TABLE "{name}" ('
                "id INTEGER PRIMARY KEY,"
                " ref INTEGER NOT NULL REFERENCES instrument(id),"
                " value TEXT NOT NULL)"
            )
            connection.executemany(
                f'INSERT INTO "{name}" VALUES (?, ?, ?)',
                [(index, index, _BULK) for index in range(1, _STRIPPED_ROWS + 1)],
            )


def _tables(path: Path) -> set[str]:
    with closing(sqlite3.connect(path)) as connection:
        return {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_schema WHERE type = 'table'"
            )
        }


def _kept_rows(path: Path) -> dict[str, list[tuple[object, ...]]]:
    with closing(sqlite3.connect(path)) as connection:
        return {
            name: connection.execute(f'SELECT * FROM "{name}" ORDER BY id').fetchall()
            for name in _KEPT
        }


def test_inventory_lists_the_requested_tables_without_modifying_the_database(
    tmp_path: Path,
) -> None:
    database = tmp_path / "metadata" / "metadata.sqlite"
    _seed_database(database)
    before = inspect_database(database)

    report = inventory_tables(database, (*_STRIP, "never_existed"))

    assert [item.name for item in report.tables] == list(_STRIP)
    assert {item.row_count for item in report.tables} == {_STRIPPED_ROWS}
    assert report.table_count == len(_STRIP) + len(_KEPT)
    assert report.mode == "dry_run"
    assert report.dangling_references == ()
    assert report.reclaimable_bytes is not None
    assert report.reclaimable_bytes >= len(_STRIP) * _STRIPPED_ROWS * len(_BULK)
    assert inspect_database(database) == before


def test_compaction_archives_then_strips_the_tables_and_restores(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    archive_dir = state_root / "backups" / "legacy-metadata"
    database = state_root / "metadata" / "metadata.sqlite"
    _seed_database(database)
    before = inspect_database(database)
    expected_kept = _kept_rows(database)

    report = compact_tables(
        database, _STRIP, archive_dir=archive_dir, state_root=state_root
    )

    assert report.mode == "compacted"
    assert report.dropped_tables == _STRIP
    assert report.integrity_check == "ok"
    assert report.database_size_bytes_after is not None
    assert report.database_size_bytes_after <= before.size_bytes // 10
    assert _tables(database) == set(_KEPT)
    assert _kept_rows(database) == expected_kept

    archive = Path(str(report.archive_path))
    archive_sha256 = report.archive_sha256
    assert archive_sha256 is not None
    assert archive.parent == archive_dir
    assert archive.with_name(f"{archive.name}.sha256").read_text(
        encoding="utf-8"
    ).split()[0] == archive_sha256.removeprefix("sha256:")
    assert restore_database(archive, tmp_path / "restored.sqlite").table_row_counts == (
        before.table_row_counts
    )

    again = compact_tables(
        database, _STRIP, archive_dir=archive_dir, state_root=state_root
    )
    assert again.mode == "nothing_to_compact"
    # Reading a WAL-mode archive leaves empty ``-wal``/``-shm`` scaffolding; only
    # the archive and its checksum sidecar may exist besides that.
    assert sorted(
        name
        for name in (entry.name for entry in archive_dir.iterdir())
        if not name.endswith(("-wal", "-shm"))
    ) == [archive.name, f"{archive.name}.sha256"]


def test_rerun_finishes_a_vacuum_that_failed_after_the_tables_were_stripped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_root = tmp_path / "workstation"
    database = state_root / "metadata" / "metadata.sqlite"
    _seed_database(database)
    size_before = database.stat().st_size
    calls = 0
    real_vacuum = sqlite_table_compaction._vacuum

    def _fail_once(connection: sqlite3.Connection, *, note: str) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise SqliteTableCompactionError("simulated VACUUM failure")
        real_vacuum(connection, note=note)

    monkeypatch.setattr(sqlite_table_compaction, "_vacuum", _fail_once)

    with pytest.raises(SqliteTableCompactionError, match="simulated VACUUM failure"):
        compact_tables(
            database, _STRIP, archive_dir=state_root / "backups", state_root=state_root
        )
    assert _tables(database) == set(_KEPT)
    assert database.stat().st_size == size_before

    report = compact_tables(
        database, _STRIP, archive_dir=state_root / "backups", state_root=state_root
    )

    assert report.mode == "vacuumed"
    assert report.integrity_check == "ok"
    assert database.stat().st_size <= size_before // 10


def test_compaction_is_blocked_by_a_retained_foreign_key(tmp_path: Path) -> None:
    database = tmp_path / "metadata.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("CREATE TABLE retired_a (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE kept_notes ("
            "id INTEGER PRIMARY KEY, trade_id INTEGER REFERENCES retired_a(id))"
        )
        connection.commit()

    report = inventory_tables(database, ("retired_a", "retired_b"))
    assert report.dangling_references == (("kept_notes", "retired_a"),)
    with pytest.raises(SqliteTableCompactionError, match="kept_notes->retired_a"):
        compact_tables(
            database,
            ("retired_a",),
            archive_dir=tmp_path / "archive",
            state_root=tmp_path,
        )
    assert _tables(database) == {"retired_a", "kept_notes"}
    assert not (tmp_path / "archive").exists()


def test_compaction_is_blocked_by_a_trigger_or_view_naming_a_stripped_table(
    tmp_path: Path,
) -> None:
    database = tmp_path / "metadata.sqlite"
    with closing(sqlite3.connect(database)) as connection:
        # Both objects outlive ``retired_a`` and only fail when first used, so a
        # compaction that reported success would break later inserts and reads.
        connection.execute("CREATE TABLE retired_a (id INTEGER PRIMARY KEY, v TEXT)")
        connection.execute("CREATE TABLE kept_notes (id INTEGER PRIMARY KEY, v TEXT)")
        connection.execute(
            "CREATE TRIGGER kept_audit AFTER INSERT ON kept_notes "
            "BEGIN INSERT INTO retired_a(v) VALUES (NEW.v); END"
        )
        connection.execute("CREATE VIEW kept_valuation AS SELECT v FROM Retired_A")
        # A trigger on the stripped table goes with it and must not block.
        connection.execute(
            "CREATE TRIGGER retired_audit AFTER INSERT ON retired_a "
            "BEGIN INSERT INTO kept_notes(v) VALUES (NEW.v); END"
        )
        connection.commit()

    report = inventory_tables(database, ("retired_a",))

    assert report.dangling_references == (
        ("trigger kept_audit", "retired_a"),
        ("view kept_valuation", "retired_a"),
    )
    with pytest.raises(
        SqliteTableCompactionError, match="view kept_valuation->retired_a"
    ):
        compact_tables(
            database,
            ("retired_a",),
            archive_dir=tmp_path / "archive",
            state_root=tmp_path,
        )
    assert _tables(database) == {"retired_a", "kept_notes"}
    assert not (tmp_path / "archive").exists()


def test_compaction_fails_closed_while_the_server_or_a_reader_holds_the_database(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    database = state_root / "metadata" / "metadata.sqlite"
    archive_dir = state_root / "backups" / "legacy-metadata"
    _seed_database(database)
    before = inspect_database(database)

    with acquire_server_runtime_lock(state_root):
        with pytest.raises(SqliteTableCompactionLockError, match="server is running"):
            compact_tables(
                database, _STRIP, archive_dir=archive_dir, state_root=state_root
            )
    assert not archive_dir.exists()

    # A connection that touched the database but runs no query still blocks.
    idle_reader = sqlite3.connect(database)
    try:
        idle_reader.execute("PRAGMA journal_mode = WAL")
        idle_reader.execute("SELECT COUNT(*) FROM kept_00").fetchone()
        with pytest.raises(SqliteTableCompactionLockError, match="another connection"):
            compact_tables(
                database, _STRIP, archive_dir=archive_dir, state_root=state_root
            )
    finally:
        idle_reader.close()
    assert list(archive_dir.iterdir()) == []
    assert inspect_database(database) == before


def test_database_changed_after_archiving_aborts_before_dropping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_root = tmp_path / "workstation"
    database = state_root / "metadata" / "metadata.sqlite"
    _seed_database(database)
    real_backup = sqlite_table_compaction.backup_database

    def _archive_then_write(source: Path, destination: Path) -> object:
        report = real_backup(source, destination)
        with closing(sqlite3.connect(source)) as writer:
            writer.execute("INSERT INTO kept_01 VALUES (99, 'late')")
            writer.commit()
        return report

    monkeypatch.setattr(sqlite_table_compaction, "backup_database", _archive_then_write)

    with pytest.raises(SqliteTableCompactionError, match="database changed"):
        compact_tables(
            database, _STRIP, archive_dir=state_root / "backups", state_root=state_root
        )
    assert set(_STRIP) <= _tables(database)
    assert list((state_root / "backups").iterdir()) == []


class _Usage(NamedTuple):
    total: int
    used: int
    free: int


def test_core_hot_backup_passes_after_compaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)
    # metadata is not in the default core set; the breaker only sees it when opted in.
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "trading,ditto,metadata")
    state_root = tmp_path / "workstation"
    database = state_root / "metadata" / "metadata.sqlite"
    _seed_database(database)
    for relative in ("trading/trading.sqlite", "state/ditto.sqlite"):
        sibling = state_root / relative
        sibling.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(sibling)) as connection:
            connection.execute("CREATE TABLE ledger (id INTEGER PRIMARY KEY)")
            connection.commit()
    # Free space covers 2x the compacted databases but not 2x the legacy one.
    service = WorkstationBackupService(
        state_root,
        policy=WorkstationBackupPolicy(max_dir_bytes=1 << 30, min_free_bytes=0),
        disk_usage_fn=lambda _target: _Usage(
            total=1 << 30, used=0, free=5 * 1024 * 1024
        ),
    )
    with pytest.raises(WorkstationBackupSpaceError):
        service.backup()

    compact_tables(
        database,
        _STRIP,
        archive_dir=state_root / "backups" / "legacy-metadata",
        state_root=state_root,
    )

    receipt = service.backup()
    assert receipt.status == "completed"
    assert receipt.included_dbs == ("trading", "ditto", "metadata")
