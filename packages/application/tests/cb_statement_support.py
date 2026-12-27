"""Shared real journal and bond reference setup for statement tests."""

from datetime import UTC, datetime
from pathlib import Path

from ditto_application.commands.account_ledger import (
    CreateAccountCommand,
    CreateAccountHandler,
    ManualAccountCommandHandler,
)
from ditto_data.reference.store import ReferenceStore
from ditto_execution.statements import build_reference_symbol_resolver
from ditto_execution.storage.sqlite.account_journal import SqliteAccountEventJournal
from ditto_kernel.reference import CBProfileRow, InstrumentMasterRow


def seed_cb_statement_handler(
    tmp_path: Path,
) -> tuple[SqliteAccountEventJournal, ManualAccountCommandHandler]:
    state_root = tmp_path / "state"
    ref_store = ReferenceStore(state_root)
    ref_store.upsert_instruments(
        [
            InstrumentMasterRow(
                instrument_id=1001,
                vendor_code="600519.SH",
                ticker="600519",
                name="贵州茅台",
                asset_class="stock",
                exchange="SSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=1002,
                vendor_code="000001.SZ",
                ticker="000001",
                name="平安银行",
                asset_class="stock",
                exchange="SZSE",
                board="main",
            ),
            InstrumentMasterRow(
                instrument_id=5001,
                vendor_code="110099.SH",
                ticker="110099",
                name="茅台转债",
                asset_class="cb",
                exchange="SSE",
            ),
        ]
    )
    ref_store.upsert_cb_profiles(
        [
            CBProfileRow(
                instrument_id=5001,
                underlying_instrument_id=1001,
                par_value=100.0,
                initial_convert_price=10.0,
            )
        ]
    )

    ws_db = state_root / "workstation" / "workstation.sqlite"
    ws_db.parent.mkdir(parents=True, exist_ok=True)
    journal = SqliteAccountEventJournal(str(ws_db))
    assert ref_store.user_version() == 3

    CreateAccountHandler(journal=journal).handle(
        CreateAccountCommand.manual(
            account_id="acct-cb-1",
            name="转债实盘账户",
            opened_at=datetime(2025, 1, 1, tzinfo=UTC),
        )
    )
    handler = ManualAccountCommandHandler(
        journal=journal,
        clock=lambda: datetime(2025, 6, 30, 12, 0, tzinfo=UTC),
        symbol_resolver=build_reference_symbol_resolver(ref_store),
        cb_profile_lookup=ref_store.get_cb_profile,
    )
    return journal, handler
