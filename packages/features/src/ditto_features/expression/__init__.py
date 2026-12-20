"""Unified derived expression compiler exports."""

from ditto_features.expression.aliases import (
    LEGACY_DSL_COLUMN_ALIASES,
    normalize_dsl_column_name,
    normalize_dsl_column_ref,
)
from ditto_features.expression.compiler import (
    ExpressionCompiler,
    compute_compile_cache_key,
    detect_dependency_cycles,
)
from ditto_features.expression.contracts import (
    Analysis,
    AnalysisWarning,
    CompiledDerivedExpression,
    CompileIdentity,
)

__all__ = [
    "LEGACY_DSL_COLUMN_ALIASES",
    "Analysis",
    "AnalysisWarning",
    "CompileIdentity",
    "CompiledDerivedExpression",
    "ExpressionCompiler",
    "compute_compile_cache_key",
    "detect_dependency_cycles",
    "normalize_dsl_column_name",
    "normalize_dsl_column_ref",
]
