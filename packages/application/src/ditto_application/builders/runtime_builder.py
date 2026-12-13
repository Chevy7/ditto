"""
已发布策略 Spec 的运行时装配器.

Facade 委托到 deserialization + template_builders 子模块.
"""

from __future__ import annotations

from ditto_strategy.alpha.parameters import CandidateParameter
from ditto_strategy.alpha.selection_evidence import SelectionEvidenceSink
from ditto_strategy.contracts import StrategyCatalogReader

from ditto_application.builders._typed_runtime import build_typed_legacy_runtime
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.strategy_runtime import (
    PublishedStrategyRuntime,
)

__all__ = [
    "StrategyRuntimeBuilder",
]


class StrategyRuntimeBuilder:
    """从 published StrategySpecRecord 组装 Core runtime 对象。"""

    def __init__(
        self,
        *,
        catalog_service: StrategyCatalogReader,
    ) -> None:
        self._catalog_service = catalog_service

    def build_published_runtime(
        self,
        strategy_id: str,
        version: int | None = None,
        *,
        candidate_parameters: tuple[CandidateParameter, ...] = (),
        evidence_sink: SelectionEvidenceSink | None = None,
    ) -> PublishedStrategyRuntime:
        """读取 published spec 并构造 ``StrategySpec + StrategyPipeline``。"""
        record = (
            self._catalog_service.get_active_published(strategy_id)
            if version is None
            else self._catalog_service.get_spec(strategy_id, version)
        )
        if record is None:
            msg = (
                f"未找到策略定义: strategy_id={strategy_id}, "
                f"version={version if version is not None else 'active'}"
            )
            raise AppBuilderError(msg)

        resolved = build_typed_legacy_runtime(
            record=record,
            candidate_parameters=candidate_parameters,
            evidence_sink=evidence_sink,
        )
        return PublishedStrategyRuntime(
            record=record,
            spec=resolved.legacy_spec,
            base_spec=resolved.base_spec,
            resolved_spec=resolved.resolved_spec,
            pipeline=resolved.pipeline,
            compiled_expressions=resolved.compiled_expressions,
            base_spec_hash=resolved.base_spec_hash,
            spec_hash=resolved.resolved_spec_hash,
            parameter_hash=resolved.parameter_hash,
            effective_parameters=resolved.effective_parameters,
        )
