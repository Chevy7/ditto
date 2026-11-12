"""SQLite append-only persistence for immutable factor evaluation runs."""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import NamedTuple

import orjson
from ditto_platform.foundation import SQLiteClient

from ditto_features.errors import EvaluationRunIntegrityError
from ditto_features.evaluation.run_records import (
    FactorEvaluationRunRecord,
    record_payload_hash,
)

__all__ = [
    "EvaluationRunFence",
    "SQLiteFactorEvaluationRunStore",
]

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS factor_evaluation_run (
    run_id       TEXT PRIMARY KEY,
    factor_id    TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
"""

_CREATE_FACTOR_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_factor_evaluation_run_factor "
    "ON factor_evaluation_run(factor_id, created_at DESC, run_id DESC);"
)

_CREATE_FENCE_TABLE = """
CREATE TABLE IF NOT EXISTS factor_evaluation_idempotency (
    operation_id TEXT NOT NULL,
    key_hash     TEXT NOT NULL,
    request_hash TEXT NOT NULL,
    run_id       TEXT NOT NULL,
    PRIMARY KEY (operation_id, key_hash)
);
"""

_INSERT_RUN = """
INSERT INTO factor_evaluation_run
    (run_id, factor_id, created_at, payload_hash, payload_json)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(run_id) DO NOTHING
"""

_INSERT_FENCE = """
INSERT INTO factor_evaluation_idempotency (operation_id, key_hash, request_hash, run_id)
VALUES (?, ?, ?, ?)
ON CONFLICT(operation_id, key_hash) DO NOTHING
"""

_GET_RUN = (
    "SELECT payload_hash, payload_json FROM factor_evaluation_run WHERE run_id = ?"
)

_LIST_BY_FACTOR = """
SELECT run_id, payload_hash, payload_json
FROM factor_evaluation_run
WHERE factor_id = ?
ORDER BY created_at DESC, run_id DESC
LIMIT ?
"""

_GET_FENCE = """
SELECT request_hash, run_id
FROM factor_evaluation_idempotency
WHERE operation_id = ? AND key_hash = ?
"""


class EvaluationRunFence(NamedTuple):
    """Durable binding of one idempotency key to its first completed run."""

    request_hash: str
    run_id: str


def _timestamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _decode(
    payload_json: str,
    *,
    payload_hash: str,
    expected_run_id: str,
) -> FactorEvaluationRunRecord:
    """Rebuild one record and refuse payloads that break their identity."""
    if record_payload_hash_of_json(payload_json) != payload_hash:
        raise EvaluationRunIntegrityError(
            "persisted factor evaluation run payload does not match its hash",
            run_id=expected_run_id,
        )
    try:
        record = FactorEvaluationRunRecord.from_payload(orjson.loads(payload_json))
    except ValueError as exc:
        raise EvaluationRunIntegrityError(
            "persisted factor evaluation run payload is not decodable",
            run_id=expected_run_id,
        ) from exc
    if record.run_id != expected_run_id:
        raise EvaluationRunIntegrityError(
            "persisted factor evaluation run payload does not rebuild its identity",
            run_id=expected_run_id,
        )
    return record


def record_payload_hash_of_json(payload_json: str) -> str:
    """Re-hash stored canonical bytes without re-serializing the record."""
    return hashlib.sha256(
        orjson.dumps(orjson.loads(payload_json), option=orjson.OPT_SORT_KEYS)
    ).hexdigest()


class SQLiteFactorEvaluationRunStore:
    """Content-addressed append-only store for saved evaluation runs."""

    def __init__(self, sqlite_client: SQLiteClient) -> None:
        self._sqlite_client = sqlite_client

    def init_schema(self) -> None:
        """Create the immutable run table, index, and idempotency fence."""
        self._sqlite_client.executescript(
            _CREATE_TABLE + _CREATE_FACTOR_INDEX + _CREATE_FENCE_TABLE
        )
        self._sqlite_client.commit()

    def save(
        self,
        record: FactorEvaluationRunRecord,
        *,
        fence: tuple[str, str, str] | None = None,
    ) -> FactorEvaluationRunRecord:
        """
        Append one run (and optionally its idempotency fence) atomically.

        An exact identity replay converges on the first-stored entry: series
        content is deterministic over the pinned provenance, and ``created_at``
        never joins the identity. A tampered or foreign payload under a known
        identity fails closed instead of overwriting.
        """
        payload_json = orjson.dumps(
            record.payload, option=orjson.OPT_SORT_KEYS
        ).decode()
        payload_hash = record_payload_hash(record)
        existing = self.get(record.run_id)
        if existing is not None:
            if existing.identity_payload != record.identity_payload:
                raise EvaluationRunIntegrityError(
                    "factor evaluation run identity already owns different content",
                    run_id=record.run_id,
                )
            if fence is not None and self.find_fence(fence[0], fence[1]) is None:
                # The run predates this key: bind the fence to the stored run
                # so the retry contract still holds, without rewriting content.
                # 提交释放写锁——不提交会把该连接的写事务泄漏回连接池。
                self._bind_fence(*fence, record.run_id)
                self._sqlite_client.commit()
            return existing
        self._sqlite_client.execute(
            _INSERT_RUN,
            (
                record.run_id,
                record.provenance.factor_id,
                _timestamp(record.created_at),
                payload_hash,
                payload_json,
            ),
        )
        row = self._sqlite_client.fetchone(_GET_RUN, (record.run_id,))
        if row is None:
            self._sqlite_client.rollback()
            raise EvaluationRunIntegrityError(
                "factor evaluation run row vanished before verification",
                run_id=record.run_id,
            )
        try:
            stored = _decode(
                str(row["payload_json"]),
                payload_hash=str(row["payload_hash"]),
                expected_run_id=record.run_id,
            )
        except EvaluationRunIntegrityError:
            self._sqlite_client.rollback()
            raise
        if stored.identity_payload != record.identity_payload:
            self._sqlite_client.rollback()
            raise EvaluationRunIntegrityError(
                "factor evaluation run identity already owns different content",
                run_id=record.run_id,
            )
        if fence is not None:
            self._bind_fence(*fence, record.run_id)
        self._sqlite_client.commit()
        return stored

    def get(self, run_id: str) -> FactorEvaluationRunRecord | None:
        """Read and authenticate one exact run."""
        row = self._sqlite_client.fetchone(_GET_RUN, (run_id,))
        if row is None:
            return None
        return _decode(
            str(row["payload_json"]),
            payload_hash=str(row["payload_hash"]),
            expected_run_id=run_id,
        )

    def list_for_factor(
        self,
        factor_id: str,
        *,
        limit: int = 20,
    ) -> tuple[FactorEvaluationRunRecord, ...]:
        """List one factor's saved runs, newest first, without re-evaluating."""
        rows = self._sqlite_client.fetchall(
            _LIST_BY_FACTOR,
            (factor_id, _positive_limit(limit)),
        )
        return tuple(
            _decode(
                str(row["payload_json"]),
                payload_hash=str(row["payload_hash"]),
                expected_run_id=str(row["run_id"]),
            )
            for row in rows
        )

    def find_fence(
        self,
        operation_id: str,
        key_hash: str,
    ) -> EvaluationRunFence | None:
        """Return the first-completed binding of one idempotency key."""
        row = self._sqlite_client.fetchone(_GET_FENCE, (operation_id, key_hash))
        if row is None:
            return None
        return EvaluationRunFence(
            request_hash=str(row["request_hash"]),
            run_id=str(row["run_id"]),
        )

    def _bind_fence(
        self,
        operation_id: str,
        key_hash: str,
        request_hash: str,
        run_id: str,
    ) -> None:
        """Bind one idempotency key to its run; a foreign binding fails closed."""
        self._sqlite_client.execute(
            _INSERT_FENCE,
            (operation_id, key_hash, request_hash, run_id),
        )
        stored = self._sqlite_client.fetchone(_GET_FENCE, (operation_id, key_hash))
        if (
            stored is None
            or str(stored["request_hash"]) != request_hash
            or str(stored["run_id"]) != run_id
        ):
            self._sqlite_client.rollback()
            raise EvaluationRunIntegrityError(
                "idempotency fence already binds a different request",
                run_id=run_id,
            )


def _positive_limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < 1:
        # 上限是调用方编程合同（HTTP 已限 1..100）：坏值按编程错误暴露。
        raise ValueError("factor evaluation run list limit must be positive")
    return limit
