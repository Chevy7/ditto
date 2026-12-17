"""SQLite store for signal execution plans, fill legs, and order draft batches."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, cast
from uuid import uuid4

import orjson
from ditto_platform.foundation import SQLiteClient
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_execution.contracts import (
    ConfirmedPendingLegRecord,
    OrderDraftBatchRecord,
    SignalExecutionPlanRecord,
    SignalPlanFillLegRecord,
)
from ditto_execution.errors import ExecutionError, SignalPlanConflictError

__all__ = [
    "SIGNAL_EXECUTION_PLANS_DDL",
    "SignalPlanStorageError",
    "SqliteSignalExecutionPlanStore",
]


class SignalPlanStorageError(ExecutionError):
    """Raised when signal execution plan persistence or deserialization fails."""


_CREATE_SIGNAL_EXECUTION_PLANS = """
CREATE TABLE IF NOT EXISTS signal_execution_plans (
    plan_id                  TEXT    PRIMARY KEY,
    account_id               TEXT    NOT NULL,
    signal_date              TEXT    NOT NULL,
    basis_close_date         TEXT    NOT NULL,
    earliest_executable_date TEXT    NOT NULL,
    instrument_id            INTEGER NOT NULL CHECK (instrument_id > 0),
    side                     TEXT    NOT NULL CHECK (side IN ('buy', 'sell')),
    planned_shares           INTEGER NOT NULL CHECK (planned_shares > 0),
    plan_price               TEXT    NOT NULL,
    stop_price               TEXT    NULL,
    target_price             TEXT    NULL,
    risk_1r                  TEXT    NULL,
    plan_version             INTEGER NOT NULL DEFAULT 1 CHECK (plan_version >= 1),
    status                   TEXT    NOT NULL CHECK (
        status IN ('pending', 'partially_booked', 'fully_booked', 'vetoed', 'blocked')
    ),
    confirmed_pending_json   TEXT    NULL,
    created_at               TEXT    NOT NULL,
    updated_at               TEXT    NOT NULL
);
"""

_CREATE_IDX_SIGNAL_PLANS_ACCOUNT_DATE = (
    "CREATE INDEX IF NOT EXISTS idx_signal_execution_plans_account_date "
    "ON signal_execution_plans(account_id, signal_date);"
)

_CREATE_IDX_SIGNAL_PLANS_INSTRUMENT_DATE = (
    "CREATE INDEX IF NOT EXISTS idx_signal_execution_plans_instrument_date "
    "ON signal_execution_plans(instrument_id, signal_date);"
)

_CREATE_SIGNAL_PLAN_FILL_LEGS = """
CREATE TABLE IF NOT EXISTS signal_plan_fill_legs (
    leg_id            TEXT    PRIMARY KEY,
    plan_id           TEXT    NOT NULL,
    leg_seq           INTEGER NOT NULL CHECK (leg_seq >= 1),
    manual_entry_id   TEXT    NOT NULL,
    shares            INTEGER NOT NULL CHECK (shares > 0),
    price             TEXT    NOT NULL,
    executed_at       TEXT    NOT NULL,
    status            TEXT    NOT NULL CHECK (status IN ('active', 'reversed')),
    reversal_entry_id TEXT    NULL,
    created_at        TEXT    NOT NULL,
    FOREIGN KEY (plan_id) REFERENCES signal_execution_plans(plan_id),
    UNIQUE (plan_id, leg_seq)
);
"""

_CREATE_IDX_SIGNAL_PLAN_LEGS_PLAN_SEQ = (
    "CREATE INDEX IF NOT EXISTS idx_signal_plan_fill_legs_plan_seq "
    "ON signal_plan_fill_legs(plan_id, leg_seq);"
)

_CREATE_ORDER_DRAFT_BATCHES = """
CREATE TABLE IF NOT EXISTS order_draft_batches (
    batch_id          TEXT PRIMARY KEY,
    account_id        TEXT NOT NULL,
    signal_date       TEXT NOT NULL,
    items_json        TEXT NOT NULL,
    cash_summary_json TEXT NOT NULL,
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);
"""

_CREATE_IDX_ORDER_DRAFT_BATCHES_ACCOUNT_DATE = (
    "CREATE INDEX IF NOT EXISTS idx_order_draft_batches_account_date "
    "ON order_draft_batches(account_id, signal_date, updated_at DESC);"
)

SIGNAL_EXECUTION_PLANS_DDL = (
    _CREATE_SIGNAL_EXECUTION_PLANS
    + _CREATE_IDX_SIGNAL_PLANS_ACCOUNT_DATE
    + _CREATE_IDX_SIGNAL_PLANS_INSTRUMENT_DATE
    + _CREATE_SIGNAL_PLAN_FILL_LEGS
    + _CREATE_IDX_SIGNAL_PLAN_LEGS_PLAN_SEQ
    + _CREATE_ORDER_DRAFT_BATCHES
    + _CREATE_IDX_ORDER_DRAFT_BATCHES_ACCOUNT_DATE
)

_INSERT_PLAN = """
INSERT INTO signal_execution_plans (
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, side, planned_shares, plan_price, stop_price, target_price,
    risk_1r, plan_version, status, confirmed_pending_json, created_at, updated_at
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_UPDATE_PLAN_CAS = """
UPDATE signal_execution_plans
SET
    account_id = ?,
    signal_date = ?,
    basis_close_date = ?,
    earliest_executable_date = ?,
    instrument_id = ?,
    side = ?,
    planned_shares = ?,
    plan_price = ?,
    stop_price = ?,
    target_price = ?,
    risk_1r = ?,
    plan_version = ?,
    status = ?,
    confirmed_pending_json = ?,
    updated_at = ?
WHERE plan_id = ? AND plan_version = ?
"""

_SELECT_PLAN_VERSION = """
SELECT plan_version
FROM signal_execution_plans
WHERE plan_id = ?
"""

_SELECT_LEG_STATE = """
SELECT status, reversal_entry_id
FROM signal_plan_fill_legs
WHERE leg_id = ?
"""

_UPSERT_FILL_LEG = """
INSERT INTO signal_plan_fill_legs (
    leg_id, plan_id, leg_seq, manual_entry_id, shares, price, executed_at,
    status, reversal_entry_id, created_at
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(leg_id) DO UPDATE SET
    status = excluded.status,
    reversal_entry_id = excluded.reversal_entry_id
WHERE signal_plan_fill_legs.status != 'reversed'
"""

_SELECT_PLAN = """
SELECT
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, side, planned_shares, plan_price, stop_price, target_price,
    risk_1r, plan_version, status, confirmed_pending_json, created_at, updated_at
FROM signal_execution_plans
WHERE plan_id = ?
"""

_LIST_PLANS = """
SELECT
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, side, planned_shares, plan_price, stop_price, target_price,
    risk_1r, plan_version, status, confirmed_pending_json, created_at, updated_at
FROM signal_execution_plans
WHERE (? IS NULL OR account_id = ?)
  AND (? IS NULL OR signal_date = ?)
  AND (? IS NULL OR instrument_id = ?)
  AND (? IS NULL OR status = ?)
ORDER BY signal_date DESC, created_at ASC, plan_id ASC
"""

_SELECT_LEGS_FOR_PLAN = """
SELECT
    leg_id, plan_id, leg_seq, manual_entry_id, shares, price, executed_at,
    status, reversal_entry_id, created_at
FROM signal_plan_fill_legs
WHERE plan_id = ?
ORDER BY leg_seq ASC
"""

_UPSERT_DRAFT_BATCH = """
INSERT INTO order_draft_batches (
    batch_id, account_id, signal_date, items_json, cash_summary_json,
    created_at, updated_at
)
VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(batch_id) DO UPDATE SET
    account_id = excluded.account_id,
    signal_date = excluded.signal_date,
    items_json = excluded.items_json,
    cash_summary_json = excluded.cash_summary_json,
    updated_at = excluded.updated_at
"""

_SELECT_DRAFT_BATCH = """
SELECT
    batch_id, account_id, signal_date, items_json, cash_summary_json,
    created_at, updated_at
FROM order_draft_batches
WHERE batch_id = ?
"""

_LIST_DRAFT_BATCHES = """
SELECT
    batch_id, account_id, signal_date, items_json, cash_summary_json,
    created_at, updated_at
FROM order_draft_batches
WHERE (? IS NULL OR account_id = ?)
  AND (? IS NULL OR signal_date = ?)
ORDER BY updated_at DESC, batch_id ASC
LIMIT ?
"""


def _decimal_str(value: Decimal | None) -> str | None:
    return format(value, "f") if value is not None else None


def _optional_decimal(value: object) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value))


def _serialize_confirmed_pending(
    pending: ConfirmedPendingLegRecord | None,
) -> str | None:
    if pending is None:
        return None
    payload = {
        "shares": pending.shares,
        "price": format(pending.price, "f"),
        "executed_at": pending.executed_at,
        "confirmed_at": pending.confirmed_at.isoformat(),
    }
    return orjson.dumps(payload).decode("utf-8")


def _deserialize_confirmed_pending(
    raw: str | None,
) -> ConfirmedPendingLegRecord | None:
    if raw is None:
        return None
    data = cast(dict[str, Any], orjson.loads(raw))
    return ConfirmedPendingLegRecord(
        shares=int(data["shares"]),
        price=Decimal(str(data["price"])),
        executed_at=str(data["executed_at"]),
        confirmed_at=datetime.fromisoformat(str(data["confirmed_at"])),
    )


def _row_to_leg(row: tuple[Any, ...]) -> SignalPlanFillLegRecord:
    return SignalPlanFillLegRecord(
        leg_id=str(row[0]),
        plan_id=str(row[1]),
        leg_seq=int(row[2]),
        manual_entry_id=str(row[3]),
        shares=int(row[4]),
        price=Decimal(str(row[5])),
        executed_at=str(row[6]),
        status=cast(Literal["active", "reversed"], str(row[7])),
        reversal_entry_id=str(row[8]) if row[8] is not None else None,
        created_at=datetime.fromisoformat(str(row[9])),
    )


def _row_to_plan(
    row: tuple[Any, ...],
    legs: tuple[SignalPlanFillLegRecord, ...],
) -> SignalExecutionPlanRecord:
    return SignalExecutionPlanRecord(
        plan_id=str(row[0]),
        account_id=str(row[1]),
        signal_date=str(row[2]),
        basis_close_date=str(row[3]),
        earliest_executable_date=str(row[4]),
        instrument_id=int(row[5]),
        side=cast(Literal["buy", "sell"], str(row[6])),
        planned_shares=int(row[7]),
        plan_price=Decimal(str(row[8])),
        stop_price=_optional_decimal(row[9]),
        target_price=_optional_decimal(row[10]),
        risk_1r=_optional_decimal(row[11]),
        plan_version=int(row[12]),
        status=cast(
            Literal["pending", "partially_booked", "fully_booked", "vetoed", "blocked"],
            str(row[13]),
        ),
        confirmed_pending=_deserialize_confirmed_pending(
            str(row[14]) if row[14] is not None else None
        ),
        legs=legs,
        created_at=datetime.fromisoformat(str(row[15])),
        updated_at=datetime.fromisoformat(str(row[16])),
    )


def _row_to_batch(row: tuple[Any, ...]) -> OrderDraftBatchRecord:
    raw_items = cast(list[dict[str, object]], orjson.loads(str(row[3])))
    raw_summary = cast(dict[str, object], orjson.loads(str(row[4])))
    return OrderDraftBatchRecord(
        batch_id=str(row[0]),
        account_id=str(row[1]),
        signal_date=str(row[2]),
        items=tuple(raw_items),
        cash_summary=raw_summary,
        created_at=datetime.fromisoformat(str(row[5])),
        updated_at=datetime.fromisoformat(str(row[6])),
    )


class SqliteSignalExecutionPlanStore:
    """SQLite store for ``SignalExecutionPlanStorePort`` in ``trading.sqlite``."""

    def __init__(
        self,
        client: SQLiteClient,
        *,
        ensure_schema: bool = False,
    ) -> None:
        self._client = client
        if ensure_schema:
            self._client.executescript(SIGNAL_EXECUTION_PLANS_DDL)
            self._client.commit()

    def get_plan(self, plan_id: str) -> SignalExecutionPlanRecord | None:
        """Return one execution plan with all fill legs ordered by ``leg_seq``."""
        conn = self._client.conn
        row = conn.execute(_SELECT_PLAN, (plan_id,)).fetchone()
        if row is None:
            return None
        leg_rows = conn.execute(_SELECT_LEGS_FOR_PLAN, (plan_id,)).fetchall()
        legs = tuple(_row_to_leg(tuple(leg)) for leg in leg_rows)
        return _row_to_plan(tuple(row), legs)

    def list_plans(
        self,
        *,
        account_id: str | None = None,
        signal_date: str | None = None,
        instrument_id: int | None = None,
        status: str | None = None,
    ) -> tuple[SignalExecutionPlanRecord, ...]:
        """List execution plans matching optional filters."""
        if instrument_id is not None and not is_sqlite_int64(instrument_id):
            return ()
        conn = self._client.conn
        rows = conn.execute(
            _LIST_PLANS,
            (
                account_id,
                account_id,
                signal_date,
                signal_date,
                instrument_id,
                instrument_id,
                status,
                status,
            ),
        ).fetchall()
        results: list[SignalExecutionPlanRecord] = []
        for raw_row in rows:
            row_tuple = tuple(raw_row)
            plan_id = str(row_tuple[0])
            leg_rows = conn.execute(_SELECT_LEGS_FOR_PLAN, (plan_id,)).fetchall()
            legs = tuple(_row_to_leg(tuple(leg)) for leg in leg_rows)
            results.append(_row_to_plan(row_tuple, legs))
        return tuple(results)

    @contextmanager
    def atomic(self) -> Generator[None]:
        """Run multi-store ``trading.sqlite`` mutations in one atomic transaction."""
        conn = self._client.conn
        if conn.in_transaction:
            yield
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()

    @contextmanager
    def _write_tx(self) -> Generator[None]:
        conn = self._client.conn
        if conn.in_transaction:
            sp = f"ditto_plan_{uuid4().hex[:12]}"
            conn.execute(f"SAVEPOINT {sp}")
            try:
                yield
            except BaseException:
                conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                conn.execute(f"RELEASE SAVEPOINT {sp}")
                raise
            else:
                conn.execute(f"RELEASE SAVEPOINT {sp}")
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()

    def save_plan(
        self,
        plan: SignalExecutionPlanRecord,
        *,
        expected_version: int | None = None,
    ) -> SignalExecutionPlanRecord:
        """Atomically persist plan header & fill legs with version CAS & leg guards."""
        conn = self._client.conn
        try:
            with self._write_tx():
                self._upsert_plan_header(conn, plan, expected_version=expected_version)
                self._upsert_fill_legs(conn, plan.legs)
        except sqlite3.IntegrityError as exc:
            raise SignalPlanStorageError(
                f"signal execution plan integrity error for {plan.plan_id}: {exc}"
            ) from exc
        return plan

    def _upsert_plan_header(
        self,
        conn: sqlite3.Connection,
        plan: SignalExecutionPlanRecord,
        *,
        expected_version: int | None,
    ) -> None:
        existing_row = conn.execute(_SELECT_PLAN_VERSION, (plan.plan_id,)).fetchone()
        if expected_version == 0:
            if existing_row is not None:
                raise SignalPlanConflictError(
                    f"signal execution plan already exists: {plan.plan_id}"
                )
            self._insert_plan_uncommitted(conn, plan)
            return
        if expected_version is not None:
            cur = self._update_plan_cas_uncommitted(
                conn, plan, expected_version=expected_version
            )
            if cur.rowcount != 1:
                actual = int(existing_row[0]) if existing_row is not None else None
                raise SignalPlanConflictError(
                    f"signal execution plan version conflict for "
                    f"{plan.plan_id}: expected {expected_version}, found {actual}"
                )
            return
        if existing_row is None:
            self._insert_plan_uncommitted(conn, plan)
            return
        current_version = int(existing_row[0])
        if plan.plan_version < current_version:
            raise SignalPlanConflictError(
                f"stale signal execution plan version for "
                f"{plan.plan_id}: got {plan.plan_version} < stored {current_version}"
            )
        self._update_plan_cas_uncommitted(conn, plan, expected_version=current_version)

    @staticmethod
    def _upsert_fill_legs(
        conn: sqlite3.Connection,
        legs: tuple[SignalPlanFillLegRecord, ...],
    ) -> None:
        for leg in legs:
            leg_row = conn.execute(_SELECT_LEG_STATE, (leg.leg_id,)).fetchone()
            if leg_row is not None and str(leg_row[0]) == "reversed":
                existing_rev = str(leg_row[1]) if leg_row[1] is not None else None
                if leg.status != "reversed" or leg.reversal_entry_id != existing_rev:
                    raise SignalPlanConflictError(
                        f"cannot overwrite reversed fill leg {leg.leg_id}"
                    )
                continue
            conn.execute(
                _UPSERT_FILL_LEG,
                (
                    leg.leg_id,
                    leg.plan_id,
                    leg.leg_seq,
                    leg.manual_entry_id,
                    leg.shares,
                    format(leg.price, "f"),
                    leg.executed_at,
                    leg.status,
                    leg.reversal_entry_id,
                    leg.created_at.isoformat(),
                ),
            )

    @staticmethod
    def _insert_plan_uncommitted(
        conn: sqlite3.Connection,
        plan: SignalExecutionPlanRecord,
    ) -> sqlite3.Cursor:
        return conn.execute(
            _INSERT_PLAN,
            (
                plan.plan_id,
                plan.account_id,
                plan.signal_date,
                plan.basis_close_date,
                plan.earliest_executable_date,
                plan.instrument_id,
                plan.side,
                plan.planned_shares,
                format(plan.plan_price, "f"),
                _decimal_str(plan.stop_price),
                _decimal_str(plan.target_price),
                _decimal_str(plan.risk_1r),
                plan.plan_version,
                plan.status,
                _serialize_confirmed_pending(plan.confirmed_pending),
                plan.created_at.isoformat(),
                plan.updated_at.isoformat(),
            ),
        )

    @staticmethod
    def _update_plan_cas_uncommitted(
        conn: sqlite3.Connection,
        plan: SignalExecutionPlanRecord,
        *,
        expected_version: int,
    ) -> sqlite3.Cursor:
        return conn.execute(
            _UPDATE_PLAN_CAS,
            (
                plan.account_id,
                plan.signal_date,
                plan.basis_close_date,
                plan.earliest_executable_date,
                plan.instrument_id,
                plan.side,
                plan.planned_shares,
                format(plan.plan_price, "f"),
                _decimal_str(plan.stop_price),
                _decimal_str(plan.target_price),
                _decimal_str(plan.risk_1r),
                plan.plan_version,
                plan.status,
                _serialize_confirmed_pending(plan.confirmed_pending),
                plan.updated_at.isoformat(),
                plan.plan_id,
                expected_version,
            ),
        )

    def get_draft_batch(self, batch_id: str) -> OrderDraftBatchRecord | None:
        """Return one saved order draft batch by ``batch_id``."""
        row = self._client.conn.execute(_SELECT_DRAFT_BATCH, (batch_id,)).fetchone()
        if row is None:
            return None
        return _row_to_batch(tuple(row))

    def delete_plan(self, plan_id: str) -> bool:
        """Delete an unbooked signal plan (rejecting any plan with booked fill legs)."""
        with self._write_tx():
            conn = self._client.conn
            exists = conn.execute(
                "SELECT 1 FROM signal_execution_plans WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if exists is None:
                return False
            legs = conn.execute(
                "SELECT COUNT(*) FROM signal_plan_fill_legs WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if legs is not None and int(legs[0]) > 0:
                raise SignalPlanConflictError(
                    f"cannot delete signal plan {plan_id} with booked fill legs"
                )
            conn.execute(
                "DELETE FROM signal_execution_plans WHERE plan_id = ?",
                (plan_id,),
            )
        return True

    def save_draft_batch(
        self,
        batch: OrderDraftBatchRecord,
    ) -> OrderDraftBatchRecord:
        """Upsert one non-ledger order draft batch."""
        conn = self._client.conn
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                _UPSERT_DRAFT_BATCH,
                (
                    batch.batch_id,
                    batch.account_id,
                    batch.signal_date,
                    orjson.dumps(list(batch.items)).decode("utf-8"),
                    orjson.dumps(batch.cash_summary).decode("utf-8"),
                    batch.created_at.isoformat(),
                    batch.updated_at.isoformat(),
                ),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise SignalPlanStorageError(
                f"order draft batch integrity error for {batch.batch_id}: {exc}"
            ) from exc
        except Exception:
            conn.rollback()
            raise
        return batch

    def list_draft_batches(
        self,
        *,
        account_id: str | None = None,
        signal_date: str | None = None,
        limit: int = 50,
    ) -> tuple[OrderDraftBatchRecord, ...]:
        """List saved non-ledger order draft batches newest first."""
        bounded_limit = max(1, min(limit, 200))
        rows = self._client.conn.execute(
            _LIST_DRAFT_BATCHES,
            (
                account_id,
                account_id,
                signal_date,
                signal_date,
                bounded_limit,
            ),
        ).fetchall()
        return tuple(_row_to_batch(tuple(row)) for row in rows)
