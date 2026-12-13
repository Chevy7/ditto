"""
StrategyCatalogService -- 策略 Spec CRUD 与轻量 active pointer 读取.

Protocol 方法名与 contracts.py 对齐：get_spec / list_specs / list_versions /
get_active_published / get_version_state。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from ditto_strategy.models import (
    StrategyActivePointerRecord,
    StrategyActiveSnapshot,
    StrategyCatalogState,
    StrategyMutationReceipt,
    StrategySpecRecord,
)

__all__ = [
    "StrategyCatalogService",
    "StrategySpecReaderProtocol",
    "StrategySpecWriterProtocol",
]


@runtime_checkable
class StrategySpecReaderProtocol(Protocol):
    """策略 Spec 读取协议 — 方法名与 contracts.StrategyCatalogReader 对齐."""

    def get_spec(
        self, strategy_id: str, version: int | None = None
    ) -> StrategySpecRecord | None:
        """获取策略 Spec，version=None 返回最新版本."""
        ...

    def list_specs(self) -> list[StrategySpecRecord]:
        """列出所有策略 Spec（最新版本）."""
        ...

    def list_versions(self, strategy_id: str) -> list[StrategySpecRecord]:
        """列出策略的所有版本."""
        ...

    def get_version_state(self, strategy_id: str, version: int) -> str | None:
        """返回轻量状态（draft/published/archived）."""
        ...

    def get_active_pointer(
        self, strategy_id: str
    ) -> StrategyActivePointerRecord | None:
        """返回当前 active 版本指针."""
        ...

    def get_active_snapshot(self, strategy_id: str) -> StrategyActiveSnapshot | None:
        """在单次原子查询中同时返回 active pointer 与对应 Spec payload."""
        ...

    def get_mutation_receipt(self, event_id: str) -> StrategyMutationReceipt | None:
        """按幂等事件 ID 读取持久化收据."""
        ...


@runtime_checkable
class StrategySpecWriterProtocol(Protocol):
    """策略 Spec 写入协议（append-only immutable payload + 轻量状态）."""

    def save(
        self,
        record: StrategySpecRecord,
        *,
        state: StrategyCatalogState = "draft",
        receipt: StrategyMutationReceipt | None = None,
    ) -> None:
        """保存策略 Spec 记录."""
        ...

    def activate_version(
        self,
        strategy_id: str,
        version: int,
        *,
        updated_at: str = "",
    ) -> StrategyActivePointerRecord:
        """将指定版本标记为 published 并更新 active 指针."""
        ...


class StrategyCatalogService:
    """策略目录服务 -- Spec CRUD + 轻量状态与 active pointer 读取."""

    def __init__(
        self,
        reader: StrategySpecReaderProtocol,
        writer: StrategySpecWriterProtocol,
    ) -> None:
        self._reader = reader
        self._writer = writer

    def save_spec(
        self,
        record: StrategySpecRecord,
        *,
        state: StrategyCatalogState = "draft",
        receipt: StrategyMutationReceipt | None = None,
    ) -> None:
        """保存策略 Spec."""
        self._writer.save(record, state=state, receipt=receipt)

    def activate_version(
        self,
        strategy_id: str,
        version: int,
        *,
        updated_at: str = "",
    ) -> StrategyActivePointerRecord:
        """将版本激活为当前 published/active 版本（幂等）."""
        return self._writer.activate_version(
            strategy_id,
            version,
            updated_at=updated_at,
        )

    def get_spec(
        self, strategy_id: str, version: int | None = None
    ) -> StrategySpecRecord | None:
        """获取策略 Spec，version=None 返回最新版本."""
        return self._reader.get_spec(strategy_id, version)

    def list_specs(self) -> list[StrategySpecRecord]:
        """列出所有策略 Spec（最新版本）."""
        return self._reader.list_specs()

    def list_versions(self, strategy_id: str) -> list[StrategySpecRecord]:
        """列出策略的所有版本."""
        return self._reader.list_versions(strategy_id)

    def get_active_pointer(
        self, strategy_id: str
    ) -> StrategyActivePointerRecord | None:
        """返回 active pointer（无则返回 None）."""
        return self._reader.get_active_pointer(strategy_id)

    def get_active_snapshot(self, strategy_id: str) -> StrategyActiveSnapshot | None:
        """原子读取 active pointer 与对应的 published spec payload."""
        return self._reader.get_active_snapshot(strategy_id)

    def get_active_published(self, strategy_id: str) -> StrategySpecRecord | None:
        """返回 active pointer 指向的 published spec payload，无则返回 None."""
        snapshot = self._reader.get_active_snapshot(strategy_id)
        return None if snapshot is None else snapshot.record

    def get_version_state(self, strategy_id: str, version: int) -> str | None:
        """返回版本状态字符串（draft/published/archived）."""
        return self._reader.get_version_state(strategy_id, version)

    def get_mutation_receipt(self, event_id: str) -> StrategyMutationReceipt | None:
        """按幂等事件 ID 读取持久化收据."""
        return self._reader.get_mutation_receipt(event_id)
