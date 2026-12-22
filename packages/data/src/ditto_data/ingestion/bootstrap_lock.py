"""Cross-process and in-process unified ``.bootstrap.lock`` lease coordination."""

from __future__ import annotations

import fcntl
import json
import os
import threading
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from ditto_kernel.exceptions import DataError
from ditto_platform.foundation import logger

__all__ = [
    "BOOTSTRAP_LOCK_FILENAME",
    "BootstrapLockBusyError",
    "BootstrapLockInfo",
    "BootstrapLockKind",
    "acquire_bootstrap_lock",
    "bootstrap_lock_path",
    "is_bootstrap_lock_active",
    "read_bootstrap_lock_info",
]

BOOTSTRAP_LOCK_FILENAME: Final[str] = ".bootstrap.lock"
type BootstrapLockKind = Literal["cli_bootstrap", "web_bootstrap", "heal_holes"]


@dataclass(frozen=True, slots=True)
class BootstrapLockInfo:
    """Metadata describing the holder of ``<state_root>/runtime/.bootstrap.lock``."""

    pid: int
    holder_id: str
    kind: BootstrapLockKind
    started_at: str
    fetch_lanes: int

    def to_dict(self) -> dict[str, object]:
        """Serialize metadata to a JSON-compatible dictionary."""
        return {
            "pid": self.pid,
            "holder_id": self.holder_id,
            "kind": self.kind,
            "started_at": self.started_at,
            "fetch_lanes": self.fetch_lanes,
        }


class BootstrapLockBusyError(DataError):
    """Raised when ``.bootstrap.lock`` is already held by another active operation."""

    def __init__(self, path: Path, holder: BootstrapLockInfo | None = None) -> None:
        detail = (
            f"holder={holder.holder_id} kind={holder.kind} pid={holder.pid}"
            if holder is not None
            else "another process"
        )
        super().__init__(f"Bootstrap lock {path} is already active ({detail})")
        self.path = path
        self.holder = holder


_IN_PROCESS_GUARD = threading.Lock()
_IN_PROCESS_LOCKS: dict[Path, BootstrapLockInfo] = {}


def bootstrap_lock_path(state_root: Path) -> Path:
    """Return canonical ``<state_root>/runtime/.bootstrap.lock`` path."""
    return (
        state_root.expanduser().resolve(strict=False)
        / "runtime"
        / BOOTSTRAP_LOCK_FILENAME
    )


def _narrow_lock_kind(raw: object) -> BootstrapLockKind:
    if raw == "web_bootstrap":
        return "web_bootstrap"
    if raw == "heal_holes":
        return "heal_holes"
    return "cli_bootstrap"


def _parse_lock_payload(raw_text: str) -> BootstrapLockInfo | None:
    if not raw_text.strip():
        return None
    try:
        parsed = json.loads(raw_text)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    pid_raw = parsed.get("pid")
    lanes_raw = parsed.get("fetch_lanes")
    return BootstrapLockInfo(
        pid=int(pid_raw) if isinstance(pid_raw, int) else 0,
        holder_id=str(parsed.get("holder_id") or "external"),
        kind=_narrow_lock_kind(parsed.get("kind")),
        started_at=str(parsed.get("started_at") or ""),
        fetch_lanes=int(lanes_raw) if isinstance(lanes_raw, int) else 1,
    )


def _read_lock_file_best_effort(path: Path) -> BootstrapLockInfo:
    try:
        parsed = _parse_lock_payload(path.read_text(encoding="utf-8"))
        if parsed is not None:
            return parsed
    except OSError:
        pass
    return BootstrapLockInfo(
        pid=0,
        holder_id="external",
        kind="cli_bootstrap",
        started_at="",
        fetch_lanes=1,
    )


def read_bootstrap_lock_info(state_root: Path) -> BootstrapLockInfo | None:
    """
    Non-blockingly inspect whether ``.bootstrap.lock`` is actively held.

    Never unlinks the lock file (eliminating POSIX flock-vs-unlink inode
    split-brain); relies strictly on the in-process lease table and
    non-blocking ``flock``. Stale payloads from crashed processes are
    detected immediately because the kernel releases ``flock`` on exit.
    """
    path = bootstrap_lock_path(state_root)
    with _IN_PROCESS_GUARD:
        in_proc = _IN_PROCESS_LOCKS.get(path)
    if in_proc is not None:
        return in_proc
    if not path.is_file():
        return None
    fd: int | None = None
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _read_lock_file_best_effort(path)
        else:
            # Lock succeeded -> no live process holds it (stale/idle lock file).
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            return None
    except OSError:
        return None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def is_bootstrap_lock_active(state_root: Path) -> bool:
    """Return True iff an active CLI/Web bootstrap or hole-healing lease is held."""
    return read_bootstrap_lock_info(state_root) is not None


@contextmanager
def acquire_bootstrap_lock(
    state_root: Path,
    *,
    kind: BootstrapLockKind = "cli_bootstrap",
    fetch_lanes: int = 2,
    holder_id: str | None = None,
) -> Generator[BootstrapLockInfo]:
    """Acquire non-blocking ``<state_root>/runtime/.bootstrap.lock`` lease."""
    path = bootstrap_lock_path(state_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    info = BootstrapLockInfo(
        pid=os.getpid(),
        holder_id=holder_id or f"{kind}-{uuid.uuid4().hex[:10]}",
        kind=kind,
        started_at=datetime.now(UTC).isoformat(),
        fetch_lanes=max(1, int(fetch_lanes)),
    )

    with _IN_PROCESS_GUARD:
        existing = _IN_PROCESS_LOCKS.get(path)
        if existing is not None:
            raise BootstrapLockBusyError(path, existing)
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise BootstrapLockBusyError(
                path, _read_lock_file_best_effort(path)
            ) from None
        try:
            payload = json.dumps(info.to_dict(), ensure_ascii=False).encode("utf-8")
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, payload)
            os.fsync(fd)
        except OSError:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)
            raise
        _IN_PROCESS_LOCKS[path] = info

    logger.info(
        "Acquired unified .bootstrap.lock lease",
        event="bootstrap_lock_acquired",
        path=str(path),
        holder_id=info.holder_id,
        kind=info.kind,
        pid=info.pid,
        fetch_lanes=info.fetch_lanes,
    )
    try:
        yield info
    finally:
        # Clear payload, unlock, and close fd BEFORE removing in-process entry
        # (never unlink the lock file so inode identity stays stable across flock).
        with _IN_PROCESS_GUARD:
            try:
                os.ftruncate(fd, 0)
            except OSError:
                pass
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass
            _IN_PROCESS_LOCKS.pop(path, None)
        logger.info(
            "Released unified .bootstrap.lock lease",
            event="bootstrap_lock_released",
            path=str(path),
            holder_id=info.holder_id,
            kind=info.kind,
        )
