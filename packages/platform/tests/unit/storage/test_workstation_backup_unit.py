"""Unit & integration tests for tiered storage-budget workstation hot backup."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

import pytest
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupError,
    WorkstationBackupPolicy,
    WorkstationBackupService,
    WorkstationBackupSpaceError,
    WorkstationRestoreLockError,
    latest_workstation_backup_receipt,
    resolve_enabled_dbs,
)


class _FakeUsage(NamedTuple):
    total: int
    used: int
    free: int


def _seed_workstation(state_root: Path) -> dict[str, Path]:
    paths = {
        "trading": state_root / "trading" / "trading.sqlite",
        "ditto": state_root / "state" / "ditto.sqlite",
        "metadata": state_root / "metadata" / "metadata.sqlite",
    }
    for name, db_path in paths.items():
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(
                "CREATE TABLE ledger ("
                "id INTEGER PRIMARY KEY, tag TEXT NOT NULL, val INTEGER NOT NULL)"
            )
            conn.execute(
                "INSERT INTO ledger (id, tag, val) VALUES (1, ?, 100)", (name,)
            )
            conn.commit()
        finally:
            conn.close()

    att_dir = state_root / "state" / "attachments" / "acc-1"
    att_dir.mkdir(parents=True, exist_ok=True)
    (att_dir / "note.txt").write_text("broker receipt #1\n", encoding="utf-8")

    art_dir = state_root / "strategy-artifacts" / "run-1"
    art_dir.mkdir(parents=True, exist_ok=True)
    (art_dir / "equity.json").write_text('{"nav": 1.25}\n', encoding="utf-8")
    return paths


def test_resolve_enabled_dbs_defaults_env_and_validation() -> None:
    assert resolve_enabled_dbs("core", env_enabled_dbs="") == ("trading",)
    assert resolve_enabled_dbs("core", env_enabled_dbs="ditto,trading") == (
        "trading",
        "ditto",
    )
    assert resolve_enabled_dbs("full") == ("trading", "ditto", "metadata")
    with pytest.raises(WorkstationBackupError, match="Unknown backup database"):
        resolve_enabled_dbs("core", env_enabled_dbs="trading,bogus")


def test_core_profile_defaults_to_trading_only_under_active_reader_and_env_opt_in(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dbs = _seed_workstation(tmp_path)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    # Hold an active read connection on trading.sqlite while hot-backing up.
    reader = sqlite3.connect(f"file:{dbs['trading'].as_posix()}?mode=ro", uri=True)
    try:
        assert reader.execute("SELECT COUNT(*) FROM ledger").fetchone() == (1,)
        svc = WorkstationBackupService(
            tmp_path,
            disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
        )
        receipt = svc.backup(profile="core")
    finally:
        reader.close()

    assert receipt.status == "completed"
    assert receipt.compression == "gzip"
    assert receipt.included_dbs == ("trading",)
    assert receipt.attachments_count == 0
    assert receipt.artifacts_count == 0
    assert receipt.archive_path is not None
    assert receipt.archive_path.is_file()
    assert receipt.checksum_path is not None
    assert receipt.checksum_path.is_file()
    with tarfile.open(receipt.archive_path, "r:gz") as tar:
        names = tar.getnames()
        assert "dbs/trading.sqlite" in names
        assert "dbs/ditto.sqlite" not in names
        assert "dbs/metadata.sqlite" not in names

    # Second call with unchanged logical content skips disk write (0 incremental).
    skipped = svc.backup(profile="core")
    assert skipped.status == "skipped_unchanged"
    assert skipped.skipped_unchanged is True
    assert skipped.archive_path == receipt.archive_path
    assert skipped.retained_archives == 1

    # Opt in to ditto.sqlite via DITTO_BACKUP_ENABLED_DBS=trading,ditto.
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "trading,ditto")
    both = svc.backup(profile="core")
    assert both.status == "completed"
    assert both.included_dbs == ("trading", "ditto")
    assert both.archive_path is not None
    with tarfile.open(both.archive_path, "r:gz") as tar:
        names = tar.getnames()
        assert "dbs/trading.sqlite" in names
        assert "dbs/ditto.sqlite" in names
        assert "dbs/metadata.sqlite" not in names

    latest = latest_workstation_backup_receipt(tmp_path)
    assert latest is not None
    assert latest["included_dbs"] == ["trading", "ditto"]


def test_full_profile_exports_all_three_dbs_attachments_artifacts_and_restores_safely(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    ext_dest = tmp_path / "external_drive"
    _seed_workstation(state_root)

    svc = WorkstationBackupService(
        state_root,
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="full", dest=ext_dest, include_artifacts=True)
    assert receipt.status == "completed"
    assert receipt.included_dbs == ("trading", "ditto", "metadata")
    assert receipt.attachments_count == 1
    assert receipt.artifacts_count == 1
    assert receipt.archive_path is not None
    assert receipt.archive_path.parent == ext_dest

    # Active write lock on target trading.sqlite MUST fail-closed on restore.
    writer = sqlite3.connect(
        state_root / "trading" / "trading.sqlite", isolation_level=None
    )
    try:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(
            WorkstationRestoreLockError, match="active SQLite write lock"
        ):
            svc.restore(receipt.archive_path)
        writer.execute("ROLLBACK")
    finally:
        writer.close()

    # Tampered checksum sidecar MUST fail-closed before touching target.
    sidecar = Path(f"{receipt.archive_path}.sha256")
    original_sidecar = sidecar.read_text(encoding="utf-8")
    sidecar.write_text("0" * 64 + f"  {receipt.archive_path.name}\n", encoding="utf-8")
    with pytest.raises(WorkstationBackupError, match="checksum mismatch"):
        svc.restore(receipt.archive_path)
    sidecar.write_text(original_sidecar, encoding="utf-8")

    # Wipe state_root completely and restore from external archive.
    shutil.rmtree(state_root)
    assert not state_root.exists()

    restored = svc.restore(receipt.archive_path)
    assert restored.status == "completed"
    assert restored.restored_dbs == ("trading", "ditto", "metadata")
    assert restored.attachments_restored == 1
    assert restored.artifacts_restored == 1

    # Verify restored SQLite DBs & files match original content identically.
    for name, rel in (
        ("trading", "trading/trading.sqlite"),
        ("ditto", "state/ditto.sqlite"),
        ("metadata", "metadata/metadata.sqlite"),
    ):
        with sqlite3.connect(state_root / rel) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert conn.execute("SELECT tag, val FROM ledger").fetchall() == [
                (name, 100)
            ]
    assert (state_root / "state" / "attachments" / "acc-1" / "note.txt").read_text(
        encoding="utf-8"
    ) == "broker receipt #1\n"
    assert (state_root / "strategy-artifacts" / "run-1" / "equity.json").read_text(
        encoding="utf-8"
    ) == '{"nav": 1.25}\n'


def test_gfs_7d_4w_rotation_and_max_dir_bytes_cap_keeping_at_least_two(
    tmp_path: Path,
) -> None:
    dbs = _seed_workstation(tmp_path)
    now = [datetime(2026, 6, 1, 22, 15, tzinfo=UTC)]

    svc = WorkstationBackupService(
        tmp_path,
        policy=WorkstationBackupPolicy(max_dir_bytes=500 * 1024 * 1024),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
        clock=lambda: now[0],
    )

    # Generate 45 daily distinct backups (spans > 6 weeks).
    for day_idx in range(45):
        now[0] = datetime(2026, 5, 1, 22, 15, tzinfo=UTC) + timedelta(days=day_idx)
        with sqlite3.connect(dbs["trading"]) as conn:
            conn.execute("UPDATE ledger SET val = ? WHERE id = 1", (1000 + day_idx,))
            conn.commit()
        receipt = svc.backup(profile="core")
        assert receipt.status == "completed"

    remaining = sorted(
        (tmp_path / "backups" / "workstation").glob("ditto-core-*.tar.gz")
    )
    # GFS keeps at most 7 daily + 4 weekly = 11 archives (never 30 or 45).
    assert 7 <= len(remaining) <= 11

    # Now enforce tiny max_dir_bytes (1 byte): must evict oldest down to >= 2 archives!
    now[0] = datetime(2026, 7, 1, 22, 15, tzinfo=UTC)
    with sqlite3.connect(dbs["trading"]) as conn:
        conn.execute("UPDATE ledger SET val = 9999 WHERE id = 1")
        conn.commit()
    capped = svc.backup(profile="core", max_dir_bytes=1)
    assert capped.retained_archives == 2
    assert len(capped.pruned_archives) >= 1
    assert capped.archive_path is not None
    assert capped.archive_path.is_file()


def test_free_space_circuit_breaker_fails_closed_and_triggers_alert(
    tmp_path: Path,
) -> None:
    _seed_workstation(tmp_path)
    alerts: list[tuple[str, str]] = []

    low_free = 1 * 1024 * 1024 * 1024  # 1 GiB (< 2 GiB default threshold)
    svc = WorkstationBackupService(
        tmp_path,
        disk_usage_fn=lambda _: _FakeUsage(100 * 1024**3, 99 * 1024**3, low_free),
        on_failure_alert=lambda summary, detail: alerts.append((summary, detail)),
    )

    with pytest.raises(WorkstationBackupSpaceError, match="below required threshold"):
        svc.backup(profile="core")

    # Zero archives written, failure receipt recorded, and alert triggered!
    assert (
        list((tmp_path / "backups" / "workstation").glob("ditto-core-*.tar.gz")) == []
    )
    assert len(alerts) == 1
    assert "failed" in alerts[0][0].lower()
    latest = latest_workstation_backup_receipt(tmp_path)
    assert latest is not None
    assert latest["status"] == "failed"
    assert "below required threshold" in str(latest["error"])

    # Also verify < 2x estimated threshold trips when min_free_bytes is small.
    alerts.clear()
    svc_2x = WorkstationBackupService(
        tmp_path,
        policy=WorkstationBackupPolicy(min_free_bytes=1),
        disk_usage_fn=lambda _: _FakeUsage(1000, 990, 10),
        on_failure_alert=lambda summary, detail: alerts.append((summary, detail)),
    )
    with pytest.raises(WorkstationBackupSpaceError, match="2x_estimated"):
        svc_2x.backup(profile="core")
    assert len(alerts) == 1
    # Ensure os import is exercised cleanly for env cleanliness.
    assert os.fspath(tmp_path)
