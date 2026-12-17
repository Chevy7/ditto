"""ETF up/down limit prices derived from a Lake v2 ``etf_daily`` bar."""

from __future__ import annotations

import math
from typing import Final

__all__ = ["DEFAULT_ETF_LIMIT_PCT", "etf_limit_pct", "etf_price_limits"]

# Main board ETFs; the fallback when neither the bar nor the master has a ratio.
DEFAULT_ETF_LIMIT_PCT: Final[float] = 0.10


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
    derives them here with one rule.
    """
    ratio = etf_limit_pct(row_limit_pct, master_limit_pct)
    return round(pre_close * (1.0 + ratio), 3), round(pre_close * (1.0 - ratio), 3)
