"""Verify transferred lot cost across statement parsing and journal commit."""

from decimal import Decimal
from pathlib import Path

import pytest
from ditto_kernel.identity import InstrumentId
from packages.application.tests.cb_statement_support import seed_cb_statement_handler


@pytest.mark.integration
@pytest.mark.parametrize("gross", ["0", "12000"])
def test_transferred_bond_retains_lot_basis_on_conversion(
    tmp_path: Path, gross: str
) -> None:
    from ditto_application.commands.account_ledger import (
        ManualEventInput,
        RecordManualEventCommand,
    )
    from ditto_portfolio.account_ledger import AccountEventType

    journal, handler = seed_cb_statement_handler(tmp_path)
    try:
        handler.record(
            RecordManualEventCommand(
                account_id="acct-cb-1",
                event=ManualEventInput(
                    event_type=AccountEventType.TRANSFER_IN,
                    trade_date="2025-05-07",
                    settlement_date="2025-05-07",
                    idempotency_key="transfer-110099",
                    actor="user",
                    instrument_id=InstrumentId(5001),
                    quantity=Decimal("100"),
                    price=Decimal("120"),
                    gross_amount=Decimal(gross),
                ),
            )
        )
        conversion = "\n".join(
            [
                "成交日期\t证券代码\t证券名称\t业务名称\t成交数量\t成交均价\t成交金额\t佣金\t印花税\t合同编号",
                "2025-05-12\t110099.SH\t茅台转债\t可转债转股\t-100\t0\t0\t0\t0\tCONV-1",
                "2025-05-12\t600519.SH\t贵州茅台\t可转债转股\t1200\t0\t0\t0\t0\tCONV-1",
            ]
        )
        preview = handler.preview_statement_import(
            account_id="acct-cb-1", raw_content=conversion, actor="user"
        )
        assert preview.can_commit, preview.errors
        assert [r.gross_amount for r in preview.items] == [Decimal("12000")] * 2
        assert (
            handler.import_csv(
                account_id="acct-cb-1", csv_text=conversion, actor="user"
            ).imported_count
            == 2
        )
        committed = journal.list_events("acct-cb-1")
        assert committed[0].gross_amount == Decimal(gross)
        assert [ev.gross_amount for ev in committed[1:]] == [Decimal("12000")] * 2
    finally:
        journal.close()
