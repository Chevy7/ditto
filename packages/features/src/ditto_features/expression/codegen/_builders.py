"""Operator tables, rolling window builder, and main dispatch for code generation."""

from __future__ import annotations

from collections.abc import Callable

import polars as pl

from ditto_features.expression.ast import CallNode, ExpressionNode
from ditto_features.expression.codegen._ast_arg_readers import (
    read_int_literal,
    require_positive,
)
from ditto_features.expression.codegen._cs_operators import (
    compile_cross_section,
    compile_grouped_cross_section,
)
from ditto_features.expression.codegen._scalar_operators import compile_scalar
from ditto_features.expression.codegen._ts_operators import compile_time_series_special
from ditto_features.expression.diagnostics import make_compile_error
from ditto_features.expression.registry import suggest_operator_names

type BinaryOperation = Callable[[pl.Expr, pl.Expr], pl.Expr]
type RollingBuilder = Callable[[pl.Expr, int], pl.Expr]

# ---------------------------------------------------------------------------
# Rolling window operator tables
# ---------------------------------------------------------------------------

_WINDOW_KIND_BY_NAME = {
    "ts_count": "count",
    "ts_max": "max",
    "ts_mean": "mean",
    "ts_median": "median",
    "ts_min": "min",
    "ts_std": "std",
    "ts_sum": "sum",
    "ts_var": "var",
}

# Rolling builders operate directly on [T - window + 1, T]; PIT input truncation
# is governed centrally by QueryClock(as_of_date, phase).
_ROLLING_BUILDERS: dict[str, RollingBuilder] = {
    "count": lambda expr, window: (
        expr.is_not_null()
        .cast(pl.Int64)
        .rolling_sum(window_size=window, min_samples=window)
    ),
    "max": lambda expr, window: expr.rolling_max(
        window_size=window,
        min_samples=window,
    ),
    "mean": lambda expr, window: expr.rolling_mean(
        window_size=window,
        min_samples=window,
    ),
    "median": lambda expr, window: expr.rolling_median(
        window_size=window,
        min_samples=window,
    ),
    "min": lambda expr, window: expr.rolling_min(
        window_size=window,
        min_samples=window,
    ),
    "std": lambda expr, window: expr.rolling_std(
        window_size=window,
        min_samples=window,
    ),
    "sum": lambda expr, window: expr.rolling_sum(
        window_size=window,
        min_samples=window,
    ),
    "var": lambda expr, window: expr.rolling_var(
        window_size=window,
        min_samples=window,
    ),
}


# ---------------------------------------------------------------------------
# Rolling window builder
# ---------------------------------------------------------------------------


def _rolling(
    argument: pl.Expr,
    raw_arguments: tuple[ExpressionNode, ...],
    index: int,
    kind: str,
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    """
    Construct a symmetric rolling expression over ``[T - window + 1, T]``.

    Input visibility truncation is enforced upstream by ``QueryClock``, keeping
    rolling windows consistent with ``ts_delay``, ``ts_delta``, ``ts_pct_change``,
    and scalar expressions on row ``T``.
    """
    window = read_int_literal(raw_arguments, index, source=source)

    require_positive(window, raw_arguments[index].span, source=source)
    builder = _ROLLING_BUILDERS.get(kind)
    if builder is None:
        raise make_compile_error(
            source=source,
            message=f"unsupported rolling kind: {kind}",
            error_code="E021_UNKNOWN_OPERATOR",
            span=raw_arguments[index].span,
        )
    return builder(argument, window).over(entity_keys)


# ---------------------------------------------------------------------------
# Main dispatch
# ---------------------------------------------------------------------------


def compile_call(
    *,
    node: CallNode,
    arguments: tuple[pl.Expr, ...],
    entity_keys: list[str],
    time_keys: list[str],
    source: str,
    eligible: pl.Expr | None = None,
) -> pl.Expr:
    """
    表达式算子编译主调度入口。

    按优先级依次尝试：特殊时序算子 → 滚动窗口算子 → 截面算子 →
    分组截面算子 → 标量算子。若均不匹配则抛出
    ``E021_UNKNOWN_OPERATOR`` 编译错误。

    Args:
        node: 原始调用节点，保留名称、参数与诊断位置。
        arguments: 已编译的 Polars 表达式参数列表。
        entity_keys: 实体分组键（如 ``["instrument_id"]``）。
        time_keys: 时间分组键（如 ``["trade_date"]``）。
        source: 源表达式文本（用于错误信息）。
        eligible: 可选的当日截面成员资格。

    Returns:
        编译后的 Polars 表达式。

    Raises:
        CompileError: 算子未知或参数不合法时。

    """
    name, raw_arguments, span = node.name, node.arguments, node.span
    ts_special = compile_time_series_special(
        name=name,
        arguments=arguments,
        raw_arguments=raw_arguments,
        entity_keys=entity_keys,
        source=source,
    )
    if ts_special is not None:
        return ts_special

    window_kind = _WINDOW_KIND_BY_NAME.get(name)
    if window_kind is not None:
        return _rolling(
            arguments[0],
            raw_arguments,
            1,
            window_kind,
            entity_keys,
            source=source,
        )

    if eligible is not None and (name.startswith("cs_") or name.startswith("group_")):
        arguments = (
            pl.when(eligible).then(arguments[0]).otherwise(None),
            *arguments[1:],
        )
    cross_section = compile_cross_section(
        name=name,
        arguments=arguments,
        raw_arguments=raw_arguments,
        source=source,
        time_keys=time_keys,
    )
    if cross_section is None:
        cross_section = compile_grouped_cross_section(
            name=name,
            arguments=arguments,
            time_keys=time_keys,
        )
    if cross_section is not None:
        if name == "cs_fill_industry_median":
            if eligible is not None:
                return pl.when(eligible).then(cross_section).otherwise(None)
            return cross_section
        # Missing or non-finite input is not a valid observation, even when the
        # group sum/std is zero.
        finite_input = (
            arguments[0].is_not_null()
            & arguments[0].cast(pl.Float64, strict=False).is_finite()
        )
        return pl.when(finite_input).then(cross_section).otherwise(None)

    scalar = compile_scalar(
        name=name,
        arguments=arguments,
        raw_arguments=raw_arguments,
        source=source,
    )
    if scalar is not None:
        return scalar

    raise make_compile_error(
        source=source,
        message=f"unknown operator '{name}'",
        error_code="E021_UNKNOWN_OPERATOR",
        span=span,
        suggestions=suggest_operator_names(name),
    )
