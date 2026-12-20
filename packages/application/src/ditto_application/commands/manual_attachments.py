"""Safe local attachment upload handler for MANUAL account ledger events."""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass
from datetime import datetime

from ditto_kernel.exceptions import DittoError
from ditto_portfolio.account_ledger import AccountEventJournalPort, AccountKind
from ditto_portfolio.account_projection import is_consolidated_manual_account_id

from ditto_application.contracts.attachment import (
    AttachmentRecordView,
    AttachmentStorePort,
)
from ditto_application.exceptions import (
    AppCommandError,
    AppConflictError,
    AppNotFoundError,
)

__all__ = [
    "ManualAttachmentCommandHandler",
    "ManualAttachmentReceipt",
    "UploadManualAttachmentCommand",
]


@dataclass(frozen=True, slots=True)
class UploadManualAttachmentCommand:
    """Base64-encoded lightweight snapshot/note upload for a MANUAL account."""

    account_id: str
    filename: str
    content_base64: str
    existing_refs: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ManualAttachmentReceipt:
    """Persisted local attachment metadata (relative path only, zero SQLite Blob)."""

    account_id: str
    relative_path: str
    extension: str
    size_bytes: int
    sha256: str
    created_at: datetime


class ManualAttachmentCommandHandler:
    """Validate MANUAL account identity and persist attachments safely on disk."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        attachment_store: AttachmentStorePort,
    ) -> None:
        self._journal = journal
        self._store = attachment_store

    def upload(self, command: UploadManualAttachmentCommand) -> ManualAttachmentReceipt:
        """Decode base64 payload and store safely under <state_root>/attachments."""
        if is_consolidated_manual_account_id(command.account_id):
            raise AppCommandError(
                "ALL_MANUAL is a virtual consolidated read-only view and "
                "cannot accept attachments",
                details={
                    "code": "CONSOLIDATED_ACCOUNT_READ_ONLY",
                    "account_id": command.account_id,
                },
            )
        account = self._journal.get_account(command.account_id)
        if account is None:
            raise AppNotFoundError(f"account not found: {command.account_id}")
        if account.kind is not AccountKind.MANUAL:
            raise AppConflictError(
                f"account is not a MANUAL account: {command.account_id}"
            )
        try:
            raw_bytes = base64.b64decode(command.content_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise AppCommandError("content_base64 is not valid base64") from exc
        try:
            record: AttachmentRecordView = self._store.save(
                filename=command.filename,
                content=raw_bytes,
                existing_refs=command.existing_refs,
            )
        except (ValueError, DittoError) as exc:
            raise AppCommandError(str(exc)) from exc
        return ManualAttachmentReceipt(
            account_id=command.account_id,
            relative_path=record.relative_path,
            extension=record.extension,
            size_bytes=record.size_bytes,
            sha256=record.sha256,
            created_at=record.created_at,
        )
