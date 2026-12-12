"""Time-series special operator builders for code generation (100% native Polars)."""

from __future__ import annotations

from collections.abc import Callable

import polars as pl

from ditto_features.expression.ast import ExpressionNode
from ditto_features.expression.codegen._helpers import read_window_at

__all__ = ["compile_time_series_special"]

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
