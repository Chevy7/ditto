"""Time-series special operator builders for code generation (100% native Polars)."""

from __future__ import annotations

from collections.abc import Callable

import polars as pl

from ditto_features.expression.ast import ExpressionNode
from ditto_features.expression.codegen._polars_expr_ops import read_window_at
from ditto_features.expression.diagnostics import make_compile_error

__all__ = ["compile_time_series_special"]

_ZERO_STD_TOLERANCE = 1e-12
_MIN_REGRESSION_WINDOW = 2

# ---------------------------------------------------------------------------
# Time-series special operators
# ---------------------------------------------------------------------------


def _ts_delay(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    period = read_window_at(raw_arguments, 1, source=source)
    return arguments[0].shift(period).over(entity_keys)


def _ts_delta(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    period = read_window_at(raw_arguments, 1, source=source)
    return arguments[0] - arguments[0].shift(period).over(entity_keys)


def _ts_pct_change(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    period = read_window_at(raw_arguments, 1, source=source)
    shifted = arguments[0].shift(period).over(entity_keys)
    return pl.when(shifted == 0).then(None).otherwise((arguments[0] / shifted) - 1)


def _ts_rank(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    window = read_window_at(raw_arguments, 1, source=source)
    return arguments[0].rolling_rank(window_size=window, min_samples=window).cast(
        pl.Float64
    ).over(entity_keys) / float(window)


def _ts_argmax(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    """Native vectorized rolling argmax over ``[T - window + 1, T]``."""
    window = read_window_at(raw_arguments, 1, source=source)
    expr = arguments[0]
    window_list = pl.concat_list([expr.shift(k) for k in range(window - 1, -1, -1)])
    valid_count = (
        expr.is_not_null()
        .cast(pl.Int64)
        .rolling_sum(window_size=window, min_samples=window)
    )
    return (
        pl.when(valid_count == window)
        .then(window_list.list.arg_max().cast(pl.Int64))
        .otherwise(None)
        .over(entity_keys)
    )


def _ts_argmin(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    """Native vectorized rolling argmin over ``[T - window + 1, T]``."""
    window = read_window_at(raw_arguments, 1, source=source)
    expr = arguments[0]
    window_list = pl.concat_list([expr.shift(k) for k in range(window - 1, -1, -1)])
    valid_count = (
        expr.is_not_null()
        .cast(pl.Int64)
        .rolling_sum(window_size=window, min_samples=window)
    )
    return (
        pl.when(valid_count == window)
        .then(window_list.list.arg_min().cast(pl.Int64))
        .otherwise(None)
        .over(entity_keys)
    )


def _ts_corr(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    window = read_window_at(raw_arguments, 2, source=source)
    return pl.rolling_corr(
        arguments[0],
        arguments[1],
        window_size=window,
        min_samples=window,
    ).over(entity_keys)


def _ts_cov(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    window = read_window_at(raw_arguments, 2, source=source)
    return pl.rolling_cov(
        arguments[0],
        arguments[1],
        window_size=window,
        min_samples=window,
    ).over(entity_keys)


def _ts_ema(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    window = read_window_at(raw_arguments, 1, source=source)
    return arguments[0].ewm_mean(span=window, min_samples=1).over(entity_keys)


def _ts_decay_linear(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    """Native vectorized linearly weighted moving average over window."""
    window = read_window_at(raw_arguments, 1, source=source)
    weights = [float(i) for i in range(1, window + 1)]
    return (
        arguments[0]
        .rolling_mean(window_size=window, weights=weights, min_samples=window)
        .over(entity_keys)
    )


def _require_min_window(
    name: str,
    window: int,
    raw_arguments: tuple[ExpressionNode, ...],
    source: str,
    *,
    min_window: int = _MIN_REGRESSION_WINDOW,
) -> None:
    if window < min_window:
        raise make_compile_error(
            source=source,
            message=f"{name} window must be >= {min_window}, got {window}",
            error_code="E033_INVALID_LITERAL",
            span=raw_arguments[1].span,
        )


def _ols_slope_weights(window: int) -> tuple[list[float], float]:
    """Return fixed linear OLS slope weights and sum of squared time deviations."""
    t_mean = (window - 1) / 2.0
    s_tt = float(window * (window * window - 1)) / 12.0
    weights = [(float(k) - t_mean) / s_tt for k in range(window)]
    return weights, s_tt


def _ts_slope(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    """Native vectorized rolling OLS slope over ``[T - window + 1, T]``."""
    window = read_window_at(raw_arguments, 1, source=source)
    _require_min_window("ts_slope", window, raw_arguments, source)
    weights, _ = _ols_slope_weights(window)
    expr_f = arguments[0].cast(pl.Float64, strict=False)
    return expr_f.rolling_sum(
        window_size=window, weights=weights, min_samples=window
    ).over(entity_keys)


def _rolling_spread(expr_f: pl.Expr, window: int) -> pl.Expr:
    """Exact comparison-based window range (immune to sliding-sum cancellation)."""
    return expr_f.rolling_max(
        window_size=window, min_samples=window
    ) - expr_f.rolling_min(window_size=window, min_samples=window)


def _ts_r2(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    """Native vectorized rolling OLS R-squared over ``[T - window + 1, T]``."""
    window = read_window_at(raw_arguments, 1, source=source)
    _require_min_window("ts_r2", window, raw_arguments, source)
    weights, s_tt = _ols_slope_weights(window)
    expr_f = arguments[0].cast(pl.Float64, strict=False)
    slope = expr_f.rolling_sum(window_size=window, weights=weights, min_samples=window)
    var_x = expr_f.rolling_var(window_size=window, min_samples=window)
    s_xx = var_x * float(window - 1)
    spread = _rolling_spread(expr_f, window)
    raw_r2 = (slope * slope * s_tt / s_xx).clip(0.0, 1.0)
    return (
        pl.when(s_xx.is_null() | slope.is_null() | spread.is_null())
        .then(None)
        .when((s_xx <= _ZERO_STD_TOLERANCE) | (spread <= _ZERO_STD_TOLERANCE))
        .then(0.0)
        .otherwise(raw_r2)
        .over(entity_keys)
    )


def _ts_skew(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    """Native vectorized rolling skewness with zero-variance & non-finite guards."""
    window = read_window_at(raw_arguments, 1, source=source)
    _require_min_window("ts_skew", window, raw_arguments, source)
    expr_f = arguments[0].cast(pl.Float64, strict=False)
    skew = expr_f.rolling_skew(window_size=window, min_samples=window)
    std = expr_f.rolling_std(window_size=window, min_samples=window)
    spread = _rolling_spread(expr_f, window)
    return (
        pl.when(
            std.is_null()
            | (std <= _ZERO_STD_TOLERANCE)
            | spread.is_null()
            | (spread <= _ZERO_STD_TOLERANCE)
            | skew.is_null()
            | ~skew.is_finite()
        )
        .then(None)
        .otherwise(skew)
        .over(entity_keys)
    )


def _ts_zscore(
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr:
    """Native vectorized rolling z-score with zero-std guard."""
    window = read_window_at(raw_arguments, 1, source=source)
    _require_min_window("ts_zscore", window, raw_arguments, source)
    expr_f = arguments[0].cast(pl.Float64, strict=False)
    mean = expr_f.rolling_mean(window_size=window, min_samples=window)
    std = expr_f.rolling_std(window_size=window, min_samples=window)
    spread = _rolling_spread(expr_f, window)
    return (
        pl.when(std.is_null() | expr_f.is_null() | spread.is_null())
        .then(None)
        .when((std <= _ZERO_STD_TOLERANCE) | (spread <= _ZERO_STD_TOLERANCE))
        .then(0.0)
        .otherwise((expr_f - mean) / std)
        .over(entity_keys)
    )


# ---------------------------------------------------------------------------
# Dispatch table
# ---------------------------------------------------------------------------

type _TsSpecialFn = Callable[
    [tuple[pl.Expr, ...], tuple[ExpressionNode, ...], list[str], str],
    pl.Expr,
]

_TS_SPECIAL_DISPATCH: dict[str, _TsSpecialFn] = {
    "ts_delay": _ts_delay,
    "ts_delta": _ts_delta,
    "ts_pct_change": _ts_pct_change,
    "ts_rank": _ts_rank,
    "ts_argmax": _ts_argmax,
    "ts_argmin": _ts_argmin,
    "ts_corr": _ts_corr,
    "ts_cov": _ts_cov,
    "ts_ema": _ts_ema,
    "ts_decay_linear": _ts_decay_linear,
    "ts_slope": _ts_slope,
    "ts_r2": _ts_r2,
    "ts_skew": _ts_skew,
    "ts_zscore": _ts_zscore,
}


def compile_time_series_special(
    *,
    name: str,
    arguments: tuple[pl.Expr, ...],
    raw_arguments: tuple[ExpressionNode, ...],
    entity_keys: list[str],
    source: str,
) -> pl.Expr | None:
    handler = _TS_SPECIAL_DISPATCH.get(name)
    if handler is None:
        return None
    return handler(arguments, raw_arguments, entity_keys, source)
