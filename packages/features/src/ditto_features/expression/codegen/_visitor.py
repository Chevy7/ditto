"""AST visitor: top-level dispatch and validation for expression code generation."""

from __future__ import annotations

import operator
from collections.abc import Callable
from dataclasses import dataclass, replace
from hashlib import sha256

import polars as pl

from ditto_features.derived_types import DerivedSpec
from ditto_features.expression.ast import (
    BinaryOpNode,
    CallNode,
    ColumnRefNode,
    ExpressionNode,
    FeatureRefNode,
    IdentifierNode,
    NumberNode,
    StringNode,
    UnaryOpNode,
)
from ditto_features.expression.codegen._builders import compile_call
from ditto_features.expression.codegen._helpers import read_window_at
from ditto_features.expression.contracts import UNQUALIFIED_SECTION_CLOCK
from ditto_features.expression.diagnostics import Span, make_compile_error
from ditto_features.expression.registry import (
    P0_OPERATOR_SPECS,
    suggest_operator_names,
)

__all__ = ["compile_expression"]

type BinaryOperation = Callable[[pl.Expr, pl.Expr], pl.Expr]


@dataclass(frozen=True)
class _CodegenContext:
    source: str
    entity_keys: list[str]
    time_keys: list[str]
    steps: list[pl.Expr]
    temporary_prefix: str
    membership_column: str | None = None
    availability_column: str | None = None
    section_deadline_column: str | None = None
    historical_operand: bool = False


_BINARY_OPERATORS: dict[str, BinaryOperation] = {
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "/": lambda left, right: left / right,
    "and": lambda left, right: left & right,
    "or": lambda left, right: left | right,
    "<": operator.lt,
    "<=": operator.le,
    ">": operator.gt,
    ">=": operator.ge,
    "==": operator.eq,
    "!=": operator.ne,
}


def compile_expression(
    expression: ExpressionNode,
    spec: DerivedSpec,
    *,
    source: str,
    membership_column: str | None = None,
    availability_column: str | None = None,
    section_deadline_column: str | None = None,
) -> tuple[pl.Expr, ...]:
    """Compile a native sequence, staging nested windows before their parents."""
    context = _CodegenContext(
        source=source,
        entity_keys=list(spec.entity_keys),
        time_keys=list(spec.effective_time_keys),
        membership_column=membership_column,
        availability_column=availability_column,
        section_deadline_column=section_deadline_column,
        steps=[],
        temporary_prefix="__ditto_expr_"
        + sha256(f"{spec.id}:{spec.version}:{source}".encode()).hexdigest()[:16]
        + ("_clock" if availability_column is not None else ""),
    )
    result = _build_expression(expression, context)
    if availability_column is not None:
        result = pl.max_horizontal(result, pl.col(availability_column))
    return (*context.steps, result)


def _build_expression(node: ExpressionNode, context: _CodegenContext) -> pl.Expr:
    literal_or_ref = _compile_literal_or_reference(node, context)
    if literal_or_ref is not None:
        return literal_or_ref
    if isinstance(node, UnaryOpNode):
        return _compile_unary_node(node, context)
    if isinstance(node, BinaryOpNode):
        return _compile_binary_node(node, context)
    if isinstance(node, CallNode):
        return _compile_call_node(node, context)
    raise make_compile_error(
        source=context.source,
        message=f"unsupported node: {node!r}",
        error_code="E021_UNKNOWN_OPERATOR",
        span=node.span,
    )


def _compile_literal_or_reference(
    node: ExpressionNode, context: _CodegenContext
) -> pl.Expr | None:
    """
    Compile literal/reference nodes to polars expressions.

    Compound nodes (UnaryOp, BinaryOp, Call) return None,
    signaling the caller to use the general _build_expression path.
    """
    if isinstance(node, UnaryOpNode | BinaryOpNode | CallNode):
        return None
    if context.availability_column is not None:
        anchor = pl.col(context.availability_column)
        return (
            pl.when(pl.lit(False)).then(anchor)
            if isinstance(node, NumberNode | StringNode)
            else anchor
        )

    col_name: str | None = None
    match node:
        case IdentifierNode(name=name):
            col_name = name
        case ColumnRefNode(dataset=dataset, column=column):
            col_name = f"{dataset}.{column}"
        case FeatureRefNode(name=name):
            col_name = name
        case NumberNode(value=value):
            if float(value).is_integer():
                return pl.lit(int(value))
            return pl.lit(value)
        case StringNode(value=value):
            return pl.lit(value)

    return pl.col(col_name) if col_name else None


def _compile_unary_node(node: UnaryOpNode, context: _CodegenContext) -> pl.Expr:
    operand = _build_expression(node.operand, context)
    if context.availability_column is not None:
        return operand
    if node.operator == "-":
        return -operand
    if node.operator == "not":
        return operand.not_()
    raise make_compile_error(
        source=context.source,
        message=f"unsupported unary operator: {node.operator}",
        error_code="E021_UNKNOWN_OPERATOR",
        span=node.span,
    )


def _compile_binary_node(node: BinaryOpNode, context: _CodegenContext) -> pl.Expr:
    left_expr = _build_expression(node.left, context)
    right_expr = _build_expression(node.right, context)
    if context.availability_column is not None:
        return pl.max_horizontal(left_expr, right_expr)
    return _compile_binary(
        node.operator,
        left_expr,
        right_expr,
        source=context.source,
        span=node.span,
    )


def _compile_call_node(node: CallNode, context: _CodegenContext) -> pl.Expr:
    _validate_operator_call(
        name=node.name,
        arguments=node.arguments,
        source=context.source,
        span=node.span,
    )
    window = node.name.startswith(("ts_", "cs_", "group_"))
    operand_context = (
        replace(context, historical_operand=True)
        if context.section_deadline_column is not None and node.name.startswith("ts_")
        else context
    )
    compiled_args = tuple(
        _compile_argument(argument, operand_context, stage_window=window)
        for argument in node.arguments
    )
    eligible = pl.col(context.membership_column) if context.membership_column else None
    if context.availability_column is not None:
        return _compile_availability_call(
            node, compiled_args, eligible, pl.col(context.availability_column), context
        )
    return compile_call(
        node=node,
        arguments=compiled_args,
        eligible=eligible,
        entity_keys=context.entity_keys,
        time_keys=context.time_keys,
        source=context.source,
    )


def _compile_argument(
    argument: ExpressionNode, context: _CodegenContext, *, stage_window: bool
) -> pl.Expr:
    compiled = _build_expression(argument, context)
    if stage_window and _contains_window(argument):
        name = f"{context.temporary_prefix}_{len(context.steps)}"
        context.steps.append(compiled.alias(name))
        return pl.col(name)
    return compiled


def _compile_availability_call(
    node: CallNode,
    arguments: tuple[pl.Expr, ...],
    eligible: pl.Expr | None,
    row_clock: pl.Expr,
    context: _CodegenContext,
) -> pl.Expr:
    """Propagate the input clocks in the same order as the value program."""
    name = node.name
    if name.startswith("ts_"):
        return _window_availability(node, arguments, row_clock, context)
    if name.startswith(("cs_", "group_")):
        clock = _section_availability(node, arguments, eligible, row_clock, context)
        if context.historical_operand and context.section_deadline_column is not None:
            deadline = pl.col(context.section_deadline_column)
            return (
                pl.when(clock >= deadline)
                .then(pl.lit(UNQUALIFIED_SECTION_CLOCK))
                .otherwise(clock)
            )
        return clock
    return pl.max_horizontal(*arguments)


def _window_availability(
    node: CallNode,
    arguments: tuple[pl.Expr, ...],
    row_clock: pl.Expr,
    context: _CodegenContext,
) -> pl.Expr:
    index = P0_OPERATOR_SPECS[node.name].int_literal_positions[0]
    period = read_window_at(node.arguments, index, source=context.source)
    anchor = pl.max_horizontal(*arguments[:index])
    entity = context.entity_keys
    if node.name in {"ts_delay", "ts_delta", "ts_pct_change"}:
        # Intervening rows can change which observation the lag selects.
        position = row_clock.shift(1).rolling_max(period, min_samples=1).over(entity)
        lagged = pl.max_horizontal(anchor.shift(period).over(entity), position)
        return lagged if node.name == "ts_delay" else pl.max_horizontal(anchor, lagged)
    combined = pl.max_horizontal(anchor, row_clock)
    if node.name == "ts_ema" and period > 1:
        return combined.cum_max().forward_fill().over(entity)
    return combined.rolling_max(period, min_samples=1).over(entity)


def _section_availability(
    node: CallNode,
    arguments: tuple[pl.Expr, ...],
    eligible: pl.Expr | None,
    row_clock: pl.Expr,
    context: _CodegenContext,
) -> pl.Expr:
    time_keys = [pl.col(key) for key in context.time_keys]
    member = eligible if eligible is not None else pl.lit(True)
    # Physical rows set the eligible sample even for a historical operand.
    value_clock = pl.when(member).then(pl.max_horizontal(arguments[0], row_clock))
    if not node.name.startswith("group_"):
        return pl.when(member).then(value_clock.max().over(time_keys))
    group_key = _compile_argument(
        node.arguments[1], replace(context, availability_column=None), stage_window=True
    )
    # A late classification could put a member in any group on that date.
    assignment_clock = pl.when(member).then(pl.max_horizontal(arguments[1], row_clock))
    return pl.when(member).then(
        pl.max_horizontal(
            value_clock.max().over([*time_keys, group_key]),
            assignment_clock.max().over(time_keys),
        )
    )


def _contains_window(node: ExpressionNode) -> bool:
    match node:
        case CallNode(name=name, arguments=arguments):
            return name.startswith(("ts_", "cs_", "group_")) or any(
                _contains_window(arg) for arg in arguments
            )
        case UnaryOpNode(operand=operand):
            return _contains_window(operand)
        case BinaryOpNode(left=left, right=right):
            return _contains_window(left) or _contains_window(right)
        case _:
            return False


def _compile_binary(
    operator: str,
    left: pl.Expr,
    right: pl.Expr,
    *,
    source: str,
    span: Span,
) -> pl.Expr:
    operation = _BINARY_OPERATORS.get(operator)
    if operation is None:
        raise make_compile_error(
            source=source,
            message=f"unsupported binary operator: {operator}",
            error_code="E021_UNKNOWN_OPERATOR",
            span=span,
        )
    return operation(left, right)


def _validate_operator_call(
    *,
    name: str,
    arguments: tuple[ExpressionNode, ...],
    source: str,
    span: Span,
) -> None:
    operator = P0_OPERATOR_SPECS.get(name)
    if operator is None:
        raise make_compile_error(
            source=source,
            message=f"unknown operator '{name}'",
            error_code="E021_UNKNOWN_OPERATOR",
            span=span,
            suggestions=suggest_operator_names(name),
        )
    if not operator.accepts_arity(len(arguments)):
        raise make_compile_error(
            source=source,
            message=(
                f"operator '{name}' expects "
                f"{operator.min_args}..{operator.max_args} arguments, "
                f"got {len(arguments)}"
            ),
            error_code="E032_ARGUMENT_ARITY",
            span=span,
        )
    if name.startswith("ts_"):
        for i, arg in enumerate(arguments):
            if isinstance(arg, StringNode):
                raise make_compile_error(
                    source=source,
                    message=f"operator '{name}' argument {i} must be numeric",
                    error_code="E031_TYPE_MISMATCH",
                    span=arg.span,
                )
