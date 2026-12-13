"""Semantic analyzer for derived expressions."""

from __future__ import annotations

from collections import OrderedDict
from enum import Enum

from ditto_features.expression.ast import (
    BinaryOpNode,
    CallNode,
    ColumnRefNode,
    ExpressionNode,
    FeatureRefNode,
    IdentifierNode,
    LetBlockNode,
    NumberNode,
    StringNode,
    UnaryOpNode,
)
from ditto_features.expression.contracts import Analysis, AnalysisWarning

__all__ = ["analyze_expression"]

_WINDOW_FUNCTIONS = frozenset(
    {
        "ts_mean",
        "ts_sum",
        "ts_std",
        "ts_var",
        "ts_max",
        "ts_min",
        "ts_count",
        "ts_median",
        "ts_delay",
        "ts_delta",
        "ts_pct_change",
        "ts_rank",
        "ts_argmax",
        "ts_argmin",
        "ts_corr",
        "ts_cov",
        "ts_ema",
        "ts_decay_linear",
        "ts_slope",
        "ts_r2",
        "ts_skew",
        "ts_zscore",
    }
)

# Rolling-class functions operate on [T - window + 1, T] (symmetric with
# shift/scalar operators; input PIT truncation is governed by QueryClock).
_ROLLING_WINDOW_FUNCTIONS = frozenset(
    {
        "ts_mean",
        "ts_sum",
        "ts_std",
        "ts_var",
        "ts_max",
        "ts_min",
        "ts_count",
        "ts_median",
        "ts_rank",
        "ts_argmax",
        "ts_argmin",
        "ts_corr",
        "ts_cov",
        "ts_ema",
        "ts_decay_linear",
        "ts_slope",
        "ts_r2",
        "ts_skew",
        "ts_zscore",
    }
)

# Shift-only functions shift by the user-specified period but do not
# apply a rolling window, so their lookback equals the period.
_SHIFT_ONLY_FUNCTIONS = frozenset(
    {
        "ts_delay",
        "ts_delta",
        "ts_pct_change",
    }
)

# Operators whose first argument must be numeric (Float), not a bare
# string literal.  Window-size positions are excluded from checking.
_NUMERIC_FIRST_ARG_OPERATORS = frozenset(
    {
        "cs_rank",
        "cs_scale",
        "cs_zscore",
        "cs_demean",
        "cs_winsorize",
        "cs_winsorize_mad",
        "cs_fill_industry_median",
        "cs_neutralize",
        "ts_mean",
        "ts_sum",
        "ts_std",
        "ts_var",
        "ts_max",
        "ts_min",
        "ts_count",
        "ts_median",
        "ts_rank",
        "ts_argmax",
        "ts_argmin",
        "ts_corr",
        "ts_cov",
        "ts_ema",
        "ts_decay_linear",
        "ts_slope",
        "ts_r2",
        "ts_skew",
        "ts_zscore",
        "ts_delay",
        "ts_delta",
        "ts_pct_change",
        "abs",
        "log",
        "log10",
        "log2",
        "floor",
        "ceil",
        "exp",
        "sqrt",
        "sign",
    }
)


class _ExprType(Enum):
    """Lightweight expression type for compile-time checking."""

    FLOAT = "float"
    STRING = "string"


def analyze_expression(expression: ExpressionNode) -> Analysis:
    """Collect compile-time metadata from an expression AST."""
    dependencies: OrderedDict[str, None] = OrderedDict()
    operators: OrderedDict[str, None] = OrderedDict()
    warnings: list[AnalysisWarning] = []
    lookback = _visit_expression(expression, dependencies, operators)
    _check_types(expression, warnings)
    operator_names = tuple(operators.keys())
    has_ts = any(name.startswith("ts_") for name in operator_names)
    has_cs = any(name.startswith(("cs_", "group_")) for name in operator_names)

    return Analysis(
        dependencies=tuple(dependencies.keys()),
        operator_names=operator_names,
        lookback=lookback,
        requires_full_day=has_cs,
        scope=_resolve_scope(has_ts=has_ts, has_cs=has_cs),
        output_schema=("value",),
        warnings=tuple(warnings),
    )


def _visit_let_block(
    node: LetBlockNode,
    dependencies: OrderedDict[str, None],
    operators: OrderedDict[str, None],
    locals_map: dict[str, int],
) -> int:
    scoped = dict(locals_map)
    max_binding_lookback = 0
    for binding in node.bindings:
        binding_lb = _visit_expression(binding.value, dependencies, operators, scoped)
        scoped[binding.name] = binding_lb
        max_binding_lookback = max(max_binding_lookback, binding_lb)
    body_lb = _visit_expression(node.body, dependencies, operators, scoped)
    return max(max_binding_lookback, body_lb)


def _visit_expression(
    node: ExpressionNode,
    dependencies: OrderedDict[str, None],
    operators: OrderedDict[str, None],
    local_lookbacks: dict[str, int] | None = None,
) -> int:
    locals_map = local_lookbacks if local_lookbacks is not None else {}
    lookback = 0
    match node:
        case IdentifierNode(name=name):
            if name in locals_map:
                return locals_map[name]
            dependencies.setdefault(name, None)
        case ColumnRefNode(dataset=dataset, column=column):
            dependencies.setdefault(f"{dataset}.{column}", None)
        case FeatureRefNode(name=name):
            dependencies.setdefault(name, None)
        case NumberNode() | StringNode():
            pass
        case UnaryOpNode(operand=operand):
            lookback = _visit_expression(operand, dependencies, operators, locals_map)
        case BinaryOpNode(left=left, right=right):
            lookback = max(
                _visit_expression(left, dependencies, operators, locals_map),
                _visit_expression(right, dependencies, operators, locals_map),
            )
        case CallNode(name=name, arguments=arguments):
            operators.setdefault(name, None)
            child_lookback = max(
                (
                    _visit_expression(argument, dependencies, operators, locals_map)
                    for argument in arguments
                ),
                default=0,
            )
            op_lookback = _extract_lookback(name, arguments)
            lookback = (
                child_lookback + op_lookback if op_lookback > 0 else child_lookback
            )
        case LetBlockNode():
            lookback = _visit_let_block(node, dependencies, operators, locals_map)
    return lookback


# ---------------------------------------------------------------------------
# Lightweight type checking
# ---------------------------------------------------------------------------


def _infer_type(node: ExpressionNode) -> _ExprType:
    """
    Infer the expression type of an AST node.

    This is a best-effort, compile-time approximation:
    - Column / feature / number references are treated as Float (the default
      for financial data columns).
    - String literals are String.
    - Function calls that return numeric values (most operators) are Float.
    - Binary arithmetic ops on Float operands produce Float.
    """
    if isinstance(node, StringNode):
        return _ExprType.STRING
    if isinstance(node, CallNode):
        return _infer_call_type(node.name, node.arguments)
    # NumberNode, IdentifierNode, ColumnRefNode, FeatureRefNode,
    # UnaryOpNode, BinaryOpNode all default to Float.
    return _ExprType.FLOAT


def _infer_call_type(name: str, arguments: tuple[ExpressionNode, ...]) -> _ExprType:
    """
    Infer the return type of a function call.

    if_else is special: it can return string or float depending on branches.
    Most other operators return Float.
    """
    _IF_ELSE_MIN_ARGS = 3
    if (
        name == "if_else"
        and len(arguments) >= _IF_ELSE_MIN_ARGS
        and (
            isinstance(arguments[1], StringNode) or isinstance(arguments[2], StringNode)
        )
    ):
        return _ExprType.STRING
    return _ExprType.FLOAT


def _check_types(
    node: ExpressionNode,
    warnings: list[AnalysisWarning],
) -> None:
    """Walk the AST and collect type mismatch warnings."""
    if isinstance(node, CallNode):
        _check_call_types(node, warnings)
        for argument in node.arguments:
            _check_types(argument, warnings)
    elif isinstance(node, UnaryOpNode):
        _check_types(node.operand, warnings)
    elif isinstance(node, BinaryOpNode):
        _check_types(node.left, warnings)
        _check_types(node.right, warnings)
    elif isinstance(node, LetBlockNode):
        for binding in node.bindings:
            _check_types(binding.value, warnings)
        _check_types(node.body, warnings)


def _check_call_types(
    node: CallNode,
    warnings: list[AnalysisWarning],
) -> None:
    """Check argument types for a function call node."""
    # Only check operators known to require a numeric first argument.
    if node.name not in _NUMERIC_FIRST_ARG_OPERATORS or not node.arguments:
        return

    first_arg = node.arguments[0]
    first_type = _infer_type(first_arg)
    if first_type is _ExprType.STRING:
        warnings.append(
            AnalysisWarning(
                message=(
                    f"operator '{node.name}' argument 0 expects numeric input, "
                    f"got string literal"
                ),
                error_code="W031_TYPE_MISMATCH",
            )
        )


def _resolve_scope(*, has_ts: bool, has_cs: bool) -> str:
    if has_ts and has_cs:
        return "mixed"
    if has_ts:
        return "ts"
    if has_cs:
        return "cs"
    return "scalar"


def _extract_lookback(name: str, arguments: tuple[ExpressionNode, ...]) -> int:
    """
    Extract lookback from windowed operators.

    Rolling and shift operators both align symmetrically on row ``T`` (input
    truncation is enforced by ``QueryClock``), so lookback equals the declared
    window/period without an artificial ``+ 1`` inflation.
    """
    if name not in _WINDOW_FUNCTIONS:
        return 0
    number_index = 1
    if name in {"ts_corr", "ts_cov"}:
        number_index = 2
    if len(arguments) <= number_index:
        return 0
    argument = arguments[number_index]
    if not isinstance(argument, NumberNode):
        return 0
    window = int(argument.value)
    if name in _ROLLING_WINDOW_FUNCTIONS or name in _SHIFT_ONLY_FUNCTIONS:
        return window
    return window
