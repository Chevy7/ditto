"""Resolved published strategy inputs consumed by execution processes."""

from dataclasses import dataclass

from ditto_strategy.alpha.parameters import EffectiveParameter
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.specs import StrategySpec, StrategySpecV2
from ditto_strategy.models import StrategySpecRecord

from ditto_application.processes.execution.factor_bridge import CompiledExpressions


@dataclass(frozen=True)
class PublishedStrategyRuntime:
    """已发布策略的运行时定义。"""

    record: StrategySpecRecord
    spec: StrategySpec
    base_spec: StrategySpecV2
    resolved_spec: StrategySpecV2
    pipeline: StrategyPipeline
    base_spec_hash: str
    spec_hash: str
    parameter_hash: str
    effective_parameters: tuple[EffectiveParameter, ...]
    compiled_expressions: CompiledExpressions | None = None
