"""Application-owned Protocol port for safe local lightweight attachments."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

__all__ = [
    "AttachmentRecordView",
    "AttachmentStorePort",
]


class AttachmentRecordView(Protocol):
    """Structural view of one persisted local attachment metadata record."""

    @property
    def relative_path(self) -> str:
        """Relative POSIX path under <state_root>/attachments."""
        ...

    @property
    def extension(self) -> str:
        """Normalized file extension without leading dot."""
        ...

    @property
    def size_bytes(self) -> int:
        """Persisted byte size."""
        ...

    @property
    def sha256(self) -> str:
        """SHA-256 hex digest of persisted bytes."""
        ...

    @property
    def created_at(self) -> datetime:
        """UTC creation timestamp."""
        ...


class AttachmentStorePort(Protocol):
    """Port for saving and validating safe local lightweight attachments."""

    def save(
        self,
        *,
        filename: str,
        content: bytes,
        existing_refs: Sequence[str] = (),
        now: datetime | None = None,
    ) -> AttachmentRecordView:
        """Persist validated attachment bytes on disk and return metadata."""
        ...

    def validate_refs(self, refs: Sequence[str]) -> tuple[str, ...]:
        """Validate attachment references (count, whitelist, no traversal/symlink)."""
        ...
