"""Cross-section operator builders for code generation."""

from __future__ import annotations

import polars as pl

from ditto_features.expression.ast import ExpressionNode, StringNode
from ditto_features.expression.codegen._helpers import read_float_literal
from ditto_features.expression.diagnostics import make_compile_error

__all__ = ["compile_cross_section", "compile_grouped_cross_section"]

# cs_winsorize sigma mode default standard-deviation multiple
_DEFAULT_WINSORIZE_SIGMA = 3.0
_QUANTILE_MODE_ARITY = 4
_SIGMA_MODE_MAX_ARITY = 2


def _finite_values(argument: pl.Expr) -> pl.Expr:
    """Mask NaN/Inf to null so cross-sectional reductions are never poisoned."""
    as_float = argument.cast(pl.Float64, strict=False)
    return pl.when(as_float.is_finite()).then(as_float).otherwise(None)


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
) -> pl.Expr | None:
    if name == "cs_rank":
        return _compile_rank(arguments[0], [pl.col(key) for key in time_keys])
    if name == "cs_scale":
        values = _finite_values(arguments[0])
        denominator = values.abs().sum().over(time_keys)
        return pl.when(denominator == 0).then(0.0).otherwise(values / denominator)
    if name == "cs_zscore":
        values = _finite_values(arguments[0])
        mean = values.mean().over(time_keys)
        std = values.std().over(time_keys)
        return (
            pl.when(std.is_null() | (std == 0))
            .then(0.0)
            .otherwise((values - mean) / std)
        )
    if name == "cs_demean":
        values = _finite_values(arguments[0])
        return values - values.mean().over(time_keys)
    if name == "cs_winsorize":
        return _compile_cs_winsorize(arguments, raw_arguments, source, time_keys)
    return None


def _compile_rank(argument: pl.Expr, group_keys: list[pl.Expr]) -> pl.Expr:
    """Normalize average ranks by the number of eligible finite inputs."""
    values = _finite_values(argument)
    return values.rank(method="average").over(group_keys) / values.count().over(
        group_keys
    )


def _compile_cs_winsorize(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    source: str,
    time_keys: list[str],
) -> pl.Expr:
    """Compile cs_winsorize with float sigma or quantile mode."""
    values = _finite_values(arguments[0])
    _first, *remaining = raw_arguments
    if remaining and isinstance(remaining[0], StringNode):
        method_node = remaining[0]
        if method_node.value == "quantile":
            if len(raw_arguments) != _QUANTILE_MODE_ARITY:
                raise make_compile_error(
                    source=source,
                    message=(
                        "cs_winsorize quantile mode requires 4 arguments: "
                        "(expr, 'quantile', lower, upper)"
                    ),
                    error_code="E032_ARGUMENT_ARITY",
                    span=method_node.span,
                )
            lower = read_float_literal(raw_arguments, 2, source=source)
            upper = read_float_literal(raw_arguments, 3, source=source)
            if not (0.0 <= lower < upper <= 1.0):
                raise make_compile_error(
                    source=source,
                    message=(
                        f"cs_winsorize quantile bounds must satisfy "
                        f"0 <= lower < upper <= 1, got ({lower}, {upper})"
                    ),
                    error_code="E033_INVALID_LITERAL",
                    span=raw_arguments[2].span,
                )
            q_lo = values.quantile(lower).over(time_keys)
            q_hi = values.quantile(upper).over(time_keys)
            return values.clip(q_lo, q_hi)
        raise make_compile_error(
            source=source,
            message=(
                f"unknown cs_winsorize mode '{method_node.value}'; "
                f"expected 'quantile' or numeric sigma"
            ),
            error_code="E033_INVALID_LITERAL",
            span=method_node.span,
        )

    # Sigma mode (default): preserves fractional sigma (e.g. 2.5)
    if len(raw_arguments) > _SIGMA_MODE_MAX_ARITY:
        raise make_compile_error(
            source=source,
            message="cs_winsorize sigma mode accepts at most 2 arguments",
            error_code="E032_ARGUMENT_ARITY",
            span=raw_arguments[2].span,
        )
    n_sigma = _DEFAULT_WINSORIZE_SIGMA
    if remaining:
        n_sigma = read_float_literal(raw_arguments, 1, source=source)
        if n_sigma <= 0.0:
            raise make_compile_error(
                source=source,
                message=f"cs_winsorize sigma must be > 0, got {n_sigma}",
                error_code="E033_INVALID_LITERAL",
                span=raw_arguments[1].span,
            )

    mean = values.mean().over(time_keys)
    std = values.std().over(time_keys)
    return (
        pl.when(std.is_not_null() & (std > 0))
        .then(values.clip(mean - n_sigma * std, mean + n_sigma * std))
        .otherwise(values)
    )


# ---------------------------------------------------------------------------
# Grouped cross-section operators
# ---------------------------------------------------------------------------


def compile_grouped_cross_section(
    *,
    name: str,
    arguments: tuple[pl.Expr, ...],
    time_keys: list[str],
) -> pl.Expr | None:
    if name not in {"group_rank", "group_zscore"}:
        return None
    groups = [*[pl.col(key) for key in time_keys], arguments[1]]
    if name == "group_rank":
        return _compile_rank(arguments[0], groups)
    if name == "group_zscore":
        values = _finite_values(arguments[0])
        mean = values.mean().over(groups)
        std = values.std().over(groups)
        return (
            pl.when(std.is_null() | (std == 0))
            .then(0.0)
            .otherwise((values - mean) / std)
        )
    return None
