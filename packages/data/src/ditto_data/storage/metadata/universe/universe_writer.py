"""UniverseWriter - 证券域写入接口."""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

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
            observed = datetime.now(UTC).isoformat(), observation_source
            open_rows = self._open_constituents(universe_id)
            current = {row["instrument_id"]: row for row in open_rows}
            if len(current) != len(open_rows):
                raise ValueError("overlapping open membership intervals")
            for instrument_id in current.keys() - requested.keys():
                row = current[instrument_id]
                # Pending members can be cancelled before their effective entry.
                end = max(effective_date, row["effective_from"])
                self._close_constituent(universe_id, row, end, observed)
            additions = [
                {"effective_from": effective_date, **record}
                for instrument_id, record in requested.items()
                if instrument_id not in current
            ]
            if additions:
                self._insert_constituents(universe_id, additions, local=observed)
            self._client.commit()
        except Exception:
            self._client.rollback()
            raise
        self._cache.invalidate_pattern("universe:constituents:*")
        return len(records)

    def _insert_constituents(
        self,
        universe_id: str,
        records: list[dict[str, Any]],
        *,
        local: _Observation | None,
    ) -> None:
        rows: list[list[Any] | tuple[Any, ...]] = []
        evidence: list[list[Any] | tuple[Any, ...]] = []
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
            key = universe_id, record["instrument_id"], start
            rows.append(
                (
                    *key,
                    end,
                    record.get("weight", 1.0),
                    record.get("source"),
                    record.get("source_ticker"),
                )
            )
            entry = _observation(
                record.get("known_at"), record.get("known_at_source"), local
            )
            exit_ = _observation(
                record.get("effective_to_known_at"),
                record.get("effective_to_known_at_source"),
                local if end is not None else None,
            )
            if exit_ is not None and end is None:
                raise ValueError("membership exit observation has no effective exit")
            if entry is not None or exit_ is not None:
                evidence.append(
                    (*key, *(entry or (None, None)), *(exit_ or (None, None)))
                )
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

    def _open_constituents(
        self, universe_id: str, instrument_id: int | None = None
    ) -> list[dict[str, Any]]:
        return self._client.fetchall(
            """SELECT instrument_id, effective_from FROM universe_constituent
            WHERE universe_id = ? AND effective_to IS NULL
                AND (? IS NULL OR instrument_id = ?)""",
            [universe_id, instrument_id, instrument_id],
        )

    def _close_constituent(
        self,
        universe_id: str,
        row: dict[str, Any],
        effective_date: str,
        observed: _Observation,
    ) -> None:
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
