"""ops SQLite 备份、验证与恢复命令。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from ditto_application.config.backup_spec import ditto_backup_layout
from ditto_apps.cli.commands.ops import app
from typer.testing import CliRunner


def _seed_database(path: Path) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE packages (artifact_id TEXT PRIMARY KEY)")
        connection.execute("INSERT INTO packages VALUES ('artifact-r1')")


def test_sqlite_backup_verify_and_restore_commands(tmp_path: Path) -> None:
    source = tmp_path / "metadata.sqlite"
    backup = tmp_path / "r1-backup.sqlite"
    restored = tmp_path / "restore-root" / "metadata.sqlite"
    _seed_database(source)
    runner = CliRunner()

    backup_result = runner.invoke(
        app,
        ["backup-sqlite", "--source", str(source), "--destination", str(backup)],
    )
    verify_result = runner.invoke(
        app,
        ["verify-sqlite", "--database", str(backup)],
    )
    restore_result = runner.invoke(
        app,
        ["restore-sqlite", "--backup", str(backup), "--destination", str(restored)],
    )

    assert backup_result.exit_code == 0, backup_result.exception
    assert verify_result.exit_code == 0, verify_result.exception
    assert restore_result.exit_code == 0, restore_result.exception
    assert '"integrity_check": "ok"' in backup_result.stdout
    assert '"packages": 1' in verify_result.stdout
    assert '"integrity_check": "ok"' in restore_result.stdout
    with sqlite3.connect(restored) as connection:
        assert connection.execute("SELECT artifact_id FROM packages").fetchone() == (
            "artifact-r1",
        )


def test_sqlite_backup_command_fails_closed_without_overwrite(tmp_path: Path) -> None:
    source = tmp_path / "metadata.sqlite"
    destination = tmp_path / "operator-evidence.sqlite"
    _seed_database(source)
    destination.write_bytes(b"preserve me")

    result = CliRunner().invoke(
        app,
        [
            "backup-sqlite",
            "--source",
            str(source),
            "--destination",
            str(destination),
        ],
    )

    assert result.exit_code == 1
    assert '"reason": "SQLITE_BACKUP_FAILED"' in result.stdout
    assert "destination already exists" in result.stdout
    assert destination.read_bytes() == b"preserve me"


def test_workstation_cli_env_overrides_and_alert_dispatch(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Cover default state-root/DB overrides and CLI alert dispatch paths."""
    from ditto_apps.cli.commands import ops as ops_mod

    state_root = tmp_path / "workstation_root"
    workstation_db = state_root / "workstation" / "workstation.sqlite"
    workstation_db.parent.mkdir(parents=True, exist_ok=True)
    _seed_database(workstation_db)

    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.setenv("DITTO_WORKSTATION_SQLITE_PATH", str(workstation_db))
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    assert ops_mod._resolve_workstation_state_root(None) == state_root.resolve()
    overrides = ops_mod._resolve_workstation_db_overrides(None)
    assert overrides is not None
    assert overrides["workstation"] == workstation_db

    # Legacy DITTO_TRADING_SQLITE_PATH fallback still resolves to workstation.
    legacy_trading_db = state_root / "legacy" / "trading.sqlite"
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.setenv("DITTO_TRADING_SQLITE_PATH", str(legacy_trading_db))
    legacy_overrides = ops_mod._resolve_workstation_db_overrides(None)
    assert legacy_overrides is not None
    assert legacy_overrides["workstation"] == legacy_trading_db

    sent: list[tuple[str, dict[str, object]]] = []

    class _FakeAlerts:
        def __init__(self, *, fail: bool = False) -> None:
            self._fail = fail

        def send_alert(
            self, template: str, ctx: dict[str, object], *_a: object
        ) -> dict[str, bool]:
            if self._fail:
                raise RuntimeError("smtp down")
            sent.append((template, ctx))
            return {"webhook": True}

    class _FakeContainer:
        def __init__(self, *, fail_send: bool = False) -> None:
            self.closed = False
            self._alerts = _FakeAlerts(fail=fail_send)

        def get(self, _dep: object) -> object:
            return self._alerts

        def close(self) -> None:
            self.closed = True

    c_ok = _FakeContainer()
    monkeypatch.setattr(ops_mod, "make_app_container", lambda: c_ok)
    ops_mod._dispatch_cli_backup_alert("Backup failed", "low space")
    assert c_ok.closed is True
    assert len(sent) == 1
    assert sent[0][0] == "system_ops_alert"

    c_fail = _FakeContainer(fail_send=True)
    monkeypatch.setattr(ops_mod, "make_app_container", lambda: c_fail)
    ops_mod._dispatch_cli_backup_alert("Backup failed", "send boom")
    assert c_fail.closed is True

    monkeypatch.setattr(
        ops_mod,
        "make_app_container",
        lambda: (_ for _ in ()).throw(RuntimeError("no container")),
    )
    ops_mod._dispatch_cli_backup_alert("Backup failed", "container boom")


def test_workstation_cli_backup_restore_and_error_paths(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Cover workstation backup/restore CLI error exits and default-env round-trip."""
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupService,
    )

    state_root = tmp_path / "workstation_root"
    for rel in ("workstation/workstation.sqlite", "reference/reference.sqlite"):
        db_file = state_root / rel
        db_file.parent.mkdir(parents=True, exist_ok=True)
        _seed_database(db_file)
    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.delenv("SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)

    runner = CliRunner()

    bad_profile = runner.invoke(
        app,
        ["backup-workstation", "--state-root", str(state_root), "--profile", "bogus"],
    )
    assert bad_profile.exit_code == 1
    assert '"reason": "WORKSTATION_BACKUP_INVALID_PROFILE"' in bad_profile.stdout

    low_space = runner.invoke(
        app,
        [
            "backup-workstation",
            "--state-root",
            str(state_root),
            "--min-free-bytes",
            str(10**18),
        ],
    )
    assert low_space.exit_code == 1
    assert '"reason": "WORKSTATION_BACKUP_LOW_DISK_SPACE"' in low_space.stdout

    empty_root = tmp_path / "empty-root"
    missing_db = runner.invoke(
        app,
        ["backup-workstation", "--state-root", str(empty_root), "--profile", "core"],
    )
    assert missing_db.exit_code == 1
    assert '"reason": "WORKSTATION_BACKUP_FAILED"' in missing_db.stdout

    missing_restore = runner.invoke(
        app,
        [
            "restore-workstation",
            "--state-root",
            str(state_root),
            "--archive",
            str(tmp_path / "does-not-exist.tar.gz"),
        ],
    )
    assert missing_restore.exit_code == 1
    assert '"reason": "WORKSTATION_RESTORE_FAILED"' in missing_restore.stdout

    ok_backup = runner.invoke(app, ["backup-workstation", "--min-free-bytes", "0"])
    assert ok_backup.exit_code == 0, ok_backup.stdout
    archive_path = next(
        WorkstationBackupService(ditto_backup_layout(state_root)).backup_dir.glob(
            "ditto-core-*.tar.gz"
        )
    )
    ok_restore = runner.invoke(
        app, ["restore-workstation", "--archive", str(archive_path)]
    )
    assert ok_restore.exit_code == 0, ok_restore.stdout


def test_cli_backup_commands_honor_sqlite_path_override_without_decoy_db(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """F6: Both ops and data backup CLIs back up SQLITE_PATH override, not a decoy."""
    import tarfile

    from ditto_apps.cli.commands.data import app as data_cli_app
    from ditto_platform.foundation.storage.workstation_backup import (
        WorkstationBackupService,
    )

    state_root = tmp_path / "override_root"
    ref_db = state_root / "reference" / "reference.sqlite"
    ref_db.parent.mkdir(parents=True, exist_ok=True)
    _seed_database(ref_db)

    custom_ws = tmp_path / "live_override_workstation.sqlite"
    with sqlite3.connect(custom_ws) as conn:
        conn.execute("CREATE TABLE live_marker (tag TEXT PRIMARY KEY)")
        conn.execute("INSERT INTO live_marker VALUES ('from-sqlite-path-override')")
        conn.commit()

    monkeypatch.setenv("DITTO_STATE_ROOT", str(state_root))
    monkeypatch.delenv("DITTO_WORKSTATION_SQLITE_PATH", raising=False)
    monkeypatch.delenv("DITTO_TRADING_SQLITE_PATH", raising=False)
    monkeypatch.setenv("SQLITE_PATH", str(custom_ws))

    runner = CliRunner()
    ops_res = runner.invoke(app, ["backup-workstation", "--min-free-bytes", "0"])
    assert ops_res.exit_code == 0, ops_res.stdout
    assert not (state_root / "workstation" / "workstation.sqlite").exists()

    archive_path = next(
        WorkstationBackupService(ditto_backup_layout(state_root)).backup_dir.glob(
            "ditto-core-*.tar.gz"
        )
    )
    extract_dir = tmp_path / "extracted_ops"
    extract_dir.mkdir()
    with tarfile.open(archive_path, "r:gz") as tf:
        tf.extract("dbs/workstation.sqlite", path=extract_dir, filter="data")
    with sqlite3.connect(extract_dir / "dbs" / "workstation.sqlite") as conn:
        assert conn.execute("SELECT tag FROM live_marker").fetchone() == (
            "from-sqlite-path-override",
        )

    data_res = runner.invoke(
        data_cli_app,
        ["backup", "--data-root", str(state_root), "--state-root", str(state_root)],
    )
    assert data_res.exit_code == 0, data_res.stdout
    assert not (state_root / "workstation" / "workstation.sqlite").exists()
