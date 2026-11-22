"""UniverseWriter - 证券域写入接口."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import orjson
from ditto_platform.foundation import DataCache, SQLiteClient, logger, traced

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


def _observation_cutoff(value: str) -> datetime:
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return datetime.fromisoformat(value)
    return datetime.combine(
        day + timedelta(days=1), time.min, ZoneInfo("Asia/Shanghai")
    )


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
        or _observation_cutoff(entry[0]) > _observation_cutoff(exit_[0])
    ):
        raise ValueError(
            "same-day membership requires ordered entry and exit observations"
        )
    return entry, exit_


class UniverseWriter:
    """
    证券域写入接口。

    提供：
    - create_universe() - 创建新的证券域
    - rebuild_universe() - 单事务整池替换（删除旧定义与区间后重建）
    - add_constituents() - 批量添加成分股
    - remove_constituent() - 移除成分股（设置 effective_to）

    所有写操作完成后自动失效相关缓存。

    Attributes:
        _client: SQLite 客户端，用于数据库访问
        _cache: 缓存管理器，用于缓存失效

    """

    def __init__(self, client: SQLiteClient, cache: DataCache[Any]) -> None:
        """
        初始化 UniverseWriter。

        Args:
            client: SQLite 客户端实例
            cache: 缓存管理器实例

        """
        self._client = client
        self._cache = cache
        logger.debug(
            "UniverseWriter initialized",
            event="universe_writer_init_complete",
        )

    @traced("data.universe_create")
    def create_universe(
        self,
        universe_id: str,
        name: str,
        description: str | None = None,
        universe_type: str = "custom",
        source_ref: str | None = None,
    ) -> None:
        """
        创建新的证券域。

        Args:
            universe_id: 证券域唯一标识符
            name: 证券域显示名称
            description: 可选描述
            universe_type: 证券域类型（custom、index、sector 等）
            source_ref: 可选的外部引用（如指数代码）

        Raises:
            sqlite3.IntegrityError: 如果 universe_id 已存在

        """
        logger.info(
            "Creating universe",
            event="universe_create_start",
            universe_id=universe_id,
            name=name,
            universe_type=universe_type,
            source_ref=source_ref,
        )

        self._client.execute(
            """INSERT INTO universe
            (universe_id, name, description, universe_type, source_ref)
            VALUES (?, ?, ?, ?, ?)""",
            [universe_id, name, description, universe_type, source_ref],
        )
        self._client.commit()

        # 失效缓存
        self._cache.invalidate_pattern("universe:*")

        logger.info(
            "Universe created successfully",
            event="universe_create_complete",
            universe_id=universe_id,
        )

    @traced("data.universe_update_metadata")
    def update_metadata(
        self,
        universe_id: str,
        name: str,
        description: str | None = None,
    ) -> bool:
        """
        更新证券域元数据（name, description）。

        Args:
            universe_id: 证券域唯一标识符
            name: 新名称
            description: 新描述

        Returns:
            是否成功更新（rowcount > 0）

        """
        logger.info(
            "Updating universe metadata",
            event="universe_update_metadata_start",
            universe_id=universe_id,
            name=name,
        )

        cursor = self._client.execute(
            "UPDATE universe SET name = ?, description = ? WHERE universe_id = ?",
            [name, description, universe_id],
        )
        self._client.commit()

        updated = cursor.rowcount > 0

        # 失效缓存
        self._cache.invalidate_pattern("universe:*")

        logger.info(
            "Universe metadata updated",
            event="universe_update_metadata_complete",
            universe_id=universe_id,
            updated=updated,
        )

        return updated

    @traced("data.universe_delete")
    def delete_universe(self, universe_id: str) -> None:
        """
        删除证券域及其所有成分股.

        Args:
            universe_id: 证券域唯一标识符

        """
        logger.info(
            "Deleting universe",
            event="universe_delete_start",
            universe_id=universe_id,
        )

        self._client.execute(
            "DELETE FROM universe_constituent WHERE universe_id = ?",
            [universe_id],
        )
        self._client.execute(
            "DELETE FROM universe WHERE universe_id = ?",
            [universe_id],
        )
        self._client.commit()

        # 失效缓存
        self._cache.invalidate_pattern("universe:*")
        self._cache.invalidate_pattern("universe:constituents:*")

        logger.info(
            "Universe deleted successfully",
            event="universe_delete_complete",
            universe_id=universe_id,
        )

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
        """
        单事务整池替换：删除旧定义与全部区间后按新定义重建.

        删除、重建定义与批量插入成分在同一事务内提交；任一步失败即
        整体回滚，标的池要么保持替换前原状、要么完整替换，绝不留下
        0 成员的半成品。

        Args:
            universe_id: 证券域标识符.
            records: 新成分记录列表，每条应包含：
                - instrument_id: 证券 ID（必需）
                - effective_from: 生效起始日期（必需）
                - effective_to: 生效结束日期（可选）
                - weight: 权重（可选，默认 1.0）
                - source: 数据源（可选）
                - source_ticker: 源代码（可选）
            name: 新证券域显示名称.
            description: 可选描述.
            universe_type: 证券域类型（custom、index、sector 等）.
            source_ref: 可选的外部引用.

        """
        logger.info(
            "Rebuilding universe atomically",
            event="universe_rebuild_start",
            universe_id=universe_id,
            record_count=len(records),
        )
        try:
            self._client.execute(
                "DELETE FROM universe_constituent WHERE universe_id = ?",
                [universe_id],
            )
            self._client.execute(
                "DELETE FROM universe WHERE universe_id = ?",
                [universe_id],
            )
            self._client.execute(
                """INSERT INTO universe
                (universe_id, name, description, universe_type, source_ref)
                VALUES (?, ?, ?, ?, ?)""",
                [universe_id, name, description, universe_type, source_ref],
            )
            if records:
                self._insert_constituents(universe_id, records, local=None)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise

        # 失效缓存
        self._cache.invalidate_pattern("universe:*")
        self._cache.invalidate_pattern("universe:constituents:*")

        logger.info(
            "Universe rebuilt atomically",
            event="universe_rebuild_complete",
            universe_id=universe_id,
            count=len(records),
        )

    @traced("data.universe_add_constituents")
    def add_constituents(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
    ) -> int:
        """
        批量添加成分股到证券域。

        Args:
            universe_id: 证券域标识符
            records: 成分股记录列表，每条记录应包含：
                - instrument_id: 证券 ID（必需）
                - effective_from: 生效起始日期（必需）
                - effective_to: 生效结束日期（可选）
                - weight: 权重（可选，默认 1.0）
                - source: 数据源（可选）
                - source_ticker: 源代码（可选）

        Returns:
            添加的记录数量

        """
        if not records:
            return 0

        logger.info(
            "Adding constituents to universe",
            event="universe_add_constituents_start",
            universe_id=universe_id,
            record_count=len(records),
        )

        self._client.execute("BEGIN IMMEDIATE")
        try:
            kind = self._client.fetchval(
                "SELECT universe_type FROM universe WHERE universe_id = ?",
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

        # 失效缓存
        self._cache.invalidate_pattern("universe:constituents:*")

        logger.info(
            "Constituents added successfully",
            event="universe_add_constituents_complete",
            universe_id=universe_id,
            count=len(records),
        )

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
        """Close open intervals and preserve when that exit became knowable."""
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
        """Apply a dated roster and retain the original observation of every change."""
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
                FROM universe_constituent AS members
                LEFT JOIN universe_membership_observation AS evidence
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
            """UPDATE universe_constituent
            SET weight = ?, source = ?, source_ticker = ?
            WHERE universe_id = ? AND instrument_id = ? AND effective_from = ?""",
            retained,
        )
        self._client.executemany(
            """INSERT INTO universe_membership_observation (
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
            self._client.executemany(
                """INSERT INTO universe_constituent (
                    universe_id, instrument_id, effective_from, effective_to,
                    weight, source, source_ticker
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )
        if evidence:
            self._client.executemany(
                """INSERT INTO universe_membership_observation (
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
            FROM universe_constituent AS members
            LEFT JOIN universe_membership_observation AS evidence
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
            or _observation_cutoff(entry[0])
            < _observation_cutoff(prior["effective_to_known_at"])
        ):
            raise ValueError(
                "same-day membership re-entry lacks a disjoint observed exit"
            )
        self._client.execute(
            """UPDATE universe_membership_observation SET
                   same_day_history = json_insert(same_day_history, '$[#]', json(?)),
                   known_at = ?, known_at_source = ?,
                   effective_to_known_at = ?, effective_to_known_at_source = ?
            WHERE universe_id = ? AND instrument_id = ? AND effective_from = ?""",
            (orjson.dumps(prior).decode(), *entry, *(exit_ or (None, None)), *key),
        )
        # A same-day closed spell has no valid dates for its metadata spans.
        self._client.execute(
            """DELETE FROM universe_constituent_prior_metadata
            WHERE universe_id = ? AND instrument_id = ? AND membership_from = ?""",
            key,
        )
        self._client.execute(
            """UPDATE universe_constituent SET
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
            FROM universe_constituent AS members
            LEFT JOIN universe_membership_observation AS evidence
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
            and _observation_cutoff(observed[0]) < _observation_cutoff(entry)
        ):
            raise ValueError("same-day membership exit observation predates entry")
        key = universe_id, row["instrument_id"], row["effective_from"]
        self._client.execute(
            """UPDATE universe_constituent SET effective_to = ?
            WHERE universe_id = ? AND instrument_id = ? AND effective_from = ?""",
            (effective_date, *key),
        )
        self._client.execute(
            """INSERT INTO universe_membership_observation (
                universe_id, instrument_id, effective_from,
                effective_to_known_at, effective_to_known_at_source
            ) VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (universe_id, instrument_id, effective_from) DO UPDATE SET
                effective_to_known_at = excluded.effective_to_known_at,
                effective_to_known_at_source = excluded.effective_to_known_at_source""",
            (*key, *observed),
        )
