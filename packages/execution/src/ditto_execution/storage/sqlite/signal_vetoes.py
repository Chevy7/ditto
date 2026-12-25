"""SQLite store for ``signal_veto`` in ``workstation.sqlite``."""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal, cast

from ditto_platform.foundation import json_dumps
from ditto_platform.foundation.db.sqlite_handle import open_sqlite_path
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.db.workstation import utc_iso_now
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient

from ditto_execution.signal_vetoes import SignalVetoInput, SignalVetoRow
from ditto_execution.storage.sqlite.schema import SIGNAL_VETOES_DDL

__all__ = [
    "SIGNAL_VETOES_DDL",
    "SQLiteSignalVetoStore",
]


def _now_iso() -> str:
    return utc_iso_now()


_ACCOUNT_SCOPE_SEP = "::acct::"


def _validate_raw_signal_id(raw_signal_id: str) -> None:
    if _ACCOUNT_SCOPE_SEP in raw_signal_id:
        raise ValueError(f"signal_id must not contain {_ACCOUNT_SCOPE_SEP!r}")


def _encode_scoped_signal_id(raw_signal_id: str, account_id: str | None) -> str:
    _validate_raw_signal_id(raw_signal_id)
    if not account_id:
        return raw_signal_id
    return f"{raw_signal_id}{_ACCOUNT_SCOPE_SEP}{account_id}"


def _decode_scoped_signal_id(stored_signal_id: str) -> str:
    if _ACCOUNT_SCOPE_SEP in stored_signal_id:
        return stored_signal_id.split(_ACCOUNT_SCOPE_SEP, 1)[0]
    return stored_signal_id


def _row_to_signal_veto(row: sqlite3.Row) -> SignalVetoRow:
    raw_tags = json.loads(str(row["veto_tags_json"] or "[]"))
    return SignalVetoRow(
        veto_id=str(row["veto_id"]),
        signal_id=_decode_scoped_signal_id(str(row["signal_id"])),
        strategy_id=str(row["strategy_id"]),
        signal_date=date.fromisoformat(str(row["signal_date"])),
        instrument_id=int(row["instrument_id"]),
        ticker=str(row["ticker"]),
        direction=cast(Literal["buy", "sell"], str(row["direction"])),
        signal_weight=float(row["signal_weight"]),
        reference_price=float(Decimal(str(row["reference_price"]))),
        veto_reason_code=str(row["veto_reason_code"]),
        veto_tags=tuple(str(t) for t in raw_tags),
        note=str(row["note"]) if row["note"] is not None else "",
        account_id=str(row["account_id"]) if row["account_id"] is not None else None,
        created_at=str(row["created_at"]),
    )


class SQLiteSignalVetoStore:
    """RPO=0 SQLite store for ``signal_veto`` in ``workstation.sqlite``."""

    def __init__(self, target: SQLitePool | Path) -> None:
        if isinstance(target, Path):
            self._pool: SQLitePool | None = None
            self._db_path: Path | None = target.expanduser()
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self.init_schema()
        else:
            self._pool = target
            self._db_path = None

    def init_schema(self) -> None:
        """Ensure ``signal_veto`` table exists."""
        if self._pool is not None:
            client = SQLiteClient(self._pool)
            client.executescript(SIGNAL_VETOES_DDL)
            client.commit()
            return
        if self._db_path is None:
            raise RuntimeError("SQLiteSignalVetoStore missing pool and db_path")
        with open_sqlite_path(self._db_path, synchronous="FULL") as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.executescript(SIGNAL_VETOES_DDL)
            conn.commit()

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if self._pool is not None:
            yield self._pool.get_connection()
            return
        if self._db_path is None:
            raise RuntimeError("SQLiteSignalVetoStore missing pool and db_path")
        with open_sqlite_path(
            self._db_path, readonly=readonly, synchronous="FULL"
        ) as conn:
            yield conn

    @contextmanager
    def _write_transaction(self) -> Generator[sqlite3.Connection]:
        with self._connection(readonly=False) as conn:
            if conn.in_transaction:
                sp = f"ditto_veto_{uuid.uuid4().hex[:12]}"
                conn.execute(f"SAVEPOINT {sp}")
                try:
                    yield conn
                except BaseException:
                    conn.execute(f"ROLLBACK TO SAVEPOINT {sp}")
                    conn.execute(f"RELEASE SAVEPOINT {sp}")
                    raise
                else:
                    conn.execute(f"RELEASE SAVEPOINT {sp}")
                return
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                if conn.in_transaction:
                    conn.rollback()
                raise
            else:
                if conn.in_transaction:
                    conn.commit()

    def record_signal_veto(self, veto: SignalVetoInput) -> SignalVetoRow:
        """Persist or update one user signal veto with PA/ICT/Wyckoff reason."""
        signal_id = veto.signal_id.strip()
        strategy_id = veto.strategy_id.strip()
        reason_code = veto.veto_reason_code.strip()
        if not signal_id or not strategy_id or not reason_code:
            msg = "signal_id, strategy_id, and veto_reason_code must be non-empty"
            raise ValueError(msg)
        if veto.direction not in ("buy", "sell"):
            msg = f"unsupported veto direction: {veto.direction!r}"
            raise ValueError(msg)
        if not math.isfinite(veto.signal_weight) or veto.signal_weight < 0.0:
            msg = "signal_weight must be finite and non-negative"
            raise ValueError(msg)
        if not math.isfinite(veto.reference_price) or veto.reference_price <= 0.0:
            msg = "reference_price must be finite and positive"
            raise ValueError(msg)
        veto_id = (veto.veto_id or f"veto:{uuid.uuid4().hex[:16]}").strip()
        clean_tags = tuple(
            dict.fromkeys(t.strip() for t in veto.veto_tags if t.strip())
        )
        now = _now_iso()
        tags_json = json_dumps(list(clean_tags))
        ticker = veto.ticker.strip() or f"UNKNOWN:{int(veto.instrument_id)}"
        price_text = format(Decimal(str(veto.reference_price)), "f")
        note_val = veto.note.strip() or None
        acct_val = veto.account_id.strip() if veto.account_id else None
        # Scope UNIQUE(signal_id, instrument_id) per account on v8 without DDL change.
        stored_signal_id = _encode_scoped_signal_id(signal_id, acct_val)
        with self._write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO signal_veto (
                    veto_id, signal_id, strategy_id, signal_date, instrument_id,
                    ticker, direction, signal_weight, reference_price,
                    veto_reason_code, veto_tags_json, note, account_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(signal_id, instrument_id) DO UPDATE SET
                    strategy_id = excluded.strategy_id,
                    signal_date = excluded.signal_date,
                    ticker = excluded.ticker,
                    direction = excluded.direction,
                    signal_weight = excluded.signal_weight,
                    reference_price = excluded.reference_price,
                    veto_reason_code = excluded.veto_reason_code,
                    veto_tags_json = excluded.veto_tags_json,
                    note = excluded.note,
                    account_id = excluded.account_id
                """,
                (
                    veto_id,
                    stored_signal_id,
                    strategy_id,
                    veto.signal_date.isoformat(),
                    int(veto.instrument_id),
                    ticker,
                    veto.direction,
                    float(veto.signal_weight),
                    price_text,
                    reason_code,
                    tags_json,
                    note_val,
                    acct_val,
                    now,
                ),
            )
            stored = conn.execute(
                """
                SELECT veto_id, signal_id, strategy_id, signal_date, instrument_id,
                       ticker, direction, signal_weight, reference_price,
                       veto_reason_code, veto_tags_json, note, account_id, created_at
                FROM signal_veto
                WHERE signal_id = ? AND instrument_id = ?
                """,
                (stored_signal_id, int(veto.instrument_id)),
            ).fetchone()
        if stored is None:
            raise RuntimeError("signal veto row missing immediately after upsert")
        return _row_to_signal_veto(stored)

    def list_signal_vetoes(
        self,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        strategy_id: str | None = None,
        account_id: str | None = None,
        include_unscoped: bool = False,
        limit: int = 200,
    ) -> list[SignalVetoRow]:
        """List persisted signal vetoes filtered by optional date/strategy/account."""
        start_s = start_date.isoformat() if start_date is not None else None
        end_s = end_date.isoformat() if end_date is not None else None
        unscoped_flag = 1 if include_unscoped else 0
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT veto_id, signal_id, strategy_id, signal_date, instrument_id,
                       ticker, direction, signal_weight, reference_price,
                       veto_reason_code, veto_tags_json, note, account_id, created_at
                FROM signal_veto
                WHERE (? IS NULL OR signal_date >= ?)
                  AND (? IS NULL OR signal_date <= ?)
                  AND (? IS NULL OR strategy_id = ?)
                  AND (
                      ? IS NULL
                      OR account_id = ?
                      OR (? = 1 AND account_id IS NULL)
                  )
                ORDER BY signal_date DESC, created_at DESC, veto_id ASC
                LIMIT ?
                """,
                (
                    start_s,
                    start_s,
                    end_s,
                    end_s,
                    strategy_id,
                    strategy_id,
                    account_id,
                    account_id,
                    unscoped_flag,
                    limit,
                ),
            ).fetchall()
        return [_row_to_signal_veto(row) for row in rows]

    def delete_signal_vetoes(
        self,
        *,
        signal_date: date,
        instrument_id: int,
        account_id: str | None = None,
        signal_id: str | None = None,
        strategy_id: str | None = None,
    ) -> int:
        """Delete signal vetoes matching exact scope (no cross-strategy wipe)."""
        clean_sid = signal_id.strip() if signal_id is not None else ""
        clean_strat = strategy_id.strip() if strategy_id is not None else ""
        if not clean_sid and not clean_strat:
            raise ValueError("delete_signal_vetoes requires signal_id or strategy_id")
        if clean_sid:
            _validate_raw_signal_id(clean_sid)
        day_s = signal_date.isoformat()
        clauses = ["signal_date = ?", "instrument_id = ?"]
        params: list[object] = [day_s, int(instrument_id)]
        if account_id is not None:
            acct_clean = account_id.strip()
            clauses.append("account_id = ?")
            params.append(acct_clean)
        if clean_strat:
            clauses.append("strategy_id = ?")
            params.append(clean_strat)
        if clean_sid:
            if account_id is not None:
                clauses.append("signal_id IN (?, ?)")
                params.append(clean_sid)
                params.append(_encode_scoped_signal_id(clean_sid, account_id.strip()))
            else:
                clauses.append("signal_id = ?")
                params.append(clean_sid)
        sql = f"DELETE FROM signal_veto WHERE {' AND '.join(clauses)}"  # noqa: S608 - fixed clause fragments, bound values
        with self._write_transaction() as conn:
            cur = conn.execute(sql, tuple(params))
            return int(cur.rowcount)
