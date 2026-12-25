"""
SQLite-backed StrategyRun Reader / Writer.

Implements StrategyRunReaderProtocol and StrategyRunWriterProtocol using
SQLitePool for direct SQL access.
"""

from __future__ import annotations

import sqlite3
from dataclasses import asdict
from pathlib import Path
from typing import Any

from ditto_platform.foundation import (
    SQLitePool,
    atomic_bytes_write,
    json_dumps,
    json_dumps_bytes,
    json_loads,
    logger,
)

from ditto_strategy._internal import utc_now
from ditto_strategy.errors import StrategyError
from ditto_strategy.runs.models import (
    BacktestJobAttempt,
    StrategyRunCheckpointRecord,
    StrategyRunRecord,
)
from ditto_strategy.storage.sqlite.schema import BACKTEST_RUNS_DDL

__all__ = [
    "SQLiteStrategyRunCheckpointReader",
    "SQLiteStrategyRunCheckpointWriter",
    "SQLiteStrategyRunReader",
    "SQLiteStrategyRunWriter",
]


def _opt_text(value: str | None) -> str | None:
    if value is None:
        return None
    return value if value != "" else None


def _opt_version_int(value: str | int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip()
    if not text:
        return None
    if text.isdecimal():
        return int(text)
    digits = "".join(ch for ch in text if ch.isdigit())
    return int(digits) if digits else None


_INSERT_IF_ABSENT_SQL = """
INSERT INTO backtest_run (
    run_id, strategy_id, strategy_version, mode,
    status, started_at, completed_at, error_message, parent_run_id,
    progress_pct, current_step, completed_days, total_days, config_json
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(run_id) DO NOTHING
"""

_GET_SQL = """
SELECT run_id, strategy_id, strategy_version, mode,
       status, started_at, completed_at, error_message, parent_run_id,
       progress_pct, current_step, completed_days, total_days, config_json
FROM backtest_run
WHERE run_id = ?
"""

_LIST_BY_STRATEGY_SQL = """
SELECT run_id, strategy_id, strategy_version, mode,
       status, started_at, completed_at, error_message, parent_run_id,
       progress_pct, current_step, completed_days, total_days, config_json
FROM backtest_run
WHERE strategy_id = ?
ORDER BY started_at DESC, run_id DESC
"""

_UPDATE_RUNNING_SQL = """
UPDATE backtest_run
SET status = ?
WHERE run_id = ? AND status = 'pending'
"""

_LATEST_BACKTEST_ATTEMPT_SQL = """
SELECT metadata
FROM backtest_artifact
WHERE run_id = ? AND artifact_type = 'diagnostics'
  AND json_extract(metadata, '$.kind') = 'backtest_job_attempt'
ORDER BY json_extract(metadata, '$.sequence') DESC
LIMIT 1
"""

_CLAIM_BACKTEST_ATTEMPT_SQL = """
UPDATE backtest_run
SET status = 'running', completed_at = NULL, error_message = NULL,
    progress_pct = 0.0, current_step = NULL, completed_days = 0, total_days = 0
WHERE run_id = ? AND mode = 'backtest' AND status = ?
  AND COALESCE(config_json, '') = ?
  AND status IN ('pending', 'running', 'failed')
"""

_RETRY_FAILED_SQL = """
UPDATE backtest_run
SET status = 'pending', started_at = ?, completed_at = NULL, error_message = NULL,
    progress_pct = 0.0, current_step = NULL, completed_days = 0,
    total_days = 0, config_json = ?
WHERE run_id = ? AND status = 'failed'
"""

_UPDATE_TERMINAL_SQL = """
UPDATE backtest_run
SET status = ?, completed_at = ?, error_message = ?
WHERE run_id = ? AND status NOT IN ('cancelled', 'completed', 'failed')
"""

_UPDATE_PENDING_FAILED_SQL = """
UPDATE backtest_run
SET status = 'failed', completed_at = ?, error_message = ?
WHERE run_id = ? AND status = 'pending'
"""

_REFRESH_BLOCKED_EVIDENCE_SQL = """
UPDATE backtest_run
SET completed_at = ?, config_json = ?
WHERE run_id = ?
  AND status = 'failed'
  AND error_message = 'blocked:REQUIRED_DATA_NOT_READY'
"""

_UPDATE_CANCELLED_SQL = """
UPDATE backtest_run
SET status = 'cancelled', completed_at = ?
WHERE run_id = ? AND status IN ('pending', 'running')
"""

_LIST_RUNS_BASE_SQL = """
SELECT run_id, strategy_id, strategy_version, mode,
       status, started_at, completed_at, error_message, parent_run_id,
       progress_pct, current_step, completed_days, total_days, config_json
FROM backtest_run
"""

_LIST_BY_PARENT_SQL = """
SELECT run_id, strategy_id, strategy_version, mode,
       status, started_at, completed_at, error_message, parent_run_id,
       progress_pct, current_step, completed_days, total_days, config_json
FROM backtest_run
WHERE parent_run_id = ?
ORDER BY started_at ASC, run_id ASC
"""

_UPDATE_PROGRESS_SQL = """
UPDATE backtest_run
SET progress_pct = ?, current_step = ?, completed_days = ?, total_days = ?
WHERE run_id = ?
"""

_UPSERT_CHECKPOINT_SQL = """
INSERT OR REPLACE INTO backtest_run_checkpoint (
    run_id, strategy_id, strategy_version, mode,
    completed_trade_date, resume_from, completed_days, total_days,
    nav, order_count, fill_count, account_state_json, account_state_hash,
    settlement_state_json, settlement_state_hash, runtime_state_json,
    runtime_state_hash, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_GET_LATEST_CHECKPOINT_SQL = """
SELECT run_id, strategy_id, strategy_version, mode,
       completed_trade_date, resume_from, completed_days, total_days,
       nav, order_count, fill_count, account_state_json, account_state_hash,
       settlement_state_json, settlement_state_hash, runtime_state_json,
       runtime_state_hash, updated_at
FROM backtest_run_checkpoint
WHERE run_id = ?
"""

_LIST_CHECKPOINTS_BY_STRATEGY_SQL = """
SELECT run_id, strategy_id, strategy_version, mode,
       completed_trade_date, resume_from, completed_days, total_days,
       nav, order_count, fill_count, account_state_json, account_state_hash,
       settlement_state_json, settlement_state_hash, runtime_state_json,
       runtime_state_hash, updated_at
FROM backtest_run_checkpoint
WHERE strategy_id = ?
ORDER BY updated_at DESC, run_id DESC
"""


def _init_schema(pool: SQLitePool) -> None:
    """Create canonical v7 backtest_run & backtest_run_checkpoint tables."""
    conn = pool.get_connection()
    conn.executescript(BACKTEST_RUNS_DDL)
    pool.commit()
    logger.debug(
        "backtest_run schema initialized",
        event="strategy_run_schema_init",
    )


def _row_to_record(row: sqlite3.Row) -> StrategyRunRecord:
    """Convert a sqlite3.Row-like object to StrategyRunRecord."""
    data: dict[str, Any] = dict(row)
    raw_version = data.get("strategy_version")
    return StrategyRunRecord(
        run_id=str(data["run_id"]),
        strategy_id=str(data["strategy_id"]),
        strategy_version="" if raw_version is None else str(raw_version),
        mode=str(data["mode"]),
        status=str(data["status"]),
        started_at="" if data.get("started_at") is None else str(data["started_at"]),
        completed_at=(
            "" if data.get("completed_at") is None else str(data["completed_at"])
        ),
        error_message=(
            "" if data.get("error_message") is None else str(data["error_message"])
        ),
        parent_run_id=(
            "" if data.get("parent_run_id") is None else str(data["parent_run_id"])
        ),
        progress_pct=float(data.get("progress_pct", 0.0)),
        current_step=(
            "" if data.get("current_step") is None else str(data["current_step"])
        ),
        completed_days=int(data.get("completed_days", 0)),
        total_days=int(data.get("total_days", 0)),
        config_json="" if data.get("config_json") is None else str(data["config_json"]),
    )


def _row_to_checkpoint_record(row: sqlite3.Row) -> StrategyRunCheckpointRecord:
    """Convert a sqlite3.Row-like object to StrategyRunCheckpointRecord."""
    data: dict[str, Any] = dict(row)
    raw_resume_from = data.get("resume_from")
    resume_from = None if raw_resume_from in (None, "") else str(raw_resume_from)
    raw_version = data.get("strategy_version")
    return StrategyRunCheckpointRecord(
        run_id=str(data["run_id"]),
        strategy_id=str(data["strategy_id"]),
        strategy_version="" if raw_version is None else str(raw_version),
        mode=str(data.get("mode", "backtest")),
        completed_trade_date=str(data["completed_trade_date"]),
        resume_from=resume_from,
        completed_days=int(data.get("completed_days", 0)),
        total_days=int(data.get("total_days", 0)),
        nav=float(data.get("nav", 0.0)),
        order_count=int(data.get("order_count", 0)),
        fill_count=int(data.get("fill_count", 0)),
        account_state_json=(
            ""
            if data.get("account_state_json") is None
            else str(data["account_state_json"])
        ),
        account_state_hash=(
            ""
            if data.get("account_state_hash") is None
            else str(data["account_state_hash"])
        ),
        settlement_state_json=(
            ""
            if data.get("settlement_state_json") is None
            else str(data["settlement_state_json"])
        ),
        settlement_state_hash=(
            ""
            if data.get("settlement_state_hash") is None
            else str(data["settlement_state_hash"])
        ),
        runtime_state_json=(
            ""
            if data.get("runtime_state_json") is None
            else str(data["runtime_state_json"])
        ),
        runtime_state_hash=(
            ""
            if data.get("runtime_state_hash") is None
            else str(data["runtime_state_hash"])
        ),
        updated_at="" if data.get("updated_at") is None else str(data["updated_at"]),
    )


class SQLiteStrategyRunWriter:
    """SQLite-backed writer implementing StrategyRunWriterProtocol."""

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool

    def init_schema(self) -> None:
        """Create strategy_run table + indexes (idempotent)."""
        _init_schema(self._pool)

    def unfinished_workbench_backtests(
        self, report_error_prefix: str
    ) -> tuple[str, ...]:
        """Find recoverable workbench runs with a pinned executable."""
        rows = self._pool.get_connection().execute(
            """SELECT run_id FROM backtest_run
               WHERE mode = 'backtest'
                 AND (
                     status IN ('pending', 'running')
                     OR (
                         status = 'failed'
                         AND instr(COALESCE(error_message, ''), ?) = 1
                     )
                 )
                 AND CASE WHEN config_json IS NOT NULL AND json_valid(config_json)
                          THEN json_type(config_json, '$.workbench_code_version')
                               = 'text'
                               AND json_extract(
                                   config_json, '$.workbench_code_version'
                               ) != ''
                          ELSE 0 END
               ORDER BY started_at, run_id""",
            (report_error_prefix,),
        )
        return tuple(row[0] for row in rows)

    def latest_backtest_attempt(self, run_id: str) -> BacktestJobAttempt | None:
        """Read the most recent durable job owner for this backtest."""
        row = (
            self._pool.get_connection()
            .execute(_LATEST_BACKTEST_ATTEMPT_SQL, (run_id,))
            .fetchone()
        )
        if row is None:
            return None
        return BacktestJobAttempt(**json_loads(row[0])["attempt"])

    def claim_backtest_attempt(
        self,
        run_id: str,
        *,
        expected_status: str,
        expected_config_json: str,
        previous: BacktestJobAttempt | None,
        attempt: BacktestJobAttempt,
    ) -> bool:
        """CAS the saved request and run status, then append its owner."""
        conn = self._pool.get_connection()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(_LATEST_BACKTEST_ATTEMPT_SQL, (run_id,)).fetchone()
            current = json_loads(row[0]) if row is not None else None
            if (current["attempt"] if current is not None else None) != (
                asdict(previous) if previous is not None else None
            ):
                return False
            cursor = conn.execute(
                _CLAIM_BACKTEST_ATTEMPT_SQL,
                (run_id, expected_status, expected_config_json),
            )
            if not cursor.rowcount:
                return False
            metadata = json_dumps(
                {
                    "kind": "backtest_job_attempt",
                    "sequence": 1 if current is None else current["sequence"] + 1,
                    "attempt": asdict(attempt),
                }
            )
            conn.execute(
                """INSERT INTO backtest_artifact (
                       artifact_id, strategy_id, run_id, artifact_type,
                       metadata, created_at
                   )
                   SELECT ?, strategy_id, run_id, 'diagnostics', ?, ?
                   FROM backtest_run WHERE run_id = ?""",
                (
                    f"{run_id}:job-attempt:{attempt.running_state_id}",
                    metadata,
                    utc_now(),
                    run_id,
                ),
            )
            return True

    def save(self, record: StrategyRunRecord) -> bool:
        """Insert a run without replacing an existing lifecycle fact."""
        conn = self._pool.get_connection()
        cursor = conn.execute(
            _INSERT_IF_ABSENT_SQL,
            (
                record.run_id,
                record.strategy_id,
                _opt_version_int(record.strategy_version),
                record.mode,
                record.status,
                _opt_text(record.started_at),
                _opt_text(record.completed_at),
                _opt_text(record.error_message),
                _opt_text(record.parent_run_id),
                record.progress_pct,
                _opt_text(record.current_step),
                record.completed_days,
                record.total_days,
                _opt_text(record.config_json),
            ),
        )
        self._pool.commit()
        logger.debug(
            "strategy_run saved",
            event="strategy_run_save",
            run_id=record.run_id,
            strategy_id=record.strategy_id,
            inserted=cursor.rowcount > 0,
        )
        return cursor.rowcount > 0

    def update_status(
        self,
        run_id: str,
        status: str,
        error_message: str = "",
    ) -> bool:
        """Update run status and terminal metadata. Returns True if found."""
        conn = self._pool.get_connection()
        if status == "cancelled":
            cursor = conn.execute(
                _UPDATE_CANCELLED_SQL,
                (utc_now(), run_id),
            )
        elif status in ("completed", "failed"):
            cursor = conn.execute(
                _UPDATE_TERMINAL_SQL,
                (status, utc_now(), _opt_text(error_message), run_id),
            )
        else:
            cursor = conn.execute(
                _UPDATE_RUNNING_SQL,
                (status, run_id),
            )
        self._pool.commit()
        updated = cursor.rowcount
        logger.debug(
            "strategy_run status updated",
            event="strategy_run_status_update",
            run_id=run_id,
            status=status,
            updated=updated,
        )
        return updated > 0

    def retry_failed(self, run_id: str, *, config_json: str = "") -> bool:
        """CAS reset one failed deterministic run for an explicit retry."""
        conn = self._pool.get_connection()
        cursor = conn.execute(
            _RETRY_FAILED_SQL,
            (utc_now(), _opt_text(config_json), run_id),
        )
        self._pool.commit()
        updated = cursor.rowcount
        logger.debug(
            "strategy_run retry requested",
            event="strategy_run_retry_failed",
            run_id=run_id,
            updated=updated,
        )
        return updated > 0

    def delete_terminal_run(self, run_id: str) -> bool:
        """Delete a failed or cancelled run record without touching active/completed."""
        conn = self._pool.get_connection()
        cursor = conn.execute(
            "DELETE FROM backtest_run "
            "WHERE run_id = ? AND status IN ('failed', 'cancelled')",
            (run_id,),
        )
        self._pool.commit()
        return cursor.rowcount > 0

    def purge_legacy_runs(
        self,
        *,
        archive_path: Path,
        reason: str,
        purged_at: str,
    ) -> dict[str, object]:
        """Archive and atomically purge pre-Track-2 legacy backtest rows."""
        conn = self._pool.get_connection()
        started = False
        try:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
                started = True
            legacy_runs = [
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM backtest_run "
                    "WHERE COALESCE(json_extract(config_json, '$.engine_track'), '') "
                    "!= 'track2' "
                    "ORDER BY started_at ASC, run_id ASC"
                ).fetchall()
            ]
            run_ids = [str(row["run_id"]) for row in legacy_runs]
            artifacts: list[dict[str, object]] = []
            checkpoints: list[dict[str, object]] = []
            audit_batches: list[dict[str, object]] = []
            execution_audits: list[dict[str, object]] = []
            if run_ids:
                placeholders = ",".join("?" for _ in run_ids)
                artifacts = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM backtest_artifact "  # noqa: S608
                        f"WHERE run_id IN ({placeholders}) ORDER BY artifact_id ASC",
                        run_ids,
                    ).fetchall()
                ]
                checkpoints = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM backtest_run_checkpoint "  # noqa: S608
                        f"WHERE run_id IN ({placeholders}) ORDER BY run_id ASC",
                        run_ids,
                    ).fetchall()
                ]
                audit_batches = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM backtest_audit_batch "  # noqa: S608
                        f"WHERE run_id IN ({placeholders}) ORDER BY run_id ASC",
                        run_ids,
                    ).fetchall()
                ]
                execution_audits = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM execution_audit "  # noqa: S608
                        f"WHERE run_id IN ({placeholders}) ORDER BY id ASC",
                        run_ids,
                    ).fetchall()
                ]
            snapshot_payload = {
                "purged_at": purged_at,
                "reason": reason,
                "purged_run_count": len(legacy_runs),
                "purged_artifact_count": len(artifacts),
                "purged_checkpoint_count": len(checkpoints),
                "purged_audit_batch_count": len(audit_batches),
                "purged_execution_audit_count": len(execution_audits),
                "runs": legacy_runs,
                "artifacts": artifacts,
                "checkpoints": checkpoints,
                "audit_batches": audit_batches,
                "execution_audits": execution_audits,
            }
            atomic_bytes_write(
                json_dumps_bytes(snapshot_payload, indent=2, sort_keys=True),
                archive_path,
            )
            if run_ids:
                placeholders = ",".join("?" for _ in run_ids)
                for table in (
                    "backtest_artifact",
                    "backtest_run_checkpoint",
                    "backtest_audit_batch",
                    "execution_audit",
                    "backtest_run",
                ):
                    conn.execute(
                        f"DELETE FROM {table} WHERE run_id IN ({placeholders})",  # noqa: S608
                        run_ids,
                    )
            if started and conn.in_transaction:
                conn.commit()
            return {
                "status": "purged",
                "reason": reason,
                "purged_at": purged_at,
                "archived_snapshot_path": str(archive_path),
                "purged_run_count": len(legacy_runs),
                "purged_artifact_count": len(artifacts),
                "purged_checkpoint_count": len(checkpoints),
                "purged_audit_batch_count": len(audit_batches),
                "purged_execution_audit_count": len(execution_audits),
            }
        except (sqlite3.Error, OSError) as exc:
            if started and conn.in_transaction:
                conn.rollback()
            raise StrategyError(f"Failed to purge legacy backtest runs: {exc}") from exc
        except BaseException:
            if started and conn.in_transaction:
                conn.rollback()
            raise

    def mark_pending_failed(self, run_id: str, error_message: str = "") -> bool:
        """Fail only an unclaimed pending run, preserving a running owner."""
        conn = self._pool.get_connection()
        cursor = conn.execute(
            _UPDATE_PENDING_FAILED_SQL,
            (utc_now(), _opt_text(error_message), run_id),
        )
        self._pool.commit()
        updated = cursor.rowcount
        logger.debug(
            "pending strategy run failure requested",
            event="strategy_run_mark_pending_failed",
            run_id=run_id,
            updated=updated,
        )
        return updated > 0

    def refresh_blocked_evidence(self, run_id: str, *, config_json: str) -> bool:
        """Refresh current required-data evidence without reopening the run."""
        conn = self._pool.get_connection()
        cursor = conn.execute(
            _REFRESH_BLOCKED_EVIDENCE_SQL,
            (utc_now(), _opt_text(config_json), run_id),
        )
        self._pool.commit()
        updated = cursor.rowcount
        logger.debug(
            "blocked strategy run evidence refresh requested",
            event="strategy_run_refresh_blocked_evidence",
            run_id=run_id,
            updated=updated,
        )
        return updated > 0

    def update_progress(
        self,
        run_id: str,
        *,
        progress_pct: float = 0.0,
        current_step: str = "",
        completed_days: int = 0,
        total_days: int = 0,
    ) -> bool:
        """Update run progress fields. Returns True if found."""
        conn = self._pool.get_connection()
        cursor = conn.execute(
            _UPDATE_PROGRESS_SQL,
            (
                progress_pct,
                _opt_text(current_step),
                completed_days,
                total_days,
                run_id,
            ),
        )
        self._pool.commit()
        updated = cursor.rowcount
        logger.debug(
            "strategy_run progress updated",
            event="strategy_run_progress_update",
            run_id=run_id,
            progress_pct=progress_pct,
            current_step=current_step,
            updated=updated,
        )
        return updated > 0


class SQLiteStrategyRunCheckpointWriter:
    """SQLite-backed writer for latest strategy-run checkpoints."""

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool

    def init_schema(self) -> None:
        """Create backtest_run_checkpoint tables and indexes."""
        _init_schema(self._pool)

    def save_checkpoint(self, record: StrategyRunCheckpointRecord) -> None:
        """UPSERT the latest checkpoint for a strategy run."""
        updated_at = record.updated_at or utc_now()
        conn = self._pool.get_connection()
        conn.execute(
            _UPSERT_CHECKPOINT_SQL,
            (
                record.run_id,
                record.strategy_id,
                _opt_version_int(record.strategy_version),
                record.mode,
                record.completed_trade_date,
                record.resume_from,
                record.completed_days,
                record.total_days,
                record.nav,
                record.order_count,
                record.fill_count,
                _opt_text(record.account_state_json),
                _opt_text(record.account_state_hash),
                _opt_text(record.settlement_state_json),
                _opt_text(record.settlement_state_hash),
                _opt_text(record.runtime_state_json),
                _opt_text(record.runtime_state_hash),
                _opt_text(updated_at),
            ),
        )
        self._pool.commit()
        logger.debug(
            "strategy_run checkpoint saved",
            event="strategy_run_checkpoint_save",
            run_id=record.run_id,
            strategy_id=record.strategy_id,
            completed_trade_date=record.completed_trade_date,
        )


def _filtered_runs(
    strategy_id: str | None,
    status: str | None,
    start_date: str | None,
    end_date: str | None,
    search: str | None = None,
) -> tuple[str, list[str | int]]:
    conditions: list[str] = []
    params: list[str | int] = []
    if strategy_id is not None:
        conditions.append("strategy_id = ?")
        params.append(strategy_id)
    if status is not None:
        if status == "active":
            conditions.append("status IN ('pending', 'running')")
        else:
            conditions.append("status = ?")
            params.append(status)
    if start_date is not None:
        conditions.append("started_at >= ?")
        params.append(start_date)
    if end_date is not None:
        conditions.append("started_at <= ?")
        params.append(end_date)
    if search is not None and search.strip():
        needle = f"%{search.strip().lower()}%"
        conditions.append(
            "(LOWER(run_id) LIKE ? OR LOWER(strategy_id) LIKE ?"
            " OR LOWER(COALESCE(config_json, '')) LIKE ?)"
        )
        params.extend((needle, needle, needle))
    where = ""
    if conditions:
        where = " WHERE " + " AND ".join(conditions)
    return where, params


class SQLiteStrategyRunReader:
    """SQLite-backed reader implementing StrategyRunReaderProtocol."""

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool

    def get(self, run_id: str) -> StrategyRunRecord | None:
        """Get a strategy run by run_id."""
        conn = self._pool.get_connection()
        row = conn.execute(_GET_SQL, (run_id,)).fetchone()
        if row is None:
            return None
        return _row_to_record(row)

    def list_by_strategy(self, strategy_id: str) -> list[StrategyRunRecord]:
        """List all runs for a given strategy_id ordered by started_at DESC."""
        conn = self._pool.get_connection()
        rows = conn.execute(_LIST_BY_STRATEGY_SQL, (strategy_id,)).fetchall()
        return [_row_to_record(row) for row in rows]

    def list_runs(
        self,
        *,
        strategy_id: str | None = None,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[StrategyRunRecord]:
        """跨策略运行记录查询，支持多维度过滤与分页."""
        where, params = _filtered_runs(
            strategy_id, status, start_date, end_date, search
        )
        sql = _LIST_RUNS_BASE_SQL + where + " ORDER BY started_at DESC, run_id DESC"

        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        if offset is not None:
            if limit is None:
                sql += " LIMIT ?"
                params.append(1000)
            sql += " OFFSET ?"
            params.append(offset)

        conn = self._pool.get_connection()
        rows = conn.execute(sql, params).fetchall()
        return [_row_to_record(row) for row in rows]

    def list_runs_page(
        self,
        *,
        strategy_id: str | None,
        status: str | None,
        start_date: str | None,
        end_date: str | None,
        limit: int,
        offset: int,
        search: str | None = None,
    ) -> tuple[list[StrategyRunRecord], int]:
        """Read the page and filtered total from one SQLite snapshot."""
        where, params = _filtered_runs(
            strategy_id, status, start_date, end_date, search
        )
        sql = (
            "SELECT total.match_count, page.* FROM ("  # noqa: S608 - fixed filter clauses, bound values.
            + "SELECT COUNT(*) AS match_count FROM backtest_run"
            + where
            + ") AS total LEFT JOIN ("
            + "SELECT run_id, started_at FROM backtest_run"
            + where
            + " ORDER BY started_at DESC, run_id DESC LIMIT ? OFFSET ?) AS keys ON TRUE"
            + " LEFT JOIN backtest_run AS page ON page.run_id = keys.run_id"
            + " ORDER BY keys.started_at DESC, keys.run_id DESC"
        )
        # SQLite binds signed 64-bit integers; an XL offset is still an empty page.
        sqlite_offset = min(offset, (1 << 63) - 1)
        rows = (
            self._pool.get_connection()
            .execute(sql, (*params, *params, limit, sqlite_offset))
            .fetchall()
        )
        return [_row_to_record(row) for row in rows if row["run_id"] is not None], rows[
            0
        ]["match_count"]

    def count_runs_by_status(
        self,
        *,
        strategy_id: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        search: str | None = None,
    ) -> dict[str, int]:
        """Return catalog-wide counts grouped by status under non-status filters."""
        where, params = _filtered_runs(strategy_id, None, start_date, end_date, search)
        sql = (
            "SELECT status, COUNT(*) AS cnt FROM backtest_run"  # noqa: S608 - fixed filter clauses, bound values.
            + where
            + " GROUP BY status"
        )
        rows = self._pool.get_connection().execute(sql, params).fetchall()
        return {str(row["status"]): int(row["cnt"]) for row in rows}

    def list_by_parent(self, parent_run_id: str) -> list[StrategyRunRecord]:
        """列出指定运行的所有重放记录."""
        conn = self._pool.get_connection()
        rows = conn.execute(_LIST_BY_PARENT_SQL, (parent_run_id,)).fetchall()
        return [_row_to_record(row) for row in rows]


class SQLiteStrategyRunCheckpointReader:
    """SQLite-backed reader for latest strategy-run checkpoints."""

    def __init__(self, pool: SQLitePool) -> None:
        self._pool = pool

    def get_latest_checkpoint(self, run_id: str) -> StrategyRunCheckpointRecord | None:
        """Get the latest checkpoint row for a strategy run."""
        conn = self._pool.get_connection()
        row = conn.execute(_GET_LATEST_CHECKPOINT_SQL, (run_id,)).fetchone()
        if row is None:
            return None
        return _row_to_checkpoint_record(row)

    def list_checkpoints_by_strategy(
        self,
        strategy_id: str,
    ) -> list[StrategyRunCheckpointRecord]:
        """List latest checkpoint rows for runs of a strategy."""
        conn = self._pool.get_connection()
        rows = conn.execute(
            _LIST_CHECKPOINTS_BY_STRATEGY_SQL,
            (strategy_id,),
        ).fetchall()
        return [_row_to_checkpoint_record(row) for row in rows]
