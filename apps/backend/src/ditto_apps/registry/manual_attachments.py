"""Composition-root binding for safe local lightweight MANUAL ledger attachments."""

from __future__ import annotations

from datetime import UTC, datetime

from dishka import Provider, Scope, provide
from ditto_application.commands.account_ledger import (
    ManualAccountCommandHandler,
    OnboardingPriceLookup,
)
from ditto_application.commands.manual_attachments import ManualAttachmentCommandHandler
from ditto_application.contracts.attachment import AttachmentStorePort
from ditto_data.config.data_store import DataStoreSettings
from ditto_execution.statements import (
    build_reference_symbol_resolver,
)
from ditto_execution.storage.attachments import SafeAttachmentStore
from ditto_kernel.reference import ReferenceReaderPort
from ditto_portfolio.account_ledger import AccountEventJournalPort

__all__ = [
    "ManualAccountAttachmentWiringProvider",
    "ManualAttachmentStorageProvider",
]


class ManualAttachmentStorageProvider(Provider):
    """Bind SafeAttachmentStore (<state_root>/workstation/attachments) to port."""

    scope = Scope.APP

    @provide
    def attachment_store_port(
        self,
        settings: DataStoreSettings,
    ) -> AttachmentStorePort:
        """Provide safe local attachment store under ``workstation/attachments``."""
        return SafeAttachmentStore(
            state_root=settings.resolved_state_root / "workstation"
        )

    @provide
    def manual_attachment_handler(
        self,
        account_journal: AccountEventJournalPort,
        attachment_store: AttachmentStorePort,
    ) -> ManualAttachmentCommandHandler:
        """Provide MANUAL account safe local attachment upload handler."""
        return ManualAttachmentCommandHandler(
            journal=account_journal,
            attachment_store=attachment_store,
        )


class ManualAccountAttachmentWiringProvider(Provider):
    """Override ManualAccountCommandHandler in app container with attachment checks."""

    scope = Scope.APP

    @provide
    def manual_account_command_handler(
        self,
        journal: AccountEventJournalPort,
        attachment_store: AttachmentStorePort,
        reference_store: ReferenceReaderPort,
        price_lookup: OnboardingPriceLookup,
    ) -> ManualAccountCommandHandler:
        """Bind attachment validator, symbol resolver, label & PIT price lookup."""

        def _label_lookup(instrument_id: int) -> tuple[str, str] | None:
            record = reference_store.get_instrument(instrument_id)
            if record is None:
                return None
            return (record.vendor_code, record.name)

        return ManualAccountCommandHandler(
            journal=journal,
            clock=lambda: datetime.now(UTC),
            attachment_store=attachment_store,
            symbol_resolver=build_reference_symbol_resolver(reference_store),
            instrument_label_lookup=_label_lookup,
            cb_profile_lookup=reference_store.get_cb_profile,
            price_lookup=price_lookup,
        )
