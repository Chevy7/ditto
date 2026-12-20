"""Unit & integration tests for tiered storage-budget workstation hot backup."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tarfile
import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple, cast

import pytest
from ditto_platform.foundation.storage import workstation_backup as wb_mod
from ditto_platform.foundation.storage.workstation_backup import (
    WorkstationBackupError,
    WorkstationBackupLayout,
    WorkstationBackupPolicy,
    WorkstationBackupService,
    WorkstationBackupSpaceError,
    WorkstationBackupSpec,
    WorkstationRestoreLockError,
)
from ditto_platform.foundation.storage.workstation_backup import (
    latest_workstation_backup_receipt as _raw_latest_receipt,
)
from ditto_platform.foundation.storage.workstation_backup import (
    resolve_enabled_dbs as _raw_resolve_enabled_dbs,
)

_TEST_SPEC = WorkstationBackupSpec(
    all_dbs=("workstation", "reference", "lake_catalog"),
    default_core_dbs=("workstation", "reference"),
    db_relative_paths={
        "workstation": Path("workstation/workstation.sqlite"),
        "reference": Path("reference/reference.sqlite"),
        "lake_catalog": Path("catalog/lake_catalog.sqlite"),
    },
    attachments_relpath=Path("workstation/attachments"),
    artifacts_relpath=Path("strategy-artifacts"),
    artifacts_member_prefix="strategy-artifacts",
    backup_dir_relpath=Path("backups/workstation"),
    server_lock_relpath=Path("runtime/.server.lock"),
    archive_prefix="ditto",
    env_enabled_dbs="DITTO_BACKUP_ENABLED_DBS",
    env_max_dir_bytes="DITTO_BACKUP_MAX_DIR_BYTES",
    env_min_free_bytes="DITTO_BACKUP_MIN_FREE_BYTES",
)


def resolve_enabled_dbs(profile, *, dbs=None, env_enabled_dbs=None):
    return _raw_resolve_enabled_dbs(
        profile, spec=_TEST_SPEC, dbs=dbs, env_enabled_dbs=env_enabled_dbs
    )


def latest_workstation_backup_receipt(
    state_root: Path, *, backup_dir: Path | None = None
):
    return _raw_latest_receipt(state_root, backup_dir=backup_dir, spec=_TEST_SPEC)


def _layout(state_root: Path) -> WorkstationBackupLayout:
    return WorkstationBackupLayout(state_root=state_root, spec=_TEST_SPEC)


class _FakeUsage(NamedTuple):
    total: int
    used: int
    free: int


def _seed_workstation(state_root: Path) -> dict[str, Path]:
    paths = {
        "workstation": state_root / "workstation" / "workstation.sqlite",
        "reference": state_root / "reference" / "reference.sqlite",
        "lake_catalog": state_root / "catalog" / "lake_catalog.sqlite",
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

    att_dir = state_root / "workstation" / "attachments" / "acc-1"
    att_dir.mkdir(parents=True, exist_ok=True)
    (att_dir / "note.txt").write_text("broker receipt #1\n", encoding="utf-8")

    art_dir = state_root / "strategy-artifacts" / "run-1"
    art_dir.mkdir(parents=True, exist_ok=True)
    (art_dir / "equity.json").write_text('{"nav": 1.25}\n', encoding="utf-8")
    return paths


def test_resolve_enabled_dbs_defaults_env_and_validation() -> None:
    # The daily hot backup covers both RPO=0 databases; lake_catalog is opt-in.
    assert resolve_enabled_dbs("core", env_enabled_dbs="") == (
        "workstation",
        "reference",
    )
    assert resolve_enabled_dbs("core", env_enabled_dbs="reference,workstation") == (
        "workstation",
        "reference",
    )
    assert resolve_enabled_dbs("full") == ("workstation", "reference", "lake_catalog")
    with pytest.raises(WorkstationBackupError, match="Unknown backup database"):
        resolve_enabled_dbs("core", env_enabled_dbs="workstation,bogus")


def test_core_backup_outlook_follows_enabled_dbs_and_the_space_breaker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dbs = _seed_workstation(tmp_path)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)
    # Free space is injected (reading the real volume twice races other writers)
    # and the floor is zero, so the 2x estimate is what the breaker compares.
    svc = WorkstationBackupService(
        _layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=0),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )

    def family_bytes(*names: str) -> int:
        return sum(
            candidate.stat().st_size
            for name in names
            for candidate in (
                dbs[name],
                Path(f"{dbs[name]}-wal"),
                Path(f"{dbs[name]}-shm"),
            )
            if candidate.is_file()
        )

    estimated, required, free = svc.core_backup_outlook()
    assert estimated == family_bytes("workstation", "reference")
    assert required == estimated * 2
    assert free == 50 * 1024**3

    # Opting the two large databases in doubles what the breaker demands.
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "workstation,reference,lake_catalog")
    estimated, required, _ = svc.core_backup_outlook()
    assert estimated == family_bytes("workstation", "reference", "lake_catalog")
    assert required == estimated * 2


def test_core_profile_defaults_to_the_ledger_under_an_active_reader_and_env_opts_in_dbs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dbs = _seed_workstation(tmp_path)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)

    # Hold an active read connection on workstation.sqlite while hot-backing up.
    reader = sqlite3.connect(f"file:{dbs['workstation'].as_posix()}?mode=ro", uri=True)
    try:
        assert reader.execute("SELECT COUNT(*) FROM ledger").fetchone() == (1,)
        svc = WorkstationBackupService(
            _layout(tmp_path),
            disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
        )
        receipt = svc.backup(profile="core")
    finally:
        reader.close()

    assert receipt.status == "completed"
    assert receipt.compression == "gzip"
    assert receipt.included_dbs == ("workstation", "reference")
    assert receipt.attachments_count == 0
    assert receipt.artifacts_count == 0
    assert receipt.archive_path is not None
    assert receipt.archive_path.is_file()
    assert receipt.checksum_path is not None
    assert receipt.checksum_path.is_file()
    with tarfile.open(receipt.archive_path, "r:gz") as tar:
        names = tar.getnames()
        assert "dbs/workstation.sqlite" in names
        assert "dbs/reference.sqlite" in names
        assert "dbs/lake_catalog.sqlite" not in names

    # Second call with unchanged logical content skips disk write (0 incremental).
    skipped = svc.backup(profile="core")
    assert skipped.status == "skipped_unchanged"
    assert skipped.skipped_unchanged is True
    assert skipped.archive_path == receipt.archive_path
    assert skipped.retained_archives == 1

    # Opting lake_catalog in through the env adds it alongside both RPO=0 DBs.
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "workstation,reference,lake_catalog")
    all_three = svc.backup(profile="core")
    assert all_three.status == "completed"
    assert all_three.included_dbs == ("workstation", "reference", "lake_catalog")
    assert all_three.archive_path is not None
    with tarfile.open(all_three.archive_path, "r:gz") as tar:
        names = tar.getnames()
        assert "dbs/workstation.sqlite" in names
        assert "dbs/reference.sqlite" in names
        assert "dbs/lake_catalog.sqlite" in names

    latest = latest_workstation_backup_receipt(tmp_path)
    assert latest is not None
    assert latest["included_dbs"] == ["workstation", "reference", "lake_catalog"]


def test_full_profile_exports_all_three_dbs_attachments_artifacts_and_restores_safely(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "workstation"
    ext_dest = tmp_path / "external_drive"
    _seed_workstation(state_root)

    svc = WorkstationBackupService(
        _layout(state_root),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="full", dest=ext_dest, include_artifacts=True)
    assert receipt.status == "completed"
    assert receipt.included_dbs == ("workstation", "reference", "lake_catalog")
    assert receipt.attachments_count == 1
    assert receipt.artifacts_count == 1
    assert receipt.archive_path is not None
    assert receipt.archive_path.parent == ext_dest

    # Active write lock on target trading.sqlite MUST fail-closed on restore.
    writer = sqlite3.connect(
        state_root / "workstation" / "workstation.sqlite", isolation_level=None
    )
    try:
        writer.execute("BEGIN IMMEDIATE")
        with pytest.raises(
            WorkstationRestoreLockError, match="active SQLite connection or lock"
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
    assert restored.restored_dbs == ("workstation", "reference", "lake_catalog")
    assert restored.attachments_restored == 1
    assert restored.artifacts_restored == 1

    # Verify restored SQLite DBs & files match original content identically.
    for name, rel in (
        ("workstation", "workstation/workstation.sqlite"),
        ("reference", "reference/reference.sqlite"),
        ("lake_catalog", "catalog/lake_catalog.sqlite"),
    ):
        with sqlite3.connect(state_root / rel) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert conn.execute("SELECT tag, val FROM ledger").fetchall() == [
                (name, 100)
            ]
    note_path = state_root / "workstation" / "attachments" / "acc-1" / "note.txt"
    assert note_path.read_text(encoding="utf-8") == "broker receipt #1\n"
    assert (state_root / "strategy-artifacts" / "run-1" / "equity.json").read_text(
        encoding="utf-8"
    ) == '{"nav": 1.25}\n'


def test_gfs_7d_4w_rotation_and_max_dir_bytes_cap_keeping_at_least_two(
    tmp_path: Path,
) -> None:
    dbs = _seed_workstation(tmp_path)
    now = [datetime(2026, 6, 1, 22, 15, tzinfo=UTC)]

    svc = WorkstationBackupService(
        _layout(tmp_path),
        policy=WorkstationBackupPolicy(max_dir_bytes=500 * 1024 * 1024),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
        clock=lambda: now[0],
    )

    # Generate 45 daily distinct backups (spans > 6 weeks).
    for day_idx in range(45):
        now[0] = datetime(2026, 5, 1, 22, 15, tzinfo=UTC) + timedelta(days=day_idx)
        with sqlite3.connect(dbs["workstation"]) as conn:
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
    with sqlite3.connect(dbs["workstation"]) as conn:
        conn.execute("UPDATE ledger SET val = 9999 WHERE id = 1")
        conn.commit()
    capped = svc.backup(profile="core", max_dir_bytes=1)
    assert capped.retained_archives == 2
    assert len(capped.pruned_archives) >= 1
    assert capped.archive_path is not None
    assert capped.archive_path.is_file()


def test_a_narrower_nightly_never_prunes_a_wider_archive_of_the_same_day(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dbs = _seed_workstation(tmp_path)
    now = [datetime(2026, 6, 13, 22, 15, tzinfo=UTC)]
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
        clock=lambda: now[0],
    )

    def touch(name: str, value: int) -> None:
        with sqlite3.connect(dbs[name]) as conn:
            conn.execute("UPDATE ledger SET val = ? WHERE id = 1", (value,))
            conn.commit()

    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)
    for day in (13, 14):
        now[0] = datetime(2026, 6, day, 22, 15, tzinfo=UTC)
        touch("workstation", 100 + day)
        assert svc.backup(profile="core").status == "completed"

    # A wider opted-in run in the morning, then the ledger-only nightly on the same day.
    now[0] = datetime(2026, 6, 15, 10, 0, tzinfo=UTC)
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "workstation,reference,lake_catalog")
    touch("reference", 200)
    wide = svc.backup(profile="core")
    assert wide.status == "completed"
    assert wide.included_dbs == ("workstation", "reference", "lake_catalog")

    now[0] = datetime(2026, 6, 15, 22, 15, tzinfo=UTC)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS")
    touch("workstation", 300)
    nightly = svc.backup(profile="core")
    assert nightly.status == "completed"
    assert nightly.included_dbs == ("workstation", "reference")
    assert wide.archive_path is not None
    assert wide.archive_path.is_file()
    assert wide.archive_path.name not in nightly.pruned_archives


def test_free_space_circuit_breaker_fails_closed_and_triggers_alert(
    tmp_path: Path,
) -> None:
    _seed_workstation(tmp_path)
    alerts: list[tuple[str, str]] = []

    low_free = 1 * 1024 * 1024 * 1024  # 1 GiB (< 2 GiB default threshold)
    svc = WorkstationBackupService(
        _layout(tmp_path),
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
        _layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=1),
        disk_usage_fn=lambda _: _FakeUsage(1000, 990, 10),
        on_failure_alert=lambda summary, detail: alerts.append((summary, detail)),
    )
    with pytest.raises(WorkstationBackupSpaceError, match="2x_estimated"):
        svc_2x.backup(profile="core")
    assert len(alerts) == 1
    # Ensure os import is exercised cleanly for env cleanliness.
    assert os.fspath(tmp_path)


def test_restore_blocks_idle_wal_connection_and_rolls_back_multi_db_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dbs = _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    full_receipt = svc.backup(profile="full")
    assert full_receipt.archive_path is not None

    # 1. Idle WAL connection (zero active queries) MUST fail-closed on restore.
    idle_wal = sqlite3.connect(dbs["workstation"], timeout=5.0)
    try:
        idle_wal.execute("PRAGMA journal_mode = WAL")
        idle_wal.execute("SELECT COUNT(*) FROM ledger").fetchone()
        with pytest.raises(
            WorkstationRestoreLockError, match="active SQLite connection or lock"
        ):
            svc.restore(full_receipt.archive_path)
    finally:
        idle_wal.close()

    # 2. Mutate live DBs; fail on DB #2 during restore -> DB #1 rolls back.
    for name, db_path in dbs.items():
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("UPDATE ledger SET val = 777 WHERE tag = ?", (name,))
            conn.commit()
        finally:
            conn.close()

    orig_replace = WorkstationBackupService._atomic_replace_sqlite
    calls = 0

    def _fail_second(
        self: WorkstationBackupService,
        *,
        staged_path: Path,
        target_path: Path,
        expected_logical_sha256: str,
    ) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise WorkstationBackupError("simulated second DB restore failure")
        orig_replace(
            self,
            staged_path=staged_path,
            target_path=target_path,
            expected_logical_sha256=expected_logical_sha256,
        )

    monkeypatch.setattr(
        WorkstationBackupService, "_atomic_replace_sqlite", _fail_second
    )
    with pytest.raises(WorkstationBackupError, match="simulated second DB"):
        svc.restore(full_receipt.archive_path)

    # First DB ("trading") MUST have been rolled back to 777, not left at 100.
    with sqlite3.connect(dbs["workstation"]) as conn:
        assert conn.execute("SELECT val FROM ledger").fetchone() == (777,)


def test_backup_full_stages_extra_files_preflight_enospc_alert_and_skip_integrity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "work#1"
    _seed_workstation(state_root)
    att_file = state_root / "workstation" / "attachments" / "acc-1" / "note.txt"
    svc = WorkstationBackupService(
        _layout(state_root),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )

    # 1. Mutate live attachment AFTER staging and BEFORE tar creation -> archive intact!
    orig_write_tar = wb_mod._write_tar_gz_archive

    def _mutate_before_tar(**kwargs: Any) -> tuple[Path, Path, str]:
        att_file.write_text("mutated after staging\n", encoding="utf-8")
        return orig_write_tar(**kwargs)

    monkeypatch.setattr(wb_mod, "_write_tar_gz_archive", _mutate_before_tar)
    full_receipt = svc.backup(profile="full", include_artifacts=True)
    monkeypatch.setattr(wb_mod, "_write_tar_gz_archive", orig_write_tar)
    assert full_receipt.archive_path is not None

    # Restore succeeds without checksum mismatch using staged pre-mutation bytes.
    restored = svc.restore(full_receipt.archive_path)
    assert restored.status == "completed"
    assert att_file.read_text(encoding="utf-8") == "broker receipt #1\n"

    # 2. Missing requested DB on --dbs restore fails closed.
    core_receipt = svc.backup(profile="core", dbs=["workstation"])
    assert core_receipt.archive_path is not None
    with pytest.raises(WorkstationBackupError, match="not found in archive: reference"):
        svc.restore(core_receipt.archive_path, dbs=["workstation", "reference"])

    # 3. Deleting the .sha256 sidecar disables skip_unchanged and rebuilds.
    Path(f"{core_receipt.archive_path}.sha256").unlink()
    rebuilt = svc.backup(profile="core")
    assert rebuilt.status == "completed"
    assert rebuilt.skipped_unchanged is False
    assert rebuilt.archive_path is not None
    assert Path(f"{rebuilt.archive_path}.sha256").is_file()

    # 4. Combined core + full archives both obey max_dir_bytes total directory cap.
    capped = svc.backup(profile="core", force=True, max_dir_bytes=1)
    all_remaining = list(
        (state_root / "backups" / "workstation").glob("ditto-*.tar.gz")
    )
    assert capped.retained_archives == 2
    assert len(all_remaining) == 2

    # 5. Pre-flight breaker runs before staging and alerts even on ENOSPC.
    snapshot_called = False

    def _boom_snapshot(*_args: object, **_kwargs: object) -> object:
        nonlocal snapshot_called
        snapshot_called = True
        raise AssertionError("pre-flight breaker must abort before staging snapshots")

    alerts: list[tuple[str, str]] = []
    svc_enospc = WorkstationBackupService(
        _layout(state_root),
        disk_usage_fn=lambda _: _FakeUsage(10**9, 10**9, 0),
        on_failure_alert=lambda summary, detail: alerts.append((summary, detail)),
    )
    monkeypatch.setattr(svc_enospc, "_snapshot_one_db", _boom_snapshot)
    monkeypatch.setattr(
        svc_enospc,
        "_write_latest_receipt",
        lambda *_a, **_kw: (_ for _ in ()).throw(OSError("No space left on device")),
    )
    with pytest.raises(WorkstationBackupSpaceError):
        svc_enospc.backup(profile="core")
    assert snapshot_called is False
    assert len(alerts) == 1


def test_concurrent_backups_do_not_collide_on_receipt_or_retention(
    tmp_path: Path,
) -> None:
    _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    barrier = threading.Barrier(2)
    errors: list[Exception] = []
    statuses: list[str] = []
    lock = threading.Lock()

    def _run() -> None:
        try:
            barrier.wait(timeout=5.0)
            receipt = svc.backup(profile="core", force=True)
            with lock:
                statuses.append(receipt.status)
        except Exception as exc:  # pragma: no cover - asserted empty below
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=_run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15.0)

    assert errors == []
    assert statuses == ["completed", "completed"]


def test_workstation_backup_validation_env_overrides_and_failure_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Cover env parsing, corrupt receipts, db overrides & staging failures."""
    import json

    assert resolve_enabled_dbs("core", env_enabled_dbs="   ") == (
        "workstation",
        "reference",
    )
    with pytest.raises(WorkstationBackupError, match="At least one database"):
        resolve_enabled_dbs("core", dbs=[])

    monkeypatch.setenv("DITTO_TEST_INT", "42")
    assert wb_mod._env_int("DITTO_TEST_INT", 7) == 42
    monkeypatch.setenv("DITTO_TEST_INT", "not-a-number")
    assert wb_mod._env_int("DITTO_TEST_INT", 7) == 7
    monkeypatch.setenv("DITTO_TEST_INT", "-5")
    assert wb_mod._env_int("DITTO_TEST_INT", 7) == 7

    receipt_dir = tmp_path / "backups" / "workstation"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    receipt_file = receipt_dir / "latest-receipt.json"
    for payload in ("{broken json", '["not-a-dict"]'):
        receipt_file.write_text(payload, encoding="utf-8")
        assert latest_workstation_backup_receipt(tmp_path) is None

    empty_svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    assert empty_svc.state_root == tmp_path.resolve()
    assert empty_svc.backup_dir == (tmp_path / "backups" / "workstation").resolve()

    for prof, pattern in (
        ("invalid", "Unsupported backup profile"),
        ("core", "Required SQLite database"),
        ("full", "No SQLite databases found"),
    ):
        with pytest.raises(WorkstationBackupError, match=pattern):
            empty_svc.backup(profile=cast(Any, prof))

    # Seed workstation + custom db_paths override + staging failure alerts.
    _seed_workstation(tmp_path)
    custom_trading = tmp_path / "custom" / "trading.sqlite"
    custom_trading.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(tmp_path / "workstation" / "workstation.sqlite", custom_trading)
    alerts: list[tuple[str, str]] = []
    svc = WorkstationBackupService(
        _layout(tmp_path),
        db_paths={"workstation": custom_trading},
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
        on_failure_alert=lambda summary, detail: alerts.append((summary, detail)),
    )

    monkeypatch.setattr(
        svc,
        "_stage_backup_payload",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("io glitch")),
    )
    with pytest.raises(WorkstationBackupError, match="staging/archiving: io glitch"):
        svc.backup(profile="core")
    assert len(alerts) == 1
    failed_receipt = latest_workstation_backup_receipt(tmp_path)
    assert failed_receipt is not None
    assert failed_receipt["status"] == "failed"
    monkeypatch.undo()

    # Corrupt receipt -> fallback matches archive manifest; re-check free space.
    first = svc.backup(profile="core")
    assert first.status == "completed"
    assert first.archive_path is not None
    receipt_file.write_text("{corrupt", encoding="utf-8")
    skipped = svc.backup(profile="core")
    assert skipped.status == "skipped_unchanged"
    assert skipped.archive_path == first.archive_path

    monkeypatch.setattr(svc, "_estimate_source_bytes", lambda **_kw: 0)
    rechecked = svc.backup(profile="core", force=True)
    assert rechecked.status == "completed"
    assert json.loads(json.dumps(first.to_dict()))["status"] == "completed"


def test_workstation_backup_archive_helpers_and_manifest_fallbacks(
    tmp_path: Path,
) -> None:
    """Cover retention cap, stamp parsing, symlink sizing & manifest fallbacks."""
    _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    assert svc._list_all_archives(tmp_path / "no-such-dir") == []
    svc.backup_dir.mkdir(parents=True, exist_ok=True)
    (svc.backup_dir / "nested-subdir").mkdir(exist_ok=True)
    assert all(p.is_file() for p in svc._list_all_archives(svc.backup_dir))

    f1 = tmp_path / "cap" / "ditto-core-20260601T000000Z.tar.gz"
    f2 = tmp_path / "cap" / "ditto-core-20260602T000000Z.tar.gz"
    f3 = tmp_path / "cap" / "ditto-core-20260603T000000Z.tar.gz"
    f1.parent.mkdir(parents=True, exist_ok=True)
    for fp in (f1, f2, f3):
        fp.write_bytes(b"x" * 100)
    pruned = wb_mod._apply_dir_space_cap(
        [f3, f2, f1], max_dir_bytes=150, min_keep=2, newest_archive=f1
    )
    assert pruned == [f2.name]
    assert f1.exists()

    assert wb_mod._parse_stamp("not-a-stamp") is None
    non_matching = tmp_path / "plain.tar.gz"
    non_matching.write_bytes(b"abc")
    assert (
        wb_mod._extract_archive_dt(non_matching, _TEST_SPEC.archive_pattern()).tzinfo
        == UTC
    )
    assert (
        wb_mod._extract_archive_iso(non_matching, _TEST_SPEC.archive_pattern()) is None
    )
    assert wb_mod._archive_pair_bytes(tmp_path / "missing.tar.gz") == 0

    sym_dir = tmp_path / "sym-tree"
    sym_dir.mkdir(exist_ok=True)
    target_file = sym_dir / "real.txt"
    target_file.write_text("hello", encoding="utf-8")
    (sym_dir / "link.txt").symlink_to(target_file)
    assert wb_mod._tree_total_bytes(sym_dir) == 5

    bad_tar = tmp_path / "bad.tar.gz"
    bad_tar.write_bytes(b"not-gzip")
    bad_hex = wb_mod._sha256(bad_tar).removeprefix("sha256:")
    Path(f"{bad_tar}.sha256").write_text(
        f"{bad_hex}  {bad_tar.name}\n", encoding="utf-8"
    )
    assert (
        wb_mod._match_archive_manifest(
            bad_tar,
            profile="core",
            included_dbs=("workstation",),
            combined_logical_sha256="sha256:abc",
        )
        is None
    )

    no_manifest = tmp_path / "no-manifest.tar.gz"
    with tarfile.open(no_manifest, "w:gz") as tar:
        tar.add(target_file, arcname="other.txt")
    nm_hex = wb_mod._sha256(no_manifest).removeprefix("sha256:")
    Path(f"{no_manifest}.sha256").write_text(
        f"{nm_hex}  {no_manifest.name}\n", encoding="utf-8"
    )
    assert (
        wb_mod._match_archive_manifest(
            no_manifest,
            profile="core",
            included_dbs=("workstation",),
            combined_logical_sha256="sha256:abc",
        )
        is None
    )
    assert (
        wb_mod._verify_intact_candidate_archive(
            no_manifest, expected_sha256="sha256:wrong"
        )
        is None
    )
    Path(f"{no_manifest}.sha256").write_text("bad-format\n", encoding="utf-8")
    assert (
        wb_mod._verify_intact_candidate_archive(no_manifest, expected_sha256=None)
        is None
    )
    Path(f"{no_manifest}.sha256").write_text("0" * 64 + "  x\n", encoding="utf-8")
    assert (
        wb_mod._verify_intact_candidate_archive(no_manifest, expected_sha256=None)
        is None
    )


def _write_test_archive_with_sidecar(path: Path, builder: Any) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        builder(tar)
    sha = wb_mod._sha256(path).removeprefix("sha256:")
    Path(f"{path}.sha256").write_text(f"{sha}  {path.name}\n", encoding="utf-8")
    return path


def _add_tar_bytes(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    import io

    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))


def test_workstation_restore_locks_and_tar_security_guards(tmp_path: Path) -> None:
    """Cover lake writer lock, sidecar checks, and tar symlink/traversal guards."""
    import fcntl
    import json

    _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="full", include_artifacts=True)
    assert receipt.archive_path is not None

    lake_lock = tmp_path / "lake" / ".writer.lock"
    lake_lock.parent.mkdir(parents=True, exist_ok=True)
    lake_lock.write_text("", encoding="utf-8")
    with lake_lock.open("a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            with pytest.raises(WorkstationRestoreLockError, match="lake writer lock"):
                svc.restore(receipt.archive_path)
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    assert svc.restore(receipt.archive_path).status == "completed"

    with pytest.raises(WorkstationBackupError, match="does not exist"):
        svc.restore(tmp_path / "missing.tar.gz")

    no_sidecar = tmp_path / "copy.tar.gz"
    shutil.copy2(receipt.archive_path, no_sidecar)
    with pytest.raises(WorkstationBackupError, match="Missing required checksum"):
        svc.restore(no_sidecar, require_sidecar=True)

    Path(f"{no_sidecar}.sha256").write_text("not-valid-hex\n", encoding="utf-8")
    with pytest.raises(WorkstationBackupError, match="Invalid SHA-256 sidecar"):
        svc.restore(no_sidecar, require_sidecar=True)

    for filename, builder, pattern in (
        (
            "sym.tar.gz",
            lambda tar: tar.addfile(
                _make_symlink_info("dbs/link.sqlite", "/etc/passwd")
            ),
            "unsafe tar entry type",
        ),
        (
            "trav.tar.gz",
            lambda tar: _add_tar_bytes(tar, "a/../../escape.txt", b"boom"),
            "escapes target root",
        ),
        (
            "no-manifest-restore.tar.gz",
            lambda tar: tar.addfile(_make_dir_info("dbs")),
            r"missing manifest\.json",
        ),
        (
            "corrupt-manifest.tar.gz",
            lambda tar: _add_tar_bytes(tar, "manifest.json", b"{not json"),
            r"Corrupt manifest\.json",
        ),
        (
            "list-manifest.tar.gz",
            lambda tar: _add_tar_bytes(tar, "manifest.json", b"[]"),
            "must be a JSON object",
        ),
        (
            "empty-dbs.tar.gz",
            lambda tar: _add_tar_bytes(
                tar, "manifest.json", json.dumps({"databases": []}).encode("utf-8")
            ),
            "contains no databases",
        ),
    ):
        arc = _write_test_archive_with_sidecar(tmp_path / filename, builder)
        with pytest.raises(WorkstationBackupError, match=pattern):
            svc.restore(arc)

    bad_gz = tmp_path / "corrupt.tar.gz"
    bad_gz.write_bytes(b"not a gzip stream")
    bad_hex = wb_mod._sha256(bad_gz).removeprefix("sha256:")
    Path(f"{bad_gz}.sha256").write_text(f"{bad_hex}  {bad_gz.name}\n", encoding="utf-8")
    with pytest.raises(WorkstationBackupError, match="Failed to unpack"):
        svc.restore(bad_gz)


def test_workstation_restore_checksum_and_rollback_guards(tmp_path: Path) -> None:
    """Cover staged DB/extra checksum mismatches and orphan rollback cleanup."""
    import json

    _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    trading_path = tmp_path / "workstation" / "workstation.sqlite"
    trading_bytes = trading_path.read_bytes()
    trading_file_sha = wb_mod._sha256(trading_path)
    with sqlite3.connect(trading_path) as conn:
        trading_logical_sha = wb_mod._logical_sha256(conn)

    def _manifest_for(
        *,
        file_sha: str = trading_file_sha,
        logical_sha: str = trading_logical_sha,
        attachments: list[dict[str, str]] | None = None,
        combined: str = "sha256:mismatch",
    ) -> bytes:
        payload = {
            "profile": "core",
            "databases": [
                {
                    "name": "workstation",
                    "relative_path": "workstation/workstation.sqlite",
                    "archive_member": "dbs/workstation.sqlite",
                    "file_sha256": file_sha,
                    "logical_sha256": logical_sha,
                }
            ],
            "attachments": attachments or [],
            "artifacts": [],
            "combined_logical_sha256": combined,
        }
        return json.dumps(payload).encode("utf-8")

    missing_member_arc = _write_test_archive_with_sidecar(
        tmp_path / "missing-member.tar.gz",
        lambda tar: _add_tar_bytes(tar, "manifest.json", _manifest_for()),
    )
    with pytest.raises(WorkstationBackupError, match="missing declared database"):
        svc.restore(missing_member_arc)

    bad_file_sha_arc = _write_test_archive_with_sidecar(
        tmp_path / "bad-file-sha.tar.gz",
        lambda tar: (
            _add_tar_bytes(tar, "manifest.json", _manifest_for(file_sha="sha256:x")),
            _add_tar_bytes(tar, "dbs/workstation.sqlite", trading_bytes),
        ),
    )
    with pytest.raises(WorkstationBackupError, match="Staged file checksum mismatch"):
        svc.restore(bad_file_sha_arc)

    bad_logical_arc = _write_test_archive_with_sidecar(
        tmp_path / "bad-logical.tar.gz",
        lambda tar: (
            _add_tar_bytes(tar, "manifest.json", _manifest_for(logical_sha="sha256:x")),
            _add_tar_bytes(tar, "dbs/workstation.sqlite", trading_bytes),
        ),
    )
    with pytest.raises(WorkstationBackupError, match="logical SHA-256 mismatch"):
        svc.restore(bad_logical_arc)

    att_entry = {
        "relative_path": "a.txt",
        "archive_member": "attachments/a.txt",
        "file_sha256": "sha256:wrong",
    }
    missing_extra_arc = _write_test_archive_with_sidecar(
        tmp_path / "missing-extra.tar.gz",
        lambda tar: (
            _add_tar_bytes(
                tar, "manifest.json", _manifest_for(attachments=[att_entry])
            ),
            _add_tar_bytes(tar, "dbs/workstation.sqlite", trading_bytes),
        ),
    )
    with pytest.raises(WorkstationBackupError, match="missing declared file"):
        svc.restore(missing_extra_arc)

    bad_extra_sha_arc = _write_test_archive_with_sidecar(
        tmp_path / "bad-extra-sha.tar.gz",
        lambda tar: (
            _add_tar_bytes(
                tar, "manifest.json", _manifest_for(attachments=[att_entry])
            ),
            _add_tar_bytes(tar, "dbs/workstation.sqlite", trading_bytes),
            _add_tar_bytes(tar, "attachments/a.txt", b"hello"),
        ),
    )
    with pytest.raises(WorkstationBackupError, match="Archive file checksum mismatch"):
        svc.restore(bad_extra_sha_arc)

    bad_combined_arc = _write_test_archive_with_sidecar(
        tmp_path / "bad-combined.tar.gz",
        lambda tar: (
            _add_tar_bytes(tar, "manifest.json", _manifest_for(combined="sha256:bad")),
            _add_tar_bytes(tar, "dbs/workstation.sqlite", trading_bytes),
        ),
    )
    with pytest.raises(WorkstationBackupError, match="combined logical SHA-256"):
        svc.restore(bad_combined_arc)

    orphan = tmp_path / "orphan.sqlite"
    orphan.write_bytes(b"temp")
    wb_mod._rollback_sqlite_file(orphan, None)
    assert not orphan.exists()


def _make_symlink_info(name: str, linkname: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name=name)
    info.type = tarfile.SYMTYPE
    info.linkname = linkname
    return info


def _make_dir_info(name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name=name)
    info.type = tarfile.DIRTYPE
    return info


def test_restore_rolls_back_target_db_on_post_replace_verification_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fault injection: post-replace integrity/SHA failure MUST roll back 100 -> 777."""
    dbs = _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    core_receipt = svc.backup(profile="core")
    full_receipt = svc.backup(profile="full")
    assert core_receipt.archive_path is not None
    assert full_receipt.archive_path is not None

    # Mutate live ledger after backup (100 -> 777) across all DBs.
    for name, db_path in dbs.items():
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("UPDATE ledger SET val = 777 WHERE tag = ?", (name,))
            conn.commit()

    # 1. Single-DB core restore: inject post-replace SHA mismatch AFTER replace().
    orig_logical = wb_mod._logical_sha256
    post_replace_seen = 0

    def _corrupt_post_replace_core(conn: sqlite3.Connection) -> str:
        nonlocal post_replace_seen
        db_file = Path(conn.execute("PRAGMA database_list").fetchone()[2])
        if db_file == dbs["workstation"].resolve():
            post_replace_seen += 1
            return "sha256:injected-mismatch"
        return orig_logical(conn)

    monkeypatch.setattr(wb_mod, "_logical_sha256", _corrupt_post_replace_core)
    with pytest.raises(
        WorkstationBackupError, match="Post-restore verification failed"
    ):
        svc.restore(core_receipt.archive_path)
    assert post_replace_seen == 1

    # Live trading.sqlite MUST remain 777 (zero overwrite).
    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (777,)

    # 2. Multi-DB full restore: DB #1 ok, DB #2 fails post-replace -> BOTH roll back.
    post_replace_db2 = 0

    def _corrupt_post_replace_db2(conn: sqlite3.Connection) -> str:
        nonlocal post_replace_db2
        db_file = Path(conn.execute("PRAGMA database_list").fetchone()[2])
        if db_file == dbs["reference"].resolve():
            post_replace_db2 += 1
            return "sha256:injected-mismatch-db2"
        return orig_logical(conn)

    monkeypatch.setattr(wb_mod, "_logical_sha256", _corrupt_post_replace_db2)
    with pytest.raises(
        WorkstationBackupError, match="Post-restore verification failed"
    ):
        svc.restore(full_receipt.archive_path)
    assert post_replace_db2 == 1

    for db_path in dbs.values():
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (
                777,
            )


def test_restore_rolls_back_all_dbs_and_extra_trees_on_extra_tree_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fault injection: failure during extra-tree restore rolls back DBs AND files."""
    dbs = _seed_workstation(tmp_path)
    new_att_in_backup = (
        tmp_path / "workstation" / "attachments" / "acc-1" / "only-in-backup.txt"
    )
    new_att_in_backup.write_text("archived extra\n", encoding="utf-8")

    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    full_receipt = svc.backup(profile="full", include_artifacts=True)
    assert full_receipt.archive_path is not None

    # Advance live state: all 3 DBs = 777, note.txt updated, only-in-backup deleted,
    # equity.json updated.
    for name, db_path in dbs.items():
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("UPDATE ledger SET val = 777 WHERE tag = ?", (name,))
            conn.commit()
    att_note = tmp_path / "workstation" / "attachments" / "acc-1" / "note.txt"
    art_equity = tmp_path / "strategy-artifacts" / "run-1" / "equity.json"
    att_note.write_text("live broker receipt v2\n", encoding="utf-8")
    new_att_in_backup.unlink()
    art_equity.write_text('{"nav": 9.99}\n', encoding="utf-8")

    orig_copy = wb_mod._atomic_copy_file

    def _fail_on_artifacts(src: Path, dst: Path) -> None:
        if "strategy-artifacts" in dst.parts:
            raise OSError("simulated disk error while restoring strategy-artifacts")
        orig_copy(src, dst)

    monkeypatch.setattr(wb_mod, "_atomic_copy_file", _fail_on_artifacts)
    with pytest.raises(OSError, match="strategy-artifacts"):
        svc.restore(full_receipt.archive_path)

    # All 3 DBs MUST roll back to 777.
    for db_path in dbs.values():
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (
                777,
            )
    # Overwritten attachment MUST roll back, newly created attachment MUST be removed,
    # and live artifact MUST remain untouched.
    assert att_note.read_text(encoding="utf-8") == "live broker receipt v2\n"
    assert not new_att_in_backup.exists()
    assert art_equity.read_text(encoding="utf-8") == '{"nav": 9.99}\n'


def test_backup_and_restore_stage_on_target_volume_never_system_tmp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Staging dirs live under target_dir / state_root backups, never system /tmp."""
    import tempfile as stdlib_tempfile

    state_root = tmp_path / "workstation"
    ext_dest = tmp_path / "external_volume"
    _seed_workstation(state_root)
    svc = WorkstationBackupService(
        _layout(state_root),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )

    observed_dirs: list[Path | None] = []
    orig_tempdir = stdlib_tempfile.TemporaryDirectory

    def _recording_tempdir(*args: Any, **kwargs: Any) -> Any:
        raw_dir = kwargs.get("dir")
        observed_dirs.append(Path(raw_dir) if raw_dir is not None else None)
        return orig_tempdir(*args, **kwargs)

    # Even if system TMPDIR points to an unusable directory, backup & restore succeed.
    monkeypatch.setenv("TMPDIR", str(tmp_path / "unusable-system-tmp"))
    monkeypatch.setattr(wb_mod.tempfile, "TemporaryDirectory", _recording_tempdir)

    receipt = svc.backup(profile="full", dest=ext_dest, include_artifacts=True)
    assert receipt.archive_path is not None
    assert observed_dirs[-1] == ext_dest.resolve()
    assert list(ext_dest.glob(".staging-*")) == []

    restored = svc.restore(receipt.archive_path)
    assert restored.status == "completed"
    assert observed_dirs[-1] == (state_root / "backups").resolve()
    assert list((state_root / "backups").glob(".restore-staging-*")) == []


def test_restore_enforces_lake_writer_lock_creation_server_lock_and_handle_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fix lake/.writer.lock TOCTOU, idle server runtime lock, and handle close."""
    import fcntl

    dbs = _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="core", dbs=["reference"])
    assert receipt.archive_path is not None

    # 1. Active server runtime lock blocks restore even with zero open SQLite handles.
    with wb_mod.acquire_server_runtime_lock(tmp_path):
        with pytest.raises(WorkstationRestoreLockError, match="server runtime lock"):
            svc.restore(receipt.archive_path)

    # 2. When lake/.writer.lock does NOT exist beforehand, restore MUST create & lock it
    #    AND close target locked SQLite connection before replacing the target file.
    lake_lock = tmp_path / "lake" / ".writer.lock"
    assert not lake_lock.exists()

    orig_replace = WorkstationBackupService._atomic_replace_sqlite
    checks: dict[str, bool] = {
        "lake_lock_held": False,
        "conn_closed_before_replace": False,
    }

    def _inspect_during_replace(
        self: WorkstationBackupService,
        *,
        staged_path: Path,
        target_path: Path,
        expected_logical_sha256: str,
    ) -> None:
        assert lake_lock.is_file()
        with lake_lock.open("a+", encoding="utf-8") as fh:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                checks["lake_lock_held"] = True
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        orig_replace(
            self,
            staged_path=staged_path,
            target_path=target_path,
            expected_logical_sha256=expected_logical_sha256,
        )

    orig_acquire = wb_mod._acquire_exclusive_sqlite_lock
    acquired_conns: list[sqlite3.Connection] = []

    def _track_acquire(stack: Any, db_path: Path) -> sqlite3.Connection | None:
        conn = orig_acquire(stack, db_path)
        if conn is not None:
            acquired_conns.append(conn)
        return conn

    def _inspect_with_conn_check(
        self: WorkstationBackupService,
        *,
        staged_path: Path,
        target_path: Path,
        expected_logical_sha256: str,
    ) -> None:
        if acquired_conns:
            try:
                acquired_conns[-1].execute("SELECT 1")
            except sqlite3.ProgrammingError:
                checks["conn_closed_before_replace"] = True
        _inspect_during_replace(
            self,
            staged_path=staged_path,
            target_path=target_path,
            expected_logical_sha256=expected_logical_sha256,
        )

    monkeypatch.setattr(wb_mod, "_acquire_exclusive_sqlite_lock", _track_acquire)
    monkeypatch.setattr(
        WorkstationBackupService, "_atomic_replace_sqlite", _inspect_with_conn_check
    )
    assert svc.restore(receipt.archive_path).status == "completed"
    assert checks["lake_lock_held"] is True
    assert checks["conn_closed_before_replace"] is True
    assert dbs["reference"].is_file()


def test_verify_archive_and_restore_wrap_corrupt_sqlite_and_missing_manifest_keys(
    tmp_path: Path,
) -> None:
    """Valid-sidecar archives with corrupt SQLite or missing keys fail closed."""
    import hashlib
    import json

    _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )

    # 1. Corrupt non-SQLite bytes whose file_sha256 matches the manifest entry.
    corrupt_bytes = b"not-a-sqlite-database-header-at-all" * 32
    corrupt_sha = f"sha256:{hashlib.sha256(corrupt_bytes).hexdigest()}"
    corrupt_manifest = json.dumps(
        {
            "profile": "core",
            "databases": [
                {
                    "name": "workstation",
                    "relative_path": "workstation/workstation.sqlite",
                    "archive_member": "dbs/workstation.sqlite",
                    "file_sha256": corrupt_sha,
                    "logical_sha256": "sha256:ignored",
                }
            ],
            "attachments": [],
            "artifacts": [],
            "combined_logical_sha256": "sha256:ignored",
        }
    ).encode("utf-8")
    corrupt_arc = _write_test_archive_with_sidecar(
        tmp_path / "corrupt-sqlite.tar.gz",
        lambda tar: (
            _add_tar_bytes(tar, "manifest.json", corrupt_manifest),
            _add_tar_bytes(tar, "dbs/workstation.sqlite", corrupt_bytes),
        ),
    )
    assert svc.verify_archive(corrupt_arc) is False
    with pytest.raises(WorkstationBackupError):
        svc.restore(corrupt_arc)

    # 2. Manifest database entry missing required "file_sha256" key.
    trading_bytes = (tmp_path / "workstation" / "workstation.sqlite").read_bytes()
    missing_key_manifest = json.dumps(
        {
            "profile": "core",
            "databases": [
                {
                    "name": "workstation",
                    "relative_path": "workstation/workstation.sqlite",
                    "archive_member": "dbs/workstation.sqlite",
                    "logical_sha256": "sha256:ignored",
                }
            ],
            "attachments": [],
            "artifacts": [],
            "combined_logical_sha256": "sha256:ignored",
        }
    ).encode("utf-8")
    missing_key_arc = _write_test_archive_with_sidecar(
        tmp_path / "missing-file-sha.tar.gz",
        lambda tar: (
            _add_tar_bytes(tar, "manifest.json", missing_key_manifest),
            _add_tar_bytes(tar, "dbs/workstation.sqlite", trading_bytes),
        ),
    )
    assert svc.verify_archive(missing_key_arc) is False
    with pytest.raises(WorkstationBackupError):
        svc.restore(missing_key_arc)


def test_backup_post_staging_free_space_recheck_does_not_double_count_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Post-staging free-space recheck must add back same-volume staged bytes."""
    state_root = tmp_path / "workstation"
    trading_db = state_root / "workstation" / "workstation.sqlite"
    trading_db.parent.mkdir(parents=True, exist_ok=True)
    # Create a ~100 MiB SQLite DB using compressible zero blobs so backup stays fast.
    with closing(sqlite3.connect(trading_db)) as conn:
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("CREATE TABLE bulk (id INTEGER PRIMARY KEY, payload BLOB)")
        chunk = bytes(1024 * 1024)  # 1 MiB
        conn.executemany(
            "INSERT INTO bulk (id, payload) VALUES (?, ?)",
            [(idx, chunk) for idx in range(100)],
        )
        conn.commit()

    initial_free = int(2.05 * 1024**3)  # 2.05 GiB (> 2 GiB min_free_bytes)
    volume_total = 100 * 1024**3
    target_dir = state_root / "backups" / "workstation"

    def _stateful_disk_usage(path: Path) -> _FakeUsage:
        del path
        written = wb_mod._tree_total_bytes(target_dir)
        free = max(0, initial_free - written)
        return _FakeUsage(volume_total, volume_total - free, free)

    svc = WorkstationBackupService(
        _layout(state_root),
        disk_usage_fn=_stateful_disk_usage,
    )

    # Simulate DB growing by >= 1 page right as online snapshot runs so
    # staged.raw_bytes_total > estimated_raw_bytes triggers post-staging re-check.
    orig_snapshot = WorkstationBackupService._snapshot_one_db

    def _growing_snapshot(
        self: WorkstationBackupService,
        db_name: wb_mod.WorkstationDbName,
        src_path: Path,
        stage_dir: Path,
    ) -> wb_mod.DatabaseBackupEntry:
        with closing(sqlite3.connect(src_path)) as conn:
            conn.execute(
                "INSERT INTO bulk (id, payload) VALUES (9999, ?)", (b"x" * 8192,)
            )
            conn.commit()
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return orig_snapshot(self, db_name, src_path, stage_dir)

    monkeypatch.setattr(WorkstationBackupService, "_snapshot_one_db", _growing_snapshot)

    receipt = svc.backup(profile="core", dbs=["workstation"])
    assert receipt.status == "completed"
    assert receipt.succeeded is True
    assert receipt.free_bytes_before == initial_free
    assert svc.latest_receipt() is not None


def test_restore_rolls_back_all_dbs_and_attachments_on_keyboard_interrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """KeyboardInterrupt (BaseException) during extra-tree restore must roll back."""
    dbs = _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    full_receipt = svc.backup(profile="full", include_artifacts=True)
    assert full_receipt.archive_path is not None

    for name, db_path in dbs.items():
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute("UPDATE ledger SET val = 777 WHERE tag = ?", (name,))
            conn.commit()
    att_note = tmp_path / "workstation" / "attachments" / "acc-1" / "note.txt"
    att_note.write_text("live attachment before interrupt\n", encoding="utf-8")

    orig_restore_extra = wb_mod._restore_extra_tree

    def _interrupt_during_extra(
        staging: Path,
        dest_root: Path,
        entries: Any,
        *,
        rollback_dir: Path,
        replaced_files: list[tuple[Path, Path | None]],
    ) -> int:
        if "strategy-artifacts" in dest_root.parts:
            raise KeyboardInterrupt("operator Ctrl-C during restore")
        return orig_restore_extra(
            staging,
            dest_root,
            entries,
            rollback_dir=rollback_dir,
            replaced_files=replaced_files,
        )

    monkeypatch.setattr(wb_mod, "_restore_extra_tree", _interrupt_during_extra)
    with pytest.raises(KeyboardInterrupt, match="Ctrl-C"):
        svc.restore(full_receipt.archive_path)

    for db_path in dbs.values():
        with closing(sqlite3.connect(db_path)) as conn:
            assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (
                777,
            )
    assert att_note.read_text(encoding="utf-8") == "live attachment before interrupt\n"


def test_backup_and_restore_are_mutually_exclusive_during_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Concurrent backup() during restore() after first DB replace must fail closed."""
    _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    full_receipt = svc.backup(profile="full", include_artifacts=True)
    assert full_receipt.archive_path is not None

    orig_replace = WorkstationBackupService._atomic_replace_sqlite
    replaced_count = 0
    concurrent_backup_error: list[Exception] = []

    def _trigger_backup_after_first_replace(
        self: WorkstationBackupService,
        *,
        staged_path: Path,
        target_path: Path,
        expected_logical_sha256: str,
    ) -> None:
        nonlocal replaced_count
        orig_replace(
            self,
            staged_path=staged_path,
            target_path=target_path,
            expected_logical_sha256=expected_logical_sha256,
        )
        replaced_count += 1
        if replaced_count == 1:
            try:
                svc.backup(profile="full")
            except Exception as exc:
                concurrent_backup_error.append(exc)

    monkeypatch.setattr(
        WorkstationBackupService,
        "_atomic_replace_sqlite",
        _trigger_backup_after_first_replace,
    )
    restored = svc.restore(full_receipt.archive_path)
    assert restored.status == "completed"
    assert replaced_count == 3
    assert len(concurrent_backup_error) == 1
    assert isinstance(concurrent_backup_error[0], WorkstationRestoreLockError)

    # Once restore completes and releases lock, backup() succeeds again.
    monkeypatch.undo()
    post_restore_backup = svc.backup(profile="full", force=True)
    assert post_restore_backup.status == "completed"


def test_restore_preflight_free_space_check_fails_closed_before_mutation(
    tmp_path: Path,
) -> None:
    """Abort restore before extracting or mutating live DBs when free space is low."""
    dbs = _seed_workstation(tmp_path)
    backup_svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = backup_svc.backup(profile="core")
    assert receipt.archive_path is not None

    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        conn.execute("UPDATE ledger SET val = 777 WHERE id = 1")
        conn.commit()

    tight_svc = WorkstationBackupService(
        _layout(tmp_path),
        policy=WorkstationBackupPolicy(min_free_bytes=10 * 1024**3),
        disk_usage_fn=lambda _: _FakeUsage(100 * 1024**3, 99 * 1024**3, 1024),
    )
    with pytest.raises(WorkstationBackupSpaceError, match="Restore aborted"):
        tight_svc.restore(receipt.archive_path)

    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (777,)


def test_restore_rollback_preserves_rescue_dir_when_rollback_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Preserve snapshots in rescue dir when rollback itself fails (e.g. ENOSPC)."""
    import ditto_platform.foundation.storage.workstation_backup as wb

    dbs = _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="core")
    assert receipt.archive_path is not None

    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        conn.execute("UPDATE ledger SET val = 777 WHERE id = 1")
        conn.commit()

    orig_check = wb._integrity_and_row_counts

    def _fail_post_replace(conn: sqlite3.Connection) -> tuple[str, dict[str, int]]:
        db_file = conn.execute("PRAGMA database_list").fetchone()[2]
        if Path(db_file).resolve() == dbs["workstation"].resolve():
            raise RuntimeError("injected post-replace verification failure")
        return orig_check(conn)

    def _fail_rollback(_target: Path, _snap: Path | None) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(wb, "_integrity_and_row_counts", _fail_post_replace)
    monkeypatch.setattr(wb, "_rollback_sqlite_file", _fail_rollback)

    with pytest.raises(
        WorkstationBackupError,
        match=r"pre-restore snapshots preserved at .*rollback-rescue-",
    ):
        svc.restore(receipt.archive_path)

    rescue_dirs = list((tmp_path / "backups").glob("rollback-rescue-*"))
    assert len(rescue_dirs) == 1
    rescued_snaps = list(rescue_dirs[0].glob("*workstation.sqlite"))
    assert len(rescued_snaps) == 1
    with closing(sqlite3.connect(rescued_snaps[0])) as conn:
        assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (777,)


def test_restore_recovers_corrupt_header_and_corrupt_snapshot_target_dbs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disaster-recovery restore must recover corrupt live SQLite files cleanly."""
    import ditto_platform.foundation.storage.workstation_backup as wb

    dbs = _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="core")
    assert receipt.archive_path is not None

    # Case 1: Header-corrupt live DB ("file is not a database")
    dbs["workstation"].write_bytes(b"NOT_A_VALID_SQLITE_HEADER" * 128)
    restored = svc.restore(receipt.archive_path)
    assert restored.status == "completed"
    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (100,)

    # Case 2: Readable header, interior page corruption discovered during backup()
    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        conn.execute("UPDATE ledger SET val = 555 WHERE id = 1")
        conn.commit()

    def _malformed_snapshot(_src: sqlite3.Connection, _dst: Path) -> None:
        raise sqlite3.DatabaseError("database disk image is malformed")

    monkeypatch.setattr(wb, "_snapshot_live_db_for_rollback", _malformed_snapshot)
    restored2 = svc.restore(receipt.archive_path)
    assert restored2.status == "completed"
    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (100,)

    # Case 3: OperationalError (e.g. disk full) during rollback snapshot is NOT
    # misdiagnosed as corruption; restore aborts wrapped as WorkstationBackupError.
    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        conn.execute("UPDATE ledger SET val = 666 WHERE id = 1")
        conn.commit()

    def _disk_full_snapshot(_src: sqlite3.Connection, _dst: Path) -> None:
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(wb, "_snapshot_live_db_for_rollback", _disk_full_snapshot)
    with pytest.raises(WorkstationBackupError, match="database or disk is full"):
        svc.restore(receipt.archive_path)
    with closing(sqlite3.connect(dbs["workstation"])) as conn:
        assert conn.execute("SELECT val FROM ledger WHERE id = 1").fetchone() == (666,)


def test_restore_lock_acquisition_error_wrapping_and_sidecar_stat_race(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Wrap unexpected OS/SQLite lock errors and tolerate vanishing sidecars."""
    _seed_workstation(tmp_path)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="core")
    assert receipt.archive_path is not None

    def _boom_locks(_targets: object) -> object:
        raise OSError("simulated lock open failure")

    monkeypatch.setattr(svc, "_hold_restore_locks", _boom_locks)
    with pytest.raises(
        WorkstationBackupError,
        match="Workstation restore failed while acquiring locks",
    ):
        svc.restore(receipt.archive_path)

    # _sqlite_file_family_bytes skips a sidecar that vanishes between is_file and stat.
    race_db = tmp_path / "race.sqlite"
    race_db.write_bytes(b"x" * 128)
    vanished_wal = Path(f"{race_db}-wal")
    orig_is_file = Path.is_file

    def _toctou_is_file(self: Path, *, follow_symlinks: bool = True) -> bool:
        if self == vanished_wal:
            return True
        return orig_is_file(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "is_file", _toctou_is_file)
    family_bytes = wb_mod._sqlite_file_family_bytes(race_db)
    assert family_bytes == 128


def test_restore_rollback_cross_device_sidecar_and_extra_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise cross-device fallback, raw WAL restore, and extra failure isolation."""
    # 1. _restore_snapshot_file falls back to atomic copy when stat() raises OSError.
    snap_a = tmp_path / "snap_a.bin"
    snap_a.write_bytes(b"payload-a")
    dst_a = tmp_path / "target" / "dst_a.bin"
    orig_stat = Path.stat

    def _stat_oserror_on_snap_a(
        self: Path, *, follow_symlinks: bool = True
    ) -> os.stat_result:
        if self == snap_a:
            raise OSError("stat unavailable")
        return orig_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", _stat_oserror_on_snap_a)
    wb_mod._restore_snapshot_file(snap_a, dst_a)
    assert dst_a.read_bytes() == b"payload-a"
    monkeypatch.undo()

    # 2. _rollback_sqlite_file rejects missing snapshot and restores raw -wal sidecar.
    db_target = tmp_path / "live" / "trading.sqlite"
    db_target.parent.mkdir(parents=True, exist_ok=True)
    db_target.write_bytes(b"new-db")
    with pytest.raises(WorkstationBackupError, match="Rollback snapshot missing"):
        wb_mod._rollback_sqlite_file(db_target, tmp_path / "does-not-exist.sqlite")

    raw_snap = tmp_path / "snaps" / "raw.sqlite"
    raw_snap.parent.mkdir(parents=True, exist_ok=True)
    raw_snap.write_bytes(b"orig-corrupt-db")
    Path(f"{raw_snap}-wal").write_bytes(b"orig-corrupt-wal")
    wb_mod._rollback_sqlite_file(db_target, raw_snap)
    assert db_target.read_bytes() == b"orig-corrupt-db"
    assert Path(f"{db_target}-wal").read_bytes() == b"orig-corrupt-wal"

    # 3. _rollback_restored_state records extra-file error and still rolls back DBs.
    extra_target = tmp_path / "extra.txt"
    extra_snap = tmp_path / "extra.snap"
    extra_snap.write_text("old", encoding="utf-8")
    db_target2 = tmp_path / "live" / "ditto.sqlite"
    db_target2.write_bytes(b"mutated")
    db_snap2 = tmp_path / "snaps" / "ditto.sqlite"
    db_snap2.write_bytes(b"restored-ok")

    def _fail_extra(_dst: Path, _snap: Path | None) -> None:
        raise OSError("extra rollback permission denied")

    monkeypatch.setattr(wb_mod, "_rollback_extra_file", _fail_extra)
    failures = wb_mod._rollback_restored_state(
        replaced_dbs=[(db_target2, db_snap2)],
        replaced_extras=[(extra_target, extra_snap)],
        locked_conns={},
    )
    assert any("extra.txt" in msg for msg in failures)
    assert db_target2.read_bytes() == b"restored-ok"


def test_preserve_rollback_rescue_dir_edge_cases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise rescue dir empty, collision suffix, copytree fallback, and failure."""
    backup_root = tmp_path / "backups"
    backup_root.mkdir(parents=True, exist_ok=True)
    empty_dir = tmp_path / "empty_rb"
    empty_dir.mkdir()
    assert (
        wb_mod._preserve_rollback_rescue_dir(
            rollback_dir=empty_dir, backup_root=backup_root, stamp="20261216T000000Z"
        )
        is None
    )

    # Collision with existing rollback-rescue-<stamp> allocates -1 suffix.
    (backup_root / "rollback-rescue-20261216T000000Z").mkdir()
    rb1 = tmp_path / "rb1"
    rb1.mkdir()
    (rb1 / "a.sqlite").write_bytes(b"snap1")
    rescued1 = wb_mod._preserve_rollback_rescue_dir(
        rollback_dir=rb1, backup_root=backup_root, stamp="20261216T000000Z"
    )
    assert rescued1 == backup_root / "rollback-rescue-20261216T000000Z-1"
    assert (rescued1 / "a.sqlite").read_bytes() == b"snap1"

    # EXDEV replace OSError falls back to shutil.copytree.
    rb2 = tmp_path / "rb2"
    rb2.mkdir()
    (rb2 / "b.sqlite").write_bytes(b"snap2")

    def _fail_replace(self: Path, target: Any) -> Path:
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(Path, "replace", _fail_replace)
    rescued2 = wb_mod._preserve_rollback_rescue_dir(
        rollback_dir=rb2, backup_root=backup_root, stamp="20261216T000001Z"
    )
    assert rescued2 == backup_root / "rollback-rescue-20261216T000001Z"
    assert (rescued2 / "b.sqlite").read_bytes() == b"snap2"

    # Both replace and copytree failing returns None without raising.
    def _fail_copytree(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copytree", _fail_copytree)
    assert (
        wb_mod._preserve_rollback_rescue_dir(
            rollback_dir=rb2, backup_root=backup_root, stamp="20261216T000002Z"
        )
        is None
    )


def test_b16_core_backup_outlook_fails_closed_when_selected_db_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B16 #1: core_backup_outlook must fail closed when a selected DB is missing."""
    dbs = _seed_workstation(tmp_path)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)
    dbs["reference"].unlink()

    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    with pytest.raises(WorkstationBackupError, match="Missing required core backup"):
        svc.core_backup_outlook()


def test_b16_invalid_enabled_dbs_records_failure_receipt_and_fires_alert(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B16 #2: invalid DITTO_BACKUP_ENABLED_DBS writes failure receipt + alerts."""
    _seed_workstation(tmp_path)
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "workstaton")
    alerts: list[tuple[str, str]] = []
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
        on_failure_alert=lambda summary, detail: alerts.append((summary, detail)),
    )
    with pytest.raises(WorkstationBackupError, match="Unknown backup database"):
        svc.backup(profile="core")

    assert len(alerts) == 1
    assert "workstaton" in alerts[0][1]
    latest = latest_workstation_backup_receipt(tmp_path)
    assert latest is not None
    assert latest["status"] == "failed"
    assert "workstaton" in str(latest["error"])


def test_b16_restore_receipt_reports_untouched_dbs_for_partial_restore(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B16 #3: WorkstationRestoreReceipt surfaces untouched_dbs explicitly."""
    _seed_workstation(tmp_path)
    monkeypatch.delenv("DITTO_BACKUP_ENABLED_DBS", raising=False)
    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    core_receipt = svc.backup(profile="core")
    assert core_receipt.archive_path is not None
    restored = svc.restore(core_receipt.archive_path)
    assert restored.restored_dbs == ("workstation", "reference")
    assert restored.untouched_dbs == ("lake_catalog",)
    assert restored.to_dict()["untouched_dbs"] == ["lake_catalog"]


def test_b16_full_profile_ignores_core_env_enabled_dbs_strictness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B16 #4: --profile full must not inherit core DITTO_BACKUP_ENABLED_DBS."""
    dbs = _seed_workstation(tmp_path)
    dbs["lake_catalog"].unlink()
    monkeypatch.setenv("DITTO_BACKUP_ENABLED_DBS", "workstation,reference,lake_catalog")

    svc = WorkstationBackupService(
        _layout(tmp_path),
        disk_usage_fn=lambda _: _FakeUsage(10**12, 10**11, 50 * 1024**3),
    )
    receipt = svc.backup(profile="full")
    assert receipt.status == "completed"
    assert receipt.included_dbs == ("workstation", "reference")
