"""
Online hot-backup and read-only integrity verification for ``ditto.sqlite``.

Uses Python's stdlib SQLite Online Backup API (safe under concurrent WAL
readers/writers), verifies ``PRAGMA integrity_check`` on the snapshot before
atomic compression, compresses exclusively with stdlib Gzip (100% restorable
inside shell-less distroless containers without external binaries), and enforces
rolling retention.
"""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import sqlite3
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, Literal

__all__ = [
    "DEFAULT_BACKUP_RETENTION_DAYS",
    "DEFAULT_MAX_BACKUP_BYTES",
    "SQLiteBackupReceipt",
    "SQLiteBackupService",
]

DEFAULT_BACKUP_RETENTION_DAYS: Final[int] = 30
DEFAULT_MAX_BACKUP_BYTES: Final[int] = 10 * 1024 * 1024

type BackupCompression = Literal["zstd", "gzip"]


@dataclass(frozen=True, slots=True)
class SQLiteBackupReceipt:
    """Immutable receipt returned after a verified online hot backup."""

    backup_path: Path
    source_db_path: Path
    compression: BackupCompression
    raw_bytes: int
    compressed_bytes: int
    sha256: str
    integrity_ok: bool
    duration_ms: float
    created_at: str

    def to_dict(self) -> dict[str, object]:
        """Serialize receipt to JSON-friendly dictionary."""
        return {
            "backup_path": str(self.backup_path),
            "source_db_path": str(self.source_db_path),
            "compression": self.compression,
            "raw_bytes": self.raw_bytes,
            "compressed_bytes": self.compressed_bytes,
            "sha256": self.sha256,
            "integrity_ok": self.integrity_ok,
            "duration_ms": round(self.duration_ms, 2),
            "created_at": self.created_at,
        }


def _check_sqlite_integrity(db_path: Path) -> bool:
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    try:
        rows = conn.execute("PRAGMA integrity_check").fetchall()
        return [str(row[0]) for row in rows] == ["ok"]
    finally:
        conn.close()


def _detect_zstd_binary() -> str | None:
    return shutil.which("zstd")


def _compress_file(
    raw_path: Path,
    dest_dir: Path,
    stem: str,
) -> tuple[Path, BackupCompression]:
    final_path = dest_dir / f"{stem}.sqlite.gz"
    tmp_path = dest_dir / f".{stem}.sqlite.gz.tmp"
    try:
        with (
            raw_path.open("rb") as src,
            gzip.open(tmp_path, "wb", compresslevel=6) as dst,
        ):
            shutil.copyfileobj(src, dst)
        with tmp_path.open("rb") as fh:
            os.fsync(fh.fileno())
        tmp_path.replace(final_path)
        return final_path, "gzip"
    finally:
        tmp_path.unlink(missing_ok=True)


def _decompress_to_file(backup_path: Path, raw_target: Path) -> None:
    if backup_path.suffix == ".zst":
        zstd_bin = _detect_zstd_binary()
        if zstd_bin is None:
            msg = f"Cannot decompress {backup_path.name}: zstd binary not installed"
            raise RuntimeError(msg)
        subprocess.run(  # noqa: S603 - fixed local zstd invocation
            [zstd_bin, "-d", "-q", "-f", "-o", str(raw_target), str(backup_path)],
            check=True,
            capture_output=True,
        )
        return
    if backup_path.suffix == ".gz":
        with gzip.open(backup_path, "rb") as src, raw_target.open("wb") as dst:
            shutil.copyfileobj(src, dst)
        return
    shutil.copy2(backup_path, raw_target)


class SQLiteBackupService:
    """Online hot backup, integrity verification, restore, and retention manager."""

    def __init__(self, db_path: Path, backup_dir: Path) -> None:
        self._db_path = db_path
        self._backup_dir = backup_dir
        self._backup_dir.mkdir(parents=True, exist_ok=True)

    @property
    def backup_dir(self) -> Path:
        """Return directory holding compressed rolling backups."""
        return self._backup_dir

    def create_backup(
        self,
        *,
        retention_days: int = DEFAULT_BACKUP_RETENTION_DAYS,
    ) -> SQLiteBackupReceipt:
        """Create an atomic verified online hot backup and prune expired archives."""
        started = time.perf_counter()
        if not self._db_path.is_file():
            msg = f"SQLite database does not exist: {self._db_path}"
            raise FileNotFoundError(msg)

        now = datetime.now(UTC)
        stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        stem = f"ditto-{stamp}"

        with tempfile.TemporaryDirectory(prefix="ditto-sqlite-backup-") as tmp_dir:
            raw_snapshot = Path(tmp_dir) / f"{stem}.sqlite"
            src_conn = sqlite3.connect(
                f"file:{self._db_path.as_posix()}?mode=ro",
                uri=True,
                timeout=30.0,
            )
            dst_conn = sqlite3.connect(raw_snapshot, timeout=30.0)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()

            integrity_ok = _check_sqlite_integrity(raw_snapshot)
            if not integrity_ok:
                msg = (
                    "Online backup snapshot failed PRAGMA integrity_check: "
                    f"{self._db_path}"
                )
                raise RuntimeError(msg)

            raw_bytes = raw_snapshot.stat().st_size
            backup_path, compression = _compress_file(
                raw_snapshot, self._backup_dir, stem
            )

        compressed_bytes = backup_path.stat().st_size
        digest = hashlib.sha256(backup_path.read_bytes()).hexdigest()
        if retention_days > 0:
            self.prune_old_backups(retention_days=retention_days)

        duration_ms = (time.perf_counter() - started) * 1000.0
        return SQLiteBackupReceipt(
            backup_path=backup_path,
            source_db_path=self._db_path,
            compression=compression,
            raw_bytes=raw_bytes,
            compressed_bytes=compressed_bytes,
            sha256=digest,
            integrity_ok=integrity_ok,
            duration_ms=duration_ms,
            created_at=now.isoformat(),
        )

    def verify_backup(self, backup_path: Path) -> bool:
        """Decompress one archive and verify ``PRAGMA integrity_check``."""
        if not backup_path.is_file():
            return False
        with tempfile.TemporaryDirectory(prefix="ditto-sqlite-verify-") as tmp_dir:
            restored = Path(tmp_dir) / "verify.sqlite"
            try:
                _decompress_to_file(backup_path, restored)
                return _check_sqlite_integrity(restored)
            except (OSError, sqlite3.Error, subprocess.SubprocessError, RuntimeError):
                return False

    def restore_backup(self, backup_path: Path, target_db_path: Path) -> Path:
        """Restore a verified backup archive atomically, refusing active locks."""
        target_db_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=target_db_path.parent,
            prefix=f".{target_db_path.name}.restore.",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_target = Path(tmp_name)
        sidecars = (
            Path(f"{target_db_path}-wal"),
            Path(f"{target_db_path}-shm"),
            Path(f"{target_db_path}-journal"),
        )
        probe: sqlite3.Connection | None = None
        try:
            _decompress_to_file(backup_path, tmp_target)
            if not _check_sqlite_integrity(tmp_target):
                msg = (
                    "Backup archive failed integrity check during restore: "
                    f"{backup_path}"
                )
                raise RuntimeError(msg)
            if target_db_path.is_file():
                probe = sqlite3.connect(
                    str(target_db_path), timeout=0.0, isolation_level=None
                )
                try:
                    probe.execute("PRAGMA busy_timeout = 0")
                    probe.execute("PRAGMA locking_mode = EXCLUSIVE")
                    probe.execute("BEGIN EXCLUSIVE")
                    probe.execute("COMMIT")
                except sqlite3.OperationalError as exc:
                    msg = (
                        "Refusing restore: target SQLite database has an active "
                        f"connection or write lock ({target_db_path})"
                    )
                    raise RuntimeError(msg) from exc
            for sidecar in sidecars:
                sidecar.unlink(missing_ok=True)
            tmp_target.replace(target_db_path)
            for sidecar in sidecars:
                sidecar.unlink(missing_ok=True)
            return target_db_path
        finally:
            if probe is not None:
                probe.close()
            tmp_target.unlink(missing_ok=True)

    def list_backups(self) -> list[Path]:
        """List backup archives sorted newest first."""
        candidates = [
            path
            for path in self._backup_dir.iterdir()
            if path.is_file()
            and path.name.startswith("ditto-")
            and path.name.endswith((".sqlite.zst", ".sqlite.gz", ".sqlite"))
        ]
        return sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True)

    def prune_old_backups(
        self,
        *,
        retention_days: int = DEFAULT_BACKUP_RETENTION_DAYS,
    ) -> list[Path]:
        """Remove backup archives older than ``retention_days``."""
        cutoff = (datetime.now(UTC) - timedelta(days=retention_days)).timestamp()
        pruned: list[Path] = []
        for path in self.list_backups():
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                pruned.append(path)
        return pruned
