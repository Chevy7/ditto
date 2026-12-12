"""Shared pure helpers for D7 factor expression cross-check tests.

Provides AST node builders, engine compilation helpers, and the value-tolerant
comparator exposed via ``cx``. Reference implementations stay in each test
module so they remain independent of the codegen engine.
"""

from __future__ import annotations

import math
from types import SimpleNamespace

import polars as pl
import pytest
from ditto_features.derived_types import (
    DerivedRole,
    DerivedSpec,
    MaterializationProfile,
)
from ditto_features.expression.ast import (
    BinaryOpNode,
    CallNode,
    ExpressionNode,
    IdentifierNode,
    NumberNode,
    StringNode,
)
from ditto_features.expression.codegen import compile_expression
from ditto_features.expression.contracts import evaluate_expression_steps
from ditto_features.expression.diagnostics import SourcePosition, Span

ENTITY_KEYS: tuple[str, ...] = ("instrument_id",)
TIME_KEYS: tuple[str, ...] = ("trade_date",)

_ZERO_POS = SourcePosition(offset=0, line=1, column=1)
_ZERO_SPAN = Span(start=_ZERO_POS, end=_ZERO_POS)


def _col(column: str) -> IdentifierNode:
    return IdentifierNode(name=column, span=_ZERO_SPAN)


def _num(value: float) -> NumberNode:
    return NumberNode(value=value, span=_ZERO_SPAN)


def _lit_str(value: str) -> StringNode:
    return StringNode(value=value, span=_ZERO_SPAN)


def _binary(operator: str, left: ExpressionNode, right: ExpressionNode) -> BinaryOpNode:
    return BinaryOpNode(operator=operator, left=left, right=right, span=_ZERO_SPAN)


def _spec() -> DerivedSpec:
    return DerivedSpec(
        id="crosscheck",
        version=1,
        role=DerivedRole.FEATURE,
        materialization_profile=MaterializationProfile.SERIES,
        expression="",
    )


def _call_node(name: str, *arguments: ExpressionNode) -> CallNode:
    return CallNode(name=name, arguments=tuple(arguments), span=_ZERO_SPAN)


def _compile_call(name: str, *arguments: ExpressionNode) -> tuple[pl.Expr, ...]:
    node = CallNode(name=name, arguments=tuple(arguments), span=_ZERO_SPAN)
    return compile_expression(node, _spec(), source=f"{name}(...)")


def _compile(node: ExpressionNode) -> tuple[pl.Expr, ...]:
    """Compile an arbitrary (possibly nested) AST node via the codegen engine."""
    return compile_expression(node, _spec(), source="crosscheck")


def _assert_expr_matches_reference(
    df: pl.DataFrame,
    *,
    engine: pl.Expr | tuple[pl.Expr, ...],
    reference: pl.Expr,
    column: str = "_cmp",
) -> None:
    """Assert engine expression matches an independent polars reference.

    Tolerant of NaN (both must be NaN), null (both must be null) and float
    rounding (relative + absolute tolerance). Row-level divergence is reported
    with its index so PIT / window-edge leaks point at the offender.
    """
    engine_vals = (
        evaluate_expression_steps(df, engine, output=column)[column].to_list()
        if isinstance(engine, tuple)
        else df.select(engine.alias(column)).to_series().to_list()
    )
    reference_vals = df.select(reference.alias(column)).to_series().to_list()
    assert len(engine_vals) == len(reference_vals)
    for index, (engine_val, reference_val) in enumerate(
        zip(engine_vals, reference_vals, strict=True)
    ):
        _assert_value_matches(index, engine_val, reference_val)


def _assert_value_matches(index: int, engine: object, reference: object) -> None:
    if engine is None or reference is None:
        null_msg = (
            f"row {index}: null mismatch engine={engine!r} reference={reference!r}"
        )
        assert engine is None, null_msg
        assert reference is None, null_msg
        return
    if isinstance(engine, float) and isinstance(reference, float):
        if math.isnan(engine) or math.isnan(reference):
            nan_msg = (
                f"row {index}: NaN mismatch engine={engine!r} reference={reference!r}"
            )
            assert math.isnan(engine), nan_msg
            assert math.isnan(reference), nan_msg
            return
        assert engine == pytest.approx(reference, rel=1e-6, abs=1e-9), (
            f"row {index}: engine={engine!r} reference={reference!r}"
        )
        return
    assert engine == reference, (
        f"row {index}: engine={engine!r} reference={reference!r}"
    )


cx = SimpleNamespace(
    col=_col,
    num=_num,
    lit_str=_lit_str,
    binary=_binary,
    call_node=_call_node,
    compile_call=_compile_call,
    compile=_compile,
    assert_expr_matches_reference=_assert_expr_matches_reference,
    ENTITY_KEYS=ENTITY_KEYS,
    TIME_KEYS=TIME_KEYS,
)
