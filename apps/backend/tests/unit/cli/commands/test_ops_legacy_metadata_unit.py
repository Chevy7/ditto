"""ops 旧版 metadata.sqlite 归档瘦身命令。"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from ditto_apps.cli.commands.ops import app
from ditto_platform.foundation.storage.workstation_backup import (
    acquire_server_runtime_lock,
)
from typer.testing import CliRunner


def _seed_legacy_state(state_root: Path) -> None:
    database = state_root / "metadata" / "metadata.sqlite"
    database.parent.mkdir(parents=True)
    with closing(sqlite3.connect(database, autocommit=True)) as connection:
        connection.execute("CREATE TABLE instrument (id INTEGER PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE margin_trading ("
            "id INTEGER PRIMARY KEY, instrument_id INTEGER REFERENCES instrument(id),"
            "value TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO margin_trading VALUES (?, 1, ?)",
            [(index, "x" * 2048) for index in range(300)],
        )
        connection.execute(
            "CREATE TABLE strategy_spec (id INTEGER PRIMARY KEY, v TEXT)"
        )
        connection.execute("INSERT INTO strategy_spec VALUES (1, 'kept')")


def test_compact_legacy_metadata_previews_then_archives_and_strips(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    _seed_legacy_state(state_root)
    runner = CliRunner()
    args = ["compact-legacy-metadata", "--state-root", str(state_root)]

    dry_run = runner.invoke(app, [*args, "--dry-run"])
    assert dry_run.exit_code == 0, dry_run.exception
    assert '"mode": "dry_run"' in dry_run.stdout
    assert '"name": "margin_trading"' in dry_run.stdout
    assert '"row_count": 300' in dry_run.stdout

    preview = runner.invoke(app, args)
    assert preview.exit_code == 2
    assert '"status": "confirmation_required"' in preview.stdout
    assert not (state_root / "backups").exists()

    done = runner.invoke(app, [*args, "--yes"])
    assert done.exit_code == 0, done.exception
    assert '"mode": "compacted"' in done.stdout
    assert '"margin_trading"' in done.stdout
    with closing(
        sqlite3.connect(state_root / "metadata" / "metadata.sqlite")
    ) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_schema WHERE type = 'table' ORDER BY name"
        ).fetchall() == [("instrument",), ("strategy_spec",)]
    (archive,) = (state_root / "backups" / "legacy-metadata").glob("*.sqlite")
    with closing(sqlite3.connect(archive)) as connection:
        assert connection.execute("SELECT COUNT(*) FROM margin_trading").fetchone() == (
            300,
        )


def test_compact_legacy_metadata_fails_closed_while_the_server_runs(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    _seed_legacy_state(state_root)

    with acquire_server_runtime_lock(state_root):
        result = CliRunner().invoke(
            app, ["compact-legacy-metadata", "--state-root", str(state_root), "--yes"]
        )

    assert result.exit_code == 1
    assert '"reason": "LEGACY_METADATA_ACTIVE_LOCK"' in result.stdout
    assert not (state_root / "backups").exists()


def test_compact_legacy_metadata_reports_a_missing_database_as_json(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    state_root.mkdir()

    result = CliRunner().invoke(
        app, ["compact-legacy-metadata", "--state-root", str(state_root), "--yes"]
    )

    assert result.exit_code == 1
    assert '"reason": "LEGACY_METADATA_COMPACTION_FAILED"' in result.stdout
    assert "does not exist" in result.stdout
