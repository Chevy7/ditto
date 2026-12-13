"""
Safe local filesystem storage for lightweight trade snapshots (zero SQLite Blob).

Attachments are written under ``<state_root>/attachments/YYYY/MM/<uuid>.<ext>``
and referenced in SQLite strictly by relative POSIX paths. All path traversal
(``..``), absolute paths, escaping symlinks, unsupported extensions, bad magic
bytes, oversized payloads (>5 MiB), and >3 snapshots per event fail closed.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Final

from ditto_execution.errors import ExecutionError

__all__ = [
    "ALLOWED_ATTACHMENT_EXTENSIONS",
    "MAX_ATTACHMENTS_PER_EVENT",
    "MAX_ATTACHMENT_BYTES",
    "AttachmentRecord",
    "AttachmentValidationError",
    "SafeAttachmentStore",
]

ALLOWED_ATTACHMENT_EXTENSIONS: Final[frozenset[str]] = frozenset(
    {"png", "jpg", "jpeg", "webp", "md"}
)
MAX_ATTACHMENT_BYTES: Final[int] = 5 * 1024 * 1024
MAX_ATTACHMENTS_PER_EVENT: Final[int] = 3

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


class AttachmentValidationError(ExecutionError, ValueError):
    """Raised when an attachment upload or path reference violates safety rules."""


@dataclass(frozen=True, slots=True)
class AttachmentRecord:
    """Metadata for one locally stored lightweight attachment."""

    relative_path: str
    extension: str
    size_bytes: int
    sha256: str
    created_at: datetime


def _extract_allowed_extension(filename: str) -> str:
    cleaned = filename.strip()
    if not cleaned or "\x00" in cleaned or "/" in cleaned or "\\" in cleaned:
        raise AttachmentValidationError(
            "filename must be a plain basename without separators"
        )
    if "." not in cleaned:
        raise AttachmentValidationError("filename must include a whitelisted extension")
    ext = cleaned.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise AttachmentValidationError(
            f"unsupported attachment extension {ext!r}; allowed: "
            + f"{sorted(ALLOWED_ATTACHMENT_EXTENSIONS)}"
        )
    return ext


_WEBP_MIN_BYTES: Final[int] = 12


def _validate_image_magic(ext: str, content: bytes) -> None:
    if ext == "png" and not content.startswith(_PNG_MAGIC):
        raise AttachmentValidationError("PNG attachment failed magic-byte verification")
    if ext in {"jpg", "jpeg"} and not content.startswith(_JPEG_MAGIC):
        raise AttachmentValidationError(
            "JPEG attachment failed magic-byte verification"
        )
    if ext == "webp" and (
        len(content) < _WEBP_MIN_BYTES
        or content[:4] != b"RIFF"
        or content[8:12] != b"WEBP"
    ):
        raise AttachmentValidationError(
            "WebP attachment failed magic-byte verification"
        )


def _validate_content_bytes(ext: str, content: bytes) -> None:
    if not content:
        raise AttachmentValidationError("attachment content must be non-empty")
    if len(content) > MAX_ATTACHMENT_BYTES:
        raise AttachmentValidationError(
            f"attachment exceeds 5 MiB limit ({len(content)} bytes)"
        )
    if ext == "md":
        try:
            content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AttachmentValidationError(
                "Markdown attachment must be valid UTF-8"
            ) from exc
        return
    _validate_image_magic(ext, content)


def _validate_relative_ref(relative_ref: str) -> PurePosixPath:
    if not relative_ref or not relative_ref.strip():
        raise AttachmentValidationError("attachment reference must be non-empty")
    if "\x00" in relative_ref or "\\" in relative_ref:
        raise AttachmentValidationError(
            "attachment reference contains illegal characters"
        )
    if relative_ref.startswith("/") or relative_ref.startswith("~"):
        raise AttachmentValidationError(
            "absolute or home-relative attachment path rejected"
        )
    if ":" in relative_ref.split("/", 1)[0]:
        raise AttachmentValidationError("drive-prefixed attachment path rejected")
    pure = PurePosixPath(relative_ref)
    if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise AttachmentValidationError(
            f"path traversal detected in attachment reference: {relative_ref!r}"
        )
    if "." not in pure.name:
        raise AttachmentValidationError("attachment reference missing file extension")
    ext = pure.name.rsplit(".", 1)[-1].lower()
    if ext not in ALLOWED_ATTACHMENT_EXTENSIONS:
        raise AttachmentValidationError(f"disallowed attachment extension: {ext!r}")
    return pure


class SafeAttachmentStore:
    """Filesystem attachment store isolated under ``<state_root>/attachments``."""

    def __init__(self, state_root: Path) -> None:
        resolved_state = state_root.expanduser()
        if not resolved_state.is_absolute():
            raise AttachmentValidationError("state_root must be an absolute path")
        self._root = (resolved_state / "attachments").resolve()

    @property
    def attachments_root(self) -> Path:
        """Return canonical resolved ``<state_root>/attachments`` directory."""
        return self._root

    def save(
        self,
        *,
        filename: str,
        content: bytes,
        existing_refs: Sequence[str] = (),
        now: datetime | None = None,
    ) -> AttachmentRecord:
        """Validate and persist one attachment, returning its relative path."""
        if len(existing_refs) >= MAX_ATTACHMENTS_PER_EVENT:
            raise AttachmentValidationError(
                f"at most {MAX_ATTACHMENTS_PER_EVENT} snapshots are allowed per trade"
            )
        ext = _extract_allowed_extension(filename)
        _validate_content_bytes(ext, content)
        timestamp = now if now is not None else datetime.now(UTC)
        rel_posix = (
            f"{timestamp.year:04d}/{timestamp.month:02d}/{uuid.uuid4().hex}.{ext}"
        )
        target = self.resolve_safe_path(rel_posix, require_exists=False)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Re-verify parent chain after mkdir against symlink swap.
        self._assert_no_symlink_escape(target)
        target.write_bytes(content)
        digest = sha256(content).hexdigest()
        return AttachmentRecord(
            relative_path=rel_posix,
            extension=ext,
            size_bytes=len(content),
            sha256=digest,
            created_at=timestamp,
        )

    def resolve_safe_path(
        self,
        relative_ref: str,
        *,
        require_exists: bool = True,
    ) -> Path:
        """Resolve ``relative_ref`` strictly inside ``attachments_root``."""
        pure = _validate_relative_ref(relative_ref)
        candidate = self._root.joinpath(*pure.parts)
        self._assert_no_symlink_escape(candidate)
        if require_exists and not candidate.is_file():
            raise AttachmentValidationError(
                f"attachment does not exist: {relative_ref!r}"
            )
        return candidate

    def read_bytes(self, relative_ref: str) -> bytes:
        """Read one safely validated attachment from disk."""
        path = self.resolve_safe_path(relative_ref, require_exists=True)
        return path.read_bytes()

    def validate_refs(
        self,
        refs: Sequence[str],
        *,
        require_exists: bool = False,
    ) -> tuple[str, ...]:
        """Validate count (<=3) and path safety for every attachment ref."""
        if len(refs) > MAX_ATTACHMENTS_PER_EVENT:
            raise AttachmentValidationError(
                f"at most {MAX_ATTACHMENTS_PER_EVENT} snapshots are allowed per trade"
            )
        normalized: list[str] = []
        for ref in refs:
            self.resolve_safe_path(ref, require_exists=require_exists)
            normalized.append(ref)
        return tuple(normalized)

    def _assert_no_symlink_escape(self, candidate: Path) -> None:
        # Walk every component below attachments_root and reject symlinks.
        current = self._root
        try:
            rel = candidate.relative_to(self._root)
        except ValueError as exc:
            raise AttachmentValidationError(
                "attachment path escapes attachments_root"
            ) from exc
        for part in rel.parts:
            current = current / part
            if current.is_symlink():
                raise AttachmentValidationError(
                    "symlink component is forbidden inside attachments store"
                )
        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(self._root):
            raise AttachmentValidationError(
                "resolved attachment path escapes attachments_root"
            )
