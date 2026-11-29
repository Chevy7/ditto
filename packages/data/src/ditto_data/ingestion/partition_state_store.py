"""SQLite current-state and append-only events for ingestion partitions."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from itertools import pairwise
from typing import Any

import orjson
from ditto_platform.foundation import SQLiteClient

from ditto_data.ingestion.partition_state import (
    NORMAL_PARTITION_STAGES,
    PartitionCheckpoint,
    PartitionLifecycleEvent,
    PartitionLifecycleStatus,
)

__all__ = ["SQLitePartitionLifecycleStore"]

_NEXT_STAGE: dict[PartitionLifecycleStatus, PartitionLifecycleStatus] = dict(
    pairwise(NORMAL_PARTITION_STAGES)
)

_EVIDENCE_FIELD: dict[PartitionLifecycleStatus, str] = {
    PartitionLifecycleStatus.PAYLOAD_COMMITTED: "payload_id",
    PartitionLifecycleStatus.COMPLETE: "complete_evidence_id",
}


_UNFINISHED = f"status != '{PartitionLifecycleStatus.COMPLETE.value}'"
_REVISION_ROOT = (
    "CASE WHEN instr({chunk}, ':revision:') = 0 THEN {chunk} "
    "ELSE substr({chunk}, 1, instr({chunk}, ':revision:') - 1) END"
)


class SQLitePartitionLifecycleStore:
    """Durable R2 partition lifecycle and recovery checkpoint store."""

    def __init__(self, client: SQLiteClient, *, initialize: bool = True) -> None:
        self._client = client
        if initialize:
            self._create_tables()

    def _create_tables(self) -> None:
        self._client.execute(
            """
            CREATE TABLE IF NOT EXISTS ingestion_partition_checkpoints (
                chunk_id TEXT PRIMARY KEY,
                dataset_id TEXT NOT NULL,
                source TEXT NOT NULL,
                request_start TEXT NOT NULL,
                request_end TEXT NOT NULL,
                status TEXT NOT NULL,
                payload_id TEXT,
                complete_evidence_id TEXT,
                error_code TEXT,
                updated_at TEXT NOT NULL
            )
            """
        )
        if self._column_missing(
            "ingestion_partition_checkpoints", "complete_evidence_id"
        ):
            # Upgraded stores predate the COMPLETE snapshot evidence binding.
            self._client.execute(
                """ALTER TABLE ingestion_partition_checkpoints
                ADD COLUMN complete_evidence_id TEXT"""
            )
        # #447: retry-budget/异常态列已删除；存量库原地降列（live 全部行为
        # COMPLETE，无信息丢失），失败改为阶段内 error_code。
        for column in ("last_successful_stage", "attempt", "retry_budget"):
            if not self._column_missing("ingestion_partition_checkpoints", column):
                self._client.execute(
                    f"ALTER TABLE ingestion_partition_checkpoints DROP COLUMN {column}"
                )
        self._client.execute(
            """
            CREATE TABLE IF NOT EXISTS ingestion_partition_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                chunk_id TEXT NOT NULL,
                from_status TEXT,
                to_status TEXT NOT NULL,
                evidence_id TEXT,
                error_code TEXT,
                occurred_at TEXT NOT NULL,
                FOREIGN KEY(chunk_id)
                    REFERENCES ingestion_partition_checkpoints(chunk_id)
            )
            """
        )
        if not self._column_missing("ingestion_partition_events", "attempt"):
            self._client.execute(
                "ALTER TABLE ingestion_partition_events DROP COLUMN attempt"
            )
        self._client.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_ingestion_partition_repair
            ON ingestion_partition_checkpoints(dataset_id, source, status)
            """
        )
        self._client.execute(
            "CREATE INDEX IF NOT EXISTS idx_ingestion_partition_evidence "
            + "ON ingestion_partition_checkpoints(complete_evidence_id, status)"
        )
        self._client.execute(
            f"""
            CREATE INDEX IF NOT EXISTS idx_ingestion_partition_pending_scope
            ON ingestion_partition_checkpoints(
                dataset_id, source, request_end, request_start
            )
            WHERE {_UNFINISHED}
            """
        )
        self._client.execute(
            f"""
            CREATE INDEX IF NOT EXISTS idx_ingestion_partition_event_revision_root
            ON ingestion_partition_events({_REVISION_ROOT.format(chunk="chunk_id")})
            """
        )
        self._client.commit()

    def _column_missing(self, table: str, column: str) -> bool:
        rows = self._client.fetchall(f"PRAGMA table_info({table})")
        return all(row["name"] != column for row in rows)

    def plan_partition(self, checkpoint: PartitionCheckpoint) -> None:
        """Create a PLANNED checkpoint and initial audit event."""
        if checkpoint.status is not PartitionLifecycleStatus.PLANNED:
            raise ValueError("new partition checkpoint must start at PLANNED")
        if checkpoint.error_code is not None:
            raise ValueError("new partition checkpoint cannot start with an error")
        existing = self.get_checkpoint(checkpoint.chunk_id)
        if existing is not None:
            if existing == checkpoint:
                return
            if not (
                checkpoint.is_active_write_intent(checkpoint.updated_at)
                and replace(existing, updated_at=checkpoint.updated_at, error_code=None)
                == checkpoint
                and existing.updated_at <= checkpoint.updated_at
            ):
                raise ValueError(
                    f"partition checkpoint conflict: {checkpoint.chunk_id}"
                )
        try:
            if existing is None:
                self._insert_checkpoint(checkpoint)
            else:
                self._update_checkpoint(checkpoint)
            self._insert_event(
                chunk_id=checkpoint.chunk_id,
                from_status=existing.status if existing is not None else None,
                to_status=checkpoint.status,
                evidence_id=None,
                error_code=None,
                occurred_at=checkpoint.updated_at,
            )
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise

    def advance_partition(
        self,
        chunk_id: str,
        to_status: PartitionLifecycleStatus,
        *,
        occurred_at: datetime,
        evidence_id: str | None = None,
    ) -> PartitionCheckpoint:
        """Advance exactly one normal lifecycle stage."""
        current = self._require_checkpoint(chunk_id)
        if current.status is to_status:
            field = _EVIDENCE_FIELD.get(to_status)
            if field is None or getattr(current, field) == evidence_id:
                return current
            raise ValueError("idempotent partition transition evidence mismatch")
        expected = _NEXT_STAGE.get(current.status)
        if expected is not to_status:
            raise ValueError(
                f"invalid partition transition: {current.status} -> {to_status}"
            )
        evidence_field = _EVIDENCE_FIELD.get(to_status)
        if evidence_field is not None and not evidence_id:
            raise ValueError(f"partition stage {to_status} requires evidence_id")
        changes: dict[str, object] = {
            "status": to_status,
            "error_code": None,
            "updated_at": occurred_at,
        }
        if evidence_field is not None:
            changes[evidence_field] = evidence_id
        updated = replace(current, **changes)
        self._persist_transition(
            current=current,
            updated=updated,
            evidence_id=evidence_id,
            error_code=None,
            occurred_at=occurred_at,
        )
        return updated

    def record_partition_error(
        self,
        chunk_id: str,
        *,
        error_code: str,
        occurred_at: datetime,
    ) -> PartitionCheckpoint:
        """
        Annotate the current stage with a failure code (#447: 失败无独立态).

        阶段不动、不产生转换事件；成功推进会清空 error_code。恢复＝
        同请求重跑，各阶段按证据幂等。
        """
        if not error_code or error_code.strip() != error_code:
            raise ValueError("partition failure requires error_code")
        current = self._require_checkpoint(chunk_id)
        if current.status is PartitionLifecycleStatus.COMPLETE:
            raise ValueError("complete partition is immutable")
        updated = replace(
            current,
            error_code=error_code,
            updated_at=occurred_at,
        )
        try:
            self._update_checkpoint(updated)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise
        return updated

    def get_checkpoint(self, chunk_id: str) -> PartitionCheckpoint | None:
        """Return the current recovery boundary for one chunk."""
        row = self._client.fetchone(
            "SELECT * FROM ingestion_partition_checkpoints WHERE chunk_id = ?",
            [chunk_id],
        )
        return None if row is None else checkpoint_from_row(row)

    def get_latest_checkpoint(self, chunk_id: str) -> PartitionCheckpoint | None:
        """Resolve revisions by durable event order, independent of clock drift."""
        prefix = f"{chunk_id}:revision:"
        row = self._client.fetchone(
            """
            SELECT c.* FROM ingestion_partition_checkpoints c
            JOIN ingestion_partition_events e ON e.chunk_id = c.chunk_id
            WHERE c.chunk_id = ? OR substr(c.chunk_id, 1, ?) = ?
            ORDER BY e.event_id DESC LIMIT 1
            """,
            [chunk_id, len(prefix), prefix],
        )
        return None if row is None else checkpoint_from_row(row)

    def list_incomplete(
        self,
        *,
        dataset_id: str | None = None,
        source: str | None = None,
        scoped_keys: tuple[tuple[str, str], ...] | None = None,
        trade_dates: tuple[str, ...] | None = None,
    ) -> tuple[PartitionCheckpoint, ...]:
        """List active unfinished revisions; superseded attempts remain in the audit."""
        conditions = [_UNFINISHED]
        parameters: list[str] = []
        for condition, value in (
            ("dataset_id = ?", dataset_id),
            ("source = ?", source),
            (
                """(dataset_id, source) IN (
                    SELECT value ->> 0, value ->> 1 FROM json_each(?)
                )""",
                orjson.dumps(scoped_keys).decode() if scoped_keys is not None else None,
            ),
        ):
            if value is not None:
                conditions.append(condition)
                parameters.append(value)
        if trade_dates is not None:
            if not trade_dates:
                return ()
            conditions.append(
                """request_end >= ? AND request_start <= ?
                AND EXISTS (
                    SELECT 1 FROM json_each(?) AS dates
                    WHERE request_start <= dates.value AND request_end >= dates.value
                )"""
            )
            parameters.extend(
                (min(trade_dates), max(trade_dates), orjson.dumps(trade_dates).decode())
            )

        # Scope the candidate checkpoints, then resolve their latest event in
        # the entire revision chain. A superseding event can belong to a COMPLETE
        # or out-of-scope checkpoint and must still suppress an old candidate.
        rows = self._client.fetchall(
            f"""
            SELECT candidate.*
            FROM ingestion_partition_checkpoints AS candidate
            WHERE {" AND ".join(conditions)}
              AND candidate.chunk_id = (
                  SELECT chunk_id FROM ingestion_partition_events
                  WHERE ({_REVISION_ROOT.format(chunk="chunk_id")})
                      = ({_REVISION_ROOT.format(chunk="candidate.chunk_id")})
                  ORDER BY event_id DESC LIMIT 1
              )
            ORDER BY request_start, request_end, chunk_id
            """,  # noqa: S608 - fixed predicates, bound values
            parameters,
        )
        return tuple(checkpoint_from_row(row) for row in rows)

    def list_complete_for_snapshots(
        self, snapshot_ids: tuple[str, ...]
    ) -> tuple[PartitionCheckpoint, ...]:
        """Read immutable completion receipts using the exact evidence IDs."""
        if not snapshot_ids:
            return ()
        rows = self._client.fetchall(
            """SELECT c.* FROM ingestion_partition_checkpoints c
               WHERE c.complete_evidence_id IN (SELECT value FROM json_each(?))
                 AND c.status = ?
               ORDER BY c.request_start, c.request_end, c.chunk_id""",
            [
                orjson.dumps(snapshot_ids).decode(),
                PartitionLifecycleStatus.COMPLETE.value,
            ],
        )
        return tuple(checkpoint_from_row(row) for row in rows)

    def list_complete(
        self,
        *,
        dataset_id: str | None = None,
        source: str | None = None,
        complete_evidence_id: str | None = None,
    ) -> tuple[PartitionCheckpoint, ...]:
        """Return every immutable COMPLETE checkpoint in deterministic order."""
        parameters = [
            PartitionLifecycleStatus.COMPLETE.value,
            dataset_id,
            dataset_id,
            source,
            source,
        ]
        query = """SELECT * FROM ingestion_partition_checkpoints
            WHERE status = ? AND (? IS NULL OR dataset_id = ?)
              AND (? IS NULL OR source = ?)
            ORDER BY request_start, request_end, chunk_id"""
        if complete_evidence_id is not None:
            query = """SELECT * FROM ingestion_partition_checkpoints
                WHERE complete_evidence_id = ? AND status = ?
                  AND (? IS NULL OR dataset_id = ?) AND (? IS NULL OR source = ?)
                ORDER BY request_start, request_end, chunk_id"""
            parameters.insert(0, complete_evidence_id)
        rows = self._client.fetchall(query, parameters)
        return tuple(checkpoint_from_row(row) for row in rows)

    def list_events(self, chunk_id: str) -> tuple[PartitionLifecycleEvent, ...]:
        """Return append-only lifecycle events in transition order."""
        rows = self._client.fetchall(
            """
            SELECT * FROM ingestion_partition_events
            WHERE chunk_id = ?
            ORDER BY event_id
            """,
            [chunk_id],
        )
        return tuple(_event_from_row(row) for row in rows)

    def _require_checkpoint(self, chunk_id: str) -> PartitionCheckpoint:
        checkpoint = self.get_checkpoint(chunk_id)
        if checkpoint is None:
            raise ValueError(f"unknown partition checkpoint: {chunk_id}")
        return checkpoint

    def _insert_checkpoint(self, checkpoint: PartitionCheckpoint) -> None:
        self._client.execute(
            """
            INSERT INTO ingestion_partition_checkpoints (
                chunk_id, dataset_id, source, request_start, request_end, status,
                payload_id, complete_evidence_id, error_code, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            _checkpoint_params(checkpoint),
        )

    def _update_checkpoint(self, checkpoint: PartitionCheckpoint) -> None:
        params = list(_checkpoint_params(checkpoint))
        self._client.execute(
            """
            UPDATE ingestion_partition_checkpoints
            SET dataset_id = ?, source = ?, request_start = ?, request_end = ?,
                status = ?, payload_id = ?, complete_evidence_id = ?,
                error_code = ?, updated_at = ?
            WHERE chunk_id = ?
            """,
            [*params[1:], params[0]],
        )

    def _persist_transition(
        self,
        *,
        current: PartitionCheckpoint,
        updated: PartitionCheckpoint,
        evidence_id: str | None,
        error_code: str | None,
        occurred_at: datetime,
    ) -> None:
        try:
            self._update_checkpoint(updated)
            self._insert_event(
                chunk_id=updated.chunk_id,
                from_status=current.status,
                to_status=updated.status,
                evidence_id=evidence_id,
                error_code=error_code,
                occurred_at=occurred_at,
            )
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise

    def _insert_event(
        self,
        *,
        chunk_id: str,
        from_status: PartitionLifecycleStatus | None,
        to_status: PartitionLifecycleStatus,
        evidence_id: str | None,
        error_code: str | None,
        occurred_at: datetime,
    ) -> None:
        self._client.execute(
            """
            INSERT INTO ingestion_partition_events (
                chunk_id, from_status, to_status, evidence_id,
                error_code, occurred_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                chunk_id,
                from_status.value if from_status is not None else None,
                to_status.value,
                evidence_id,
                error_code,
                occurred_at.isoformat(),
            ],
        )


def _checkpoint_params(checkpoint: PartitionCheckpoint) -> list[object]:
    return [
        checkpoint.chunk_id,
        checkpoint.dataset_id,
        checkpoint.source,
        checkpoint.request_start,
        checkpoint.request_end,
        checkpoint.status.value,
        checkpoint.payload_id,
        checkpoint.complete_evidence_id,
        checkpoint.error_code,
        checkpoint.updated_at.isoformat(),
    ]


def _optional_status(value: object) -> PartitionLifecycleStatus | None:
    return None if value is None else PartitionLifecycleStatus(str(value))


def checkpoint_from_row(row: dict[str, Any]) -> PartitionCheckpoint:
    """Decode a persisted lifecycle checkpoint."""
    return PartitionCheckpoint(
        chunk_id=str(row["chunk_id"]),
        dataset_id=str(row["dataset_id"]),
        source=str(row["source"]),
        request_start=str(row["request_start"]),
        request_end=str(row["request_end"]),
        status=PartitionLifecycleStatus(str(row["status"])),
        payload_id=str(row["payload_id"]) if row["payload_id"] is not None else None,
        complete_evidence_id=(
            str(row["complete_evidence_id"])
            if row.get("complete_evidence_id") is not None
            else None
        ),
        error_code=str(row["error_code"]) if row["error_code"] is not None else None,
        updated_at=datetime.fromisoformat(str(row["updated_at"])),
    )


def _event_from_row(row: dict[str, Any]) -> PartitionLifecycleEvent:
    return PartitionLifecycleEvent(
        event_id=int(row["event_id"]),
        chunk_id=str(row["chunk_id"]),
        from_status=_optional_status(row["from_status"]),
        to_status=PartitionLifecycleStatus(str(row["to_status"])),
        evidence_id=(
            str(row["evidence_id"]) if row["evidence_id"] is not None else None
        ),
        error_code=str(row["error_code"]) if row["error_code"] is not None else None,
        occurred_at=datetime.fromisoformat(str(row["occurred_at"])),
    )
