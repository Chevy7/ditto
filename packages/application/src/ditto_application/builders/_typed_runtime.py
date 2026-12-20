"""Direct typed StrategySpec runtime compilation seam."""

from __future__ import annotations

from dataclasses import dataclass

from ditto_features.factor_signal_spec import (
    factor_normalized_column,
    factor_value_column,
)
from ditto_strategy.alpha.builtins.scoring import FactorScoreColumnBinding
from ditto_strategy.alpha.parameters import (
    CandidateParameter,
    EffectiveParameter,
    ParameterBinder,
)
from ditto_strategy.alpha.pipeline import StrategyPipeline
from ditto_strategy.alpha.selection_evidence import SelectionEvidenceSink
from ditto_strategy.alpha.spec_deserialization import deserialize_strategy_spec
from ditto_strategy.alpha.specs import StrategyKind, StrategySpec
from ditto_strategy.errors import StrategySpecError
from ditto_strategy.models import StrategySpecRecord

from ditto_application.builders.selection_evidence_pipeline import (
    build_selection_evidence_pipeline,
)
from ditto_application.builders.template_builders import (
    build_alpha_stages,
    build_portfolio_stages,
)
from ditto_application.exceptions import AppBuilderError
from ditto_application.processes.execution.factor_bridge import (
    CompiledExpressions,
    FactorBridge,
)


@dataclass(frozen=True)
class TypedLegacyRuntime:
    """Version-policy-neutral result of binding and compiling one exact record."""

    legacy_spec: StrategySpec
    base_spec: StrategySpec
    resolved_spec: StrategySpec
    pipeline: StrategyPipeline
    base_spec_hash: str
    resolved_spec_hash: str
    parameter_hash: str
    effective_parameters: tuple[EffectiveParameter, ...]
    compiled_expressions: CompiledExpressions | None


def build_typed_legacy_runtime(
    *,
    record: StrategySpecRecord,
    candidate_parameters: tuple[CandidateParameter, ...],
    evidence_sink: SelectionEvidenceSink | None = None,
    factor_bridge: FactorBridge | None = None,
) -> TypedLegacyRuntime:
    """Bind one exact catalog record and compile its builtin DecisionStage pipeline."""
    try:
        legacy_spec = deserialize_strategy_spec(record)
        binding = ParameterBinder().bind(
            legacy_spec,
            candidate_parameters=candidate_parameters,
        )
    except StrategySpecError as exc:
        raise AppBuilderError(str(exc), details=exc.details) from exc
    compiled_expressions = _compile_signal_expressions(
        binding.resolved_spec,
        factor_bridge=factor_bridge,
    )
    factor_bindings = (
        _compiled_factor_bindings(binding.resolved_spec, compiled_expressions)
        if evidence_sink is not None
        else ()
    )
    strategy_kind = (
        StrategyKind.STOCK_SELECTION
        if binding.resolved_spec.template
        in {"stock_selection", "stock_sector_rotation"}
        else StrategyKind.ETF_ROTATION
    )
    stages = [
        *build_alpha_stages(
            binding.resolved_spec,
            factor_bindings=factor_bindings,
            evidence_sink=evidence_sink,
        ),
        *build_portfolio_stages(binding.resolved_spec),
    ]
    pipeline = build_selection_evidence_pipeline(
        stages,
        evidence_sink=evidence_sink,
        strategy_kind=strategy_kind,
    )
    return TypedLegacyRuntime(
        legacy_spec=binding.resolved_spec,
        base_spec=binding.base_spec,
        resolved_spec=binding.resolved_spec,
        pipeline=pipeline,
        base_spec_hash=binding.base_spec_hash,
        resolved_spec_hash=binding.resolved_spec_hash,
        parameter_hash=binding.parameter_hash,
        effective_parameters=binding.effective_parameters,
        compiled_expressions=compiled_expressions,
    )


def _compiled_factor_bindings(
    spec: StrategySpec,
    compiled: CompiledExpressions | None,
) -> tuple[FactorScoreColumnBinding, ...]:
    """Bind only compiler-proven factor identities to materialized score columns."""
    if compiled is None:
        return ()
    aggregated: dict[str, FactorScoreColumnBinding] = {}
    for index, factor_id in enumerate(spec.signal_expressions):
        existing = aggregated.get(factor_id)
        if existing is None:
            aggregated[factor_id] = FactorScoreColumnBinding(
                factor_id=factor_id,
                raw_column=factor_value_column(index),
                processed_column=factor_value_column(index),
                normalized_column=factor_normalized_column(index),
                weight=compiled.weights[index],
            )
        else:
            aggregated[factor_id] = FactorScoreColumnBinding(
                factor_id=existing.factor_id,
                raw_column=existing.raw_column,
                processed_column=existing.processed_column,
                normalized_column=existing.normalized_column,
                weight=existing.weight + compiled.weights[index],
            )
    return tuple(aggregated.values())


def _compile_signal_expressions(
    spec: StrategySpec,
    *,
    factor_bridge: FactorBridge | None,
) -> CompiledExpressions | None:
    if not spec.signal_expressions:
        return None
    bridge = factor_bridge if factor_bridge is not None else FactorBridge()
    return bridge.compile_and_validate(
        expressions=spec.signal_expressions,
        weights=spec.signal_weights or (1.0,) * len(spec.signal_expressions),
    )
