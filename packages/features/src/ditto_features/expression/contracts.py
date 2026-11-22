"""Expression-layer compile contracts."""

from __future__ import annotations

from dataclasses import dataclass, field

import polars as pl

__all__ = [
    "Analysis",
    "AnalysisWarning",
    "CompileIdentity",
    "CompiledDerivedExpression",
]


@dataclass(frozen=True)
class AnalysisWarning:
    """Lightweight compile-time warning produced during expression analysis."""

    message: str
    error_code: str


@dataclass(frozen=True)
class Analysis:
    """Semantic analysis metadata extracted from a derived expression."""

    dependencies: tuple[str, ...]
    operator_names: tuple[str, ...]
    lookback: int
    requires_full_day: bool
    scope: str
    output_schema: tuple[str, ...] = ("value",)
    warnings: tuple[AnalysisWarning, ...] = ()
    lookback_uses_cross_section: bool = False


@dataclass(frozen=True)
class CompileIdentity:
    """Stable compile identity for cache keys and artifact metadata."""

    compile_input_hash: str
    operator_fingerprint: str
    compiler_fingerprint: str
    cache_key: str
    engine_codegen_version: str
    analysis_version: str
    polars_version: str
    expr_serialization_format: str
    operator_versions: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    global_compile_flags: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CompiledDerivedExpression:
    """Compiled expression plus semantic metadata."""

    derived_id: str
    version: int
    steps: tuple[pl.Expr, ...]
    analysis: Analysis
    compile_identity: CompileIdentity

    def evaluate(self, frame: pl.DataFrame, output: str = "value") -> pl.DataFrame:
        """Evaluate native Polars steps in order without exposing temporary columns."""
        return evaluate_expression_steps(frame, self.steps, output=output)

    def serialize(self) -> bytes:
        """Bind every executable step, including intermediate window calculations."""
        return serialize_expression_steps(self.steps)


def evaluate_expression_steps(
    frame: pl.DataFrame, steps: tuple[pl.Expr, ...], *, output: str = "value"
) -> pl.DataFrame:
    """Materialize inner windows before evaluating a surrounding window."""
    if not steps:
        raise ValueError("expression program has no steps")
    names = [step.meta.output_name() for step in steps[:-1]]
    if set(names).intersection(frame.columns) or output in names:
        raise ValueError("expression temporary column conflicts with input")
    for step in steps[:-1]:
        frame = frame.with_columns(step)
    return frame.with_columns(steps[-1].alias(output)).drop(names)


def serialize_expression_steps(steps: tuple[pl.Expr, ...]) -> bytes:
    """Length-delimited native expression bytes give the whole program one identity."""
    if type(steps) is not tuple or not steps:
        raise ValueError("expression program requires a nonempty tuple")
    payloads: list[bytes] = []
    for step in steps:
        if type(step) is not pl.Expr or set(vars(step)) != {"_pyexpr"}:
            raise ValueError("expression program contains invalid execution state")
        payload = step.meta.serialize()
        if type(payload) is not bytes:
            raise ValueError("expression serialization must be bytes")
        payloads.append(len(payload).to_bytes(8, "big") + payload)
    return b"".join(payloads)
