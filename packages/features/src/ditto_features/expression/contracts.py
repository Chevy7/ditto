"""Expression-layer compile contracts."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import polars as pl

__all__ = [
    "Analysis",
    "AnalysisWarning",
    "CompileIdentity",
    "CompiledDerivedExpression",
]


# A tainted clock follows real lags and windows but can never qualify.
UNQUALIFIED_SECTION_CLOCK = datetime.max.replace(tzinfo=UTC)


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
    availability_steps: tuple[pl.Expr, ...] = ()

    def evaluate(self, frame: pl.DataFrame, output: str = "value") -> pl.DataFrame:
        """Evaluate native Polars steps in order without exposing temporary columns."""
        return evaluate_expression_steps(frame, self.steps, output=output)

    def evaluate_with_availability(
        self, frame: pl.DataFrame, *, availability_column: str
    ) -> pl.DataFrame:
        """Read the original input columns from both programs before overwriting."""
        outputs = ("value", availability_column)
        frame, value_temporaries = _stage_expression_steps(frame, self.steps, outputs)
        frame, clock_temporaries = _stage_expression_steps(
            frame, self.availability_steps, outputs
        )
        return frame.with_columns(
            self.steps[-1].alias("value"),
            self.availability_steps[-1].alias(availability_column),
        ).drop(*value_temporaries, *clock_temporaries)

    def serialize(self) -> bytes:
        """Bind every executable step, including intermediate window calculations."""
        values = serialize_expression_steps(self.steps)
        if type(self.availability_steps) is tuple and not self.availability_steps:
            return values
        availability = serialize_expression_steps(self.availability_steps)
        return len(values).to_bytes(8, "big") + values + availability


def evaluate_expression_steps(
    frame: pl.DataFrame, steps: tuple[pl.Expr, ...], *, output: str = "value"
) -> pl.DataFrame:
    """Materialize inner windows before evaluating a surrounding window."""
    frame, names = _stage_expression_steps(frame, steps, (output,))
    return frame.with_columns(steps[-1].alias(output)).drop(names)


def _stage_expression_steps(
    frame: pl.DataFrame, steps: tuple[pl.Expr, ...], outputs: tuple[str, ...]
) -> tuple[pl.DataFrame, list[str]]:
    if not steps:
        raise ValueError("expression program has no steps")
    names = [step.meta.output_name() for step in steps[:-1]]
    if set(names).intersection((*frame.columns, *outputs)):
        raise ValueError("expression temporary column conflicts with input")
    for step in steps[:-1]:
        frame = frame.with_columns(step)
    return frame, names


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
