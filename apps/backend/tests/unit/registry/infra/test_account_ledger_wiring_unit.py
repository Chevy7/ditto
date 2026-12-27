"""Composition-root wiring for the account-ledger storage port."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import create_autospec

from dishka import Provider, Scope, make_container, provide
from ditto_application.commands.account_ledger import (
    CreateAccountHandler,
    ManualAccountCommandHandler,
)
from ditto_application.providers.account_ledger import AppAccountLedgerProvider
from ditto_application.queries.account_ledger import AccountLedgerQuery
from ditto_data.lake.query_service import LakeQueryService
from ditto_execution.di import ExecutionStorageProvider
from ditto_platform.foundation import (
    SQLitePool,
    WorkstationDatabase,
)
from ditto_portfolio.account_ledger import AccountEventJournalPort


class _TestSqliteProvider(Provider):
    scope = Scope.APP

    def __init__(self, database: Path) -> None:
        super().__init__()
        self._database = database

    @provide
    def lake_query(self) -> LakeQueryService:
        return create_autospec(LakeQueryService, instance=True)

    @provide
    def sqlite_pool(self) -> Iterator[SQLitePool]:
        pool = SQLitePool(str(self._database))
        try:
            yield pool
        finally:
            pool.close_all()

    @provide
    def workstation_database(self, sqlite_pool: SQLitePool) -> WorkstationDatabase:
        return WorkstationDatabase(sqlite_pool)


def test_account_ledger_port_and_application_handlers_share_one_lifetime(
    tmp_path: Path,
) -> None:
    database = tmp_path / "metadata.sqlite"
    container = make_container(
        _TestSqliteProvider(database),
        ExecutionStorageProvider(),
        AppAccountLedgerProvider(),
    )
    try:
        journal = container.get(AccountEventJournalPort)

        assert container.get(AccountEventJournalPort) is journal
        assert isinstance(container.get(CreateAccountHandler), CreateAccountHandler)
        assert isinstance(
            container.get(ManualAccountCommandHandler),
            ManualAccountCommandHandler,
        )
        assert isinstance(container.get(AccountLedgerQuery), AccountLedgerQuery)
    finally:
        container.close()

    assert database.exists()
