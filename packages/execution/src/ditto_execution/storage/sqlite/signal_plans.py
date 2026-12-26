"""SQLite store for signal execution plans, fill legs, and order draft batches."""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, cast
from uuid import uuid4

from ditto_platform.foundation import (
    SQLiteClient,
    format_utc_iso,
    json_dumps,
    json_loads,
)
from ditto_platform.foundation.storage.sqlite_client import is_sqlite_int64

from ditto_execution.contracts import (
    ConfirmedPendingLegRecord,
    OrderDraftBatchRecord,
    SignalExecutionPlanRecord,
    SignalPlanFillLegRecord,
    SignalPlanMetadataRecord,
)
from ditto_execution.errors import ExecutionError, SignalPlanConflictError
from ditto_execution.storage.sqlite.schema import SIGNAL_EXECUTION_PLANS_DDL

__all__ = [
    "SIGNAL_EXECUTION_PLANS_DDL",
    "SignalPlanStorageError",
    "SqliteSignalExecutionPlanStore",
]


class SignalPlanStorageError(ExecutionError):
    """Raised when signal execution plan persistence or deserialization fails."""


_INSERT_PLAN = """
INSERT INTO signal_execution_plan (
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, ticker, side, planned_shares, plan_price, stop_price, target_price,
    risk_1r, plan_version, status, confirmed_pending_json, created_at, updated_at
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_UPDATE_PLAN_CAS = """
UPDATE signal_execution_plan
SET
    account_id = ?,
    signal_date = ?,
    basis_close_date = ?,
    earliest_executable_date = ?,
    instrument_id = ?,
    ticker = ?,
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
FROM signal_execution_plan
WHERE plan_id = ?
"""

_SELECT_LEG_STATE = """
SELECT status, reversal_entry_id
FROM signal_plan_fill_leg
WHERE leg_id = ?
"""

_UPSERT_FILL_LEG = """
INSERT INTO signal_plan_fill_leg (
    leg_id, plan_id, leg_seq, manual_entry_id, shares, price, executed_at,
    status, reversal_entry_id, created_at
)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(leg_id) DO UPDATE SET
    status = excluded.status,
    reversal_entry_id = excluded.reversal_entry_id
WHERE signal_plan_fill_leg.status != 'reversed'
"""

_SELECT_PLAN = """
SELECT
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, ticker, side, planned_shares, plan_price, stop_price, target_price,
    risk_1r, plan_version, status, confirmed_pending_json, created_at, updated_at
FROM signal_execution_plan
WHERE plan_id = ?
"""

_LIST_PLANS = """
SELECT
    plan_id, account_id, signal_date, basis_close_date, earliest_executable_date,
    instrument_id, ticker, side, planned_shares, plan_price, stop_price, target_price,
    risk_1r, plan_version, status, confirmed_pending_json, created_at, updated_at
FROM signal_execution_plan
WHERE (? IS NULL OR account_id = ?)
  AND (? IS NULL OR signal_date = ? OR (
      signal_date <= ? AND confirmed_pending_json IS NOT NULL AND (
          json_type(confirmed_pending_json, '$.pending') = 'object'
          OR json_type(confirmed_pending_json, '$.shares') = 'integer'
      )
  ))
  AND (? IS NULL OR instrument_id = ?)
  AND (? IS NULL OR status = ?)
ORDER BY signal_date DESC, created_at ASC, plan_id ASC
"""

_SELECT_LEGS_FOR_PLAN = """
SELECT
    leg_id, plan_id, leg_seq, manual_entry_id, shares, price, executed_at,
    status, reversal_entry_id, created_at
FROM signal_plan_fill_leg
WHERE plan_id = ?
ORDER BY leg_seq ASC
"""

_UPSERT_DRAFT_BATCH = """
INSERT INTO order_draft_batch (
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
FROM order_draft_batch
WHERE batch_id = ?
"""

_LIST_DRAFT_BATCHES = """
SELECT
    batch_id, account_id, signal_date, items_json, cash_summary_json,
    created_at, updated_at
FROM order_draft_batch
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


def _serialize_plan_payload(
    pending: ConfirmedPendingLegRecord | None,
    *,
    signal_id: str | None = None,
    strategy_id: str | None = None,
    stopped_remaining_shares: int = 0,
    stopped_remaining_reason: str | None = None,
    stopped_at: datetime | None = None,
) -> str | None:
    pending_dict = (
        {
            "shares": pending.shares,
            "price": format(pending.price, "f"),
            "executed_at": pending.executed_at,
            "confirmed_at": pending.confirmed_at.isoformat(),
        }
        if pending is not None
        else None
    )
    has_meta = (
        signal_id is not None
        or strategy_id is not None
        or stopped_remaining_shares > 0
        or stopped_remaining_reason is not None
        or stopped_at is not None
    )
    if not has_meta:
        return json_dumps(pending_dict) if pending_dict is not None else None
    meta: dict[str, Any] = {}
    if signal_id is not None:
        meta["signal_id"] = signal_id
    if strategy_id is not None:
        meta["strategy_id"] = strategy_id
    if stopped_remaining_shares > 0:
        meta["stopped_remaining_shares"] = stopped_remaining_shares
    if stopped_remaining_reason is not None:
        meta["stopped_remaining_reason"] = stopped_remaining_reason
    if stopped_at is not None:
        meta["stopped_at"] = stopped_at.isoformat()
    return json_dumps({"pending": pending_dict, "meta": meta})


def _deserialize_plan_payload(
    raw: str | None,
) -> tuple[ConfirmedPendingLegRecord | None, SignalPlanMetadataRecord]:
    if raw is None:
        return None, SignalPlanMetadataRecord()
    data = cast(dict[str, Any], json_loads(raw))
    if "pending" in data or "meta" in data:
        pending_raw = data.get("pending")
        meta = cast(dict[str, Any], data.get("meta") or {})
        pending = (
            ConfirmedPendingLegRecord(
                shares=int(pending_raw["shares"]),
                price=Decimal(str(pending_raw["price"])),
                executed_at=str(pending_raw["executed_at"]),
                confirmed_at=datetime.fromisoformat(str(pending_raw["confirmed_at"])),
            )
            if isinstance(pending_raw, dict)
            else None
        )
        stopped_at_raw = meta.get("stopped_at")
        return (
            pending,
            SignalPlanMetadataRecord(
                signal_id=(
                    str(meta["signal_id"])
                    if meta.get("signal_id") is not None
                    else None
                ),
                strategy_id=(
                    str(meta["strategy_id"])
                    if meta.get("strategy_id") is not None
                    else None
                ),
                stopped_remaining_shares=int(meta.get("stopped_remaining_shares") or 0),
                stopped_remaining_reason=(
                    str(meta["stopped_remaining_reason"])
                    if meta.get("stopped_remaining_reason") is not None
                    else None
                ),
                stopped_at=(
                    datetime.fromisoformat(str(stopped_at_raw))
                    if stopped_at_raw
                    else None
                ),
            ),
        )
    pending = ConfirmedPendingLegRecord(
        shares=int(data["shares"]),
        price=Decimal(str(data["price"])),
        executed_at=str(data["executed_at"]),
        confirmed_at=datetime.fromisoformat(str(data["confirmed_at"])),
    )
    return pending, SignalPlanMetadataRecord()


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
    raw_ticker = str(row[6])
    ticker = "" if raw_ticker.startswith("UNKNOWN:") else raw_ticker
    confirmed_pending, meta = _deserialize_plan_payload(
        str(row[15]) if row[15] is not None else None
    )
    return SignalExecutionPlanRecord(
        plan_id=str(row[0]),
        account_id=str(row[1]),
        signal_date=str(row[2]),
        basis_close_date=str(row[3]),
        earliest_executable_date=str(row[4]),
        instrument_id=int(row[5]),
        ticker=ticker,
        side=cast(Literal["buy", "sell"], str(row[7])),
        planned_shares=int(row[8]),
        plan_price=Decimal(str(row[9])),
        stop_price=_optional_decimal(row[10]),
        target_price=_optional_decimal(row[11]),
        risk_1r=_optional_decimal(row[12]),
        plan_version=int(row[13]),
        status=cast(
            Literal["pending", "partially_booked", "fully_booked", "vetoed", "blocked"],
            str(row[14]),
        ),
        confirmed_pending=confirmed_pending,
        legs=legs,
        created_at=datetime.fromisoformat(str(row[16])),
        updated_at=datetime.fromisoformat(str(row[17])),
        signal_id=meta.signal_id,
        strategy_id=meta.strategy_id,
        stopped_remaining_shares=meta.stopped_remaining_shares,
        stopped_remaining_reason=meta.stopped_remaining_reason,
        stopped_at=meta.stopped_at,
    )


def _row_to_batch(row: tuple[Any, ...]) -> OrderDraftBatchRecord:
    raw_items = cast(list[dict[str, object]], json_loads(str(row[3])))
    raw_summary = cast(dict[str, object], json_loads(str(row[4])))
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
        include_pending_through: str | None = None,
    ) -> tuple[SignalExecutionPlanRecord, ...]:
        """Also include open confirmations through the cutoff across signal dates."""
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
                include_pending_through,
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
                    format_utc_iso(leg.created_at),
                ),
            )

    @staticmethod
    def _insert_plan_uncommitted(
        conn: sqlite3.Connection,
        plan: SignalExecutionPlanRecord,
    ) -> sqlite3.Cursor:
        ticker = plan.ticker.strip() or f"UNKNOWN:{plan.instrument_id}"
        return conn.execute(
            _INSERT_PLAN,
            (
                plan.plan_id,
                plan.account_id,
                plan.signal_date,
                plan.basis_close_date,
                plan.earliest_executable_date,
                plan.instrument_id,
                ticker,
                plan.side,
                plan.planned_shares,
                format(plan.plan_price, "f"),
                _decimal_str(plan.stop_price),
                _decimal_str(plan.target_price),
                _decimal_str(plan.risk_1r),
                plan.plan_version,
                plan.status,
                _serialize_plan_payload(
                    plan.confirmed_pending,
                    signal_id=plan.signal_id,
                    strategy_id=plan.strategy_id,
                    stopped_remaining_shares=plan.stopped_remaining_shares,
                    stopped_remaining_reason=plan.stopped_remaining_reason,
                    stopped_at=plan.stopped_at,
                ),
                format_utc_iso(plan.created_at),
                format_utc_iso(plan.updated_at),
            ),
        )

    @staticmethod
    def _update_plan_cas_uncommitted(
        conn: sqlite3.Connection,
        plan: SignalExecutionPlanRecord,
        *,
        expected_version: int,
    ) -> sqlite3.Cursor:
        ticker = plan.ticker.strip() or f"UNKNOWN:{plan.instrument_id}"
        return conn.execute(
            _UPDATE_PLAN_CAS,
            (
                plan.account_id,
                plan.signal_date,
                plan.basis_close_date,
                plan.earliest_executable_date,
                plan.instrument_id,
                ticker,
                plan.side,
                plan.planned_shares,
                format(plan.plan_price, "f"),
                _decimal_str(plan.stop_price),
                _decimal_str(plan.target_price),
                _decimal_str(plan.risk_1r),
                plan.plan_version,
                plan.status,
                _serialize_plan_payload(
                    plan.confirmed_pending,
                    signal_id=plan.signal_id,
                    strategy_id=plan.strategy_id,
                    stopped_remaining_shares=plan.stopped_remaining_shares,
                    stopped_remaining_reason=plan.stopped_remaining_reason,
                    stopped_at=plan.stopped_at,
                ),
                format_utc_iso(plan.updated_at),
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
                "SELECT 1 FROM signal_execution_plan WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if exists is None:
                return False
            legs = conn.execute(
                "SELECT COUNT(*) FROM signal_plan_fill_leg WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if legs is not None and int(legs[0]) > 0:
                raise SignalPlanConflictError(
                    f"cannot delete signal plan {plan_id} with booked fill legs"
                )
            conn.execute(
                "DELETE FROM signal_execution_plan WHERE plan_id = ?",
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
                    json_dumps(list(batch.items)),
                    json_dumps(batch.cash_summary),
                    format_utc_iso(batch.created_at),
                    format_utc_iso(batch.updated_at),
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
