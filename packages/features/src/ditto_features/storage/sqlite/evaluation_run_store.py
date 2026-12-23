"""SQLite append-only persistence for immutable factor evaluation runs."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Generator
from contextlib import closing, contextmanager
from datetime import datetime

from ditto_platform.foundation import (
    SQLiteClient,
    json_dumps,
    json_dumps_bytes,
    json_loads,
    legacy_orjson_compat_bytes,
)

from ditto_features.errors import EvaluationRunIntegrityError
from ditto_features.evaluation.run_records import (
    FactorEvaluationRunRecord,
    record_payload_hash,
)
from ditto_features.evaluation.run_store_port import EvaluationRunFence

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

_MATCH_DIAGNOSTICS = """
SELECT run_id, payload_hash, payload_json
FROM factor_evaluation_run
WHERE factor_id = ?
  AND CASE WHEN json_valid(payload_json) THEN (
    json_extract(payload_json, '$.provenance.factor_version') = ?
    AND json_extract(payload_json, '$.provenance.dataset_id') = ?
    AND json_extract(payload_json, '$.provenance.universe') = ?
    AND json_extract(payload_json, '$.provenance.catalog_snapshot_id') = ?5
    AND json_extract(payload_json, '$.input_identity.data_version_id') = ?5
    AND (?6 IS NULL
         OR json_extract(payload_json, '$.provenance.evaluation_period[0]') = ?6)
    AND (?7 IS NULL
         OR json_extract(payload_json, '$.provenance.evaluation_period[1]') = ?7)
    AND json_extract(payload_json, '$.sample.unpriced_label_count') IS NOT NULL
  ) ELSE 1 END
"""

_GET_FENCE = """
SELECT request_hash, run_id
FROM factor_evaluation_idempotency
WHERE operation_id = ? AND key_hash = ?
"""


def _timestamp(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def _decode(
    payload_json: str,
    *,
    payload_hash: str,
    expected_run_id: str,
) -> FactorEvaluationRunRecord:
    """Rebuild one record and refuse payloads that break their identity."""
    try:
        # 重哈希先解析存储字节：篡改成非法 JSON 时 json.JSONDecodeError
        # （ValueError 族）也必须收敛为完整性拒绝，而不是裸 500。
        parsed = json_loads(payload_json)
        actual_hash = hashlib.sha256(
            json_dumps_bytes(parsed, sort_keys=True)
        ).hexdigest()
        if actual_hash != payload_hash:
            legacy_hash = hashlib.sha256(legacy_orjson_compat_bytes(parsed)).hexdigest()
            if legacy_hash != payload_hash:
                raise EvaluationRunIntegrityError(
                    "persisted factor evaluation run payload does not match its hash",
                    run_id=expected_run_id,
                )
        record = FactorEvaluationRunRecord.from_payload(parsed)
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
        json_dumps_bytes(json_loads(payload_json), sort_keys=True)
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

    @contextmanager
    def _write_transaction(
        self, validate: Callable[[], None] | None = None
    ) -> Generator[None]:
        """
        Run one immediate write transaction over the pooled connection.

        突变中途的任何失败（含 ``sqlite3.OperationalError``，如 database is
        locked）都回滚后原样上抛：把线程本地池化连接留在打开的写事务里会
        造成 store 级写中断，并让已插入的 run 以未提交幻影行存在。
        """
        conn = self._sqlite_client.conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            if validate is not None:
                validate()
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    def save(
        self,
        record: FactorEvaluationRunRecord,
        *,
        fence: tuple[str, str, str] | None = None,
        validate: Callable[[], None] | None = None,
    ) -> FactorEvaluationRunRecord:
        """
        Append one run (and optionally its idempotency fence) atomically.

        An exact identity replay converges on the first-stored entry: series
        content is deterministic over the pinned provenance, and ``created_at``
        never joins the identity. A tampered or foreign payload under a known
        identity fails closed instead of overwriting.
        """
        payload_json = json_dumps(record.payload, sort_keys=True)
        payload_hash = record_payload_hash(record)
        if validate is not None:
            validate()
        existing = self.get(record.run_id)
        if existing is not None:
            if existing.identity_payload != record.identity_payload:
                raise EvaluationRunIntegrityError(
                    "factor evaluation run identity already owns different content",
                    run_id=record.run_id,
                )
            with self._write_transaction(validate):
                if fence is not None and self.find_fence(fence[0], fence[1]) is None:
                    self._bind_fence(*fence, record.run_id)
            return existing
        with self._write_transaction(validate):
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
                raise EvaluationRunIntegrityError(
                    "factor evaluation run row vanished before verification",
                    run_id=record.run_id,
                )
            stored = _decode(
                str(row["payload_json"]),
                payload_hash=str(row["payload_hash"]),
                expected_run_id=record.run_id,
            )
            if stored.identity_payload != record.identity_payload:
                raise EvaluationRunIntegrityError(
                    "factor evaluation run identity already owns different content",
                    run_id=record.run_id,
                )
            if fence is not None:
                self._bind_fence(*fence, record.run_id)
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

    def count_for_factor(self, factor_id: str) -> int:
        """Count all saved runs through the same per-factor ledger index."""
        row = self._sqlite_client.fetchone(
            "SELECT COUNT(*) AS total FROM factor_evaluation_run WHERE factor_id = ?",
            (factor_id,),
        )
        return int(row["total"]) if row is not None else 0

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

    def iter_diagnostics(
        self,
        *,
        factor_id: str,
        factor_version: int,
        dataset_id: str,
        universe: str,
        data_version_id: str,
        period: tuple[str | None, str | None],
    ) -> Generator[FactorEvaluationRunRecord]:
        """Stream matching stored diagnostics through the existing integrity check."""
        with closing(
            self._sqlite_client.execute(
                _MATCH_DIAGNOSTICS,
                (
                    factor_id,
                    factor_version,
                    dataset_id,
                    universe,
                    data_version_id,
                    *period,
                ),
            )
        ) as rows:
            for row in rows:
                yield _decode(
                    str(row["payload_json"]),
                    payload_hash=str(row["payload_hash"]),
                    expected_run_id=str(row["run_id"]),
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
        """
        Bind one idempotency key to its run; a foreign binding fails closed.

        调用方（``save``）持有 ``_write_transaction`` 显式事务；本方法只做
        突变与校验，任何失败（包括 IntegrityError）由调用方统一回滚后上抛。
        """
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
            raise EvaluationRunIntegrityError(
                "idempotency fence already binds a different request",
                run_id=run_id,
            )


def _positive_limit(limit: int) -> int:
    if isinstance(limit, bool) or limit < 1:
        # 上限是调用方编程合同（HTTP 已限 1..100）：坏值按编程错误暴露。
        raise ValueError("factor evaluation run list limit must be positive")
    return limit
