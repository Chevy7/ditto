"""SQLite store for ``signal_vetoes`` in ``workstation.sqlite``."""

from __future__ import annotations

import json
import math
import sqlite3
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Final, Literal, cast

import orjson
from ditto_platform.foundation.db.sqlite_handle import open_sqlite_path
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient

from ditto_execution.signal_vetoes import SignalVetoInput, SignalVetoRow

__all__ = [
    "SIGNAL_VETOES_DDL",
    "SQLiteSignalVetoStore",
]

SIGNAL_VETOES_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS signal_vetoes (
    veto_id TEXT PRIMARY KEY,
    signal_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    signal_date TEXT NOT NULL,
    instrument_id INTEGER NOT NULL,
    ts_code TEXT NOT NULL DEFAULT '',
    direction TEXT NOT NULL CHECK (direction IN ('buy', 'sell')),
    signal_weight REAL NOT NULL CHECK (signal_weight >= 0.0),
    reference_price REAL NOT NULL CHECK (reference_price > 0.0),
    veto_reason_code TEXT NOT NULL,
    veto_tags_json TEXT NOT NULL DEFAULT '[]',
    note TEXT NOT NULL DEFAULT '',
    account_id TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (signal_id, instrument_id)
);

CREATE INDEX IF NOT EXISTS idx_signal_vetoes_date
    ON signal_vetoes (signal_date DESC, strategy_id);
"""


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _row_to_signal_veto(row: sqlite3.Row) -> SignalVetoRow:
    raw_tags = json.loads(str(row["veto_tags_json"] or "[]"))
    return SignalVetoRow(
        veto_id=str(row["veto_id"]),
        signal_id=str(row["signal_id"]),
        strategy_id=str(row["strategy_id"]),
        signal_date=date.fromisoformat(str(row["signal_date"])),
        instrument_id=int(row["instrument_id"]),
        ts_code=str(row["ts_code"]),
        direction=cast(Literal["buy", "sell"], str(row["direction"])),
        signal_weight=float(row["signal_weight"]),
        reference_price=float(row["reference_price"]),
        veto_reason_code=str(row["veto_reason_code"]),
        veto_tags=tuple(str(t) for t in raw_tags),
        note=str(row["note"]),
        account_id=str(row["account_id"]) if row["account_id"] is not None else None,
        created_at=str(row["created_at"]),
    )


class SQLiteSignalVetoStore:
    """RPO=0 SQLite store for ``signal_vetoes`` in ``workstation.sqlite``."""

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
        """Ensure ``signal_vetoes`` table exists."""
        if self._pool is not None:
            client = SQLiteClient(self._pool)
            client.executescript(SIGNAL_VETOES_DDL)
            client.commit()
            return
        if self._db_path is None:
            raise RuntimeError("SQLiteSignalVetoStore missing pool and db_path")
        with open_sqlite_path(self._db_path) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(SIGNAL_VETOES_DDL)
            conn.commit()

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if self._pool is not None:
            yield self._pool.get_connection()
            return
        if self._db_path is None:
            raise RuntimeError("SQLiteSignalVetoStore missing pool and db_path")
        with open_sqlite_path(self._db_path, readonly=readonly) as conn:
            yield conn

    @contextmanager
    def _write_transaction(self) -> Generator[sqlite3.Connection]:
        with self._connection(readonly=False) as conn:
            started = False
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
                started = True
            try:
                yield conn
            except BaseException:
                if started and conn.in_transaction:
                    conn.rollback()
                raise
            else:
                if started and conn.in_transaction:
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
        tags_json = orjson.dumps(list(clean_tags)).decode("utf-8")
        with self._write_transaction() as conn:
            conn.execute(
                """
                INSERT INTO signal_vetoes (
                    veto_id, signal_id, strategy_id, signal_date, instrument_id,
                    ts_code, direction, signal_weight, reference_price,
                    veto_reason_code, veto_tags_json, note, account_id, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(signal_id, instrument_id) DO UPDATE SET
                    strategy_id = excluded.strategy_id,
                    signal_date = excluded.signal_date,
                    ts_code = excluded.ts_code,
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
                    signal_id,
                    strategy_id,
                    veto.signal_date.isoformat(),
                    int(veto.instrument_id),
                    veto.ts_code.strip(),
                    veto.direction,
                    float(veto.signal_weight),
                    float(veto.reference_price),
                    reason_code,
                    tags_json,
                    veto.note.strip(),
                    veto.account_id.strip() if veto.account_id else None,
                    now,
                ),
            )
            stored = conn.execute(
                """
                SELECT veto_id, signal_id, strategy_id, signal_date, instrument_id,
                       ts_code, direction, signal_weight, reference_price,
                       veto_reason_code, veto_tags_json, note, account_id, created_at
                FROM signal_vetoes
                WHERE signal_id = ? AND instrument_id = ?
                """,
                (signal_id, int(veto.instrument_id)),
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
                       ts_code, direction, signal_weight, reference_price,
                       veto_reason_code, veto_tags_json, note, account_id, created_at
                FROM signal_vetoes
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
    ) -> int:
        """Delete recorded signal vetoes matching date, instrument, and account."""
        day_s = signal_date.isoformat()
        with self._write_transaction() as conn:
            if account_id is not None:
                cur = conn.execute(
                    """
                    DELETE FROM signal_vetoes
                    WHERE signal_date = ?
                      AND instrument_id = ?
                      AND (account_id = ? OR account_id IS NULL)
                    """,
                    (day_s, int(instrument_id), account_id),
                )
            else:
                cur = conn.execute(
                    """
                    DELETE FROM signal_vetoes
                    WHERE signal_date = ? AND instrument_id = ?
                    """,
                    (day_s, int(instrument_id)),
                )
            return int(cur.rowcount)
