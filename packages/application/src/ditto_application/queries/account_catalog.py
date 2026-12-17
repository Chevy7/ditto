"""
Read-only account and paper-session catalogs for entity pickers.

The comparison workspace needs to offer MANUAL/PAPER accounts and their
paper sessions without hand-typed internal identifiers; these queries are
plain deterministic reads over the journal and session stores.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from ditto_execution.paper.session import PaperSessionStorePort
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventJournalPort,
    AccountKind,
    ledger_hash,
)
from ditto_portfolio.account_projection import (
    CONSOLIDATED_MANUAL_ACCOUNT_ID,
    CONSOLIDATED_MANUAL_ACCOUNT_NAME,
    consolidate_ledger_hash,
)

__all__ = [
    "AccountCatalogEntryView",
    "ListManualAccountsQuery",
    "ListPaperAccountsQuery",
    "ListPaperSessionsQuery",
    "PaperSessionCatalogEntryView",
]


@dataclass(frozen=True, kw_only=True)
class AccountCatalogEntryView:
    """One selectable account identity with optional Paper context metadata."""

    account_id: str
    account_kind: str
    account_name: str
    currency: str
    opened_at: datetime
    bound_strategy_id: str | None = None
    bound_strategy_name: str | None = None
    auto_follow: bool = False
    price_mode: str | None = None
    latest_session_id: str | None = None
    latest_session_trade_date: str | None = None
    latest_session_status: str | None = None
    ledger_event_count: int = 0
    ledger_hash: str | None = None


@dataclass(frozen=True, kw_only=True)
class PaperSessionCatalogEntryView:
    """One selectable paper session bound to one PAPER account."""

    session_id: str
    account_id: str
    strategy_id: str
    trade_date: str
    status: str
    revision: int
    created_at: datetime
    updated_at: datetime


def _entry(account: AccountDefinition) -> AccountCatalogEntryView:
    return AccountCatalogEntryView(
        account_id=account.account_id,
        account_kind=account.kind.value,
        account_name=account.name,
        currency=account.currency,
        opened_at=account.opened_at,
    )


class ListManualAccountsQuery:
    """List MANUAL accounts in deterministic id order."""

    def __init__(self, *, journal: AccountEventJournalPort) -> None:
        self._journal = journal

    def list(
        self,
        *,
        include_consolidated: bool = False,
    ) -> tuple[AccountCatalogEntryView, ...]:
        """Return every MANUAL account; optionally include virtual ALL_MANUAL view."""
        manual_accounts = [
            account
            for account in self._journal.list_accounts()
            if account.kind is AccountKind.MANUAL
        ]
        entries = [_entry(account) for account in manual_accounts]
        if include_consolidated and manual_accounts:
            full_hashes: list[tuple[str, str]] = []
            total_events = 0
            for acct in manual_accounts:
                evs = self._journal.list_events(acct.account_id)
                total_events += len(evs)
                full_hashes.append((acct.account_id, ledger_hash(evs)))
            entries.insert(
                0,
                AccountCatalogEntryView(
                    account_id=CONSOLIDATED_MANUAL_ACCOUNT_ID,
                    account_kind=AccountKind.MANUAL.value,
                    account_name=CONSOLIDATED_MANUAL_ACCOUNT_NAME,
                    currency="CNY",
                    opened_at=min(acct.opened_at for acct in manual_accounts),
                    ledger_event_count=total_events,
                    ledger_hash=consolidate_ledger_hash(full_hashes),
                ),
            )
        return tuple(entries)


class ListPaperAccountsQuery:
    """List PAPER accounts in deterministic id order with binding & session context."""

    def __init__(
        self,
        *,
        journal: AccountEventJournalPort,
        store: PaperSessionStorePort | None = None,
        strategy_name_lookup: Callable[[str], str | None] | None = None,
    ) -> None:
        self._journal = journal
        self._store = store
        self._strategy_name_lookup = strategy_name_lookup

    def list(self) -> tuple[AccountCatalogEntryView, ...]:
        """Return every PAPER account; an empty catalog is a valid answer."""
        entries: list[AccountCatalogEntryView] = []
        for account in self._journal.list_accounts():
            if account.kind is not AccountKind.PAPER:
                continue
            events = self._journal.list_events(account.account_id)
            event_count = len(events)
            lhash = ledger_hash(events) if events else None
            bound_strategy_id: str | None = None
            bound_strategy_name: str | None = None
            auto_follow = False
            price_mode: str | None = None
            latest_session_id: str | None = None
            latest_session_trade_date: str | None = None
            latest_session_status: str | None = None
            if self._store is not None:
                binding = self._store.get_auto_follow_binding(account.account_id)
                if binding is not None:
                    bound_strategy_id = binding.strategy_id
                    auto_follow = binding.auto_follow
                    price_mode = binding.price_mode
                    if self._strategy_name_lookup is not None:
                        bound_strategy_name = self._strategy_name_lookup(
                            binding.strategy_id
                        )
                sessions = self._store.list_sessions(account.account_id)
                if sessions:
                    latest = sessions[-1]
                    latest_session_id = latest.session_id
                    latest_session_trade_date = latest.trade_date
                    latest_session_status = latest.status.value
            entries.append(
                AccountCatalogEntryView(
                    account_id=account.account_id,
                    account_kind=account.kind.value,
                    account_name=account.name,
                    currency=account.currency,
                    opened_at=account.opened_at,
                    bound_strategy_id=bound_strategy_id,
                    bound_strategy_name=bound_strategy_name,
                    auto_follow=auto_follow,
                    price_mode=price_mode,
                    latest_session_id=latest_session_id,
                    latest_session_trade_date=latest_session_trade_date,
                    latest_session_status=latest_session_status,
                    ledger_event_count=event_count,
                    ledger_hash=lhash,
                )
            )
        return tuple(entries)


class ListPaperSessionsQuery:
    """List one account's paper sessions in deterministic trade-date order."""

    def __init__(self, *, store: PaperSessionStorePort) -> None:
        self._store = store

    def list(self, account_id: str) -> tuple[PaperSessionCatalogEntryView, ...]:
        """Return the account's sessions; an unknown account simply has none."""
        return tuple(
            PaperSessionCatalogEntryView(
                session_id=session.session_id,
                account_id=session.account_id,
                strategy_id=session.strategy_id,
                trade_date=session.trade_date,
                status=session.status.value,
                revision=session.revision,
                created_at=session.created_at,
                updated_at=session.updated_at,
            )
            for session in self._store.list_sessions(account_id)
        )
