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


def financial_dependencies(compiled: CompiledExpressions | None) -> tuple[str, ...]:
    """Price-only expressions do not acquire unrelated financial datasets."""
    columns: set[str] = (
        {
            field
            for expression in compiled.expressions
            for field in expression.analysis.dependencies
        }
        if compiled
        else set()
    )
    if "roe" in columns:
        return ("income_statement", "balance_sheet")
    return (
        ("income_statement",)
        if columns.intersection(
            {"eps", "net_margin", "pe_ratio", "fundamentals.earnings_per_share"}
        )
        else ()
    )


def requires_classification(runtime: PublishedStrategyRuntime) -> bool:
    """Only actual industry consumers require a published classification input."""
    return "industry_mapping" in runtime.spec.required_datasets or any(
        getattr(stage, "neutralize_by", None) == "sector_id"
        or getattr(stage, "sector_column", None) == "sector_id"
        for stage in runtime.pipeline.stages
    )
