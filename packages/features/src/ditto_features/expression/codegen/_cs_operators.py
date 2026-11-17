"""Cross-section operator builders for code generation."""

from __future__ import annotations

import polars as pl

from ditto_features.expression.ast import ExpressionNode, StringNode
from ditto_features.expression.codegen._helpers import (
    read_float_literal,
    read_int_literal,
)

__all__ = ["compile_cross_section", "compile_grouped_cross_section"]

# cs_winsorize sigma 模式默认标准差倍数
_DEFAULT_WINSORIZE_SIGMA = 3

# ---------------------------------------------------------------------------
# Cross-section operators
# ---------------------------------------------------------------------------


def compile_cross_section(
    *,
    name: str,
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    source: str,
    time_keys: list[str],
    eligible: pl.Expr | None = None,
) -> pl.Expr | None:
    if name == "cs_rank":
        return _compile_rank(arguments[0], [pl.col(key) for key in time_keys], eligible)
    if name == "cs_scale":
        denominator = arguments[0].abs().sum().over(time_keys)
        return pl.when(denominator == 0).then(0.0).otherwise(arguments[0] / denominator)
    if name == "cs_zscore":
        mean = arguments[0].mean().over(time_keys)
        std = arguments[0].std().over(time_keys)
        return pl.when(std == 0).then(0.0).otherwise((arguments[0] - mean) / std)
    if name == "cs_demean":
        return arguments[0] - arguments[0].mean().over(time_keys)
    if name == "cs_winsorize":
        return _compile_cs_winsorize(arguments, raw_arguments, source, time_keys)
    return None


def _compile_rank(
    argument: pl.Expr, group_keys: list[pl.Expr], eligible: pl.Expr | None = None
) -> pl.Expr:
    """Rank an already evaluated argument within its current groups."""
    group_size = (eligible.sum() if eligible is not None else pl.len()).over(group_keys)
    return (
        argument.rank(method="ordinal").over(group_keys).cast(pl.Float64) / group_size
    )


def _compile_cs_winsorize(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    source: str,
    time_keys: list[str],
) -> pl.Expr:
    """Compile cs_winsorize with sigma or quantile mode."""
    _first, *remaining = raw_arguments
    if remaining and isinstance(remaining[0], StringNode):
        method_node = remaining[0]
        if method_node.value == "quantile":
            lower = read_float_literal(raw_arguments, 2, source=source)
            upper = read_float_literal(raw_arguments, 3, source=source)
            q_lo = arguments[0].quantile(lower).over(time_keys)
            q_hi = arguments[0].quantile(upper).over(time_keys)
            return arguments[0].clip(q_lo, q_hi)
    # Sigma mode (default)
    mean = arguments[0].mean().over(time_keys)
    std = arguments[0].std().over(time_keys)
    n_sigma = _DEFAULT_WINSORIZE_SIGMA
    if remaining:
        n_sigma = read_int_literal(raw_arguments, 1, source=source)
    return arguments[0].clip(mean - n_sigma * std, mean + n_sigma * std)


# ---------------------------------------------------------------------------
# Grouped cross-section operators
# ---------------------------------------------------------------------------


def compile_grouped_cross_section(
    *,
    name: str,
    arguments: tuple[pl.Expr, ...],
    time_keys: list[str],
    eligible: pl.Expr | None = None,
) -> pl.Expr | None:
    if name not in {"group_rank", "group_zscore"}:
        return None
    groups = [*[pl.col(key) for key in time_keys], arguments[1]]
    if name == "group_rank":
        return _compile_rank(arguments[0], groups, eligible)
    if name == "group_zscore":
        mean = arguments[0].mean().over(groups)
        std = arguments[0].std().over(groups)
        return pl.when(std == 0).then(0.0).otherwise((arguments[0] - mean) / std)
    return None
