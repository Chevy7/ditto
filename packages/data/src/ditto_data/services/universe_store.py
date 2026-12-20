"""
Business control-plane SQLite store for user-defined universes and rebalance schedules.

Lives in ``data/metadata/metadata.sqlite`` (business tables: ``universe``,
``universe_constituent``, ``universe_membership_observations``,
``universe_constituent_prior_metadata``, ``universe_rebalances``).
Replaces the legacy 4-file ``ditto_data.storage.metadata.universe`` package.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import orjson
import polars as pl
from ditto_platform.foundation import (
    DataCache,
    SQLiteClient,
    logger,
    traced,
    utc_iso_now,
)

from ditto_data.helpers.pit.membership import membership_disclosure

__all__ = [
    "RebalanceReader",
    "RebalanceWriter",
    "UniverseReader",
    "UniverseWriter",
]

type _Observation = tuple[str, str]


def _observation(
    known_at: object, source: object, local: _Observation | None
) -> _Observation | None:
    if known_at is None and source is None:
        return local
    if (
        not isinstance(known_at, str)
        or not isinstance(source, str)
        or not source.strip()
    ):
        raise ValueError("membership observation requires both time and source")
    try:
        return date.fromisoformat(known_at).isoformat(), source
    except ValueError:
        timestamp = datetime.fromisoformat(known_at)
        if timestamp.tzinfo is None:
            raise ValueError(
                "membership observation requires an aware timestamp"
            ) from None
        return timestamp.astimezone(UTC).isoformat(), source


def _record_observations(
    record: dict[str, Any],
    start: str,
    end: str | None,
    local: _Observation | None,
) -> tuple[_Observation | None, _Observation | None]:
    entry = _observation(record.get("known_at"), record.get("known_at_source"), local)
    exit_ = _observation(
        record.get("effective_to_known_at"),
        record.get("effective_to_known_at_source"),
        local if end is not None else None,
    )
    if exit_ is not None and end is None:
        raise ValueError("membership exit observation has no effective exit")
    if end == start and (
        entry is None
        or exit_ is None
        or membership_disclosure(entry[0]) > membership_disclosure(exit_[0])
    ):
        raise ValueError(
            "same-day membership requires ordered entry and exit observations"
        )
    return entry, exit_


class UniverseReader:
    """Read interface for user-defined universes and dated membership intervals."""

    def __init__(self, client: SQLiteClient, cache: DataCache[Any]) -> None:
        self._client = client
        self._cache = cache

    def get_universe(self, universe_id: str) -> dict[str, Any] | None:
        """Return a single universe definition dict or ``None``."""
        cache_key = f"universe:{universe_id}"
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        row = self._client.fetchone(
            "SELECT * FROM universes WHERE universe_id = ?",
            [universe_id],
        )
        if row is not None:
            self._cache.set(cache_key, row)
        return row

    def list_universes(self, universe_type: str | None = None) -> pl.DataFrame:
        """List all defined universes optionally filtered by ``universe_type``."""
        sql = "SELECT * FROM universes"
        params: list[Any] = []
        if universe_type:
            sql += " WHERE universe_type = ?"
            params.append(universe_type)
        rows = self._client.fetchall(sql, params)
        return pl.DataFrame(rows) if rows else pl.DataFrame()

    def get_constituent_history(self, universe_id: str) -> list[dict[str, Any]]:
        """Read all membership intervals with observation timestamps."""
        rows = self._client.fetchall(
            """SELECT members.*, evidence.known_at, evidence.known_at_source,
                      evidence.effective_to_known_at,
                      evidence.effective_to_known_at_source,
                      evidence.same_day_history
            FROM universe_constituents AS members
            LEFT JOIN universe_membership_observations AS evidence
                USING (universe_id, instrument_id, effective_from)
            WHERE members.universe_id = ?
            ORDER BY members.instrument_id, members.effective_from""",
            [universe_id],
        )
        history: list[dict[str, Any]] = []
        for row in rows:
            archive = row.pop("same_day_history")
            if archive is not None:
                history.extend(orjson.loads(archive))
            for key in (
                "known_at",
                "known_at_source",
                "effective_to_known_at",
                "effective_to_known_at_source",
            ):
                if row[key] is None:
                    del row[key]
            history.append(row)
        return history

    def get_constituents(
        self,
        universe_id: str,
        asof: str | None = None,
    ) -> pl.DataFrame:
        """Query membership intervals effective at ``asof`` (or currently open)."""
        if asof:
            rows = self._client.fetchall(
                """SELECT m.universe_id, m.instrument_id,
                          m.effective_from, m.effective_to,
                          CASE WHEN prior.effective_to IS NULL THEN m.weight
                              ELSE prior.weight END AS weight,
                          CASE WHEN prior.effective_to IS NULL THEN m.source
                              ELSE prior.source END AS source,
                          CASE WHEN prior.effective_to IS NULL THEN m.source_ticker
                              ELSE prior.source_ticker END AS source_ticker,
                          m.created_at
                FROM universe_constituents AS m
                LEFT JOIN universe_constituent_prior_metadata AS prior
                    ON prior.universe_id = m.universe_id
                    AND prior.instrument_id = m.instrument_id
                    AND prior.membership_from = m.effective_from
                    AND prior.effective_to = (
                        SELECT MIN(revision.effective_to)
                        FROM universe_constituent_prior_metadata AS revision
                        WHERE revision.universe_id = m.universe_id
                            AND revision.instrument_id = m.instrument_id
                            AND revision.membership_from = m.effective_from
                            AND revision.effective_to > ?
                    )
                WHERE m.universe_id = ?
                  AND m.effective_from <= ?
                  AND (m.effective_to IS NULL OR m.effective_to > ?)
                ORDER BY m.instrument_id""",
                [asof, universe_id, asof, asof],
            )
        else:
            rows = self._client.fetchall(
                """SELECT * FROM universe_constituents
                WHERE universe_id = ? AND effective_to IS NULL
                ORDER BY instrument_id""",
                [universe_id],
            )
        return pl.DataFrame(rows, infer_schema_length=None) if rows else pl.DataFrame()

    def get_constituent_instrument_ids(
        self,
        universe_id: str,
        asof: str | None = None,
    ) -> list[int]:
        """Return constituent instrument IDs effective at ``asof``."""
        df = self.get_constituents(universe_id, asof)
        return df["instrument_id"].to_list() if not df.is_empty() else []


class UniverseWriter:
    """Write interface for user-defined universes with full interval auditing."""

    def __init__(self, client: SQLiteClient, cache: DataCache[Any]) -> None:
        self._client = client
        self._cache = cache

    @traced("data.universe_create")
    def create_universe(
        self,
        universe_id: str,
        name: str,
        description: str | None = None,
        universe_type: str = "custom",
        source_ref: str | None = None,
    ) -> None:
        """Create a new user-defined universe."""
        self._client.execute(
            """INSERT INTO universes
            (universe_id, name, description, universe_type, source_ref, created_at)
            VALUES (?, ?, ?, ?, ?, ?)""",
            [universe_id, name, description, universe_type, source_ref, utc_iso_now()],
        )
        self._client.commit()
        self._cache.invalidate_pattern("universe:*")

    @traced("data.universe_update_metadata")
    def update_metadata(
        self,
        universe_id: str,
        name: str,
        description: str | None = None,
    ) -> bool:
        """Update universe display name and description."""
        cursor = self._client.execute(
            """UPDATE universes
            SET name = ?, description = ?, updated_at = ?
            WHERE universe_id = ?""",
            [name, description, utc_iso_now(), universe_id],
        )
        self._client.commit()
        self._cache.invalidate_pattern("universe:*")
        return cursor.rowcount > 0

    @traced("data.universe_delete")
    def delete_universe(self, universe_id: str) -> None:
        """Delete a universe and all of its membership rows."""
        self._client.execute(
            "DELETE FROM universe_constituents WHERE universe_id = ?",
            [universe_id],
        )
        self._client.execute(
            "DELETE FROM universes WHERE universe_id = ?",
            [universe_id],
        )
        self._client.commit()
        self._cache.invalidate_pattern("universe:*")
        self._cache.invalidate_pattern("universe:constituents:*")

    @traced("data.universe_rebuild")
    def rebuild_universe(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
        *,
        name: str,
        description: str | None = None,
        universe_type: str = "custom",
        source_ref: str | None = None,
    ) -> None:
        """Atomically replace a universe definition and all of its intervals."""
        try:
            self._client.execute(
                "DELETE FROM universe_constituents WHERE universe_id = ?",
                [universe_id],
            )
            self._client.execute(
                "DELETE FROM universes WHERE universe_id = ?",
                [universe_id],
            )
            self._client.execute(
                """INSERT INTO universes
                (universe_id, name, description, universe_type, source_ref, created_at)
                VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    universe_id,
                    name,
                    description,
                    universe_type,
                    source_ref,
                    utc_iso_now(),
                ],
            )
            if records:
                self._insert_constituents(universe_id, records, local=None)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise
        self._cache.invalidate_pattern("universe:*")
        self._cache.invalidate_pattern("universe:constituents:*")

    @traced("data.universe_add_constituents")
    def add_constituents(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
    ) -> int:
        """Batch-add constituents to an existing universe."""
        if not records:
            return 0
        self._client.execute("BEGIN IMMEDIATE")
        try:
            kind = self._client.fetchval(
                "SELECT universe_type FROM universes WHERE universe_id = ?",
                [universe_id],
            )
            local = (
                (datetime.now(UTC).isoformat(), "local:universe")
                if kind in ("custom", "index", "sector")
                else None
            )
            self._insert_constituents(universe_id, records, local=local)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise
        self._cache.invalidate_pattern("universe:constituents:*")
        return len(records)

    @traced("data.universe_remove_constituent")
    def remove_constituent(
        self,
        universe_id: str,
        instrument_id: int,
        effective_date: str,
        *,
        known_at: str | None = None,
        known_at_source: str | None = None,
    ) -> None:
        """Close open intervals and preserve exit observation time."""
        effective_date = date.fromisoformat(effective_date).isoformat()
        self._client.execute("BEGIN IMMEDIATE")
        try:
            observed = _observation(known_at, known_at_source, None) or (
                datetime.now(UTC).isoformat(),
                "local:universe",
            )
            rows = self._open_constituents(universe_id, instrument_id)
            for row in rows:
                if row["effective_from"] > effective_date:
                    raise ValueError("membership exit predates entry")
                self._close_constituent(universe_id, row, effective_date, observed)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise
        self._cache.invalidate_pattern("universe:constituents:*")

    @traced("data.universe_replace_constituents")
    def replace_constituents(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
        effective_date: str,
        *,
        observation_source: str = "local:universe",
    ) -> int:
        """Apply a dated roster and retain prior metadata and observation timestamps."""
        if not records:
            return 0
        if not observation_source.strip():
            raise ValueError("membership observation source is required")
        effective_date = date.fromisoformat(effective_date).isoformat()
        requested = {record["instrument_id"]: record for record in records}
        if len(requested) != len(records):
            raise ValueError("duplicate member in universe replacement")
        self._client.execute("BEGIN IMMEDIATE")
        try:
            newest = self._client.fetchval(
                """SELECT MAX(MAX(members.effective_from,
                                  COALESCE(members.effective_to, ''),
                                  COALESCE(evidence.roster_asof, '')))
                FROM universe_constituents AS members
                LEFT JOIN universe_membership_observations AS evidence
                    USING (universe_id, instrument_id, effective_from)
                WHERE members.universe_id = ?""",
                [universe_id],
            )
            if isinstance(newest, str) and effective_date < newest:
                raise ValueError("universe roster update predates recorded membership")
            observed = datetime.now(UTC).isoformat(), observation_source
            open_rows = self._open_constituents(universe_id)
            current = {row["instrument_id"]: row for row in open_rows}
            if len(current) != len(open_rows):
                raise ValueError("overlapping open membership intervals")
            for instrument_id in current.keys() - requested.keys():
                self._close_constituent(
                    universe_id, current[instrument_id], effective_date, observed
                )
            changes: list[dict[str, Any]] = []
            for instrument_id in requested.keys() - current.keys():
                record = requested[instrument_id]
                start = str(record.get("effective_from", effective_date))
                if start != effective_date:
                    raise ValueError(
                        "new roster member requires the roster effective date"
                    )
                changes.append({**record, "effective_from": start})
            self._insert_constituents(universe_id, changes, local=observed)
            self._refresh_retained(universe_id, effective_date, current, requested)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise
        self._cache.invalidate_pattern("universe:constituents:*")
        return len(records)

    def _refresh_retained(
        self,
        universe_id: str,
        effective_date: str,
        current: dict[int, dict[str, Any]],
        requested: dict[int, dict[str, Any]],
    ) -> None:
        retained: list[list[Any] | tuple[Any, ...]] = []
        previous: list[list[Any] | tuple[Any, ...]] = []
        for instrument_id in current.keys() & requested.keys():
            prior, record = current[instrument_id], requested[instrument_id]
            start = prior["effective_from"]
            key = universe_id, instrument_id, start
            fields = ("weight", "source", "source_ticker")
            old = tuple(prior[field] for field in fields)
            new = tuple(record.get(field, prior[field]) for field in fields)
            retained.append((*new, *key))
            if new != old and start < effective_date:
                previous.append((*key, effective_date, *old))
        if not retained:
            return
        if previous:
            self._client.executemany(
                """INSERT INTO universe_constituent_prior_metadata (
                    universe_id, instrument_id, membership_from, effective_to,
                    weight, source, source_ticker
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (universe_id, instrument_id, membership_from, effective_to)
                    DO NOTHING""",
                previous,
            )
        self._client.executemany(
            """UPDATE universe_constituents
            SET weight = ?, source = ?, source_ticker = ?
            WHERE universe_id = ? AND instrument_id = ? AND effective_from = ?""",
            retained,
        )
        self._client.executemany(
            """INSERT INTO universe_membership_observations (
                universe_id, instrument_id, effective_from, roster_asof
            ) VALUES (?, ?, ?, ?)
            ON CONFLICT (universe_id, instrument_id, effective_from) DO UPDATE
                SET roster_asof = excluded.roster_asof""",
            [(*row[3:], effective_date) for row in retained],
        )

    def _insert_constituents(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
        *,
        local: _Observation | None,
    ) -> None:
        if not records:
            return
        rows: list[list[Any] | tuple[Any, ...]] = []
        evidence: list[list[Any] | tuple[Any, ...]] = []
        histories = self._observed_membership_history(universe_id, records, local)
        new_keys: set[tuple[int, str]] = set()
        for record in records:
            start = date.fromisoformat(str(record["effective_from"])).isoformat()
            raw_end = record.get("effective_to")
            end = (
                date.fromisoformat(str(raw_end)).isoformat()
                if raw_end is not None
                else None
            )
            if end is not None and end < start:
                raise ValueError("membership exit predates entry")
            instrument_id = int(record["instrument_id"])
            key = universe_id, instrument_id, start
            entry, exit_ = _record_observations(record, start, end, local)
            if (instrument_id, start) in new_keys:
                raise ValueError("duplicate membership entry in batch")
            new_keys.add((instrument_id, start))
            history = histories.setdefault(instrument_id, [])
            if any(
                old["effective_from"] < (end or "9999-12-31")
                and start < (old["effective_to"] or "9999-12-31")
                for old in history
            ):
                raise ValueError("overlapping effective membership intervals")
            prior = next(
                (old for old in history if old["effective_from"] == start), None
            )
            history.append({"effective_from": start, "effective_to": end})
            values = (
                end,
                record.get("weight", 1.0),
                record.get("source"),
                record.get("source_ticker"),
            )
            if prior is not None:
                self._reenter_same_day(key, prior, values, entry, exit_)
                continue
            rows.append((*key, *values))
            if entry is not None or exit_ is not None:
                evidence.append(
                    (*key, *(entry or (None, None)), *(exit_ or (None, None)))
                )
        if rows:
            now_iso = utc_iso_now()
            self._client.executemany(
                """INSERT INTO universe_constituents (
                    universe_id, instrument_id, effective_from, effective_to,
                    weight, source, source_ticker, ticker, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(*r, r[6], now_iso) for r in rows],
            )
        if evidence:
            self._client.executemany(
                """INSERT INTO universe_membership_observations (
                    universe_id, instrument_id, effective_from, known_at,
                    known_at_source, effective_to_known_at, effective_to_known_at_source
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                evidence,
            )

    def _observed_membership_history(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
        local: _Observation | None,
    ) -> dict[int, list[dict[str, Any]]]:
        histories: dict[int, list[dict[str, Any]]] = {}
        if local is None and all(record.get("known_at") is None for record in records):
            return histories
        for row in self._client.fetchall(
            """SELECT members.*, evidence.known_at, evidence.known_at_source,
                      evidence.effective_to_known_at,
                      evidence.effective_to_known_at_source
            FROM universe_constituents AS members
            LEFT JOIN universe_membership_observations AS evidence
                USING (universe_id, instrument_id, effective_from)
            WHERE members.universe_id = ? AND members.instrument_id IN (
                SELECT value FROM json_each(?)
            )""",
            (
                universe_id,
                orjson.dumps([int(row["instrument_id"]) for row in records]).decode(),
            ),
        ):
            histories.setdefault(row["instrument_id"], []).append(row)
        return histories

    def _reenter_same_day(
        self,
        key: tuple[str, int, str],
        prior: dict[str, Any],
        values: tuple[Any, ...],
        entry: _Observation | None,
        exit_: _Observation | None,
    ) -> None:
        if (
            prior["effective_to"] != key[2]
            or prior["known_at"] is None
            or prior["effective_to_known_at"] is None
            or entry is None
            or membership_disclosure(entry[0])
            < membership_disclosure(prior["effective_to_known_at"])
        ):
            raise ValueError(
                "same-day membership re-entry lacks a disjoint observed exit"
            )
        self._client.execute(
            """UPDATE universe_membership_observations SET
                   same_day_history = json_insert(same_day_history, '$[#]', json(?)),
                   known_at = ?, known_at_source = ?,
                   effective_to_known_at = ?, effective_to_known_at_source = ?
            WHERE universe_id = ? AND instrument_id = ? AND effective_from = ?""",
            (orjson.dumps(prior).decode(), *entry, *(exit_ or (None, None)), *key),
        )
        self._client.execute(
            """DELETE FROM universe_constituent_prior_metadata
            WHERE universe_id = ? AND instrument_id = ? AND membership_from = ?""",
            key,
        )
        self._client.execute(
            """UPDATE universe_constituents SET
                   effective_to = ?, weight = ?, source = ?, source_ticker = ?,
                   created_at = CURRENT_TIMESTAMP
            WHERE universe_id = ? AND instrument_id = ? AND effective_from = ?""",
            (*values, *key),
        )

    def _open_constituents(
        self, universe_id: str, instrument_id: int | None = None
    ) -> list[dict[str, Any]]:
        return self._client.fetchall(
            """SELECT members.instrument_id, members.effective_from, members.weight,
                      members.source, members.source_ticker, evidence.known_at
            FROM universe_constituents AS members
            LEFT JOIN universe_membership_observations AS evidence
                USING (universe_id, instrument_id, effective_from)
            WHERE members.universe_id = ? AND members.effective_to IS NULL
                AND (? IS NULL OR members.instrument_id = ?)""",
            [universe_id, instrument_id, instrument_id],
        )

    def _close_constituent(
        self,
        universe_id: str,
        row: dict[str, Any],
        effective_date: str,
        observed: _Observation,
    ) -> None:
        entry = row["known_at"]
        if (
            row["effective_from"] == effective_date
            and entry is not None
            and membership_disclosure(observed[0]) < membership_disclosure(entry)
        ):
            raise ValueError("same-day membership exit observation predates entry")
        key = universe_id, row["instrument_id"], row["effective_from"]
        self._client.execute(
            """UPDATE universe_constituents SET effective_to = ?
            WHERE universe_id = ? AND instrument_id = ? AND effective_from = ?""",
            (effective_date, *key),
        )
        self._client.execute(
            """INSERT INTO universe_membership_observations (
                universe_id, instrument_id, effective_from,
                effective_to_known_at, effective_to_known_at_source
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (universe_id, instrument_id, effective_from) DO UPDATE SET
                effective_to_known_at = excluded.effective_to_known_at,
                effective_to_known_at_source = excluded.effective_to_known_at_source""",
            (*key, *observed),
        )


class RebalanceReader:
    """Read interface for user-defined universe rebalance schedules."""

    def __init__(self, client: SQLiteClient, cache: DataCache[Any]) -> None:
        self._client = client
        self._cache = cache

    def get_next_rebalance(
        self,
        universe_id: str,
        after_date: str,
    ) -> dict[str, Any] | None:
        """Return next scheduled rebalance after ``after_date``."""
        row = self._client.fetchone(
            """SELECT * FROM universe_rebalances
            WHERE universe_id = ? AND rebalance_date > ?
            ORDER BY rebalance_date ASC LIMIT 1""",
            [universe_id, after_date],
        )
        return dict(row) if row else None

    def list_rebalances(self, universe_id: str) -> list[dict[str, Any]]:
        """List all scheduled rebalances for ``universe_id`` newest-first."""
        rows = self._client.fetchall(
            """SELECT * FROM universe_rebalances
            WHERE universe_id = ?
            ORDER BY rebalance_date DESC""",
            [universe_id],
        )
        return [dict(r) for r in rows]


class RebalanceWriter:
    """Write interface for user-defined universe rebalance schedules."""

    def __init__(self, client: SQLiteClient, cache: DataCache[Any]) -> None:
        self._client = client
        self._cache = cache

    @traced("data.universe.record_rebalance")
    def record_rebalance(
        self,
        universe_id: str,
        rebalance_date: str,
        description: str | None = None,
    ) -> None:
        """Record a rebalance date for ``universe_id``."""
        logger.info(
            "Recording rebalance schedule",
            event="rebalance_record_start",
            universe_id=universe_id,
            rebalance_date=rebalance_date,
        )
        self._client.execute(
            """INSERT INTO universe_rebalances
            (universe_id, rebalance_date, description)
            VALUES (?, ?, ?)""",
            [universe_id, rebalance_date, description],
        )
        self._client.commit()
        self._cache.invalidate_pattern("universe:rebalance:*")
