"""Strategy query facade — 封装 StrategyCatalogService 只读查询."""

from __future__ import annotations

from ditto_strategy.contracts import (
    StrategyCatalogDetailReader,
    StrategyCatalogReader,
)
from ditto_strategy.errors import StrategySpecError
from ditto_strategy.models import StrategySpecRecord

from ditto_application.contracts import (
    StrategyActiveInfo,
    StrategySpecInfo,
    StrategySpecValidationInfo,
    StrategyVersionDetailInfo,
    StrategyVersionDiffInfo,
    StrategyVersionInfo,
    to_spec_info,
)
from ditto_application.exceptions import AppBuilderError, AppQueryError
from ditto_application.strategy_spec_deserialization import (
    canonical_spec_hash_for_record,
    canonical_spec_payload_for_record,
    diff_canonical_payloads,
    matches_spec_hash_for_record,
)

__all__ = ["StrategyQueryFacade"]


class StrategyQueryFacade:
    """策略只读查询 facade，基于轻量 StrategyCatalogService 投影 App DTO."""

    def __init__(
        self,
        catalog_service: StrategyCatalogReader,
    ) -> None:
        self._service = catalog_service

    def list_specs(self) -> list[StrategySpecInfo]:
        """列出所有策略（最新版本）."""
        return [self._to_info(r) for r in self._service.list_specs()]

    def get_spec(
        self, strategy_id: str, version: int | None = None
    ) -> StrategySpecInfo | None:
        """获取策略详情，version=None 返回最新版本."""
        record = self._service.get_spec(strategy_id, version)
        return self._to_info(record) if record is not None else None

    def get_active_published(self, strategy_id: str) -> StrategySpecInfo | None:
        """获取 active pointer 指向的 published payload，无则返回 None."""
        record = self._service.get_active_published(strategy_id)
        return to_spec_info(record, status="active") if record is not None else None

    def get_version_detail(
        self,
        strategy_id: str,
        version: int,
    ) -> StrategyVersionDetailInfo | None:
        """Return one immutable canonical payload and its catalog state."""
        record = self._service.get_spec(strategy_id, version)
        if record is None:
            return None
        state = self._resolve_status(record)
        try:
            canonical_spec = canonical_spec_payload_for_record(record)
            canonical_hash = canonical_spec_hash_for_record(record)
        except (AppBuilderError, StrategySpecError, ValueError) as exc:
            raise AppQueryError(
                f"Invalid immutable strategy version payload: {strategy_id} v{version}",
                details={
                    "code": "STRATEGY_VERSION_SPEC_INVALID",
                    "strategy_id": strategy_id,
                    "version": version,
                },
            ) from exc
        if record.spec_hash and not matches_spec_hash_for_record(
            record, record.spec_hash
        ):
            raise AppQueryError(
                f"Immutable strategy version hash mismatch: {strategy_id} v{version}",
                details={
                    "code": "STRATEGY_VERSION_SPEC_HASH_MISMATCH",
                    "strategy_id": strategy_id,
                    "version": version,
                },
            )
        review_outcome = "approved" if state == "published" else "pending"
        return StrategyVersionDetailInfo(
            strategy_id=record.strategy_id,
            version=record.version,
            canonical_spec=canonical_spec,
            spec_hash=record.spec_hash or canonical_hash,
            parent_version=record.parent_version,
            state=state,
            review_outcome=review_outcome,
            created_at=record.created_at,
        )

    def list_versions(self, strategy_id: str) -> list[StrategyVersionInfo]:
        """列出策略的所有版本（newest first）."""
        records = self._service.list_versions(strategy_id)
        infos: list[StrategyVersionInfo] = []
        for record in records:
            state = self._resolve_status(record)
            review_outcome = "approved" if state == "published" else "pending"
            infos.append(
                StrategyVersionInfo(
                    strategy_id=record.strategy_id,
                    version=record.version,
                    parent_version=record.parent_version,
                    spec_hash=record.spec_hash,
                    state=state,
                    review_outcome=review_outcome,
                    created_at=record.created_at,
                )
            )
        return infos

    def validate_spec(
        self,
        strategy_id: str,
        version: int,
        spec_json: dict[str, object],
    ) -> StrategySpecValidationInfo | None:
        """校验 candidate ``spec_json``，返回 hash + 合法性 + 变更检测."""
        base = self._service.get_spec(strategy_id, version)
        if base is None:
            return None
        try:
            base_hash = canonical_spec_hash_for_record(base)
        except (AppBuilderError, StrategySpecError, ValueError):
            base_hash = base.spec_hash
        candidate_record = StrategySpecRecord(
            strategy_id=strategy_id,
            name="",
            spec_json=spec_json,
        )
        try:
            candidate_hash = canonical_spec_hash_for_record(candidate_record)
        except (AppBuilderError, StrategySpecError, ValueError) as exc:
            return StrategySpecValidationInfo(
                strategy_id=strategy_id,
                version=version,
                canonical_hash="",
                base_spec_hash=base_hash,
                changed=False,
                valid=False,
                errors=(str(exc),),
            )
        return StrategySpecValidationInfo(
            strategy_id=strategy_id,
            version=version,
            canonical_hash=candidate_hash,
            base_spec_hash=base_hash,
            changed=candidate_hash != base_hash,
            valid=True,
            errors=(),
        )

    def diff_version(
        self,
        strategy_id: str,
        version: int,
    ) -> StrategyVersionDiffInfo | None:
        """计算指定版本相对父版本的 canonical spec 字段级 diff."""
        records = self._service.list_versions(strategy_id)
        target = self._find_record(records, version)
        if target is None:
            return None
        target_hash = target.spec_hash
        if target.parent_version is None:
            return StrategyVersionDiffInfo(
                strategy_id=strategy_id,
                version=version,
                parent_version=None,
                base_spec_hash="",
                target_spec_hash=target_hash,
                changed=False,
                changes=(),
            )
        parent = self._find_record(records, target.parent_version)
        if parent is None:
            return None
        base_hash = parent.spec_hash
        if target_hash and base_hash and target_hash == base_hash:
            return StrategyVersionDiffInfo(
                strategy_id=strategy_id,
                version=version,
                parent_version=target.parent_version,
                base_spec_hash=base_hash,
                target_spec_hash=target_hash,
                changed=False,
                changes=(),
            )
        changes = diff_canonical_payloads(
            canonical_spec_payload_for_record(parent),
            canonical_spec_payload_for_record(target),
        )
        return StrategyVersionDiffInfo(
            strategy_id=strategy_id,
            version=version,
            parent_version=target.parent_version,
            base_spec_hash=base_hash,
            target_spec_hash=target_hash,
            changed=bool(changes),
            changes=changes,
        )

    @staticmethod
    def _find_record(
        records: list[StrategySpecRecord],
        version: int,
    ) -> StrategySpecRecord | None:
        for record in records:
            if record.version == version:
                return record
        return None

    def get_active(self, strategy_id: str) -> StrategyActiveInfo | None:
        """返回 active pointer + published payload；无 pointer/payload 返回 None."""
        if isinstance(self._service, StrategyCatalogDetailReader):
            snapshot = self._service.get_active_snapshot(strategy_id)
            if snapshot is None:
                return None
            return StrategyActiveInfo(
                strategy_id=strategy_id,
                active_version=snapshot.pointer.active_version,
                pointer_revision=snapshot.pointer.pointer_revision,
                spec=to_spec_info(snapshot.record, status="active"),
            )
        record = self._service.get_active_published(strategy_id)
        if record is None:
            return None
        return StrategyActiveInfo(
            strategy_id=strategy_id,
            active_version=record.version,
            pointer_revision=1,
            spec=to_spec_info(record, status="active"),
        )

    def _to_info(self, record: StrategySpecRecord) -> StrategySpecInfo:
        return to_spec_info(record, status=self._resolve_status(record))

    def _resolve_status(self, record: StrategySpecRecord) -> str:
        if isinstance(self._service, StrategyCatalogDetailReader):
            state = self._service.get_version_state(record.strategy_id, record.version)
            if state is not None:
                return state
        return "draft"
