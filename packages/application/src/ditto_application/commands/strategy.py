"""策略 Spec CRUD 命令 DTO + Handler — 创建/更新/激活策略（轻量 catalog）."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import cast

from ditto_strategy.alpha.spec_deserialization import (
    canonical_spec_hash_for_record,
)
from ditto_strategy.contracts import StrategyCatalogRepository
from ditto_strategy.errors import CorruptMutationReceiptError
from ditto_strategy.models import StrategyMutationReceipt, StrategySpecRecord

from ditto_application.contracts.core import StrategySpecInfo, to_spec_info
from ditto_application.exceptions import AppCommandError
from ditto_application.runtime.mutation_idempotency import (
    MutationIdempotency,
    mutation_event_id,
)

__all__ = [
    "CreateStrategyCommand",
    "CreateStrategyHandler",
    "PublishStrategyCommand",
    "PublishStrategyHandler",
    "UpdateStrategyCommand",
    "UpdateStrategyHandler",
]


def _utc_now_iso() -> str:
    """Return a timezone-aware UTC ISO-8601 timestamp."""
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class CreateStrategyCommand:
    """创建策略命令."""

    strategy_id: str
    name: str
    spec_json: dict[str, object]
    tags: tuple[str, ...] = ()
    idempotency: MutationIdempotency | None = None


@dataclass(frozen=True)
class UpdateStrategyCommand:
    """更新策略命令."""

    strategy_id: str
    name: str
    spec_json: dict[str, object]
    version: int | None = None
    tags: tuple[str, ...] = ()
    idempotency: MutationIdempotency | None = None


@dataclass(frozen=True)
class PublishStrategyCommand:
    """发布/激活策略命令."""

    strategy_id: str
    version: int


def _spec_info_receipt(info: StrategySpecInfo) -> dict[str, object]:
    return {
        "strategy_id": info.strategy_id,
        "name": info.name,
        "spec_json": info.spec_json,
        "version": info.version,
        "status": info.status,
        "created_at": info.created_at,
        "tags": list(info.tags),
    }


def _spec_info_from_receipt(value: dict[str, object]) -> StrategySpecInfo:
    expected = {
        "strategy_id",
        "name",
        "spec_json",
        "version",
        "status",
        "created_at",
        "tags",
    }
    spec_json = value.get("spec_json")
    tags = value.get("tags")
    tag_values = () if not isinstance(tags, list) else cast("list[object]", tags)
    if (
        set(value) != expected
        or type(value["strategy_id"]) is not str
        or type(value["name"]) is not str
        or not isinstance(spec_json, dict)
        or type(value["version"]) is not int
        or type(value["status"]) is not str
        or type(value["created_at"]) is not str
        or not isinstance(tags, list)
        or any(type(item) is not str for item in tag_values)
    ):
        raise AppCommandError(
            "durable strategy receipt is invalid",
            details={
                "code": "IDEMPOTENCY_RECEIPT_INVALID",
                "reason": "idempotency_receipt_invalid",
            },
        )
    return StrategySpecInfo(
        strategy_id=value["strategy_id"],
        name=value["name"],
        spec_json=cast("dict[str, object]", spec_json),
        version=value["version"],
        status=value["status"],
        created_at=value["created_at"],
        tags=cast("tuple[str, ...]", tuple(tag_values)),
    )


def _replay_spec(
    catalog: StrategyCatalogRepository,
    identity: MutationIdempotency | None,
    *,
    strategy_id: str,
) -> StrategySpecInfo | None:
    if identity is None:
        return None
    try:
        stored = catalog.get_mutation_receipt(mutation_event_id(identity))
    except CorruptMutationReceiptError as exc:
        raise AppCommandError(
            "durable strategy receipt is invalid",
            details={
                "code": "IDEMPOTENCY_RECEIPT_INVALID",
                "reason": "idempotency_receipt_invalid",
            },
        ) from exc
    if stored is None:
        return None
    if (
        stored.operation_id != identity.operation_id
        or stored.strategy_id != strategy_id
    ):
        raise AppCommandError(
            "Idempotency-Key reused for a different strategy operation",
            details={
                "code": "IDEMPOTENCY_KEY_REUSED",
                "reason": "idempotency_key_reused",
            },
        )
    if stored.request_hash != identity.request_hash:
        raise AppCommandError(
            "Idempotency-Key reused with a different request payload",
            details={
                "code": "IDEMPOTENCY_KEY_REUSED",
                "reason": "idempotency_key_reused",
            },
        )
    return _spec_info_from_receipt(stored.receipt)


class CreateStrategyHandler:
    """创建策略 Spec — 写入 draft 版本（append-only）."""

    def __init__(self, catalog_service: StrategyCatalogRepository) -> None:
        self._catalog = catalog_service

    def handle(self, command: CreateStrategyCommand) -> StrategySpecInfo:
        """处理创建策略命令（重复 strategy_id 抛 conflict）."""
        replay = _replay_spec(
            self._catalog,
            command.idempotency,
            strategy_id=command.strategy_id,
        )
        if replay is not None:
            return replay
        now = _utc_now_iso()
        record = StrategySpecRecord(
            strategy_id=command.strategy_id,
            name=command.name,
            spec_json=command.spec_json,
            tags=command.tags,
            version=1,
            created_at=now,
        )
        record = replace(record, spec_hash=canonical_spec_hash_for_record(record))
        result = to_spec_info(record, status="draft")
        receipt: StrategyMutationReceipt | None = None
        if command.idempotency is not None:
            receipt = StrategyMutationReceipt(
                event_id=mutation_event_id(command.idempotency),
                strategy_id=command.strategy_id,
                operation_id=command.idempotency.operation_id,
                request_hash=command.idempotency.request_hash,
                version=1,
                receipt=_spec_info_receipt(result),
                created_at=now,
            )
        try:
            self._catalog.save_spec(record, state="draft", receipt=receipt)
        except sqlite3.IntegrityError as exc:
            replay = _replay_spec(
                self._catalog,
                command.idempotency,
                strategy_id=command.strategy_id,
            )
            if replay is not None:
                return replay
            msg = f"Strategy already exists: {command.strategy_id}"
            raise AppCommandError(
                msg,
                details={
                    "code": "STRATEGY_ALREADY_EXISTS",
                    "reason": "strategy_already_exists",
                    "strategy_id": command.strategy_id,
                },
            ) from exc
        return result


class UpdateStrategyHandler:
    """更新策略 Spec — append-only 派生新 draft 版本."""

    def __init__(self, catalog_service: StrategyCatalogRepository) -> None:
        self._catalog = catalog_service

    def handle(self, command: UpdateStrategyCommand) -> StrategySpecInfo:
        """处理更新策略命令（基于 existing 版本派生 new version）."""
        replay = _replay_spec(
            self._catalog,
            command.idempotency,
            strategy_id=command.strategy_id,
        )
        if replay is not None:
            return replay
        existing = self._catalog.get_spec(command.strategy_id)
        if existing is None:
            msg = f"Strategy not found: {command.strategy_id}"
            raise AppCommandError(msg)

        effective_version = (
            command.version if command.version is not None else existing.version
        )
        if existing.version != effective_version:
            msg = (
                f"Version conflict for strategy {command.strategy_id}: "
                f"expected {existing.version}, got {effective_version}"
            )
            raise AppCommandError(
                msg,
                details={
                    "code": "STRATEGY_REVISION_CONFLICT",
                    "reason": "strategy_revision_conflict",
                    "strategy_id": command.strategy_id,
                    "expected_version": existing.version,
                    "actual_version": effective_version,
                },
            )

        now = _utc_now_iso()
        new_version = existing.version + 1
        record = StrategySpecRecord(
            strategy_id=command.strategy_id,
            name=command.name,
            spec_json=command.spec_json,
            version=new_version,
            parent_version=existing.version,
            created_at=now,
            tags=command.tags,
        )
        record = replace(record, spec_hash=canonical_spec_hash_for_record(record))
        result = to_spec_info(record, status="draft")
        receipt: StrategyMutationReceipt | None = None
        if command.idempotency is not None:
            receipt = StrategyMutationReceipt(
                event_id=mutation_event_id(command.idempotency),
                strategy_id=command.strategy_id,
                operation_id=command.idempotency.operation_id,
                request_hash=command.idempotency.request_hash,
                version=new_version,
                receipt=_spec_info_receipt(result),
                created_at=now,
            )
        try:
            self._catalog.save_spec(record, state="draft", receipt=receipt)
        except sqlite3.IntegrityError as exc:
            replay = _replay_spec(
                self._catalog,
                command.idempotency,
                strategy_id=command.strategy_id,
            )
            if replay is not None:
                return replay
            msg = (
                f"Strategy version already exists: {command.strategy_id} v{new_version}"
            )
            raise AppCommandError(
                msg,
                details={
                    "code": "STRATEGY_VERSION_ALREADY_EXISTS",
                    "reason": "strategy_version_already_exists",
                    "strategy_id": command.strategy_id,
                    "version": new_version,
                },
            ) from exc
        return result


class PublishStrategyHandler:
    """发布/激活策略 Spec — 标记版本为 published 并更新 active pointer（幂等）."""

    def __init__(self, catalog_service: StrategyCatalogRepository) -> None:
        self._catalog = catalog_service

    def handle(self, command: PublishStrategyCommand) -> bool:
        """处理发布策略命令（version 不存在或已归档抛 AppCommandError）."""
        try:
            self._catalog.activate_version(
                strategy_id=command.strategy_id,
                version=command.version,
                updated_at=_utc_now_iso(),
            )
        except (LookupError, ValueError) as exc:
            raise AppCommandError(str(exc)) from exc
        return True
