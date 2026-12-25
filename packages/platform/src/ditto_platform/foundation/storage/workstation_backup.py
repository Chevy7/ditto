"""
Generic tiered storage-budget SQLite hot backup & fail-closed restore service.

All domain-specific database lists, relative state paths, archive filename
prefixes, and environment variable names are injected via
:class:`WorkstationBackupSpec`, keeping ``ditto_platform`` 100% domain-agnostic.
"""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
import time
import uuid
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import ExitStack, closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal

from ditto_platform.exceptions import PlatformError
from ditto_platform.foundation.concurrency.filelock import FileLockManager
from ditto_platform.foundation.observability import logger
from ditto_platform.foundation.storage.sqlite_backup import (
    _integrity_and_row_counts,
    _logical_sha256,
    _sha256,
)

__all__ = [
    "DEFAULT_GFS_DAILY_KEEP",
    "DEFAULT_GFS_WEEKLY_KEEP",
    "DEFAULT_MAX_DIR_BYTES",
    "DEFAULT_MIN_FREE_BYTES",
    "DEFAULT_MIN_KEEP_ARCHIVES",
    "SERVER_RUNTIME_LOCK_RELPATH",
    "BackupProfile",
    "DatabaseBackupEntry",
    "WorkstationBackupError",
    "WorkstationBackupLayout",
    "WorkstationBackupPolicy",
    "WorkstationBackupReceipt",
    "WorkstationBackupService",
    "WorkstationBackupSpaceError",
    "WorkstationBackupSpec",
    "WorkstationDbName",
    "WorkstationRestoreLockError",
    "WorkstationRestoreReceipt",
    "acquire_server_runtime_lock",
    "latest_workstation_backup_receipt",
    "resolve_enabled_dbs",
    "server_runtime_lock_path",
]

type BackupProfile = Literal["core", "full"]
type WorkstationDbName = str

DEFAULT_GFS_DAILY_KEEP: Final[int] = 7
DEFAULT_GFS_WEEKLY_KEEP: Final[int] = 4
DEFAULT_MAX_DIR_BYTES: Final[int] = 500 * 1024 * 1024  # 500 MiB
DEFAULT_MIN_FREE_BYTES: Final[int] = 2 * 1024 * 1024 * 1024  # 2 GiB
DEFAULT_MIN_KEEP_ARCHIVES: Final[int] = 2
_MANIFEST_SCHEMA_VERSION: Final[int] = 1
_RECEIPT_FILENAME: Final[str] = "latest-receipt.json"
_SHA256_HEX_LENGTH: Final[int] = 64
SERVER_RUNTIME_LOCK_RELPATH: Final[Path] = Path("runtime/.server.lock")


class WorkstationBackupError(PlatformError):
    """Base fail-closed error for workstation backup/restore operations."""


class WorkstationBackupSpaceError(WorkstationBackupError):
    """Raised when target volume free space breaches the pre-flight breaker."""


class WorkstationRestoreLockError(WorkstationBackupError):
    """Raised when an active write lock prevents safe workstation restore."""


type DiskUsageFn = Callable[[Path], Any]
type AlertCallback = Callable[[str, str], object]


@dataclass(frozen=True, slots=True)
class WorkstationBackupSpec:
    """Domain-injected database manifest, relative paths, and archive naming."""

    all_dbs: tuple[str, ...]
    default_core_dbs: tuple[str, ...]
    db_relative_paths: Mapping[str, Path]
    attachments_relpath: Path = Path("attachments")
    artifacts_relpath: Path = Path("artifacts")
    artifacts_member_prefix: str = "artifacts"
    backup_dir_relpath: Path = Path("backups")
    backup_workspace_relpath: Path = Path("backups")
    server_lock_relpath: Path = SERVER_RUNTIME_LOCK_RELPATH
    archive_prefix: str = "backup"
    env_enabled_dbs: str = "BACKUP_ENABLED_DBS"
    env_max_dir_bytes: str = "BACKUP_MAX_DIR_BYTES"
    env_min_free_bytes: str = "BACKUP_MIN_FREE_BYTES"

    def archive_pattern(self) -> re.Pattern[str]:
        """Compile regex matching archives produced under this specification."""
        escaped = re.escape(self.archive_prefix)
        return re.compile(
            rf"^{escaped}-(?P<profile>core|full)"
            r"-(?P<stamp>\d{8}T\d{6}(?:\d{6})?Z)\.tar\.gz$"
        )


@dataclass(frozen=True, slots=True)
class WorkstationBackupLayout:
    """Explicit state/lake root and domain specification for backup & restore."""

    state_root: Path
    spec: WorkstationBackupSpec
    lake_root: Path | None = None


@dataclass(frozen=True, slots=True)
class WorkstationBackupPolicy:
    """Retention and storage-budget guardrails for workstation backups."""

    max_dir_bytes: int | None = None
    min_free_bytes: int | None = None
    gfs_daily_keep: int = DEFAULT_GFS_DAILY_KEEP
    gfs_weekly_keep: int = DEFAULT_GFS_WEEKLY_KEEP
    min_keep_archives: int = DEFAULT_MIN_KEEP_ARCHIVES


def _validate_db_name(name: str, spec: WorkstationBackupSpec) -> WorkstationDbName:
    if name in spec.all_dbs:
        return name
    raise WorkstationBackupError(f"Unknown DB in manifest: {name!r}")


@dataclass(frozen=True, slots=True)
class DatabaseBackupEntry:
    """Integrity and logical identity for one backed-up SQLite database."""

    name: WorkstationDbName
    relative_path: str
    archive_member: str
    raw_bytes: int
    file_sha256: str
    logical_sha256: str
    integrity_check: str
    table_row_counts: dict[str, int]

    def to_dict(self) -> dict[str, object]:
        """Serialize entry into a JSON-compatible manifest dictionary."""
        return {
            "name": self.name,
            "relative_path": self.relative_path,
            "archive_member": self.archive_member,
            "raw_bytes": self.raw_bytes,
            "file_sha256": self.file_sha256,
            "logical_sha256": self.logical_sha256,
            "integrity_check": self.integrity_check,
            "table_row_counts": dict(self.table_row_counts),
        }


@dataclass(frozen=True, slots=True)
class WorkstationBackupReceipt:
    """Structured receipt emitted by ``backup_workstation``."""

    status: Literal["completed", "skipped_unchanged", "failed"]
    profile: BackupProfile
    included_dbs: tuple[WorkstationDbName, ...]
    archive_path: Path | None
    checksum_path: Path | None
    compression: Literal["gzip"]
    raw_bytes: int
    compressed_bytes: int
    combined_logical_sha256: str
    archive_sha256: str | None
    skipped_unchanged: bool
    attachments_count: int
    artifacts_count: int
    pruned_archives: tuple[str, ...]
    retained_archives: int
    dir_total_bytes: int
    free_bytes_before: int
    duration_ms: float
    created_at: str
    checked_at: str
    error: str | None = None

    @property
    def succeeded(self) -> bool:
        """Return whether the backup completed or safely skipped unchanged data."""
        return self.status in {"completed", "skipped_unchanged"}

    def to_dict(self) -> dict[str, object]:
        """Serialize receipt into a JSON-compatible dictionary."""
        return {
            "status": self.status,
            "profile": self.profile,
            "included_dbs": list(self.included_dbs),
            "archive_path": str(self.archive_path) if self.archive_path else None,
            "checksum_path": str(self.checksum_path) if self.checksum_path else None,
            "compression": self.compression,
            "raw_bytes": self.raw_bytes,
            "compressed_bytes": self.compressed_bytes,
            "combined_logical_sha256": self.combined_logical_sha256,
            "archive_sha256": self.archive_sha256,
            "skipped_unchanged": self.skipped_unchanged,
            "attachments_count": self.attachments_count,
            "artifacts_count": self.artifacts_count,
            "pruned_archives": list(self.pruned_archives),
            "retained_archives": self.retained_archives,
            "dir_total_bytes": self.dir_total_bytes,
            "free_bytes_before": self.free_bytes_before,
            "duration_ms": round(self.duration_ms, 2),
            "created_at": self.created_at,
            "checked_at": self.checked_at,
            "error": self.error,
        }


@dataclass(frozen=True, slots=True)
class WorkstationRestoreReceipt:
    """Structured receipt emitted by ``restore_workstation``."""

    status: Literal["completed"]
    profile: str
    archive_path: Path
    state_root: Path
    restored_dbs: tuple[str, ...]
    logical_hashes: dict[str, str]
    attachments_restored: int
    artifacts_restored: int
    duration_ms: float
    restored_at: str
    untouched_dbs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize restore receipt into a JSON-compatible dictionary."""
        return {
            "status": self.status,
            "profile": self.profile,
            "archive_path": str(self.archive_path),
            "state_root": str(self.state_root),
            "restored_dbs": list(self.restored_dbs),
            "untouched_dbs": list(self.untouched_dbs),
            "logical_hashes": dict(self.logical_hashes),
            "attachments_restored": self.attachments_restored,
            "artifacts_restored": self.artifacts_restored,
            "duration_ms": round(self.duration_ms, 2),
            "restored_at": self.restored_at,
        }


@dataclass(frozen=True, slots=True)
class _StagedBackupPayload:
    db_entries: tuple[DatabaseBackupEntry, ...]
    missing_dbs: tuple[WorkstationDbName, ...]
    attachment_entries: tuple[dict[str, object], ...]
    attachment_files: tuple[tuple[str, Path], ...]
    artifact_entries: tuple[dict[str, object], ...]
    artifact_files: tuple[tuple[str, Path], ...]
    raw_bytes_total: int
    combined_logical_sha256: str


@dataclass(frozen=True, slots=True)
class _VerifiedRestorePlan:
    profile: str
    staged_dbs: tuple[tuple[WorkstationDbName, Path, Path, str], ...]
    manifest_attachments: tuple[dict[str, object], ...]
    manifest_artifacts: tuple[dict[str, object], ...]


def resolve_enabled_dbs(
    profile: BackupProfile,
    *,
    spec: WorkstationBackupSpec,
    dbs: Sequence[str] | None = None,
    env_enabled_dbs: str | None = None,
) -> tuple[WorkstationDbName, ...]:
    """Resolve and validate the ordered SQLite database set for ``profile``."""
    raw_items: list[str]
    if dbs is not None:
        raw_items = [
            token.strip().lower()
            for entry in dbs
            for token in entry.split(",")
            if token.strip()
        ]
    elif profile == "full":
        return spec.all_dbs
    else:
        raw_env = (
            env_enabled_dbs
            if env_enabled_dbs is not None
            else os.getenv(spec.env_enabled_dbs, "")
        )
        raw_items = [
            token.strip().lower() for token in raw_env.split(",") if token.strip()
        ]
        if not raw_items:
            return spec.default_core_dbs

    if not raw_items:
        raise WorkstationBackupError("At least one database must be enabled for backup")

    unknown = [name for name in raw_items if name not in spec.all_dbs]
    if unknown:
        allowed = ", ".join(spec.all_dbs)
        raise WorkstationBackupError(
            f"Unknown backup database(s): {', '.join(unknown)} (allowed: {allowed})"
        )

    selected = set(raw_items)
    return tuple(name for name in spec.all_dbs if name in selected)


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        parsed = int(raw)
    except ValueError:
        return default
    return parsed if parsed >= 0 else default


def _default_backup_dir(state_root: Path, spec: WorkstationBackupSpec) -> Path:
    return state_root / spec.backup_dir_relpath


def _required_free_bytes(raw_bytes_total: int, min_free_bytes: int) -> int:
    """Free space a backup needs: the policy floor or twice the raw size."""
    return max(min_free_bytes, raw_bytes_total * 2)


def server_runtime_lock_path(
    state_root: Path,
    *,
    lock_relpath: Path = SERVER_RUNTIME_LOCK_RELPATH,
) -> Path:
    """Return the runtime lock file path marking an active server process."""
    return state_root.expanduser().resolve(strict=False) / lock_relpath


@contextmanager
def acquire_server_runtime_lock(
    state_root: Path,
    *,
    lock_relpath: Path = SERVER_RUNTIME_LOCK_RELPATH,
) -> Generator[Path]:
    """
    Hold a shared non-blocking flock while a server process is running.

    ``WorkstationBackupService.restore()`` acquires ``LOCK_EX | LOCK_NB`` on the
    same file, failing closed whenever any server process is alive. The kernel
    automatically releases ``flock`` on process crash/``SIGKILL``, avoiding
    stale-PID false positives.
    """
    lock_path = server_runtime_lock_path(state_root, lock_relpath=lock_relpath)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise WorkstationRestoreLockError(
                "Cannot acquire server runtime lock while restore is active "
                f"({lock_path})"
            ) from exc
        try:
            yield lock_path
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def latest_workstation_backup_receipt(
    state_root: Path,
    *,
    backup_dir: Path | None = None,
    spec: WorkstationBackupSpec | None = None,
) -> dict[str, Any] | None:
    """Read the persisted ``latest-receipt.json`` for ``state_root`` if present."""
    if backup_dir is not None:
        resolved_dir = backup_dir.expanduser().resolve(strict=False)
    elif spec is not None:
        resolved_dir = _default_backup_dir(
            state_root.expanduser().resolve(strict=False), spec
        )
    else:
        resolved_dir = state_root.expanduser().resolve(strict=False) / "backups"
    path = resolved_dir / _RECEIPT_FILENAME
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


class WorkstationBackupService:
    """Tiered workstation hot-backup and fail-closed restore coordinator."""

    def __init__(
        self,
        layout: WorkstationBackupLayout,
        *,
        backup_dir: Path | None = None,
        policy: WorkstationBackupPolicy | None = None,
        db_paths: Mapping[WorkstationDbName, Path] | None = None,
        disk_usage_fn: DiskUsageFn | None = None,
        clock: Callable[[], datetime] | None = None,
        on_failure_alert: AlertCallback | None = None,
    ) -> None:
        cfg = policy or WorkstationBackupPolicy()
        self._spec = layout.spec
        self._archive_re = layout.spec.archive_pattern()
        self._state_root = layout.state_root.expanduser().resolve(strict=False)
        self._lake_root = (
            layout.lake_root.expanduser().resolve(strict=False)
            if layout.lake_root is not None
            else self._state_root / "lake"
        )
        self._db_paths: dict[WorkstationDbName, Path] = {
            name: self._state_root / rel
            for name, rel in self._spec.db_relative_paths.items()
        }
        if db_paths:
            for name, override in db_paths.items():
                self._db_paths[name] = override.expanduser().resolve(strict=False)
        self._default_backup_dir = (
            backup_dir.expanduser().resolve(strict=False)
            if backup_dir is not None
            else _default_backup_dir(self._state_root, self._spec)
        )
        self._max_dir_bytes = (
            _env_int(self._spec.env_max_dir_bytes, DEFAULT_MAX_DIR_BYTES)
            if cfg.max_dir_bytes is None
            else cfg.max_dir_bytes
        )
        self._min_free_bytes = (
            _env_int(self._spec.env_min_free_bytes, DEFAULT_MIN_FREE_BYTES)
            if cfg.min_free_bytes is None
            else cfg.min_free_bytes
        )
        self._gfs_daily_keep = max(1, cfg.gfs_daily_keep)
        self._gfs_weekly_keep = max(0, cfg.gfs_weekly_keep)
        self._min_keep_archives = max(1, cfg.min_keep_archives)
        self._disk_usage_fn: DiskUsageFn = disk_usage_fn or shutil.disk_usage
        self._clock = clock or (lambda: datetime.now(UTC))
        self._on_failure_alert = on_failure_alert

    @property
    def state_root(self) -> Path:
        """Return resolved workstation state root directory."""
        return self._state_root

    @property
    def backup_dir(self) -> Path:
        """Return default local workstation backup archive directory."""
        return self._default_backup_dir

    def db_path(self, name: WorkstationDbName) -> Path:
        """Return resolved filesystem path for a managed workstation SQLite DB."""
        return self._db_paths[name]

    def core_backup_outlook(self) -> tuple[int, int, int]:
        """Size, required free space and free space of a ``core`` backup now."""
        selected = resolve_enabled_dbs("core", spec=self._spec)
        sources: list[tuple[WorkstationDbName, Path]] = []
        missing: list[str] = []
        for name in selected:
            path = self._db_paths[name]
            if path.is_file():
                sources.append((name, path))
            else:
                missing.append(f"{name} ({path})")
        if missing:
            raise WorkstationBackupError(
                "Missing required core backup database(s): " + ", ".join(missing)
            )
        estimated = self._estimate_source_bytes(
            db_sources=sources, profile="core", include_artifacts=False
        )
        volume = self._default_backup_dir
        if not volume.is_dir():
            volume = self._state_root
        return (
            estimated,
            _required_free_bytes(estimated, self._min_free_bytes),
            int(self._disk_usage_fn(volume).free),
        )

    def list_archives(
        self,
        *,
        profile: BackupProfile | None = None,
    ) -> list[Path]:
        """Return retained workstation backup archives sorted newest-first."""
        if profile is None:
            return self._list_all_archives(self._default_backup_dir)
        return self._list_profile_archives(self._default_backup_dir, profile)

    def latest_receipt(self) -> dict[str, Any] | None:
        """Read ``latest-receipt.json`` from this service's default backup directory."""
        return latest_workstation_backup_receipt(
            self._state_root,
            backup_dir=self._default_backup_dir,
        )

    def verify_archive(
        self,
        archive_path: Path,
        *,
        require_sidecar: bool = True,
    ) -> bool:
        """Verify sidecar checksum, manifest, DB integrity, and logical hashes."""
        resolved = archive_path.expanduser().resolve(strict=False)
        try:
            _verify_archive_sidecar(resolved, require_sidecar=require_sidecar)
            staging_parent = self._default_backup_dir
            staging_parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(
                prefix=".verify-staging-",
                dir=staging_parent,
            ) as tmp:
                staging = Path(tmp) / "extracted"
                staging.mkdir(parents=True, exist_ok=True)
                _safe_extract_tar_gz(resolved, staging)
                self._verify_staged_restore_plan(
                    staging=staging,
                    requested_db_filter=None,
                )
        except (
            WorkstationBackupError,
            OSError,
            sqlite3.Error,
            KeyError,
            TypeError,
            ValueError,
        ):
            return False
        return True

    def _backup_workspace_dir(self) -> Path:
        """Return the single authoritative directory for backup locks and staging."""
        return self._state_root / self._spec.backup_workspace_relpath

    def backup(
        self,
        *,
        profile: BackupProfile = "core",
        dbs: Sequence[str] | None = None,
        dest: Path | None = None,
        include_artifacts: bool = False,
        force: bool = False,
        max_dir_bytes: int | None = None,
        min_free_bytes: int | None = None,
    ) -> WorkstationBackupReceipt:
        """Create a verified tiered hot backup subject to all 4 storage guardrails."""
        if profile not in {"core", "full"}:
            raise WorkstationBackupError(
                f"Unsupported backup profile: {profile!r} (expected 'core' or 'full')"
            )

        started = time.perf_counter()
        now = self._clock().astimezone(UTC)
        now_iso = now.isoformat()
        target_dir = (
            dest.expanduser().resolve(strict=False)
            if dest is not None
            else self._default_backup_dir
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        effective_max_dir = (
            self._max_dir_bytes if max_dir_bytes is None else max_dir_bytes
        )
        effective_min_free = (
            self._min_free_bytes if min_free_bytes is None else min_free_bytes
        )

        selected_dbs = self._resolve_selected_dbs_or_fail(
            profile=profile,
            dbs=dbs,
            target_dir=target_dir,
            now_iso=now_iso,
        )
        ws_backup_lock = self._backup_workspace_dir() / "workstation_backup.lock"
        with ExitStack() as lock_stack:
            # Shared non-blocking flock allows concurrent backups to serialize on
            # ``target_dir`` while failing closed immediately if ``restore()`` holds
            # ``LOCK_EX`` on the same workstation backup lock.
            _acquire_nonblocking_flock(
                lock_stack,
                ws_backup_lock,
                shared=True,
                error_message=(
                    "Cannot start workstation backup while restore holds "
                    f"{ws_backup_lock}"
                ),
            )
            target_lock_name = (
                "workstation_backup_dest"
                if (target_dir / "workstation_backup.lock").resolve(strict=False)
                == ws_backup_lock.resolve(strict=False)
                else "workstation_backup"
            )
            lock_stack.enter_context(
                FileLockManager(target_dir).acquire(target_lock_name, timeout=30.0)
            )

            explicit_db_selection = dbs is not None or (
                profile == "core"
                and bool(os.getenv(self._spec.env_enabled_dbs, "").strip())
            )
            db_sources, missing_dbs = self._resolve_source_dbs(
                profile=profile,
                selected_dbs=selected_dbs,
                explicit_dbs=explicit_db_selection,
                target_dir=target_dir,
                now_iso=now_iso,
            )
            source_names = tuple(name for name, _ in db_sources)
            use_artifacts = include_artifacts and profile == "full"

            # Pre-flight free-space check BEFORE writing any staging snapshot.
            estimated_raw_bytes = self._estimate_source_bytes(
                db_sources=db_sources,
                profile=profile,
                include_artifacts=use_artifacts,
            )
            free_bytes = self._check_free_space_breaker(
                target_dir=target_dir,
                profile=profile,
                included_dbs=source_names,
                raw_bytes_total=estimated_raw_bytes,
                min_free_bytes=effective_min_free,
                now_iso=now_iso,
            )

            try:
                with tempfile.TemporaryDirectory(
                    prefix=".staging-backup-",
                    dir=target_dir,
                ) as tmp:
                    stage_root = Path(tmp)
                    db_stage_dir = stage_root / "dbs"
                    db_stage_dir.mkdir(parents=True, exist_ok=True)
                    staged = self._stage_backup_payload(
                        profile=profile,
                        db_sources=db_sources,
                        missing_dbs=missing_dbs,
                        stage_root=stage_root,
                        db_stage_dir=db_stage_dir,
                        include_artifacts=use_artifacts,
                    )
                    included_names = tuple(entry.name for entry in staged.db_entries)

                    if not force:
                        skipped = self._try_skip_unchanged(
                            target_dir=target_dir,
                            profile=profile,
                            staged=staged,
                            started=started,
                            now_iso=now_iso,
                            free_bytes_before=free_bytes,
                        )
                        if skipped is not None:
                            return skipped

                    if staged.raw_bytes_total > estimated_raw_bytes:
                        # Staging lives on ``target_dir``; add back already-staged bytes
                        # so same-volume free space is not double-counted, and keep
                        # pre-staging ``free_bytes`` intact for the receipt.
                        self._check_free_space_breaker(
                            target_dir=target_dir,
                            profile=profile,
                            included_dbs=included_names,
                            raw_bytes_total=staged.raw_bytes_total,
                            min_free_bytes=effective_min_free,
                            now_iso=now_iso,
                            staged_bytes_on_target=staged.raw_bytes_total,
                        )
                    archive_path, checksum_path, archive_sha = _write_tar_gz_archive(
                        target_dir=target_dir,
                        profile=profile,
                        now=now,
                        staged=staged,
                        db_stage_dir=db_stage_dir,
                        archive_prefix=self._spec.archive_prefix,
                    )
            except WorkstationBackupError:
                raise
            except Exception as exc:
                detail = (
                    f"Workstation backup ({profile}) failed during "
                    f"staging/archiving: {exc}"
                )
                self._record_failure(
                    target_dir=target_dir,
                    profile=profile,
                    selected_dbs=source_names,
                    now_iso=now_iso,
                    error=detail,
                    free_bytes=free_bytes,
                )
                raise WorkstationBackupError(detail) from exc

            pruned = self._enforce_retention(
                target_dir=target_dir,
                profile=profile,
                max_dir_bytes=effective_max_dir,
                newest_archive=archive_path,
            )
            all_retained = self._list_all_archives(target_dir)
            receipt = WorkstationBackupReceipt(
                status="completed",
                profile=profile,
                included_dbs=included_names,
                archive_path=archive_path,
                checksum_path=checksum_path,
                compression="gzip",
                raw_bytes=staged.raw_bytes_total,
                compressed_bytes=archive_path.stat().st_size,
                combined_logical_sha256=staged.combined_logical_sha256,
                archive_sha256=archive_sha,
                skipped_unchanged=False,
                attachments_count=len(staged.attachment_entries),
                artifacts_count=len(staged.artifact_entries),
                pruned_archives=tuple(pruned),
                retained_archives=len(all_retained),
                dir_total_bytes=_archives_total_bytes(all_retained),
                free_bytes_before=free_bytes,
                duration_ms=(time.perf_counter() - started) * 1000.0,
                created_at=now_iso,
                checked_at=now_iso,
            )
            self._write_latest_receipt(target_dir, receipt)
        logger.info(
            "Workstation hot backup completed",
            event="workstation_backup_completed",
            profile=profile,
            dbs=list(included_names),
            archive=str(archive_path),
            compressed_bytes=receipt.compressed_bytes,
            pruned_count=len(pruned),
        )
        return receipt

    def restore(
        self,
        archive_path: Path,
        *,
        dbs: Sequence[str] | None = None,
        include_attachments: bool = True,
        include_artifacts: bool = True,
        require_sidecar: bool = True,
    ) -> WorkstationRestoreReceipt:
        """Verify checksum/integrity, enforce exclusive lock gate, and restore."""
        started = time.perf_counter()
        resolved_archive = archive_path.expanduser().resolve(strict=False)
        _verify_archive_sidecar(resolved_archive, require_sidecar=require_sidecar)

        requested_db_filter = (
            set(resolve_enabled_dbs("full", spec=self._spec, dbs=dbs))
            if dbs is not None
            else None
        )

        staging_parent = self._backup_workspace_dir()
        staging_parent.mkdir(parents=True, exist_ok=True)
        self._check_restore_free_space(
            target_dir=staging_parent,
            archive_path=resolved_archive,
            requested_db_filter=requested_db_filter,
        )
        with tempfile.TemporaryDirectory(
            prefix=".restore-staging-",
            dir=staging_parent,
        ) as tmp:
            staging = Path(tmp) / "extracted"
            staging.mkdir(parents=True, exist_ok=True)
            rollback_dir = Path(tmp) / "rollback"
            rollback_dir.mkdir(parents=True, exist_ok=True)

            _safe_extract_tar_gz(resolved_archive, staging)
            plan = self._verify_staged_restore_plan(
                staging=staging,
                requested_db_filter=requested_db_filter,
            )

            restored_names: list[str] = []
            logical_hashes: dict[str, str] = {}
            replaced_dbs: list[tuple[Path, Path | None]] = []
            replaced_extras: list[tuple[Path, Path | None]] = []
            try:
                lock_stack, locked_conns = self._hold_restore_locks(
                    [target for _, _, target, _ in plan.staged_dbs]
                )
            except WorkstationBackupError:
                raise
            except (sqlite3.Error, OSError) as exc:
                raise WorkstationBackupError(
                    f"Workstation restore failed while acquiring locks: {exc}"
                ) from exc
            with lock_stack:
                try:
                    self._replace_all_sqlite_atomically(
                        staged_dbs=plan.staged_dbs,
                        rollback_dir=rollback_dir,
                        locked_conns=locked_conns,
                        replaced_dbs=replaced_dbs,
                        restored_names=restored_names,
                        logical_hashes=logical_hashes,
                    )

                    attachments_restored = (
                        _restore_extra_tree(
                            staging,
                            self._state_root / self._spec.attachments_relpath,
                            plan.manifest_attachments,
                            rollback_dir=rollback_dir / "attachments",
                            replaced_files=replaced_extras,
                        )
                        if include_attachments
                        else 0
                    )
                    artifacts_restored = (
                        _restore_extra_tree(
                            staging,
                            self._state_root / self._spec.artifacts_relpath,
                            plan.manifest_artifacts,
                            rollback_dir=rollback_dir / "artifacts",
                            replaced_files=replaced_extras,
                        )
                        if include_artifacts
                        else 0
                    )
                except BaseException as exc:
                    # Reclaim extracted archive space before rolling back so
                    # recovery succeeds even under tight disk pressure.
                    shutil.rmtree(staging, ignore_errors=True)
                    rollback_failures = _rollback_restored_state(
                        replaced_dbs=replaced_dbs,
                        replaced_extras=replaced_extras,
                        locked_conns=locked_conns,
                    )
                    if rollback_failures:
                        rescue_dir = _preserve_rollback_rescue_dir(
                            rollback_dir=rollback_dir,
                            backup_root=staging_parent,
                            stamp=self._clock()
                            .astimezone(UTC)
                            .strftime("%Y%m%dT%H%M%S%fZ"),
                        )
                        logger.critical(
                            "Workstation restore rollback encountered errors; "
                            "preserved rollback snapshots",
                            event="workstation_restore_rollback_preserved",
                            failures=rollback_failures,
                            rescue_dir=str(rescue_dir) if rescue_dir else None,
                        )
                        rescue_hint = (
                            f"; pre-restore snapshots preserved at {rescue_dir}"
                            if rescue_dir is not None
                            else ""
                        )
                        raise WorkstationBackupError(
                            "Restore failed and rollback was incomplete ("
                            f"{'; '.join(rollback_failures)}){rescue_hint}"
                        ) from exc
                    if isinstance(exc, sqlite3.Error):
                        raise WorkstationBackupError(
                            f"Workstation restore failed due to SQLite error: {exc}"
                        ) from exc
                    raise

        restored_at = self._clock().astimezone(UTC).isoformat()
        logger.info(
            "Workstation restore completed",
            event="workstation_restore_completed",
            archive=str(resolved_archive),
            state_root=str(self._state_root),
            restored_dbs=restored_names,
        )
        restored_set = set(restored_names)
        untouched_dbs = tuple(db for db in self._spec.all_dbs if db not in restored_set)
        return WorkstationRestoreReceipt(
            status="completed",
            profile=plan.profile,
            archive_path=resolved_archive,
            state_root=self._state_root,
            restored_dbs=tuple(restored_names),
            untouched_dbs=untouched_dbs,
            logical_hashes=logical_hashes,
            attachments_restored=attachments_restored,
            artifacts_restored=artifacts_restored,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            restored_at=restored_at,
        )

    def _resolve_selected_dbs_or_fail(
        self,
        *,
        profile: BackupProfile,
        dbs: Sequence[str] | None,
        target_dir: Path,
        now_iso: str,
    ) -> tuple[WorkstationDbName, ...]:
        try:
            return resolve_enabled_dbs(profile, spec=self._spec, dbs=dbs)
        except WorkstationBackupError as exc:
            self._record_failure(
                target_dir=target_dir,
                profile=profile,
                selected_dbs=(),
                now_iso=now_iso,
                error=str(exc),
            )
            raise

    def _resolve_source_dbs(
        self,
        *,
        profile: BackupProfile,
        selected_dbs: tuple[WorkstationDbName, ...],
        explicit_dbs: bool,
        target_dir: Path,
        now_iso: str,
    ) -> tuple[list[tuple[WorkstationDbName, Path]], tuple[WorkstationDbName, ...]]:
        db_sources: list[tuple[WorkstationDbName, Path]] = []
        missing_dbs: list[WorkstationDbName] = []
        for db_name in selected_dbs:
            src_path = self._db_paths[db_name]
            if src_path.is_file():
                db_sources.append((db_name, src_path))
            else:
                missing_dbs.append(db_name)

        required_missing: list[WorkstationDbName] = (
            missing_dbs
            if explicit_dbs
            else [
                name
                for name in missing_dbs
                if profile == "core" and name in self._spec.default_core_dbs
            ]
        )
        if required_missing:
            detail = "Required SQLite database(s) missing for backup: " + ", ".join(
                f"{name} ({self._db_paths[name]})" for name in required_missing
            )
            self._record_failure(
                target_dir=target_dir,
                profile=profile,
                selected_dbs=selected_dbs,
                now_iso=now_iso,
                error=detail,
            )
            raise WorkstationBackupError(detail)

        if not db_sources:
            detail = f"No SQLite databases found under state_root={self._state_root}"
            self._record_failure(
                target_dir=target_dir,
                profile=profile,
                selected_dbs=selected_dbs,
                now_iso=now_iso,
                error=detail,
            )
            raise WorkstationBackupError(detail)

        return db_sources, tuple(missing_dbs)

    def _estimate_source_bytes(
        self,
        *,
        db_sources: Sequence[tuple[WorkstationDbName, Path]],
        profile: BackupProfile,
        include_artifacts: bool,
    ) -> int:
        total = 0
        for _, src_path in db_sources:
            for suffix in ("", "-wal", "-shm"):
                candidate = Path(f"{src_path}{suffix}")
                try:
                    total += candidate.stat().st_size
                except OSError:
                    continue
        if profile == "full":
            total += _tree_total_bytes(
                self._state_root / self._spec.attachments_relpath
            )
        if include_artifacts:
            total += _tree_total_bytes(self._state_root / self._spec.artifacts_relpath)
        return total

    def _stage_backup_payload(
        self,
        *,
        profile: BackupProfile,
        db_sources: Sequence[tuple[WorkstationDbName, Path]],
        missing_dbs: tuple[WorkstationDbName, ...],
        stage_root: Path,
        db_stage_dir: Path,
        include_artifacts: bool,
    ) -> _StagedBackupPayload:
        db_entries: list[DatabaseBackupEntry] = []
        raw_bytes_total = 0
        for db_name, src_path in db_sources:
            entry = self._snapshot_one_db(db_name, src_path, db_stage_dir)
            db_entries.append(entry)
            raw_bytes_total += entry.raw_bytes

        att_entries: list[dict[str, object]] = []
        att_files: list[tuple[str, Path]] = []
        if profile == "full":
            att_entries, att_files, att_bytes = _collect_extra_tree(
                self._state_root / self._spec.attachments_relpath,
                member_prefix="attachments",
                stage_root=stage_root,
            )
            raw_bytes_total += att_bytes

        art_entries: list[dict[str, object]] = []
        art_files: list[tuple[str, Path]] = []
        if include_artifacts:
            art_entries, art_files, art_bytes = _collect_extra_tree(
                self._state_root / self._spec.artifacts_relpath,
                member_prefix=self._spec.artifacts_member_prefix,
                stage_root=stage_root,
            )
            raw_bytes_total += art_bytes

        combined = _compute_combined_logical_sha256(
            profile=profile,
            db_entries=db_entries,
            attachment_entries=att_entries,
            artifact_entries=art_entries,
        )
        return _StagedBackupPayload(
            db_entries=tuple(db_entries),
            missing_dbs=missing_dbs,
            attachment_entries=tuple(att_entries),
            attachment_files=tuple(att_files),
            artifact_entries=tuple(art_entries),
            artifact_files=tuple(art_files),
            raw_bytes_total=raw_bytes_total,
            combined_logical_sha256=combined,
        )

    def _try_skip_unchanged(
        self,
        *,
        target_dir: Path,
        profile: BackupProfile,
        staged: _StagedBackupPayload,
        started: float,
        now_iso: str,
        free_bytes_before: int,
    ) -> WorkstationBackupReceipt | None:
        included_names = tuple(entry.name for entry in staged.db_entries)
        unchanged = self._match_unchanged_archive(
            target_dir=target_dir,
            profile=profile,
            included_dbs=included_names,
            combined_logical_sha256=staged.combined_logical_sha256,
        )
        if unchanged is None:
            return None

        existing_archive, existing_sha = unchanged
        existing_checksum = Path(f"{existing_archive}.sha256")
        retained = self._list_all_archives(target_dir)
        receipt = WorkstationBackupReceipt(
            status="skipped_unchanged",
            profile=profile,
            included_dbs=included_names,
            archive_path=existing_archive,
            checksum_path=existing_checksum if existing_checksum.is_file() else None,
            compression="gzip",
            raw_bytes=staged.raw_bytes_total,
            compressed_bytes=existing_archive.stat().st_size,
            combined_logical_sha256=staged.combined_logical_sha256,
            archive_sha256=existing_sha,
            skipped_unchanged=True,
            attachments_count=len(staged.attachment_entries),
            artifacts_count=len(staged.artifact_entries),
            pruned_archives=(),
            retained_archives=len(retained),
            dir_total_bytes=_archives_total_bytes(retained),
            free_bytes_before=free_bytes_before,
            duration_ms=(time.perf_counter() - started) * 1000.0,
            created_at=(
                _extract_archive_iso(existing_archive, self._archive_re) or now_iso
            ),
            checked_at=now_iso,
        )
        self._write_latest_receipt(target_dir, receipt)
        return receipt

    def _check_free_space_breaker(
        self,
        *,
        target_dir: Path,
        profile: BackupProfile,
        included_dbs: tuple[WorkstationDbName, ...],
        raw_bytes_total: int,
        min_free_bytes: int,
        now_iso: str,
        staged_bytes_on_target: int = 0,
    ) -> int:
        current_free = int(self._disk_usage_fn(target_dir).free)
        effective_free = current_free + max(0, staged_bytes_on_target)
        required_free = _required_free_bytes(raw_bytes_total, min_free_bytes)
        if effective_free >= required_free:
            return effective_free
        detail = (
            f"Backup aborted (fail-closed): free space {effective_free} bytes "
            f"is below required threshold {required_free} bytes "
            f"(min_free={min_free_bytes}, 2x_estimated={raw_bytes_total * 2})"
        )
        self._record_failure(
            target_dir=target_dir,
            profile=profile,
            selected_dbs=included_dbs,
            now_iso=now_iso,
            error=detail,
            free_bytes=effective_free,
        )
        raise WorkstationBackupSpaceError(detail)

    def _check_restore_free_space(
        self,
        *,
        target_dir: Path,
        archive_path: Path,
        requested_db_filter: set[WorkstationDbName] | None,
    ) -> int:
        extracted_bytes, max_member_bytes = _estimate_tar_uncompressed_bytes(
            archive_path
        )
        live_db_bytes = 0
        largest_db_bytes = 0
        for db_name, db_path in self._db_paths.items():
            if requested_db_filter is not None and db_name not in requested_db_filter:
                continue
            db_total = _sqlite_file_family_bytes(db_path)
            live_db_bytes += db_total
            largest_db_bytes = max(largest_db_bytes, db_total)
        replace_headroom = max(largest_db_bytes, max_member_bytes)
        required_free = max(
            self._min_free_bytes,
            extracted_bytes + live_db_bytes + replace_headroom,
        )
        current_free = int(self._disk_usage_fn(target_dir).free)
        if current_free >= required_free:
            return current_free
        raise WorkstationBackupSpaceError(
            f"Restore aborted (fail-closed): free space {current_free} bytes "
            f"is below required threshold {required_free} bytes "
            f"(min_free={self._min_free_bytes}, "
            f"extracted={extracted_bytes}, live_rollback={live_db_bytes}, "
            f"replace_headroom={replace_headroom})"
        )

    def _verify_staged_restore_plan(
        self,
        *,
        staging: Path,
        requested_db_filter: set[WorkstationDbName] | None,
    ) -> _VerifiedRestorePlan:
        manifest = _load_staged_manifest(staging)
        raw_dbs = manifest.get("databases")
        if not isinstance(raw_dbs, list) or not raw_dbs:
            raise WorkstationBackupError("Archive manifest contains no databases")

        verified_entries: list[DatabaseBackupEntry] = []
        staged_dbs: list[tuple[WorkstationDbName, Path, Path, str]] = []
        present_names: set[WorkstationDbName] = set()
        for item in raw_dbs:
            entry, member_path = _verify_one_staged_db(staging, item, self._spec)
            verified_entries.append(entry)
            present_names.add(entry.name)
            if requested_db_filter is None or entry.name in requested_db_filter:
                target_path = self._db_paths[entry.name]
                staged_dbs.append(
                    (entry.name, member_path, target_path, entry.logical_sha256)
                )

        if requested_db_filter is not None:
            missing_requested = sorted(requested_db_filter - present_names)
            if missing_requested:
                raise WorkstationBackupError(
                    "Requested database(s) not found in archive: "
                    + ", ".join(missing_requested)
                )

        raw_attachments = manifest.get("attachments")
        if raw_attachments is not None and not isinstance(raw_attachments, list):
            raise WorkstationBackupError(
                "Archive manifest attachments field must be a list"
            )
        raw_artifacts = manifest.get("artifacts")
        if raw_artifacts is not None and not isinstance(raw_artifacts, list):
            raise WorkstationBackupError(
                "Archive manifest artifacts field must be a list"
            )
        manifest_attachments = tuple(raw_attachments or ())
        manifest_artifacts = tuple(raw_artifacts or ())
        _verify_staged_extra_entries(
            staging, (*manifest_attachments, *manifest_artifacts)
        )

        profile = str(manifest.get("profile", "core"))
        expected_combined = _compute_combined_logical_sha256(
            profile=profile,
            db_entries=verified_entries,
            attachment_entries=manifest_attachments,
            artifact_entries=manifest_artifacts,
        )
        if expected_combined != manifest.get("combined_logical_sha256"):
            raise WorkstationBackupError("Archive combined logical SHA-256 mismatch")

        return _VerifiedRestorePlan(
            profile=profile,
            staged_dbs=tuple(staged_dbs),
            manifest_attachments=manifest_attachments,
            manifest_artifacts=manifest_artifacts,
        )

    def _snapshot_one_db(
        self,
        db_name: WorkstationDbName,
        src_path: Path,
        stage_dir: Path,
    ) -> DatabaseBackupEntry:
        staged = stage_dir / f"{db_name}.sqlite"
        src_conn = sqlite3.connect(
            _sqlite_ro_uri(src_path),
            uri=True,
            timeout=30.0,
        )
        dst_conn = sqlite3.connect(staged, timeout=30.0)
        try:
            src_conn.execute("PRAGMA busy_timeout = 15000")
            dst_conn.execute("PRAGMA busy_timeout = 15000")
            src_conn.backup(dst_conn)
            dst_conn.commit()
            integrity, row_counts = _integrity_and_row_counts(dst_conn)
            if integrity != "ok":
                msg = (
                    f"Online backup snapshot for {db_name} failed "
                    "PRAGMA integrity_check"
                )
                raise WorkstationBackupError(msg)
            logical_sha = _logical_sha256(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        return DatabaseBackupEntry(
            name=db_name,
            relative_path=self._spec.db_relative_paths[db_name].as_posix(),
            archive_member=f"dbs/{db_name}.sqlite",
            raw_bytes=staged.stat().st_size,
            file_sha256=_sha256(staged),
            logical_sha256=logical_sha,
            integrity_check=integrity,
            table_row_counts=row_counts,
        )

    def _match_unchanged_archive(
        self,
        *,
        target_dir: Path,
        profile: BackupProfile,
        included_dbs: tuple[WorkstationDbName, ...],
        combined_logical_sha256: str,
    ) -> tuple[Path, str] | None:
        receipt_path = target_dir / _RECEIPT_FILENAME
        if receipt_path.is_file():
            try:
                latest = json.loads(receipt_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                latest = None
            if (
                isinstance(latest, dict)
                and latest.get("profile") == profile
                and latest.get("included_dbs") == list(included_dbs)
                and latest.get("combined_logical_sha256") == combined_logical_sha256
                and isinstance(latest.get("archive_path"), str)
            ):
                candidate = Path(latest["archive_path"])
                if candidate.is_file() and candidate.parent == target_dir:
                    verified_sha = _verify_intact_candidate_archive(
                        candidate,
                        expected_sha256=(
                            str(latest["archive_sha256"])
                            if latest.get("archive_sha256")
                            else None
                        ),
                    )
                    if verified_sha is not None:
                        return candidate, verified_sha

        archives = self._list_profile_archives(target_dir, profile)
        if not archives:
            return None
        return _match_archive_manifest(
            archives[0],
            profile=profile,
            included_dbs=included_dbs,
            combined_logical_sha256=combined_logical_sha256,
        )

    def _list_profile_archives(
        self,
        target_dir: Path,
        profile: BackupProfile,
    ) -> list[Path]:
        return [
            path
            for path in self._list_all_archives(target_dir)
            if (m := self._archive_re.match(path.name)) is not None
            and m.group("profile") == profile
        ]

    def _list_all_archives(self, target_dir: Path) -> list[Path]:
        candidates: list[tuple[datetime, Path]] = []
        if not target_dir.is_dir():
            return []
        for path in target_dir.iterdir():
            if not path.is_file():
                continue
            match = self._archive_re.match(path.name)
            if match is None:
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            ts = _parse_stamp(match.group("stamp")) or datetime.fromtimestamp(
                mtime, tz=UTC
            )
            candidates.append((ts, path))
        candidates.sort(key=lambda item: (item[0], item[1].name), reverse=True)
        return [path for _, path in candidates]

    def _enforce_retention(
        self,
        *,
        target_dir: Path,
        profile: BackupProfile,
        max_dir_bytes: int,
        newest_archive: Path,
    ) -> list[str]:
        """Enforce GFS (7 daily + 4 weekly) and total directory byte cap (keep >= 2)."""
        archives = self._list_profile_archives(target_dir, profile)
        if not archives:
            return []

        keep = _select_gfs_archives(
            archives,
            newest_archive=newest_archive,
            daily_keep=self._gfs_daily_keep,
            weekly_keep=self._gfs_weekly_keep,
            min_keep=self._min_keep_archives,
            archive_re=self._archive_re,
        )
        if len(keep) < len(archives):
            _protect_uncovered_sets(archives, keep)
        pruned: list[str] = []
        for path in archives:
            if path not in keep:
                _unlink_archive_pair(path)
                pruned.append(path.name)

        all_remaining = self._list_all_archives(target_dir)
        cap_pruned = _apply_dir_space_cap(
            all_remaining,
            max_dir_bytes=max_dir_bytes,
            min_keep=self._min_keep_archives,
            newest_archive=newest_archive,
        )
        pruned.extend(cap_pruned)
        return pruned

    def _hold_restore_locks(
        self, target_dbs: Sequence[Path]
    ) -> tuple[ExitStack, dict[Path, sqlite3.Connection]]:
        """Acquire and hold backup, server runtime, lake writer, and SQLite locks."""
        stack = ExitStack()
        locked_conns: dict[Path, sqlite3.Connection] = {}
        try:
            lock_root = self._backup_workspace_dir()
            lock_root.mkdir(parents=True, exist_ok=True)
            stack.enter_context(
                FileLockManager(lock_root).acquire("workstation_restore", timeout=5.0)
            )

            backup_lock = lock_root / "workstation_backup.lock"
            _acquire_nonblocking_exclusive_lock(
                stack,
                backup_lock,
                error_message=(
                    "Refusing restore: active workstation backup lock held "
                    f"({backup_lock})"
                ),
            )

            server_lock = server_runtime_lock_path(
                self._state_root,
                lock_relpath=self._spec.server_lock_relpath,
            )
            _acquire_nonblocking_exclusive_lock(
                stack,
                server_lock,
                error_message=(
                    f"Refusing restore: active server runtime lock held ({server_lock})"
                ),
            )

            lake_lock = self._lake_root / ".writer.lock"
            _acquire_nonblocking_exclusive_lock(
                stack,
                lake_lock,
                error_message=(
                    f"Refusing restore: active lake writer lock held ({lake_lock})"
                ),
            )

            for db_path in target_dbs:
                if not db_path.is_file() or db_path in locked_conns:
                    continue
                conn = _acquire_exclusive_sqlite_lock(stack, db_path)
                if conn is not None:
                    locked_conns[db_path] = conn
        except BaseException:
            stack.close()
            raise
        return stack, locked_conns

    @staticmethod
    def _reject_downgrade_restore(
        db_name: WorkstationDbName,
        staged_path: Path,
        target_path: Path,
        locked_conn: sqlite3.Connection | None,
    ) -> None:
        if not (target_path.is_file() and staged_path.is_file()):
            return
        try:
            with closing(
                sqlite3.connect(_sqlite_ro_uri(staged_path), uri=True, timeout=30.0)
            ) as s_conn:
                staged_uv = int(s_conn.execute("PRAGMA user_version").fetchone()[0])
        except (sqlite3.Error, OSError) as exc:
            raise WorkstationBackupError(
                f"Cannot verify backup schema version before restoring {db_name}: {exc}"
            ) from exc
        try:
            if locked_conn is not None:
                live_uv = int(locked_conn.execute("PRAGMA user_version").fetchone()[0])
            else:
                with closing(
                    sqlite3.connect(_sqlite_ro_uri(target_path), uri=True, timeout=30.0)
                ) as l_conn:
                    live_uv = int(l_conn.execute("PRAGMA user_version").fetchone()[0])
        except sqlite3.DatabaseError as exc:
            err_msg = str(exc).lower()
            if "file is not a database" in err_msg or "malformed" in err_msg:
                return
            raise WorkstationBackupError(
                f"Cannot verify live schema version before restoring {db_name}: {exc}"
            ) from exc
        except (sqlite3.Error, OSError) as exc:
            raise WorkstationBackupError(
                f"Cannot verify live schema version before restoring {db_name}: {exc}"
            ) from exc
        if live_uv > staged_uv:
            raise WorkstationBackupError(
                f"Refusing in-place downgrade restore for {db_name}: "
                f"live DB is v{live_uv}, backup is v{staged_uv}. "
                "Restore into an isolated directory to inspect older backups "
                "without overwriting newer schema writes."
            )

    def _replace_all_sqlite_atomically(
        self,
        *,
        staged_dbs: Sequence[tuple[WorkstationDbName, Path, Path, str]],
        rollback_dir: Path,
        locked_conns: Mapping[Path, sqlite3.Connection],
        replaced_dbs: list[tuple[Path, Path | None]],
        restored_names: list[str],
        logical_hashes: dict[str, str],
    ) -> None:
        """Replace all selected DBs, registering rollback entries before mutation."""
        backups: list[tuple[Path, Path | None]] = []
        for idx, (db_name, staged_path, target_path, _) in enumerate(staged_dbs):
            locked_conn = locked_conns.get(target_path)
            self._reject_downgrade_restore(
                db_name, staged_path, target_path, locked_conn
            )
            snap = rollback_dir / f"{idx}_{target_path.name}"
            if locked_conn is not None:
                try:
                    _snapshot_live_db_for_rollback(locked_conn, snap)
                except sqlite3.OperationalError:
                    # OperationalError (e.g. SQLITE_FULL / I/O / lock) is NOT DB
                    # corruption; abort restore without releasing exclusive lock.
                    snap.unlink(missing_ok=True)
                    raise
                except sqlite3.DatabaseError as exc:
                    logger.warning(
                        "Live target SQLite snapshot failed due to corruption; "
                        "falling back to raw file rollback copy",
                        event="workstation_restore_corrupt_target_snapshot",
                        db_path=str(target_path),
                        error=str(exc),
                    )
                    with suppress(Exception):
                        locked_conn.close()
                    snap.unlink(missing_ok=True)
                    _snapshot_raw_corrupt_target(target_path, snap)
                backups.append((target_path, snap))
            elif target_path.is_file():
                _snapshot_raw_corrupt_target(target_path, snap)
                backups.append((target_path, snap))
            else:
                backups.append((target_path, None))

        for idx, (
            db_name,
            staged_path,
            target_path,
            expected_logical,
        ) in enumerate(staged_dbs):
            locked_conn = locked_conns.get(target_path)
            if locked_conn is not None:
                with suppress(Exception):
                    locked_conn.close()
            replaced_dbs.append(backups[idx])
            self._atomic_replace_sqlite(
                staged_path=staged_path,
                target_path=target_path,
                expected_logical_sha256=expected_logical,
            )
            restored_names.append(db_name)
            logical_hashes[db_name] = expected_logical

    def _atomic_replace_sqlite(
        self,
        *,
        staged_path: Path,
        target_path: Path,
        expected_logical_sha256: str,
    ) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            dir=target_path.parent,
            prefix=f".{target_path.name}.restore.",
            suffix=".tmp",
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        sidecars = (
            Path(f"{target_path}-wal"),
            Path(f"{target_path}-shm"),
            Path(f"{target_path}-journal"),
        )
        try:
            shutil.copy2(staged_path, tmp_path)
            with tmp_path.open("rb") as fh:
                os.fsync(fh.fileno())
            for sidecar in sidecars:
                sidecar.unlink(missing_ok=True)
            tmp_path.replace(target_path)
            for sidecar in sidecars:
                sidecar.unlink(missing_ok=True)

            with closing(
                sqlite3.connect(_sqlite_ro_uri(target_path), uri=True, timeout=30.0)
            ) as conn:
                integrity, _ = _integrity_and_row_counts(conn)
                actual_logical = _logical_sha256(conn)
            for sidecar in sidecars:
                sidecar.unlink(missing_ok=True)
            if integrity != "ok" or actual_logical != expected_logical_sha256:
                raise WorkstationBackupError(
                    f"Post-restore verification failed for {target_path}"
                )
        finally:
            tmp_path.unlink(missing_ok=True)

    def _write_latest_receipt(
        self,
        target_dir: Path,
        receipt: WorkstationBackupReceipt,
    ) -> None:
        receipt_path = target_dir / _RECEIPT_FILENAME
        tmp_path = (
            target_dir / f".{_RECEIPT_FILENAME}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
        )
        try:
            tmp_path.write_text(
                json.dumps(
                    receipt.to_dict(), ensure_ascii=False, indent=2, sort_keys=True
                ),
                encoding="utf-8",
            )
            tmp_path.replace(receipt_path)
        finally:
            tmp_path.unlink(missing_ok=True)

    def _record_failure(
        self,
        *,
        target_dir: Path,
        profile: BackupProfile,
        selected_dbs: tuple[WorkstationDbName, ...],
        now_iso: str,
        error: str,
        free_bytes: int = 0,
    ) -> None:
        existing_archives = self._list_all_archives(target_dir)
        latest_archive = existing_archives[0] if existing_archives else None
        latest_sidecar = (
            Path(f"{latest_archive}.sha256") if latest_archive is not None else None
        )
        failed_receipt = WorkstationBackupReceipt(
            status="failed",
            profile=profile,
            included_dbs=selected_dbs,
            archive_path=latest_archive,
            checksum_path=(
                latest_sidecar
                if latest_sidecar is not None and latest_sidecar.is_file()
                else None
            ),
            compression="gzip",
            raw_bytes=0,
            compressed_bytes=(
                latest_archive.stat().st_size
                if latest_archive is not None and latest_archive.is_file()
                else 0
            ),
            combined_logical_sha256="",
            archive_sha256=None,
            skipped_unchanged=False,
            attachments_count=0,
            artifacts_count=0,
            pruned_archives=(),
            retained_archives=len(existing_archives),
            dir_total_bytes=_archives_total_bytes(existing_archives),
            free_bytes_before=free_bytes,
            duration_ms=0.0,
            created_at=now_iso,
            checked_at=now_iso,
            error=error,
        )
        try:
            self._write_latest_receipt(target_dir, failed_receipt)
        except OSError as write_exc:
            logger.warning(
                "Could not persist failed backup receipt (target volume may be full)",
                event="workstation_backup_receipt_write_failed",
                error=str(write_exc),
            )
        if self._on_failure_alert is not None:
            try:
                self._on_failure_alert(
                    f"Workstation backup ({profile}) failed",
                    error,
                )
            except Exception as alert_exc:  # pragma: no cover - defensive logging
                logger.warning(
                    "Backup failure alert callback raised",
                    event="workstation_backup_alert_error",
                    error=str(alert_exc),
                )


def _write_tar_gz_archive(
    *,
    target_dir: Path,
    profile: BackupProfile,
    now: datetime,
    staged: _StagedBackupPayload,
    db_stage_dir: Path,
    archive_prefix: str,
) -> tuple[Path, Path, str]:
    now_iso = now.isoformat()
    stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
    archive_name = f"{archive_prefix}-{profile}-{stamp}.tar.gz"
    archive_path = target_dir / archive_name
    tmp_archive = target_dir / f".{archive_name}.tmp"
    checksum_path = Path(f"{archive_path}.sha256")
    tmp_checksum = target_dir / f".{archive_name}.sha256.tmp"

    manifest: dict[str, object] = {
        "schema_version": _MANIFEST_SCHEMA_VERSION,
        "profile": profile,
        "created_at": now_iso,
        "compression": "gzip",
        "combined_logical_sha256": staged.combined_logical_sha256,
        "databases": [entry.to_dict() for entry in staged.db_entries],
        "missing_databases": list(staged.missing_dbs),
        "attachments": list(staged.attachment_entries),
        "artifacts": list(staged.artifact_entries),
    }
    manifest_bytes = json.dumps(
        manifest, ensure_ascii=False, indent=2, sort_keys=True
    ).encode("utf-8")

    try:
        with (
            tmp_archive.open("wb") as raw_fh,
            gzip.GzipFile(
                filename="",
                mode="wb",
                compresslevel=6,
                fileobj=raw_fh,
                mtime=0,
            ) as gz_fh,
            tarfile.open(fileobj=gz_fh, mode="w") as tar,
        ):
            manifest_info = tarfile.TarInfo(name="manifest.json")
            manifest_info.size = len(manifest_bytes)
            manifest_info.mtime = int(now.timestamp())
            tar.addfile(manifest_info, io.BytesIO(manifest_bytes))

            for entry in staged.db_entries:
                tar.add(
                    db_stage_dir / f"{entry.name}.sqlite",
                    arcname=entry.archive_member,
                )
            for member_name, src_file in staged.attachment_files:
                tar.add(src_file, arcname=member_name)
            for member_name, src_file in staged.artifact_files:
                tar.add(src_file, arcname=member_name)

        with tmp_archive.open("rb") as sync_fh:
            os.fsync(sync_fh.fileno())
        tmp_archive.replace(archive_path)

        archive_sha = _sha256(archive_path)
        sha_hex = archive_sha.removeprefix("sha256:")
        tmp_checksum.write_text(f"{sha_hex}  {archive_path.name}\n", encoding="utf-8")
        tmp_checksum.replace(checksum_path)
        return archive_path, checksum_path, archive_sha
    finally:
        tmp_archive.unlink(missing_ok=True)
        tmp_checksum.unlink(missing_ok=True)


def _select_gfs_archives(
    archives: Sequence[Path],
    *,
    newest_archive: Path,
    daily_keep: int,
    weekly_keep: int,
    min_keep: int,
    archive_re: re.Pattern[str],
) -> set[Path]:
    keep: set[Path] = {newest_archive}
    seen_days: set[tuple[int, int, int]] = set()
    daily_weeks: set[tuple[int, int]] = set()
    for path in archives:
        ts = _extract_archive_dt(path, archive_re)
        day_key = (ts.year, ts.month, ts.day)
        if day_key not in seen_days and len(seen_days) < daily_keep:
            seen_days.add(day_key)
            iso = ts.isocalendar()
            daily_weeks.add((iso.year, iso.week))
            keep.add(path)

    seen_extra_weeks: set[tuple[int, int]] = set()
    for path in archives:
        if path in keep:
            continue
        ts = _extract_archive_dt(path, archive_re)
        iso = ts.isocalendar()
        week_key = (iso.year, iso.week)
        if week_key in daily_weeks or week_key in seen_extra_weeks:
            continue
        if len(seen_extra_weeks) < weekly_keep:
            seen_extra_weeks.add(week_key)
            keep.add(path)

    target_min = min(min_keep, len(archives))
    for path in archives:
        if len(keep) >= target_min:
            break
        keep.add(path)
    return keep


def _archive_database_set(archive: Path) -> frozenset[str]:
    """Database names recorded in an archive manifest; empty when unreadable."""
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            member = tar.extractfile("manifest.json")
            if member is None:
                return frozenset()
            manifest = json.loads(member.read().decode("utf-8"))
    except (KeyError, OSError, tarfile.TarError, ValueError):
        return frozenset()
    return frozenset(str(item["name"]) for item in manifest.get("databases") or [])


def _protect_uncovered_sets(archives: Sequence[Path], keep: set[Path]) -> None:
    """
    Keep every archive whose database set no kept archive covers.

    GFS slots are per day and week, not per database set. With a ledger-only
    nightly default, an opted-in archive made the same day would otherwise be
    pruned as "the same day" and its wider set would be lost.
    """
    sets: dict[Path, frozenset[str]] = {}

    def database_set(path: Path) -> frozenset[str]:
        if path not in sets:
            sets[path] = _archive_database_set(path)
        return sets[path]

    covered = [database_set(path) for path in keep]
    for path in archives:  # newest first
        if path in keep:
            continue
        candidate = database_set(path)
        if candidate and not any(candidate <= other for other in covered):
            keep.add(path)
            covered.append(candidate)


def _apply_dir_space_cap(
    remaining: list[Path],
    *,
    max_dir_bytes: int,
    min_keep: int,
    newest_archive: Path,
) -> list[str]:
    pruned: list[str] = []
    total_bytes = _archives_total_bytes(remaining)
    while total_bytes > max_dir_bytes and len(remaining) > min_keep:
        victim = remaining.pop()
        if victim == newest_archive and len(remaining) >= 1:
            remaining.append(victim)
            victim = remaining.pop(-2)
        total_bytes -= _archive_pair_bytes(victim)
        _unlink_archive_pair(victim)
        pruned.append(victim.name)
    return pruned


def _verify_archive_sidecar(resolved_archive: Path, *, require_sidecar: bool) -> None:
    if not resolved_archive.is_file():
        raise WorkstationBackupError(
            f"Backup archive does not exist: {resolved_archive}"
        )
    sidecar = Path(f"{resolved_archive}.sha256")
    if sidecar.is_file():
        expected_hex = _parse_sha256_sidecar(sidecar)
        actual_hex = _sha256(resolved_archive).removeprefix("sha256:")
        if expected_hex != actual_hex:
            raise WorkstationBackupError(
                f"Archive checksum mismatch for {resolved_archive.name}"
            )
        return
    if require_sidecar:
        raise WorkstationBackupError(f"Missing required checksum sidecar: {sidecar}")


def _load_staged_manifest(staging: Path) -> dict[str, Any]:
    manifest_path = staging / "manifest.json"
    if not manifest_path.is_file():
        raise WorkstationBackupError("Backup archive missing manifest.json")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise WorkstationBackupError("Corrupt manifest.json in archive") from exc
    if not isinstance(manifest, dict):
        raise WorkstationBackupError("Archive manifest.json must be a JSON object")
    return manifest


def _require_manifest_str(
    mapping: object,
    key: str,
    *,
    context: str,
) -> str:
    if not isinstance(mapping, Mapping):
        raise WorkstationBackupError(f"Invalid {context} in archive manifest")
    value = mapping.get(key)
    if not isinstance(value, str) or not value:
        raise WorkstationBackupError(
            f"Archive manifest {context} missing required string field {key!r}"
        )
    return value


def _verify_one_staged_db(
    staging: Path,
    item: object,
    spec: WorkstationBackupSpec,
) -> tuple[DatabaseBackupEntry, Path]:
    raw_name = _require_manifest_str(item, "name", context="database entry")
    typed_name = _validate_db_name(raw_name, spec)
    entry_ctx = f"database entry {typed_name!r}"
    member_name = _require_manifest_str(item, "archive_member", context=entry_ctx)
    expected_file_sha = _require_manifest_str(item, "file_sha256", context=entry_ctx)
    expected_logical_sha = _require_manifest_str(
        item, "logical_sha256", context=entry_ctx
    )
    relative_path = _require_manifest_str(item, "relative_path", context=entry_ctx)

    member_path = _resolve_inside(staging, member_name)
    if not member_path.is_file():
        raise WorkstationBackupError(
            f"Archive missing declared database member: {member_name}"
        )
    actual_file_sha = _sha256(member_path)
    if actual_file_sha != expected_file_sha:
        raise WorkstationBackupError(f"Staged file checksum mismatch for {typed_name}")
    try:
        with closing(
            sqlite3.connect(_sqlite_ro_uri(member_path), uri=True, timeout=30.0)
        ) as conn:
            integrity, row_counts = _integrity_and_row_counts(conn)
            logical_sha = _logical_sha256(conn)
    except (sqlite3.Error, OSError) as exc:
        raise WorkstationBackupError(
            f"Staged database {typed_name} failed SQLite verification: {exc}"
        ) from exc
    if integrity != "ok":
        raise WorkstationBackupError(
            f"Staged database {typed_name} failed PRAGMA integrity_check"
        )
    if logical_sha != expected_logical_sha:
        raise WorkstationBackupError(
            f"Staged database {typed_name} logical SHA-256 mismatch"
        )
    entry = DatabaseBackupEntry(
        name=typed_name,
        relative_path=relative_path,
        archive_member=member_name,
        raw_bytes=member_path.stat().st_size,
        file_sha256=actual_file_sha,
        logical_sha256=logical_sha,
        integrity_check=integrity,
        table_row_counts=row_counts,
    )
    return entry, member_path


def _verify_staged_extra_entries(
    staging: Path,
    entries: Sequence[dict[str, object]],
) -> None:
    for entry in entries:
        member = _require_manifest_str(entry, "archive_member", context="extra entry")
        expected_sha = _require_manifest_str(
            entry, "file_sha256", context=f"extra entry {member!r}"
        )
        _require_manifest_str(entry, "relative_path", context=f"extra entry {member!r}")
        staged_extra = _resolve_inside(staging, member)
        if not staged_extra.is_file():
            raise WorkstationBackupError(f"Archive missing declared file: {member}")
        if _sha256(staged_extra) != expected_sha:
            raise WorkstationBackupError(f"Archive file checksum mismatch: {member}")


def _restore_extra_tree(
    staging: Path,
    dest_root: Path,
    entries: Sequence[dict[str, object]],
    *,
    rollback_dir: Path,
    replaced_files: list[tuple[Path, Path | None]],
) -> int:
    restored = 0
    for entry in entries:
        src_file = _resolve_inside(staging, str(entry["archive_member"]))
        dst_file = _resolve_inside(dest_root, str(entry["relative_path"]))
        if dst_file.is_file():
            rollback_dir.mkdir(parents=True, exist_ok=True)
            snap = rollback_dir / f"{len(replaced_files)}_{dst_file.name}"
            shutil.copy2(dst_file, snap)
            replaced_files.append((dst_file, snap))
        else:
            replaced_files.append((dst_file, None))
        _atomic_copy_file(src_file, dst_file)
        restored += 1
    return restored


def _restore_snapshot_file(snap: Path, dst: Path) -> None:
    """Restore snapshot via zero-copy same-device rename, else atomic copy."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        same_dev = snap.stat().st_dev == dst.parent.stat().st_dev
    except OSError:
        same_dev = False
    if same_dev:
        snap.replace(dst)
    else:
        _atomic_copy_file(snap, dst)


def _rollback_extra_file(dst_file: Path, snap: Path | None) -> None:
    if snap is None:
        dst_file.unlink(missing_ok=True)
    elif snap.is_file():
        _restore_snapshot_file(snap, dst_file)


def _rollback_restored_state(
    *,
    replaced_dbs: Sequence[tuple[Path, Path | None]],
    replaced_extras: Sequence[tuple[Path, Path | None]],
    locked_conns: Mapping[Path, sqlite3.Connection],
) -> list[str]:
    """
    Best-effort rollback of every mutated extra file and SQLite DB.

    Returns human-readable failure descriptions when any rollback step fails so
    callers can preserve remaining rollback snapshots instead of deleting them.
    """
    failures: list[str] = []
    for conn in locked_conns.values():
        with suppress(Exception):
            conn.close()
    for dst_file, snap in reversed(replaced_extras):
        try:
            _rollback_extra_file(dst_file, snap)
        except Exception as exc:
            failures.append(f"{dst_file.name}: {exc}")
            logger.exception(
                "Failed to roll back restored file",
                event="workstation_restore_rollback_extra_failed",
                path=str(dst_file),
            )
    for target_path, snap in reversed(replaced_dbs):
        try:
            _rollback_sqlite_file(target_path, snap)
        except Exception as exc:
            failures.append(f"{target_path.name}: {exc}")
            logger.exception(
                "Failed to roll back restored SQLite database",
                event="workstation_restore_rollback_db_failed",
                path=str(target_path),
            )
    return failures


def _preserve_rollback_rescue_dir(
    *,
    rollback_dir: Path,
    backup_root: Path,
    stamp: str,
) -> Path | None:
    """Move non-empty rollback_dir out of temp staging into durable backup root."""
    if not rollback_dir.is_dir() or not any(
        p.is_file() for p in rollback_dir.rglob("*")
    ):
        return None
    candidate = backup_root / f"rollback-rescue-{stamp}"
    suffix = 1
    while candidate.exists():
        candidate = backup_root / f"rollback-rescue-{stamp}-{suffix}"
        suffix += 1
    try:
        rollback_dir.replace(candidate)
        return candidate
    except OSError:
        try:
            shutil.copytree(rollback_dir, candidate)
            return candidate
        except OSError:
            return None


def _match_archive_manifest(
    newest: Path,
    *,
    profile: BackupProfile,
    included_dbs: tuple[WorkstationDbName, ...],
    combined_logical_sha256: str,
) -> tuple[Path, str] | None:
    verified_sha = _verify_intact_candidate_archive(newest, expected_sha256=None)
    if verified_sha is None:
        return None
    try:
        with tarfile.open(newest, mode="r:gz") as tar:
            member = tar.extractfile("manifest.json")
            if member is None:
                return None
            manifest = json.loads(member.read().decode("utf-8"))
    except (KeyError, OSError, tarfile.TarError, ValueError):
        return None
    manifest_dbs = [str(item["name"]) for item in manifest.get("databases") or []]
    if (
        manifest.get("profile") == profile
        and manifest_dbs == list(included_dbs)
        and manifest.get("combined_logical_sha256") == combined_logical_sha256
    ):
        return newest, verified_sha
    return None


def _collect_extra_tree(
    root: Path,
    *,
    member_prefix: str,
    stage_root: Path,
) -> tuple[list[dict[str, object]], list[tuple[str, Path]], int]:
    """Copy extra files into staging first so hashing & tarring see identical bytes."""
    if not root.is_dir():
        return [], [], 0
    resolved_root = root.resolve(strict=False)
    entries: list[dict[str, object]] = []
    files: list[tuple[str, Path]] = []
    total_bytes = 0
    for path in sorted(resolved_root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(resolved_root).as_posix()
        member = f"{member_prefix}/{rel}"
        staged_copy = _resolve_inside(stage_root, member)
        staged_copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, staged_copy)
        size = staged_copy.stat().st_size
        entries.append(
            {
                "relative_path": rel,
                "archive_member": member,
                "raw_bytes": size,
                "file_sha256": _sha256(staged_copy),
            }
        )
        files.append((member, staged_copy))
        total_bytes += size
    return entries, files, total_bytes


def _sqlite_ro_uri(path: Path) -> str:
    return f"{path.expanduser().resolve(strict=False).as_uri()}?mode=ro"


def _tree_total_bytes(root: Path) -> int:
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def _verify_intact_candidate_archive(
    archive_path: Path,
    *,
    expected_sha256: str | None,
) -> str | None:
    """Verify an existing archive and its ``.sha256`` sidecar before skipping backup."""
    sidecar = Path(f"{archive_path}.sha256")
    if not archive_path.is_file() or not sidecar.is_file():
        return None
    try:
        sidecar_hex = _parse_sha256_sidecar(sidecar)
        actual_sha = _sha256(archive_path)
    except (OSError, WorkstationBackupError):
        return None
    if actual_sha.removeprefix("sha256:") != sidecar_hex:
        return None
    if expected_sha256 is not None and actual_sha != expected_sha256:
        return None
    return actual_sha


def _acquire_nonblocking_flock(
    stack: ExitStack,
    lock_path: Path,
    *,
    shared: bool,
    error_message: str,
) -> None:
    """Acquire non-blocking shared or exclusive ``flock`` and register unlock."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fh = stack.enter_context(lock_path.open("a+", encoding="utf-8"))
    mode = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB
    try:
        fcntl.flock(fh.fileno(), mode)
    except BlockingIOError as exc:
        raise WorkstationRestoreLockError(error_message) from exc
    stack.callback(fcntl.flock, fh.fileno(), fcntl.LOCK_UN)


def _acquire_nonblocking_exclusive_lock(
    stack: ExitStack,
    lock_path: Path,
    *,
    error_message: str,
) -> None:
    """Acquire ``LOCK_EX | LOCK_NB`` on ``lock_path`` and register unlock."""
    _acquire_nonblocking_flock(
        stack,
        lock_path,
        shared=False,
        error_message=error_message,
    )


def _acquire_exclusive_sqlite_lock(
    stack: ExitStack, db_path: Path
) -> sqlite3.Connection | None:
    """
    Acquire an exclusive SQLite lock, failing closed on idle WAL/reader/writer.

    Returns ``None`` when the existing file is unreadable/corrupt (``DatabaseError``
    that is not a lock/busy ``OperationalError``) so disaster-recovery restore can
    proceed under the already-held workstation, server, and lake exclusive locks.
    """
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(db_path), timeout=0.0, isolation_level=None)
        conn.execute("PRAGMA busy_timeout = 0")
        conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        conn.execute("BEGIN EXCLUSIVE")
        conn.execute("COMMIT")
    except sqlite3.OperationalError as exc:
        if conn is not None:
            conn.close()
        raise WorkstationRestoreLockError(
            f"Refusing restore: active SQLite connection or lock detected on {db_path}"
        ) from exc
    except sqlite3.DatabaseError as exc:
        if conn is not None:
            conn.close()
        logger.warning(
            "Target SQLite database appears corrupt; allowing disaster-recovery "
            "restore under exclusive workstation locks",
            event="workstation_restore_corrupt_target",
            db_path=str(db_path),
            error=str(exc),
        )
        return None
    stack.callback(conn.close)
    return conn


def _snapshot_live_db_for_rollback(
    src_conn: sqlite3.Connection, dst_path: Path
) -> None:
    dst_conn = sqlite3.connect(dst_path, timeout=30.0)
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()


def _snapshot_raw_corrupt_target(target_path: Path, snap: Path) -> None:
    """Copy a corrupt target SQLite file (and sidecars) raw for rollback safety."""
    shutil.copy2(target_path, snap)
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{target_path}{suffix}")
        if sidecar.is_file():
            shutil.copy2(sidecar, Path(f"{snap}{suffix}"))


def _rollback_sqlite_file(target_path: Path, snap: Path | None) -> None:
    sidecars = (
        ("-wal", Path(f"{target_path}-wal")),
        ("-shm", Path(f"{target_path}-shm")),
        ("-journal", Path(f"{target_path}-journal")),
    )
    if snap is None:
        target_path.unlink(missing_ok=True)
        for _, sidecar in sidecars:
            sidecar.unlink(missing_ok=True)
        return
    if not snap.is_file():
        raise WorkstationBackupError(
            f"Rollback snapshot missing for {target_path}: {snap}"
        )
    # Replace target FIRST (zero-copy same-device rename when possible) so
    # we never strip live WAL sidecars before replacement succeeds.
    _restore_snapshot_file(snap, target_path)
    for suffix, sidecar in sidecars:
        snap_sidecar = Path(f"{snap}{suffix}")
        if snap_sidecar.is_file():
            _restore_snapshot_file(snap_sidecar, sidecar)
        else:
            sidecar.unlink(missing_ok=True)


def _compute_combined_logical_sha256(
    *,
    profile: str,
    db_entries: Sequence[DatabaseBackupEntry],
    attachment_entries: Sequence[dict[str, object]],
    artifact_entries: Sequence[dict[str, object]],
) -> str:
    payload = {
        "profile": profile,
        "databases": [
            {"name": e.name, "logical_sha256": e.logical_sha256}
            for e in sorted(db_entries, key=lambda x: x.name)
        ],
        "attachments": [
            {"path": e["relative_path"], "sha256": e["file_sha256"]}
            for e in sorted(attachment_entries, key=lambda x: str(x["relative_path"]))
        ],
        "artifacts": [
            {"path": e["relative_path"], "sha256": e["file_sha256"]}
            for e in sorted(artifact_entries, key=lambda x: str(x["relative_path"]))
        ],
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"sha256:{hashlib.sha256(raw).hexdigest()}"


def _parse_stamp(stamp: str) -> datetime | None:
    for fmt in ("%Y%m%dT%H%M%S%fZ", "%Y%m%dT%H%M%SZ"):
        try:
            return datetime.strptime(stamp, fmt).replace(tzinfo=UTC)
        except ValueError:
            continue
    return None


def _extract_archive_dt(path: Path, archive_re: re.Pattern[str]) -> datetime:
    match = archive_re.match(path.name)
    if match is not None:
        parsed = _parse_stamp(match.group("stamp"))
        if parsed is not None:
            return parsed
    return datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)


def _extract_archive_iso(path: Path, archive_re: re.Pattern[str]) -> str | None:
    match = archive_re.match(path.name)
    if match is None:
        return None
    parsed = _parse_stamp(match.group("stamp"))
    return parsed.isoformat() if parsed is not None else None


def _archive_pair_bytes(path: Path) -> int:
    total = 0
    try:
        total += path.stat().st_size
    except OSError:
        return 0
    sidecar = Path(f"{path}.sha256")
    try:
        total += sidecar.stat().st_size
    except OSError:
        pass
    return total


def _archives_total_bytes(archives: Sequence[Path]) -> int:
    return sum(_archive_pair_bytes(p) for p in archives)


def _unlink_archive_pair(path: Path) -> None:
    path.unlink(missing_ok=True)
    Path(f"{path}.sha256").unlink(missing_ok=True)


def _parse_sha256_sidecar(sidecar: Path) -> str:
    content = sidecar.read_text(encoding="utf-8").strip()
    token = content.split()[0] if content else ""
    if len(token) != _SHA256_HEX_LENGTH or any(
        c not in "0123456789abcdefABCDEF" for c in token
    ):
        raise WorkstationBackupError(f"Invalid SHA-256 sidecar format: {sidecar}")
    return token.lower()


def _resolve_inside(root: Path, relative: str) -> Path:
    if not relative or relative.startswith(("/", "\\")) or "\x00" in relative:
        raise WorkstationBackupError(f"Unsafe archive member path: {relative!r}")
    root_resolved = root.resolve(strict=False)
    candidate = (root_resolved / relative).resolve(strict=False)
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise WorkstationBackupError(
            f"Archive member escapes target root: {relative!r}"
        ) from exc
    return candidate


def _sqlite_file_family_bytes(db_path: Path) -> int:
    total = 0
    for candidate in (
        db_path,
        Path(f"{db_path}-wal"),
        Path(f"{db_path}-shm"),
        Path(f"{db_path}-journal"),
    ):
        try:
            if candidate.is_file():
                total += candidate.stat().st_size
        except OSError:
            continue
    return total


def _estimate_tar_uncompressed_bytes(archive: Path) -> tuple[int, int]:
    total = 0
    largest = 0
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            for info in tar.getmembers():
                if info.issym() or info.islnk() or info.isdev() or info.isfifo():
                    raise WorkstationBackupError(
                        f"Refusing unsafe tar entry type: {info.name!r}"
                    )
                if info.isfile():
                    size = max(0, int(info.size))
                    total += size
                    largest = max(largest, size)
    except WorkstationBackupError:
        raise
    except (OSError, tarfile.TarError, gzip.BadGzipFile) as exc:
        raise WorkstationBackupError(
            f"Failed to unpack backup archive {archive.name}: {exc}"
        ) from exc
    return total, largest


def _safe_extract_tar_gz(archive: Path, destination: Path) -> None:
    dest_resolved = destination.resolve(strict=False)
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            for info in tar.getmembers():
                if info.issym() or info.islnk() or info.isdev() or info.isfifo():
                    raise WorkstationBackupError(
                        f"Refusing unsafe tar entry type: {info.name!r}"
                    )
                target = _resolve_inside(dest_resolved, info.name)
                if info.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif info.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    src = tar.extractfile(info)
                    if src is None:
                        raise WorkstationBackupError(
                            f"Could not read tar entry: {info.name!r}"
                        )
                    with src, target.open("wb") as out:
                        shutil.copyfileobj(src, out)
    except (OSError, tarfile.TarError, gzip.BadGzipFile) as exc:
        raise WorkstationBackupError(
            f"Failed to unpack backup archive {archive.name}: {exc}"
        ) from exc


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        dir=dst.parent, prefix=f".{dst.name}.", suffix=".tmp"
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        shutil.copy2(src, tmp_path)
        with tmp_path.open("rb") as fh:
            os.fsync(fh.fileno())
        tmp_path.replace(dst)
    finally:
        tmp_path.unlink(missing_ok=True)
