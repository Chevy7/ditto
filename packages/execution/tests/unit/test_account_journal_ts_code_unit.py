"""Unit tests for ADR 0024 immutable ``ts_code`` embedding in account ledger events."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import orjson
import pytest
from ditto_execution.storage.sqlite.account_journal import (
    AccountJournalIntegrityError,
    SqliteAccountEventJournal,
)
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    AccountLedgerError,
    create_account_event,
)


def _manual_account() -> AccountDefinition:
    return AccountDefinition(
        account_id="manual-ts-code",
        kind=AccountKind.MANUAL,
        name="TS Code Test",
        opened_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_legacy_event_without_ts_code_keeps_payload_and_hash_byte_stable(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "workstation.sqlite"
    account = _manual_account()
    with SqliteAccountEventJournal(str(db_path)) as journal:
        journal.create_account(account)
        ev = create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ev-legacy",
                trade_date="2026-01-05",
                settlement_date="2026-01-06",
                recorded_at=datetime(2026, 1, 5, 9, 30, tzinfo=UTC),
                idempotency_key="idem-legacy",
                actor="tester",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(10001),
                quantity=Decimal("100"),
                price=Decimal("10.00"),
            ),
        )
        assert ev.ts_code is None
        journal.append(ev)
        reloaded = journal.get_event(account.account_id, "ev-legacy")
        assert reloaded == ev

    with closing(sqlite3.connect(str(db_path))) as conn:
        raw_json = conn.execute(
            "SELECT payload_json FROM account_journal_events "
            "WHERE event_id = 'ev-legacy'"
        ).fetchone()[0]
    payload = orjson.loads(raw_json)
    assert "ts_code" not in payload


def test_new_event_with_ts_code_persists_normalizes_and_detects_tampering(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "workstation.sqlite"
    account = _manual_account()
    with SqliteAccountEventJournal(str(db_path)) as journal:
        journal.create_account(account)
        ev = create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ev-with-code",
                trade_date="2026-01-05",
                settlement_date="2026-01-06",
                recorded_at=datetime(2026, 1, 5, 9, 30, tzinfo=UTC),
                idempotency_key="idem-code",
                actor="tester",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(10001),
                ts_code=" 000001.sz ",
                quantity=Decimal("100"),
                price=Decimal("10.00"),
            ),
        )
        assert ev.ts_code == "000001.SZ"
        journal.append(ev)
        reloaded = journal.get_event(account.account_id, "ev-with-code")
        assert reloaded == ev
        assert reloaded is not None
        assert reloaded.ts_code == "000001.SZ"

    # Mutating ts_code directly in SQLite must trigger hash verification failure.
    with closing(sqlite3.connect(str(db_path))) as conn:
        raw_json = conn.execute(
            "SELECT payload_json FROM account_journal_events "
            "WHERE event_id = 'ev-with-code'"
        ).fetchone()[0]
        tampered = orjson.loads(raw_json)
        tampered["ts_code"] = "600519.SH"
        with conn:
            conn.execute(
                "UPDATE account_journal_events SET payload_json = ? "
                "WHERE event_id = 'ev-with-code'",
                (orjson.dumps(tampered).decode(),),
            )

    with (
        SqliteAccountEventJournal(str(db_path)) as journal,
        pytest.raises(AccountJournalIntegrityError),
    ):
        journal.get_event(account.account_id, "ev-with-code")


def test_ts_code_validation_rejects_cash_only_or_blank_values() -> None:
    account = _manual_account()
    with pytest.raises(AccountLedgerError, match="ts_code requires instrument_id"):
        create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.DEPOSIT,
                event_id="ev-bad-cash",
                trade_date="2026-01-05",
                settlement_date="2026-01-05",
                recorded_at=datetime(2026, 1, 5, 9, 30, tzinfo=UTC),
                idempotency_key="idem-bad-cash",
                actor="tester",
                source=AccountEventSource.MANUAL_ENTRY,
                ts_code="000001.SZ",
                gross_amount=Decimal("1000.00"),
            ),
        )

    with pytest.raises(AccountLedgerError, match="ts_code must be non-empty"):
        create_account_event(
            account=account,
            draft=AccountEventDraft(
                event_type=AccountEventType.BUY,
                event_id="ev-blank",
                trade_date="2026-01-05",
                settlement_date="2026-01-06",
                recorded_at=datetime(2026, 1, 5, 9, 30, tzinfo=UTC),
                idempotency_key="idem-blank",
                actor="tester",
                source=AccountEventSource.MANUAL_ENTRY,
                instrument_id=InstrumentId(10001),
                ts_code="   ",
                quantity=Decimal("100"),
                price=Decimal("10.00"),
            ),
        )
