"""SQLite persistence for provider-specific immutable snapshots."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import orjson
from ditto_platform.foundation import SQLiteClient

from ditto_data.catalog.contracts import DataAssetRef
from ditto_data.catalog.exchange_fund_share import RAW_OBSERVATION_BATCHES
from ditto_data.catalog.provider_payload import (
    ProviderPayloadArtifact,
    ProviderPayloadReader,
)
from ditto_data.catalog.snapshot_completion import (
    attests_empty_provider_response,
    attests_empty_ticker_response,
    snapshot_completion_times,
)
from ditto_data.catalog.source_health_evidence import SourceHealthFacts
from ditto_data.catalog.source_observation import source_observation_ids
from ditto_data.catalog.source_snapshot import ProviderSnapshot
from ditto_data.catalog.workstation_baseline import BaselineObservation
from ditto_data.ingestion.partition_state_store import (
    SQLitePartitionLifecycleStore,
    checkpoint_from_row,
)
from ditto_data.storage.base.sqlite_helpers import (
    partition_keys_from_json,
    partition_keys_json,
)
from ditto_data.storage.runtime.ingestion.ingestion_log_reader import IngestionLogReader

__all__ = ["SQLiteProviderSnapshotStore", "verify_recovery_payloads"]


_INSERT_OBSERVATION_EVENT = (
    "INSERT OR IGNORE INTO provider_snapshot_observation_events VALUES (?, ?)"
)
_SELECT_OBSERVATION_EVENTS = " ".join(
    (
        "SELECT observed_at FROM provider_snapshot_observation_events",
        "WHERE snapshot_id = ?",
    )
)


# Legacy ISO dates still need Python's date parser. Retain their rows when
# pruning standard YYYY-MM-DD intervals in the covering index.
_STANDARD_REQUEST_DATES = (
    "request_start GLOB '????-??-??' AND request_end GLOB '????-??-??'"
)
_REQUEST_END_BOUND = (
    f"CASE WHEN {_STANDARD_REQUEST_DATES} THEN request_end ELSE '9999-12-31' END"
)


def _metadata_json(metadata: tuple[tuple[str, str], ...]) -> str:
    return orjson.dumps(dict(metadata)).decode()


def _first_observed_at(now: datetime, snapshot: ProviderSnapshot) -> datetime:
    """The first local observation never precedes the content's own visibility."""
    return max(now, snapshot.created_at)


def _metadata_from_json(value: object) -> tuple[tuple[str, str], ...]:
    parsed: object = orjson.loads(str(value))
    if not isinstance(parsed, dict):
        raise ValueError("provider snapshot response metadata must be an object")
    typed = cast(dict[object, object], parsed)
    if any(
        not isinstance(key, str) or not isinstance(item, str)
        for key, item in typed.items()
    ):
        raise ValueError(
            "provider snapshot response metadata must contain string pairs"
        )
    return tuple(sorted((str(key), str(item)) for key, item in typed.items()))


def verify_recovery_payloads(
    database: Path,
    payloads: ProviderPayloadReader,
    sources: tuple[str, ...],
    cutoff: datetime,
    *,
    binding: BaselineObservation | None = None,
) -> None:
    """Read the normalized provider objects named by current publications."""
    required = [
        sid for sid in sources if sid.startswith("snapshot:") and ":sha256:" in sid
    ]
    if not required:
        return
    with closing(
        sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    ) as con:
        con.row_factory = sqlite3.Row
        for sid in sorted(required):
            row = con.execute(
                "SELECT * FROM provider_snapshots WHERE snapshot_id=?", (sid,)
            ).fetchone()
            if row is None:
                raise ValueError(f"missing provider snapshot: {sid}")
            snapshot = _snapshot_from_row(dict(row))
            if snapshot.expected_snapshot_id() != sid or snapshot.created_at > cutoff:
                raise ValueError(f"invalid provider snapshot identity or time: {sid}")
            _verify_workstation_observation(snapshot, binding)
            candidates = [snapshot]
            if origin_id := snapshot.margin_requalified_from:
                origin = con.execute(
                    "SELECT * FROM provider_snapshots WHERE snapshot_id=?", (origin_id,)
                ).fetchone()
                if origin is not None:
                    candidates.append(_snapshot_from_row(dict(origin)))
            checkpoints = (
                checkpoint_from_row(dict(record))
                for item in candidates
                for record in con.execute(
                    """SELECT * FROM ingestion_partition_checkpoints
                       WHERE complete_evidence_id=?""",
                    (item.snapshot_id,),
                )
            )
            if sid not in snapshot_completion_times(
                candidates, checkpoints, completed_before=cutoff
            ):
                raise ValueError(f"provider snapshot has no COMPLETE checkpoint: {sid}")
            if attests_empty_ticker_response(snapshot) or (
                snapshot.dataset_id
                in {
                    "income_statement",
                    "balance_sheet",
                    "earnings_forecast",
                    "earnings_express",
                }
                and attests_empty_provider_response(snapshot)
            ):
                continue
            if not snapshot.payload_retained or snapshot.payload_uri is None:
                raise ValueError(f"missing retained provider payload: {sid}")
            payloads.read_payload(
                ProviderPayloadArtifact(
                    dataset_id=snapshot.dataset_id,
                    source=snapshot.source,
                    checksum=snapshot.checksum,
                    row_count=snapshot.row_count,
                    uri=snapshot.payload_uri,
                    schema_fingerprint=snapshot.schema_fingerprint,
                )
            )


def _verify_workstation_observation(
    snapshot: ProviderSnapshot, binding: BaselineObservation | None
) -> None:
    if binding is None:
        return
    identity = (
        snapshot.snapshot_id,
        snapshot.dataset_id,
        snapshot.source,
        snapshot.checksum,
    )
    expected = (binding.snapshot_id, binding.dataset, binding.source, binding.checksum)
    if (
        snapshot.research_withdrawn
        or identity != expected
        or not (
            date.fromisoformat(snapshot.request_start)
            <= binding.first
            <= binding.through
            <= date.fromisoformat(snapshot.request_end)
        )
    ):
        raise ValueError(
            f"invalid workstation observation binding: {binding.snapshot_id}"
        )


class SQLiteProviderSnapshotStore:
    """Append-only provider snapshot store."""

    def __init__(
        self,
        client: SQLiteClient,
        *,
        now: Callable[[], datetime] | None = None,
        initialize: bool = True,
    ) -> None:
        self._client = client
        self._now = now or (lambda: datetime.now(UTC))
        if initialize:
            self._create_tables()

    def _create_tables(self) -> None:
        self._client.execute(
            """
            CREATE TABLE IF NOT EXISTS provider_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                dataset_id TEXT NOT NULL,
                source TEXT NOT NULL,
                request_start TEXT NOT NULL,
                request_end TEXT NOT NULL,
                schema_version TEXT NOT NULL,
                checksum TEXT NOT NULL,
                canonical_namespace TEXT NOT NULL,
                canonical_dataset_id TEXT NOT NULL,
                canonical_partition_keys TEXT NOT NULL,
                request_parameters_hash TEXT NOT NULL,
                response_metadata TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                payload_uri TEXT,
                payload_retained INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                schema_fingerprint TEXT
            )
            """
        )
        if self._column_missing("provider_snapshots", "schema_fingerprint"):
            # Upgraded stores predate the trusted payload schema pin.
            self._client.execute(
                "ALTER TABLE provider_snapshots ADD COLUMN schema_fingerprint TEXT"
            )
        self._client.execute(
            """
            CREATE TABLE IF NOT EXISTS provider_snapshot_observation_events (
                snapshot_id TEXT NOT NULL
                    REFERENCES provider_snapshots(snapshot_id),
                observed_at TEXT NOT NULL,
                PRIMARY KEY (snapshot_id, observed_at)
            )
            """
        )
        self._client.execute(
            """
            CREATE TABLE IF NOT EXISTS provider_snapshot_raw_observations (
                snapshot_id TEXT NOT NULL REFERENCES provider_snapshots(snapshot_id),
                observation_id TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                PRIMARY KEY (snapshot_id, observation_id)
            )
            """
        )
        if not self._column_missing("provider_snapshots", "last_observed_at"):
            self._client.execute(
                """
                INSERT OR IGNORE INTO provider_snapshot_observation_events
                SELECT snapshot_id, last_observed_at FROM provider_snapshots
                WHERE last_observed_at IS NOT NULL
                """
            )
        self._client.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_provider_snapshots_canonical
            ON provider_snapshots(
                canonical_namespace,
                canonical_dataset_id,
                canonical_partition_keys,
                source
            )
            """
        )
        self._client.execute(
            f"""
            CREATE INDEX IF NOT EXISTS idx_provider_snapshots_coverage
            ON provider_snapshots(
                dataset_id, source, {_REQUEST_END_BOUND}, request_start
            )
            """
        )
        # 观察事实单一存储于 provider_snapshot_observation_events（#393 起）；
        # 旧兼容表 provider_snapshot_observations 已按 #445 删除，存量库中的
        # 遗留空壳表沿可丢弃开发数据重建边界处理，不再读写。
        self._client.commit()

    def _column_missing(self, table: str, column: str) -> bool:
        rows = self._client.fetchall(f"PRAGMA table_info({table})")
        return all(row["name"] != column for row in rows)

    def append_snapshot(self, snapshot: ProviderSnapshot) -> None:
        """Append a snapshot, treating a re-observed duplicate as idempotent."""
        existing = self.get_snapshot(snapshot.snapshot_id)
        if existing is not None:
            # A legacy row without the fingerprint pin accepts it on
            # re-ingestion instead of conflicting; both-present stays strict.
            comparable = replace(
                snapshot,
                created_at=existing.created_at,
                observations=existing.observations,
            )
            if existing.schema_fingerprint is None:
                comparable = replace(comparable, schema_fingerprint=None)
            if comparable != existing:
                raise ValueError(
                    f"immutable provider snapshot conflict: {snapshot.snapshot_id}"
                )
            if existing.schema_fingerprint is None and (
                snapshot.schema_fingerprint is not None
            ):
                update = """UPDATE provider_snapshots
                    SET schema_fingerprint = ? WHERE snapshot_id = ?"""
                self._client.execute(
                    update,
                    [snapshot.schema_fingerprint, snapshot.snapshot_id],
                )
                self._client.commit()
            self._append_observations(snapshot, existing)
            self._client.commit()
            return
        if snapshot.snapshot_id != snapshot.expected_snapshot_id():
            raise ValueError(
                "provider snapshot identity does not match required fields"
            )
        try:
            self._client.execute(
                """
                INSERT INTO provider_snapshots (
                    snapshot_id, dataset_id, source, request_start, request_end,
                    schema_version, checksum, canonical_namespace,
                    canonical_dataset_id, canonical_partition_keys,
                    request_parameters_hash, response_metadata,
                    row_count, payload_uri, payload_retained, created_at,
                    schema_fingerprint
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    snapshot.snapshot_id,
                    snapshot.dataset_id,
                    snapshot.source,
                    snapshot.request_start,
                    snapshot.request_end,
                    snapshot.schema_version,
                    snapshot.checksum,
                    snapshot.canonical_asset.namespace,
                    snapshot.canonical_asset.dataset_id,
                    partition_keys_json(snapshot.canonical_asset.partition_keys),
                    snapshot.request_parameters_hash,
                    _metadata_json(snapshot.response_metadata),
                    snapshot.row_count,
                    snapshot.payload_uri,
                    int(snapshot.payload_retained),
                    snapshot.created_at.isoformat(),
                    snapshot.schema_fingerprint,
                ],
            )
            self._append_observations(snapshot)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise

    def _append_observations(
        self, snapshot: ProviderSnapshot, existing: ProviderSnapshot | None = None
    ) -> None:
        if snapshot.margin_requalified_from is not None:
            return
        if existing is not None:
            self._backfill_observation(snapshot.snapshot_id)
            # Later reacquisitions preserve the original time and intervening revisions.
            observed = (
                snapshot.created_at.isoformat()
                if snapshot.created_at > existing.created_at
                else None
            )
        else:
            observed = _first_observed_at(self._now(), snapshot)
        if observed is not None:
            self._client.execute(
                _INSERT_OBSERVATION_EVENT, [snapshot.snapshot_id, observed]
            )
        self._append_raw_observations(snapshot)

    def _append_raw_observations(self, snapshot: ProviderSnapshot) -> None:
        # Acquisition links belong to the append-only observation ledger, never
        # to the immutable normalized content identity or response metadata.
        for identity in source_observation_ids():
            self._client.execute(
                """INSERT OR IGNORE INTO provider_snapshot_raw_observations
                   VALUES (?, ?, ?)""",
                [
                    snapshot.snapshot_id,
                    identity,
                    snapshot.created_at.astimezone(UTC).isoformat(),
                ],
            )

    def get_raw_observation_ids(
        self, snapshot_id: str, *, observed_before: datetime | None = None
    ) -> tuple[str, ...]:
        """Read acquisition links, optionally restricted to a publication cutoff."""
        if observed_before is not None and observed_before.utcoffset() is None:
            raise ValueError("raw observation cutoff must be timezone-aware")
        cutoff = (
            observed_before.astimezone(UTC).isoformat() if observed_before else None
        )
        rows = self._client.fetchall(
            """SELECT observation_id FROM provider_snapshot_raw_observations
               WHERE snapshot_id = ? AND (? IS NULL OR observed_at <= ?)
               ORDER BY observed_at, observation_id""",
            [
                snapshot_id,
                cutoff,
                cutoff,
            ],
        )
        return tuple(str(row["observation_id"]) for row in rows)

    def get_raw_observation_batches(
        self, snapshot_id: str
    ) -> tuple[tuple[str, ...], ...]:
        """Keep separately committed raw acquisitions independent on replay."""
        rows = self._client.fetchall(RAW_OBSERVATION_BATCHES, [snapshot_id])
        return tuple(
            tuple(str(identity) for identity in orjson.loads(str(row["observations"])))
            for row in rows
        )

    def _predecessor_at(self, snapshot: ProviderSnapshot) -> str | None:
        """Fold the same request scope's events without expanding the catalog."""
        partitions = {
            key.removeprefix("source_ticker=")
            for key in snapshot.canonical_asset.partition_keys
            if key.startswith("source_ticker=")
        }
        scope = snapshot.source_ticker_scope
        rows = self._client.fetchall(
            """SELECT p.snapshot_id, p.created_at, e.observed_at
               FROM provider_snapshots p
               JOIN provider_snapshot_observation_events e USING (snapshot_id)
               WHERE p.dataset_id = ? AND p.source = ?
                 AND p.canonical_namespace = ? AND p.canonical_dataset_id = ?
                 AND p.canonical_partition_keys = ?
                 AND p.request_start = ? AND p.request_end = ?
                 AND p.snapshot_id != ?
                 AND COALESCE(json_extract(p.response_metadata, '$.source_ticker'), ?)
                     IS ?""",
            [
                snapshot.dataset_id,
                snapshot.source,
                snapshot.canonical_asset.namespace,
                snapshot.canonical_asset.dataset_id,
                partition_keys_json(snapshot.canonical_asset.partition_keys),
                snapshot.request_start,
                snapshot.request_end,
                snapshot.snapshot_id,
                next(iter(partitions)) if len(partitions) == 1 else None,
                next(iter(scope)) if len(scope) == 1 else None,
            ],
        )
        # Python retains offset-aware and subsecond ordering; SQLite datetime()
        # would truncate the publication boundary and can reorder equal seconds.
        events = (
            (observed_at, str(row["snapshot_id"]))
            for row in rows
            if datetime.fromisoformat(str(row["created_at"])) <= snapshot.created_at
            for observed_at in (datetime.fromisoformat(str(row["observed_at"])),)
            if observed_at <= snapshot.created_at
        )
        latest = max(events, default=None)
        return latest[1] if latest else None

    def get_snapshot(self, snapshot_id: str) -> ProviderSnapshot | None:
        """Return one immutable snapshot by deterministic ID."""
        row = self._client.fetchone(
            "SELECT * FROM provider_snapshots WHERE snapshot_id = ?",
            [snapshot_id],
        )
        return None if row is None else _snapshot_from_row(row, self._client)

    def _backfill_observation(self, snapshot_id: str) -> None:
        """
        Upgraded stores predate the observation ledger; record re-ingestion now.

        The timestamp is the current clock, never a fabricated historical one, and
        the prior content identity stays unknown for legacy rows.
        """
        if self.get_observed_at(snapshot_id) is not None:
            return
        snapshot = self.get_snapshot(snapshot_id)
        observed_at = (
            self._now()
            if snapshot is None
            else _first_observed_at(self._now(), snapshot)
        )
        try:
            self._client.execute(
                _INSERT_OBSERVATION_EVENT,
                [snapshot_id, observed_at.isoformat()],
            )
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise

    def get_predecessor(self, snapshot_id: str) -> str | None:
        """Fold observation events into the prior observed content identity."""
        snapshot = self.get_snapshot(snapshot_id)
        if snapshot is None:
            return None
        return self._predecessor_at(snapshot)

    def get_observed_at(self, snapshot_id: str) -> datetime | None:
        """First observation event; absent for legacy evidence."""
        row = self._client.fetchone(
            """SELECT MIN(observed_at) AS observed_at
               FROM provider_snapshot_observation_events
               WHERE snapshot_id = ?""",
            [snapshot_id],
        )
        return (
            datetime.fromisoformat(str(row["observed_at"]))
            if row and row["observed_at"]
            else None
        )

    def list_snapshots(
        self,
        *,
        dataset_id: str | None = None,
        source: str | None = None,
        canonical_asset: DataAssetRef | None = None,
        covering_date: date | None = None,
        dataset_ids: tuple[str, ...] | None = None,
        scoped_keys: tuple[tuple[str, str], ...] | None = None,
        trade_dates: tuple[str, ...] | None = None,
    ) -> tuple[ProviderSnapshot, ...]:
        """List snapshots filtered by identity and inclusive request date."""
        conditions: list[str] = []
        parameters: list[str] = []
        for condition, value in (
            ("dataset_id = ?", dataset_id),
            ("source = ?", source),
            (
                "dataset_id IN (SELECT value FROM json_each(?))",
                orjson.dumps(dataset_ids).decode() if dataset_ids is not None else None,
            ),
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
        if canonical_asset is not None:
            conditions.append(
                """canonical_namespace = ? AND canonical_dataset_id = ?
                AND canonical_partition_keys = ?"""
            )
            parameters.extend(
                (
                    canonical_asset.namespace,
                    canonical_asset.dataset_id,
                    partition_keys_json(canonical_asset.partition_keys),
                )
            )
        if covering_date is not None:
            day = covering_date.isoformat()
            conditions.extend(
                (
                    f"({_REQUEST_END_BOUND}) >= ?",
                    f"(NOT ({_STANDARD_REQUEST_DATES}) OR request_start <= ?)",
                )
            )
            parameters.extend((day, day))
        if trade_dates is not None:
            conditions.append(
                f"""(NOT ({_STANDARD_REQUEST_DATES}) OR (
                    request_start <= ? AND EXISTS (
                        SELECT 1 FROM json_each(?) AS dates
                        WHERE request_start <= dates.value
                          AND request_end >= dates.value
                    )
                ))"""  # noqa: S608 - SQL date predicate is a constant
            )
            parameters.extend(
                (max(trade_dates, default=""), orjson.dumps(trade_dates).decode())
            )
            if trade_dates:
                conditions.append(f"({_REQUEST_END_BOUND}) >= ?")
                parameters.append(min(trade_dates))

        query = f"""
            SELECT provider_snapshots.*, (
                SELECT json_group_array(events.observed_at)
                FROM provider_snapshot_observation_events AS events
                WHERE events.snapshot_id = provider_snapshots.snapshot_id
            ) AS observed_times
            FROM provider_snapshots
            WHERE {" AND ".join(conditions) or "1"}
            ORDER BY source, snapshot_id
            """  # noqa: S608 - fixed predicates, bound values
        rows = self._client.fetchall(query, parameters)
        snapshots = tuple(_snapshot_from_row(row) for row in rows)
        if covering_date is None:
            return snapshots
        return tuple(
            snapshot
            for snapshot in snapshots
            if date.fromisoformat(snapshot.request_start)
            <= covering_date
            <= date.fromisoformat(snapshot.request_end)
        )

    def read_source_health(
        self,
        keys: tuple[tuple[str, str], ...],
        trade_dates: tuple[str, ...],
        *,
        lifecycle: SQLitePartitionLifecycleStore,
        log_reader: IngestionLogReader | None = None,
    ) -> SourceHealthFacts:
        """Read scoped observations, current revisions and exact receipts together."""
        if not keys or not trade_dates:
            return SourceHealthFacts((), (), ())
        connection = self._client.conn
        owns_transaction = not connection.in_transaction
        if owns_transaction:
            connection.execute("BEGIN")
        try:
            # Normalize ISO variants for snapshot coverage while preserving the
            # lifecycle reader's historical comparisons against the requested strings.
            normalized_days: list[str] = []
            for day in trade_dates:
                try:
                    normalized_days.append(date.fromisoformat(day).isoformat())
                except ValueError:
                    continue
            snapshots = self.list_snapshots(
                scoped_keys=keys, trade_dates=tuple(normalized_days)
            )
            pending = lifecycle.list_incomplete(
                scoped_keys=keys, trade_dates=trade_dates
            )
            completions = lifecycle.list_complete_for_snapshots(
                tuple(item.snapshot_id for item in snapshots)
            )
            logs = (
                ()
                if log_reader is None
                else log_reader.list_for_scope(keys, trade_dates)
            )
            return SourceHealthFacts(snapshots, pending, completions, logs)
        finally:
            if owns_transaction:
                connection.rollback()


def _snapshot_from_row(
    row: dict[str, Any], client: SQLiteClient | None = None
) -> ProviderSnapshot:
    observed_times = (
        orjson.loads(row.get("observed_times", "[]"))
        if client is None
        else [
            event["observed_at"]
            for event in client.fetchall(
                _SELECT_OBSERVATION_EVENTS, [str(row["snapshot_id"])]
            )
        ]
    )
    return ProviderSnapshot(
        snapshot_id=str(row["snapshot_id"]),
        dataset_id=str(row["dataset_id"]),
        source=str(row["source"]),
        request_start=str(row["request_start"]),
        request_end=str(row["request_end"]),
        schema_version=str(row["schema_version"]),
        checksum=str(row["checksum"]),
        canonical_asset=DataAssetRef(
            dataset_id=str(row["canonical_dataset_id"]),
            namespace=str(row["canonical_namespace"]),
            partition_keys=partition_keys_from_json(
                str(row["canonical_partition_keys"])
            ),
        ),
        request_parameters_hash=str(row["request_parameters_hash"]),
        response_metadata=_metadata_from_json(row["response_metadata"]),
        row_count=int(row["row_count"]),
        payload_uri=(
            str(row["payload_uri"]) if row["payload_uri"] is not None else None
        ),
        payload_retained=bool(row["payload_retained"]),
        created_at=datetime.fromisoformat(str(row["created_at"])),
        schema_fingerprint=(
            str(row["schema_fingerprint"])
            if row.get("schema_fingerprint") is not None
            else None
        ),
        observations=tuple(
            sorted(datetime.fromisoformat(moment) for moment in observed_times)
        ),
    )
