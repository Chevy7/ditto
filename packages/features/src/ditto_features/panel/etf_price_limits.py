"""ETF up/down limit prices derived from a Lake v2 ``etf_daily`` bar."""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

import polars as pl

__all__ = [
    "DEFAULT_ETF_LIMIT_PCT",
    "etf_limit_expr",
    "etf_limit_pct",
    "etf_price_limits",
]

# Main board ETFs; the fallback when neither the bar nor the master has a ratio.
DEFAULT_ETF_LIMIT_PCT: Final[float] = 0.10
_TICK: Final[Decimal] = Decimal("0.001")


def etf_limit_pct(row_value: object, master_value: float | None) -> float:
    """The bar's valid ``limit_pct``, else the master's, else the default."""
    for candidate in (row_value, master_value):
        if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
            value = float(candidate)
            if math.isfinite(value) and 0 < value < 1:
                return value
    return DEFAULT_ETF_LIMIT_PCT


def etf_price_limits(
    pre_close: float, row_limit_pct: object, master_limit_pct: float | None = None
) -> tuple[float, float]:
    """
    ETF up/down limit prices: previous close ± the effective ratio, tick-rounded.

    ``etf_daily`` stores no exchange limit prices, so every consumer of the lake
    derives them here with one rule. The exchange rounds half up to the 0.001
    tick; a binary-float ``round`` puts about 3.7% of 10% down limits one tick
    low, which lets a locked limit-down sell through.
    """
    ratio = etf_limit_pct(row_limit_pct, master_limit_pct)
    if not math.isfinite(pre_close):
        return pre_close, pre_close
    previous = Decimal(str(pre_close))
    move = previous * Decimal(str(ratio))
    return _half_up(previous + move), _half_up(previous - move)


def _half_up(value: Decimal) -> float:
    return float(value.quantize(_TICK, rounding=ROUND_HALF_UP))


def etf_limit_expr(pre_close: pl.Expr, ratio: pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    """``etf_price_limits`` as column expressions, for frames of bars."""

    def half_up(scaled: pl.Expr) -> pl.Expr:
        # ``round(6)`` clears binary noise so an exact half tick is recognised.
        return (((scaled * 1000.0).round(6) + 0.5).floor() / 1000.0).round(3)

    return half_up(pre_close * (1.0 + ratio)), half_up(pre_close * (1.0 - ratio))
