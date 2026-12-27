"""
SQLite provider for the portfolio ``AccountEventJournalPort`` contract.

The schema is intentionally fresh and separate from legacy execution snapshot
tables. Decimal values are stored as canonical strings inside the immutable JSON
payload, avoiding binary floating-point drift during replay.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Generator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from datetime import datetime
from decimal import Decimal
from types import TracebackType
from typing import cast
from uuid import uuid4

from ditto_kernel.identity import InstrumentId
from ditto_platform.foundation import (
    SQLiteClient,
    SQLitePool,
    format_utc_iso,
    json_dumps,
    json_loads,
)
from ditto_portfolio.account_ledger import (
    AccountDefinition,
    AccountEvent,
    AccountEventDraft,
    AccountEventSource,
    AccountEventType,
    AccountKind,
    AccountLedgerChronologyConflict,
    AccountLedgerError,
    AccountLedgerRevisionConflict,
    FlowPosition,
    create_account_event,
    ledger_hash_from_event_hashes,
)

from ditto_execution._schema import LEDGER_DDL
from ditto_execution.errors import ExecutionError

__all__ = [
    "ACCOUNT_JOURNAL_DDL",
    "AccountJournalConflictError",
    "AccountJournalIntegrityError",
    "SqliteAccountEventJournal",
]


class AccountJournalConflictError(ExecutionError):
    """An immutable account identity or append-only event already exists."""


class AccountJournalIntegrityError(ExecutionError):
    """Persisted account-journal data failed validation."""


ACCOUNT_JOURNAL_DDL = LEDGER_DDL

_INSERT_ACCOUNT = """
INSERT INTO ledger_account
    (account_id, account_kind, account_name, opened_at, currency)
VALUES (?, ?, ?, ?, ?)
"""

_SELECT_ACCOUNT = """
SELECT account_id, account_kind, account_name, opened_at, currency
FROM ledger_account
WHERE account_id = ?
"""

_LIST_ACCOUNTS = """
SELECT account_id, account_kind, account_name, opened_at, currency
FROM ledger_account
ORDER BY account_id ASC
"""

_INSERT_EVENT = """
INSERT INTO ledger_event
    (event_id, account_id, idempotency_key, event_hash, payload_json)
VALUES (?, ?, ?, ?, ?)
"""

_SELECT_EVENT = """
SELECT payload_json
FROM ledger_event
WHERE account_id = ? AND event_id = ?
"""

_SELECT_IDEMPOTENCY = """
SELECT payload_json
FROM ledger_event
WHERE account_id = ? AND idempotency_key = ?
"""

_LIST_EVENTS = """
SELECT payload_json
FROM ledger_event
WHERE account_id = ?
ORDER BY event_seq ASC
"""

_LIST_EVENT_HASHES = """
SELECT event_hash
FROM ledger_event
WHERE account_id = ?
ORDER BY event_seq ASC
"""

_HAS_LATER_TRADE_DATE = """
SELECT 1
FROM ledger_event
WHERE account_id = ? AND trade_date > ?
LIMIT 1
"""


class SqliteAccountEventJournal(AbstractContextManager["SqliteAccountEventJournal"]):
    """Fresh SQLite append-only journal for PAPER and MANUAL accounts."""

    _client: SQLiteClient | None

    def __init__(
        self,
        database: str | SQLiteClient,
        *,
        ensure_schema: bool = True,
    ) -> None:
        """Bind a pooled client or own a pool for a standalone database path."""
        if isinstance(database, str):
            owned_pool = SQLitePool(database, synchronous="FULL")
            client = SQLiteClient(owned_pool)
        else:
            owned_pool = None
            client = database
        if ensure_schema:
            connection = client.conn
            connection.executescript(LEDGER_DDL)
            connection.commit()
        self._client = client
        self._owned_pool = owned_pool

    @property
    def _db(self) -> sqlite3.Connection:
        """Return the live connection or fail after close."""
        if self._client is None:
            raise AccountJournalIntegrityError("account journal is closed")
        return self._client.conn

    def create_account(self, account: AccountDefinition) -> AccountDefinition:
        """Create an immutable identity or replay the exact existing identity."""
        if account.account_id.strip().upper() == "ALL_MANUAL":
            raise AccountLedgerError(
                "ALL_MANUAL is a reserved virtual consolidated account identifier"
            )
        existing = self.get_account(account.account_id)
        if existing is not None:
            if existing != account:
                raise AccountJournalConflictError(
                    f"account identity conflict: {account.account_id}"
                )
            return existing
        try:
            self._db.execute(
                _INSERT_ACCOUNT,
                (
                    account.account_id,
                    account.kind.value,
                    account.name,
                    format_utc_iso(account.opened_at),
                    account.currency,
                ),
            )
            self._db.commit()
        except sqlite3.IntegrityError as exc:
            self._db.rollback()
            raise AccountJournalConflictError(
                f"account identity conflict: {account.account_id}"
            ) from exc
        return account

    def create_account_with_events(
        self,
        account: AccountDefinition,
        events: tuple[AccountEvent, ...],
    ) -> tuple[AccountDefinition, tuple[AccountEvent, ...]]:
        """Atomically create an account and its Day-0 opening events in one tx."""
        if account.account_id.strip().upper() == "ALL_MANUAL":
            raise AccountLedgerError(
                "ALL_MANUAL is a reserved virtual consolidated account identifier"
            )
        try:
            with self._write_tx():
                existing = self.get_account(account.account_id)
                if existing is not None:
                    raise AccountJournalConflictError(
                        f"account identity conflict: {account.account_id}"
                    )
                self._db.execute(
                    _INSERT_ACCOUNT,
                    (
                        account.account_id,
                        account.kind.value,
                        account.name,
                        format_utc_iso(account.opened_at),
                        account.currency,
                    ),
                )
                for event in events:
                    self._append_uncommitted(event)
        except sqlite3.IntegrityError as exc:
            raise AccountJournalConflictError(
                f"atomic onboarding conflict: {account.account_id}"
            ) from exc
        return account, events

    def get_account(self, account_id: str) -> AccountDefinition | None:
        """Read one exact account definition."""
        row = self._db.execute(_SELECT_ACCOUNT, (account_id,)).fetchone()
        if row is None:
            return None
        return _account_from_row(row)

    def list_accounts(self) -> tuple[AccountDefinition, ...]:
        """Read every account identity in deterministic id order."""
        rows = self._db.execute(_LIST_ACCOUNTS).fetchall()
        return tuple(_account_from_row(row) for row in rows)

    def rename_account(self, account_id: str, new_name: str) -> AccountDefinition:
        """Update account display name without mutating immutable ledger events."""
        cleaned = new_name.strip()
        if not cleaned:
            raise AccountLedgerError("account display name must be non-empty")
        existing = self.get_account(account_id)
        if existing is None:
            raise AccountJournalConflictError(f"account not found: {account_id}")
        self._db.execute(
            "UPDATE ledger_account SET account_name = ? WHERE account_id = ?",
            (cleaned, account_id),
        )
        self._db.commit()
        updated = self.get_account(account_id)
        if updated is None:
            raise AccountJournalIntegrityError(
                f"account vanished after rename: {account_id}"
            )
        return updated

    def append(self, event: AccountEvent) -> AccountEvent:
        """Append exactly one immutable event."""
        return self.append_many((event,))[0]

    @contextmanager
    def _write_tx(self) -> Generator[None]:
        connection = self._db
        if connection.in_transaction:
            sp = f"ditto_journal_{uuid4().hex[:12]}"
            connection.execute(f"SAVEPOINT {sp}")
            try:
                yield
            except BaseException:
                connection.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                connection.execute(f"RELEASE SAVEPOINT {sp}")
                raise
            else:
                connection.execute(f"RELEASE SAVEPOINT {sp}")
            return
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
            connection.commit()
        except BaseException:
            connection.rollback()
            raise

    def _require_revision(self, account_id: str, expected: str) -> None:
        current = ledger_hash_from_event_hashes(
            row[0] for row in self._db.execute(_LIST_EVENT_HASHES, (account_id,))
        )
        if current != expected:
            raise AccountLedgerRevisionConflict(
                f"account ledger revision conflict: {account_id}"
            )

    def append_manual_if_revision(
        self, events: tuple[AccountEvent, ...], *, expected_ledger_hash: str
    ) -> None:
        """Check one prefix under the SQLite write lock and append all or none."""
        if not events:
            return
        account_id = events[0].account_id
        if any(
            event.account_id != account_id
            or event.account_kind is not AccountKind.MANUAL
            for event in events
        ):
            raise AccountJournalConflictError("expected a single MANUAL account")
        try:
            with self._write_tx():
                self._require_revision(account_id, expected_ledger_hash)
                for event in events:
                    self._append_uncommitted(event)
        except sqlite3.IntegrityError as exc:
            raise AccountJournalConflictError("account event append conflict") from exc

    def append_if_revision(
        self,
        event: AccountEvent,
        *,
        expected_ledger_hash: str,
    ) -> AccountEvent:
        """
        Append only when the account stream still matches the expected revision.

        The check and the insert share one ``BEGIN IMMEDIATE`` transaction (or
        a nested savepoint inside an outer ``trading.sqlite`` transaction), so
        any concurrent append invalidates this one instead of racing past it.
        The guarded append also refuses to trail events dated after it, because
        the ledger projection replays in append order.
        """
        try:
            with self._write_tx():
                self._require_revision(event.account_id, expected_ledger_hash)
                if self._has_later_trade_date_uncommitted(event.account_id, event):
                    raise AccountLedgerChronologyConflict(
                        f"account ledger trails later trade dates: {event.account_id}"
                    )
                self._append_uncommitted(event)
        except sqlite3.IntegrityError as exc:
            raise AccountJournalConflictError("account event append conflict") from exc
        return event

    def _has_later_trade_date_uncommitted(
        self,
        account_id: str,
        event: AccountEvent,
    ) -> bool:
        row = self._db.execute(
            _HAS_LATER_TRADE_DATE,
            (account_id, event.trade_date),
        ).fetchone()
        return row is not None

    def append_many(
        self,
        events: tuple[AccountEvent, ...],
    ) -> tuple[AccountEvent, ...]:
        """Append a batch atomically and roll back every row on any conflict."""
        if not events:
            return ()
        try:
            with self._write_tx():
                for event in events:
                    self._append_uncommitted(event)
        except sqlite3.IntegrityError as exc:
            raise AccountJournalConflictError("account event append conflict") from exc
        return events

    def _append_uncommitted(self, event: AccountEvent) -> None:
        account = self.get_account(event.account_id)
        if account is None:
            raise AccountJournalConflictError(f"account not found: {event.account_id}")
        account.assert_accepts(event)
        if self.get_event(event.account_id, event.event_id) is not None:
            raise AccountJournalConflictError(f"event_id conflict: {event.event_id}")
        if (
            self.find_by_idempotency_key(
                event.account_id,
                event.idempotency_key,
            )
            is not None
        ):
            raise AccountJournalConflictError(
                f"idempotency_key conflict: {event.idempotency_key}"
            )
        self._db.execute(
            _INSERT_EVENT,
            (
                event.event_id,
                event.account_id,
                event.idempotency_key,
                event.event_hash,
                _serialize_event(event),
            ),
        )

    def get_event(self, account_id: str, event_id: str) -> AccountEvent | None:
        """Read one exact event without falling back to latest."""
        row = self._db.execute(_SELECT_EVENT, (account_id, event_id)).fetchone()
        return self._event_from_row(account_id, row) if row is not None else None

    def find_by_idempotency_key(
        self,
        account_id: str,
        idempotency_key: str,
    ) -> AccountEvent | None:
        """Resolve one exact idempotent append receipt."""
        row = self._db.execute(
            _SELECT_IDEMPOTENCY,
            (account_id, idempotency_key),
        ).fetchone()
        return self._event_from_row(account_id, row) if row is not None else None

    def list_events(self, account_id: str) -> tuple[AccountEvent, ...]:
        """Read the complete stream in durable append order."""
        rows = self._db.execute(_LIST_EVENTS, (account_id,)).fetchall()
        return tuple(self._event_from_row(account_id, row) for row in rows)

    def _event_from_row(
        self,
        account_id: str,
        row: sqlite3.Row,
    ) -> AccountEvent:
        account = self.get_account(account_id)
        if account is None:
            raise AccountJournalIntegrityError(
                f"event account identity missing: {account_id}"
            )
        try:
            return _deserialize_event(_row_text(row, "payload_json"), account)
        except (KeyError, TypeError, ValueError) as exc:
            raise AccountJournalIntegrityError(
                f"invalid persisted account event: {account_id}"
            ) from exc

    def close(self) -> None:
        """Close the journal idempotently."""
        if self._client is not None:
            if self._owned_pool is not None:
                self._owned_pool.close_all()
            self._client = None
            self._owned_pool = None

    def __enter__(self) -> SqliteAccountEventJournal:
        """Enter a managed journal lifetime."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        """Close the journal when leaving a managed lifetime."""
        self.close()


def _serialize_event(event: AccountEvent) -> str:
    payload = {
        "event_id": event.event_id,
        "event_type": event.event_type.value,
        "trade_date": event.trade_date,
        "settlement_date": event.settlement_date,
        "recorded_at": event.recorded_at.isoformat(),
        "idempotency_key": event.idempotency_key,
        "actor": event.actor,
        "source": event.source.value,
        "instrument_id": (
            int(event.instrument_id) if event.instrument_id is not None else None
        ),
        "currency": event.currency,
        "quantity": format(event.quantity, "f"),
        "price": format(event.price, "f"),
        "gross_amount": format(event.gross_amount, "f"),
        "fees": format(event.fees, "f"),
        "tax": format(event.tax, "f"),
        "net_cash": format(event.net_cash, "f"),
        "note": event.note,
        "attachment_refs": event.attachment_refs,
        "external_reference": event.external_reference,
        "reverses_event_id": event.reverses_event_id,
        "corrects_event_id": event.corrects_event_id,
        "replacement_event_type": (
            event.replacement_event_type.value
            if event.replacement_event_type is not None
            else None
        ),
        "event_hash": event.event_hash,
    }
    # Absent-when-unset keeps pre-ADR-0024/C3 payloads byte-stable.
    for key, val in (
        ("ticker", event.ticker),
        (
            "flow_position",
            event.flow_position.value if event.flow_position is not None else None,
        ),
        (
            "planned_entry",
            format(event.planned_entry, "f")
            if event.planned_entry is not None
            else None,
        ),
        (
            "planned_stop",
            format(event.planned_stop, "f") if event.planned_stop is not None else None,
        ),
        (
            "planned_target",
            format(event.planned_target, "f")
            if event.planned_target is not None
            else None,
        ),
        ("risk_1r", format(event.risk_1r, "f") if event.risk_1r is not None else None),
        ("signal_id", event.signal_id),
        ("executed_at", event.executed_at),
        ("acquired_date", event.acquired_date),
        ("holding_period_tier", event.holding_period_tier),
        ("holding_tier_as_of_date", event.holding_tier_as_of_date),
        (
            "cum_taxable_div_per_share",
            format(event.cum_taxable_div_per_share, "f")
            if event.cum_taxable_div_per_share is not None
            else None,
        ),
        ("dividend_basis_status", event.dividend_basis_status),
    ):
        if val is not None:
            payload[key] = val
    if event.tags:
        payload["tags"] = event.tags
    return json_dumps(payload, sort_keys=True)


def _deserialize_event(payload_json: str, account: AccountDefinition) -> AccountEvent:
    payload = cast("Mapping[str, object]", json_loads(payload_json))
    replacement_raw = _optional_text(payload, "replacement_event_type")
    instrument_raw = payload.get("instrument_id")
    instrument_id = (
        InstrumentId(_integer(instrument_raw, "instrument_id"))
        if instrument_raw is not None
        else None
    )
    attachment_raw = payload.get("attachment_refs", ())
    if not isinstance(attachment_raw, Sequence) or isinstance(
        attachment_raw, str | bytes
    ):
        raise ValueError("attachment_refs must be a sequence")
    attachments = tuple(str(item) for item in cast("Sequence[object]", attachment_raw))
    flow_position_raw = _optional_text(payload, "flow_position")
    planned_entry_raw = _optional_text(payload, "planned_entry")
    planned_stop_raw = _optional_text(payload, "planned_stop")
    planned_target_raw = _optional_text(payload, "planned_target")
    risk_1r_raw = _optional_text(payload, "risk_1r")
    cum_div_raw = _optional_text(payload, "cum_taxable_div_per_share")
    tags_raw = payload.get("tags", ())
    if not isinstance(tags_raw, Sequence) or isinstance(tags_raw, str | bytes):
        raise ValueError("tags must be a sequence")
    tags = tuple(str(item) for item in cast("Sequence[object]", tags_raw))
    raw_ticker = _optional_text(payload, "ticker")
    ticker_hash_key = "ticker"
    if raw_ticker is None and "ts_code" in payload:
        raw_ticker = _optional_text(payload, "ts_code")
        if raw_ticker is not None:
            ticker_hash_key = "ts_code"
    event = create_account_event(
        account=account,
        ticker_hash_key=ticker_hash_key,
        draft=AccountEventDraft(
            event_type=AccountEventType(_text(payload, "event_type")),
            event_id=_text(payload, "event_id"),
            trade_date=_text(payload, "trade_date"),
            settlement_date=_text(payload, "settlement_date"),
            recorded_at=datetime.fromisoformat(_text(payload, "recorded_at")),
            idempotency_key=_text(payload, "idempotency_key"),
            actor=_text(payload, "actor"),
            source=AccountEventSource(_text(payload, "source")),
            instrument_id=instrument_id,
            ticker=raw_ticker,
            currency=_text(payload, "currency"),
            quantity=Decimal(_text(payload, "quantity")),
            price=Decimal(_text(payload, "price")),
            gross_amount=Decimal(_text(payload, "gross_amount")),
            fees=Decimal(_text(payload, "fees")),
            tax=Decimal(_text(payload, "tax")),
            net_cash=Decimal(_text(payload, "net_cash")),
            flow_position=(
                FlowPosition(flow_position_raw)
                if flow_position_raw is not None
                else None
            ),
            note=_text(payload, "note"),
            attachment_refs=attachments,
            external_reference=_optional_text(payload, "external_reference"),
            reverses_event_id=_optional_text(payload, "reverses_event_id"),
            corrects_event_id=_optional_text(payload, "corrects_event_id"),
            replacement_event_type=(
                AccountEventType(replacement_raw)
                if replacement_raw is not None
                else None
            ),
            planned_entry=(
                Decimal(planned_entry_raw) if planned_entry_raw is not None else None
            ),
            planned_stop=(
                Decimal(planned_stop_raw) if planned_stop_raw is not None else None
            ),
            planned_target=(
                Decimal(planned_target_raw) if planned_target_raw is not None else None
            ),
            risk_1r=Decimal(risk_1r_raw) if risk_1r_raw is not None else None,
            tags=tags,
            signal_id=_optional_text(payload, "signal_id"),
            executed_at=_optional_text(payload, "executed_at"),
            acquired_date=_optional_text(payload, "acquired_date"),
            holding_period_tier=_optional_text(payload, "holding_period_tier"),
            holding_tier_as_of_date=_optional_text(payload, "holding_tier_as_of_date"),
            cum_taxable_div_per_share=(
                Decimal(cum_div_raw) if cum_div_raw is not None else None
            ),
            dividend_basis_status=_optional_text(payload, "dividend_basis_status"),
        ),
    )
    if event.event_hash != _text(payload, "event_hash"):
        raise ValueError("persisted event hash mismatch")
    return event


def _account_from_row(row: sqlite3.Row) -> AccountDefinition:
    return AccountDefinition(
        account_id=_row_text(row, "account_id"),
        kind=AccountKind(_row_text(row, "account_kind")),
        name=_row_text(row, "account_name"),
        opened_at=datetime.fromisoformat(_row_text(row, "opened_at")),
        currency=_row_text(row, "currency"),
    )


def _row_text(row: sqlite3.Row, key: str) -> str:
    value = row[key]
    if not isinstance(value, str):
        raise AccountJournalIntegrityError(f"{key} must be text")
    return value


def _text(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    return value


def _optional_text(payload: Mapping[str, object], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text or null")
    return value


def _integer(value: object, key: str) -> int:
    if not isinstance(value, int):
        raise ValueError(f"{key} must be an integer")
    return value
