"""ETF limit Polars expression helper matching ``ditto_kernel.microstructure``."""

from __future__ import annotations

import polars as pl

__all__ = ["etf_limit_expr"]


def etf_limit_expr(pre_close: pl.Expr, ratio: pl.Expr) -> tuple[pl.Expr, pl.Expr]:
    """``etf_price_limits`` as column expressions, for frames of bars."""

    def half_up(scaled: pl.Expr) -> pl.Expr:
        # ``round(6)`` clears binary noise so an exact half tick is recognised.
        return (((scaled * 1000.0).round(6) + 0.5).floor() / 1000.0).round(3)

    return half_up(pre_close * (1.0 + ratio)), half_up(pre_close * (1.0 - ratio))
