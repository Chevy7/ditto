"""
Industry writer for CQRS pattern.

Provides write access to industry master data with cache invalidation.
Following design document at docs/plans/2026-02-09-data-metadata-cqrs-design.md
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ditto_platform.foundation import DataCache, SQLiteClient, traced

from ditto_data.models.metadata import IndustryBasic


class IndustryWriter:
    """
    申万行业主数据写入器.

    提供行业主数据的写入访问，写操作后自动失效相关缓存。

    Attributes:
        _client: SQLite 客户端，用于数据库访问.
        _cache: 缓存管理器，用于缓存失效.

    """

    def __init__(self, client: SQLiteClient, cache: DataCache[Any]) -> None:
        """
        初始化 IndustryWriter.

        Args:
            client: SQLite 客户端实例.
            cache: 缓存管理器实例.

        """
        self._client = client
        self._cache = cache

    @traced("data.industry.register")
    def register(self, industry: IndustryBasic) -> None:
        """Register or update one industry."""
        self.register_many((industry,))

    @traced("data.industry.register_many")
    def register_many(self, industries: Sequence[IndustryBasic]) -> None:
        """Update a classification snapshot in one SQLite transaction."""
        if not industries:
            return
        with self._client.conn:
            self._client.executemany(
                """INSERT OR REPLACE INTO industry_basic
                (industry_id, industry_name, industry_level,
                 parent_id, is_active, source)
                VALUES (?, ?, ?, ?, ?, ?)""",
                [
                    (
                        industry.industry_id,
                        industry.industry_name,
                        industry.industry_level,
                        industry.parent_id,
                        int(industry.is_active),
                        industry.source,
                    )
                    for industry in industries
                ],
            )
        self._cache.invalidate_pattern("industry:*")
