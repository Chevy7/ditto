"""Unit tests for immutable ``ticker`` embedding and ``ts_code`` hash stability."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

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
from ditto_portfolio.account_projection import AccountLedgerRebuilder


def _manual_account() -> AccountDefinition:
    return AccountDefinition(
        account_id="manual-ticker",
        kind=AccountKind.MANUAL,
        name="Ticker Test",
        opened_at=datetime(2026, 1, 1, tzinfo=UTC),
    )


def test_legacy_event_without_ticker_keeps_payload_and_hash_byte_stable(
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
        assert ev.ticker is None
        journal.append(ev)
        reloaded = journal.get_event(account.account_id, "ev-legacy")
        assert reloaded == ev

    with closing(sqlite3.connect(str(db_path))) as conn:
        raw_json = conn.execute(
            "SELECT payload_json FROM ledger_event WHERE event_id = 'ev-legacy'"
        ).fetchone()[0]
    payload = json.loads(raw_json)
    assert "ticker" not in payload
    assert "ts_code" not in payload


def test_new_event_with_ticker_persists_normalizes_and_detects_tampering(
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
                ticker=" 000001.sz ",
                quantity=Decimal("100"),
                price=Decimal("10.00"),
            ),
        )
        assert ev.ticker == "000001.SZ"
        journal.append(ev)
        reloaded = journal.get_event(account.account_id, "ev-with-code")
        assert reloaded == ev
        assert reloaded is not None
        assert reloaded.ticker == "000001.SZ"

    with closing(sqlite3.connect(str(db_path))) as conn:
        raw_json = conn.execute(
            "SELECT payload_json FROM ledger_event WHERE event_id = 'ev-with-code'"
        ).fetchone()[0]
        persisted = json.loads(raw_json)
        assert persisted["ticker"] == "000001.SZ"
        assert "ts_code" not in persisted
        tampered = dict(persisted)
        tampered["ticker"] = "600519.SH"
        with conn:
            conn.execute(
                "UPDATE ledger_event SET payload_json = ? "
                "WHERE event_id = 'ev-with-code'",
                (json.dumps(tampered, ensure_ascii=False, separators=(",", ":")),),
            )

    with (
        SqliteAccountEventJournal(str(db_path)) as journal,
        pytest.raises(AccountJournalIntegrityError),
    ):
        journal.get_event(account.account_id, "ev-with-code")


def test_historical_ts_code_payload_json_rehydrates_with_intact_event_hash(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "workstation.sqlite"
    account = _manual_account()
    opening_ev = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_type=AccountEventType.OPENING_CASH,
            event_id="ev-open-cash",
            trade_date="2026-01-02",
            settlement_date="2026-01-02",
            recorded_at=datetime(2026, 1, 2, 9, 0, tzinfo=UTC),
            idempotency_key="idem-open-cash",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            gross_amount=Decimal("200000.00"),
        ),
    )
    legacy_ev = create_account_event(
        account=account,
        ticker_hash_key="ts_code",
        draft=AccountEventDraft(
            event_type=AccountEventType.BUY,
            event_id="ev-hist-ts-code",
            trade_date="2026-01-05",
            settlement_date="2026-01-06",
            recorded_at=datetime(2026, 1, 5, 9, 30, tzinfo=UTC),
            idempotency_key="idem-hist-ts-code",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(10001),
            ticker="600519.SH",
            quantity=Decimal("100"),
            price=Decimal("1500.00"),
        ),
    )
    # Seed a pre-Z4 v8 ledger_event table whose generated column only read $.ts_code.
    with closing(sqlite3.connect(str(db_path))) as conn:
        conn.executescript(
            """
            CREATE TABLE ledger_account (
                account_id TEXT PRIMARY KEY,
                account_kind TEXT NOT NULL,
                account_name TEXT NOT NULL,
                opened_at TEXT NOT NULL,
                currency TEXT NOT NULL
            ) STRICT, WITHOUT ROWID;
            CREATE TABLE ledger_event (
                event_seq INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id TEXT NOT NULL UNIQUE,
                account_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                event_hash TEXT NOT NULL,
                payload_json TEXT NOT NULL CHECK (json_valid(payload_json)),
                trade_date TEXT GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.trade_date')
                ) STORED,
                event_type TEXT GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.event_type')
                ) STORED,
                instrument_id INTEGER GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.instrument_id')
                ) STORED,
                ticker TEXT GENERATED ALWAYS AS (
                    json_extract(payload_json, '$.ts_code')
                ) STORED,
                FOREIGN KEY (account_id) REFERENCES ledger_account(account_id),
                UNIQUE (account_id, idempotency_key)
            ) STRICT;
            """
        )

    with SqliteAccountEventJournal(str(db_path), ensure_schema=False) as journal:
        journal.create_account(account)
        journal.append(opening_ev)
        journal.append(legacy_ev)

    # Simulate historical row on disk hashed with key "ts_code" instead of "ticker".
    with closing(sqlite3.connect(str(db_path))) as conn:
        raw_json = conn.execute(
            "SELECT payload_json FROM ledger_event WHERE event_id = 'ev-hist-ts-code'"
        ).fetchone()[0]
        payload = json.loads(raw_json)
        payload["ts_code"] = payload.pop("ticker")
        with conn:
            conn.execute(
                "UPDATE ledger_event SET payload_json = ? "
                "WHERE event_id = 'ev-hist-ts-code'",
                (json.dumps(payload, ensure_ascii=False, separators=(",", ":")),),
            )
        gen_ticker = conn.execute(
            "SELECT ticker FROM ledger_event WHERE event_id = 'ev-hist-ts-code'"
        ).fetchone()[0]
        assert gen_ticker == "600519.SH"

    # Re-open with ensure_schema=True -> upgrades v8 generated column and appends SELL.
    post_z4_sell = create_account_event(
        account=account,
        draft=AccountEventDraft(
            event_type=AccountEventType.SELL,
            event_id="ev-post-z4-sell",
            trade_date="2026-01-08",
            settlement_date="2026-01-09",
            recorded_at=datetime(2026, 1, 8, 10, 0, tzinfo=UTC),
            idempotency_key="idem-post-z4-sell",
            actor="tester",
            source=AccountEventSource.MANUAL_ENTRY,
            instrument_id=InstrumentId(10001),
            ticker="600519.SH",
            quantity=Decimal("40"),
            price=Decimal("1550.00"),
        ),
    )
    with SqliteAccountEventJournal(str(db_path)) as journal:
        journal.append(post_z4_sell)
        rehydrated = journal.get_event(account.account_id, "ev-hist-ts-code")
        assert rehydrated is not None
        assert rehydrated.ticker == "600519.SH"
        assert rehydrated.event_hash == legacy_ev.event_hash
        events = journal.list_events(account.account_id)
        snapshot = AccountLedgerRebuilder().rebuild(
            account=account,
            events=events,
            as_of="2026-01-10",
        )
        assert snapshot.positions[0].quantity == Decimal("60")

    with closing(sqlite3.connect(str(db_path))) as conn:
        rows = conn.execute(
            "SELECT event_id, ticker, event_hash FROM ledger_event ORDER BY event_seq"
        ).fetchall()
        assert rows == [
            ("ev-open-cash", None, opening_ev.event_hash),
            ("ev-hist-ts-code", "600519.SH", legacy_ev.event_hash),
            ("ev-post-z4-sell", "600519.SH", post_z4_sell.event_hash),
        ]


def test_ticker_validation_rejects_cash_only_or_blank_values() -> None:
    account = _manual_account()
    with pytest.raises(AccountLedgerError, match="ticker requires instrument_id"):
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
                ticker="000001.SZ",
                gross_amount=Decimal("1000.00"),
            ),
        )

    with pytest.raises(AccountLedgerError, match="ticker must be non-empty"):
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
                ticker="   ",
                quantity=Decimal("100"),
                price=Decimal("10.00"),
            ),
        )
