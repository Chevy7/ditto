"""SQLite store for ``strategy_trial_counter`` in ``workstation.sqlite``."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import orjson
from ditto_platform.foundation.db.sqlite_handle import open_sqlite_path
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient

from ditto_strategy.trial_counter import StrategyTrialCounterRow

__all__ = [
    "STRATEGY_TRIAL_COUNTER_DDL",
    "SQLiteStrategyTrialCounterStore",
]

_MAX_TRIAL_SHARPE_SAMPLES: Final[int] = 1000
_MAX_ABS_SHARPE_SAMPLE: Final[float] = 1e9

STRATEGY_TRIAL_COUNTER_DDL: Final[str] = """
CREATE TABLE IF NOT EXISTS strategy_trial_counter (
    strategy_family TEXT PRIMARY KEY,
    trial_count INTEGER NOT NULL DEFAULT 0 CHECK (trial_count >= 0),
    sharpe_samples_json TEXT NOT NULL DEFAULT '[]',
    best_sharpe REAL,
    updated_at TEXT NOT NULL
);
"""


class SQLiteStrategyTrialCounterStore:
    """RPO=0 SQLite store for ``strategy_trial_counter`` in ``workstation.sqlite``."""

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
        """Ensure ``strategy_trial_counter`` table exists."""
        if self._pool is not None:
            client = SQLiteClient(self._pool)
            client.executescript(STRATEGY_TRIAL_COUNTER_DDL)
            client.commit()
            return
        if self._db_path is None:
            raise RuntimeError("SQLiteStrategyTrialCounterStore missing pool/db_path")
        with open_sqlite_path(self._db_path) as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.executescript(STRATEGY_TRIAL_COUNTER_DDL)
            conn.commit()

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if self._pool is not None:
            yield self._pool.get_connection()
            return
        if self._db_path is None:
            raise RuntimeError("SQLiteStrategyTrialCounterStore missing pool/db_path")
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

    def record_strategy_trials(
        self,
        strategy_family: str,
        sharpes: Sequence[float],
        *,
        increment_count: int | None = None,
    ) -> StrategyTrialCounterRow:
        """Atomically increment cumulative trial count and append Sharpe samples."""
        family = strategy_family.strip()
        if not family:
            raise ValueError("strategy_family must be non-empty")
        clean_sharpes = [
            float(s)
            for s in sharpes
            if not isinstance(s, bool)
            and math.isfinite(float(s))
            and abs(float(s)) < _MAX_ABS_SHARPE_SAMPLE
        ]
        delta = (
            len(clean_sharpes)
            if increment_count is None
            else max(0, int(increment_count))
        )
        now = datetime.now(UTC).isoformat()

        with self._write_transaction() as conn:
            row = conn.execute(
                """
                SELECT trial_count, sharpe_samples_json, best_sharpe
                FROM strategy_trial_counter
                WHERE strategy_family = ?
                """,
                (family,),
            ).fetchone()
            if row is None:
                prev_count = 0
                prev_samples: list[float] = []
                prev_best: float | None = None
            else:
                prev_count = int(row["trial_count"])
                raw_list = json.loads(str(row["sharpe_samples_json"] or "[]"))
                prev_samples = [float(x) for x in raw_list]
                prev_best = (
                    float(row["best_sharpe"])
                    if row["best_sharpe"] is not None
                    else None
                )

            new_count = prev_count + delta
            combined = (prev_samples + clean_sharpes)[-_MAX_TRIAL_SHARPE_SAMPLES:]
            candidates = ([prev_best] if prev_best is not None else []) + clean_sharpes
            new_best = max(candidates) if candidates else None
            samples_json = orjson.dumps(combined).decode("utf-8")

            conn.execute(
                """
                INSERT INTO strategy_trial_counter (
                    strategy_family,
                    trial_count,
                    sharpe_samples_json,
                    best_sharpe,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(strategy_family) DO UPDATE SET
                    trial_count = excluded.trial_count,
                    sharpe_samples_json = excluded.sharpe_samples_json,
                    best_sharpe = excluded.best_sharpe,
                    updated_at = excluded.updated_at
                """,
                (family, new_count, samples_json, new_best, now),
            )

        return StrategyTrialCounterRow(
            strategy_family=family,
            trial_count=new_count,
            sharpe_samples=tuple(combined),
            best_sharpe=new_best,
            updated_at=now,
        )

    def get_strategy_trial_counter(
        self,
        strategy_family: str,
    ) -> StrategyTrialCounterRow | None:
        """Return persisted trial counter for ``strategy_family`` if present."""
        with self._connection(readonly=True) as conn:
            row = conn.execute(
                """
                SELECT strategy_family, trial_count, sharpe_samples_json,
                       best_sharpe, updated_at
                FROM strategy_trial_counter
                WHERE strategy_family = ?
                """,
                (strategy_family.strip(),),
            ).fetchone()
        if row is None:
            return None
        raw_list = json.loads(str(row["sharpe_samples_json"] or "[]"))
        return StrategyTrialCounterRow(
            strategy_family=str(row["strategy_family"]),
            trial_count=int(row["trial_count"]),
            sharpe_samples=tuple(float(x) for x in raw_list),
            best_sharpe=(
                float(row["best_sharpe"]) if row["best_sharpe"] is not None else None
            ),
            updated_at=str(row["updated_at"]),
        )

    def list_strategy_trial_counters(
        self,
        *,
        limit: int = 100,
    ) -> list[StrategyTrialCounterRow]:
        """List strategy trial counters ordered by most recently updated."""
        with self._connection(readonly=True) as conn:
            rows = conn.execute(
                """
                SELECT strategy_family, trial_count, sharpe_samples_json,
                       best_sharpe, updated_at
                FROM strategy_trial_counter
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        out: list[StrategyTrialCounterRow] = []
        for row in rows:
            raw_list = json.loads(str(row["sharpe_samples_json"] or "[]"))
            out.append(
                StrategyTrialCounterRow(
                    strategy_family=str(row["strategy_family"]),
                    trial_count=int(row["trial_count"]),
                    sharpe_samples=tuple(float(x) for x in raw_list),
                    best_sharpe=(
                        float(row["best_sharpe"])
                        if row["best_sharpe"] is not None
                        else None
                    ),
                    updated_at=str(row["updated_at"]),
                )
            )
        return out
