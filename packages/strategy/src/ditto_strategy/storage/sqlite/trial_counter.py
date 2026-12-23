"""SQLite store for ``strategy_trial_counter`` & ``strategy_trial_dedup``."""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from ditto_platform.foundation import atomic_bytes_write, json_dumps, json_dumps_bytes
from ditto_platform.foundation.db.sqlite_handle import open_sqlite_path
from ditto_platform.foundation.db.sqlite_pool import SQLitePool
from ditto_platform.foundation.storage.sqlite_client import SQLiteClient

from ditto_strategy.storage.sqlite.schema import (
    STRATEGY_TRIAL_COUNTER_DDL,
    STRATEGY_TRIAL_DEDUP_DDL,
)
from ditto_strategy.trial_counter import (
    StrategyTrialCounterRow,
    TrialCounterResetAudit,
    TrialDedupEntry,
    TrialRecordBatchResult,
    TrialScope,
)

__all__ = [
    "STRATEGY_TRIAL_COUNTER_DDL",
    "STRATEGY_TRIAL_DEDUP_DDL",
    "SQLiteStrategyTrialCounterStore",
]

_MAX_TRIAL_SHARPE_SAMPLES: Final[int] = 1000
_MAX_ABS_SHARPE_SAMPLE: Final[float] = 1e9


def _clean_sharpes(values: Sequence[float | None]) -> list[float]:
    cleaned: list[float] = []
    for raw in values:
        if raw is None or isinstance(raw, bool):
            continue
        fval = float(raw)
        if math.isfinite(fval) and abs(fval) < _MAX_ABS_SHARPE_SAMPLE:
            cleaned.append(fval)
    return cleaned


def _row_to_counter(row: sqlite3.Row) -> StrategyTrialCounterRow:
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


def _select_counter_in_conn(
    conn: sqlite3.Connection,
    family: str,
) -> StrategyTrialCounterRow | None:
    row = conn.execute(
        """
        SELECT strategy_family, trial_count, sharpe_samples_json,
               best_sharpe, updated_at
        FROM strategy_trial_counter
        WHERE strategy_family = ?
        """,
        (family,),
    ).fetchone()
    return _row_to_counter(row) if row is not None else None


def _upsert_counter_in_conn(
    conn: sqlite3.Connection,
    *,
    family: str,
    delta: int,
    clean_sharpes: Sequence[float],
    now: str,
) -> StrategyTrialCounterRow:
    existing = _select_counter_in_conn(conn, family)
    if existing is None:
        prev_count = 0
        prev_samples: list[float] = []
        prev_best: float | None = None
    else:
        prev_count = existing.trial_count
        prev_samples = list(existing.sharpe_samples)
        prev_best = existing.best_sharpe

    new_count = prev_count + delta
    combined = (prev_samples + list(clean_sharpes))[-_MAX_TRIAL_SHARPE_SAMPLES:]
    candidates = ([prev_best] if prev_best is not None else []) + list(clean_sharpes)
    new_best = max(candidates) if candidates else None
    samples_json = json_dumps(combined)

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


class SQLiteStrategyTrialCounterStore:
    """RPO=0 SQLite store for ``strategy_trial_counter`` & ``strategy_trial_dedup``."""

    def __init__(
        self,
        target: SQLitePool | Path,
        *,
        read_only: bool = False,
    ) -> None:
        self._read_only = read_only
        if isinstance(target, Path):
            self._pool: SQLitePool | None = None
            self._db_path: Path | None = target.expanduser()
            if read_only:
                if not self._db_path.is_file():
                    msg = f"workstation.sqlite not found at {self._db_path}"
                    raise FileNotFoundError(msg)
            else:
                self._db_path.parent.mkdir(parents=True, exist_ok=True)
                self.init_schema()
        else:
            self._pool = target
            self._db_path = None

    def init_schema(self) -> None:
        """Ensure ``strategy_trial_counter`` and ``strategy_trial_dedup`` exist."""
        if self._read_only:
            raise PermissionError(
                "SQLiteStrategyTrialCounterStore is open in read-only mode"
            )
        if self._pool is not None:
            client = SQLiteClient(self._pool)
            client.executescript(STRATEGY_TRIAL_COUNTER_DDL)
            client.commit()
            return
        if self._db_path is None:
            raise RuntimeError("SQLiteStrategyTrialCounterStore missing pool/db_path")
        with open_sqlite_path(self._db_path, synchronous="FULL") as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = FULL")
            conn.executescript(STRATEGY_TRIAL_COUNTER_DDL)
            conn.commit()

    @contextmanager
    def _connection(self, *, readonly: bool = False) -> Generator[sqlite3.Connection]:
        if not readonly and self._read_only:
            raise PermissionError(
                "SQLiteStrategyTrialCounterStore is open in read-only mode"
            )
        if self._pool is not None:
            yield self._pool.get_connection()
            return
        if self._db_path is None:
            raise RuntimeError("SQLiteStrategyTrialCounterStore missing pool/db_path")
        with open_sqlite_path(
            self._db_path, readonly=readonly, synchronous="FULL"
        ) as conn:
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
        clean_sharpes = _clean_sharpes(sharpes)
        delta = (
            len(clean_sharpes)
            if increment_count is None
            else max(0, int(increment_count))
        )
        now = datetime.now(UTC).isoformat()

        with self._write_transaction() as conn:
            return _upsert_counter_in_conn(
                conn,
                family=family,
                delta=delta,
                clean_sharpes=clean_sharpes,
                now=now,
            )

    def record_strategy_trials_idempotent(
        self,
        strategy_family: str,
        entries: Sequence[TrialDedupEntry],
        *,
        trial_scope: TrialScope,
        record: bool = True,
    ) -> TrialRecordBatchResult:
        """Insert dedup keys & update counter atomically inside one transaction."""
        family = strategy_family.strip()
        if not family:
            raise ValueError("strategy_family must be non-empty")
        now = datetime.now(UTC).isoformat()

        if not record:
            existing = self.get_strategy_trial_counter(family)
            counter = existing or StrategyTrialCounterRow(
                strategy_family=family,
                trial_count=0,
                sharpe_samples=(),
                best_sharpe=None,
                updated_at=now,
            )
            return TrialRecordBatchResult(
                counter=counter,
                newly_recorded_count=0,
                duplicate_count=0,
            )

        deduped_batch: dict[str, TrialDedupEntry] = {}
        in_batch_dupes = 0
        for entry in entries:
            key = entry.dedup_key.strip()
            if not key:
                raise ValueError("dedup_key must be non-empty")
            if key in deduped_batch:
                in_batch_dupes += 1
            else:
                deduped_batch[key] = entry

        with self._write_transaction() as conn:
            new_sharpes_raw: list[float | None] = []
            newly_recorded = 0
            persisted_dupes = 0
            for key, entry in deduped_batch.items():
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO strategy_trial_dedup (
                        dedup_key,
                        strategy_family,
                        trial_scope,
                        recorded_trials,
                        spec_fingerprint,
                        first_recorded_at
                    ) VALUES (?, ?, ?, 1, ?, ?)
                    """,
                    (key, family, trial_scope, entry.spec_fingerprint, now),
                )
                if cur.rowcount == 1:
                    newly_recorded += 1
                    new_sharpes_raw.append(entry.sharpe)
                else:
                    persisted_dupes += 1

            if newly_recorded > 0:
                counter = _upsert_counter_in_conn(
                    conn,
                    family=family,
                    delta=newly_recorded,
                    clean_sharpes=_clean_sharpes(new_sharpes_raw),
                    now=now,
                )
            else:
                existing = _select_counter_in_conn(conn, family)
                counter = existing or StrategyTrialCounterRow(
                    strategy_family=family,
                    trial_count=0,
                    sharpe_samples=(),
                    best_sharpe=None,
                    updated_at=now,
                )

        return TrialRecordBatchResult(
            counter=counter,
            newly_recorded_count=newly_recorded,
            duplicate_count=in_batch_dupes + persisted_dupes,
        )

    def get_strategy_trial_counter(
        self,
        strategy_family: str,
    ) -> StrategyTrialCounterRow | None:
        """Return persisted trial counter for ``strategy_family`` if present."""
        with self._connection(readonly=True) as conn:
            return _select_counter_in_conn(conn, strategy_family.strip())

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
        return [_row_to_counter(row) for row in rows]

    def reset_strategy_trial_counters(
        self,
        *,
        archive_dir: Path | None = None,
        reason: str = "pre_v010_baseline_reset",
    ) -> TrialCounterResetAudit:
        """Archive current trial counters then atomically clear counter & dedup rows."""
        now = datetime.now(UTC)
        now_iso = now.isoformat()
        snapshot_path: Path | None = None

        with self._write_transaction() as conn:
            counter_rows = [
                _row_to_counter(r)
                for r in conn.execute(
                    """
                    SELECT strategy_family, trial_count, sharpe_samples_json,
                           best_sharpe, updated_at
                    FROM strategy_trial_counter
                    ORDER BY strategy_family ASC
                    """
                ).fetchall()
            ]
            dedup_row = conn.execute(
                "SELECT COUNT(*) FROM strategy_trial_dedup"
            ).fetchone()
            dedup_count = int(dedup_row[0]) if dedup_row is not None else 0

            if archive_dir is not None:
                stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
                snapshot_path = (
                    archive_dir.expanduser()
                    / f"strategy_trial_counter_reset_{stamp}.json"
                )
                payload = {
                    "reset_at": now_iso,
                    "reason": reason,
                    "cleared_counter_count": len(counter_rows),
                    "cleared_dedup_count": dedup_count,
                    "counters": [
                        {
                            "strategy_family": row.strategy_family,
                            "trial_count": row.trial_count,
                            "sharpe_samples": list(row.sharpe_samples),
                            "best_sharpe": row.best_sharpe,
                            "updated_at": row.updated_at,
                        }
                        for row in counter_rows
                    ],
                }
                atomic_bytes_write(
                    json_dumps_bytes(payload, indent=2, sort_keys=True),
                    snapshot_path,
                )

            conn.execute("DELETE FROM strategy_trial_counter")
            conn.execute("DELETE FROM strategy_trial_dedup")

        return TrialCounterResetAudit(
            archived_snapshot_path=snapshot_path,
            archived_counters=tuple(counter_rows),
            cleared_counter_count=len(counter_rows),
            cleared_dedup_count=dedup_count,
            reset_at=now_iso,
        )
