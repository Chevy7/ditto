"""
Authoritative A-share & ETF unadjusted price-limit fallback derivation rules.

Single source of truth shared by execution-reality validation
(``ditto_execution.reality.ordinary_equity``), historical backtest lake loading
(``ditto_backtest.lake_provider``), and live Wave 2 / Paper auto-follow execution
bars.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from ditto_kernel.microstructure import etf_price_limits as _etf_price_limits

from ditto_execution.reality.price import round_to_tick

__all__ = [
    "compute_price_limit_bounds",
    "resolve_bar_price_limits",
]


def _optional_limit_number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    return None


def _band_tick(
    previous: float,
    band: Decimal,
    direction: int,
    *,
    tick_size: float,
    board_segment: str | None,
) -> float:
    raw = Decimal(str(previous)) * (1 + direction * band)
    if board_segment == "bse":
        return float(
            raw.quantize(
                Decimal(str(tick_size)),
                rounding=ROUND_FLOOR if direction > 0 else ROUND_CEILING,
            )
        )
    return round_to_tick(raw, tick_size)


def compute_price_limit_bounds(
    previous: float,
    limit_rate: float,
    *,
    tick_size: float,
    board_segment: str | None = None,
) -> dict[str, float]:
    """
    Compute exchange tick-rounded ``{"limit_up": ..., "limit_down": ...}`` bounds.

    Applies BSE floor/ceiling rounding when ``board_segment == "bse"`` and standard
    half-up tick rounding otherwise, enforcing at least one tick movement away from
    ``previous`` and a strict ``tick_size`` positive floor.
    """
    band = Decimal(str(limit_rate))
    bounds: dict[str, float] = {}
    for name, direction in (("limit_up", 1), ("limit_down", -1)):
        value = _band_tick(
            previous,
            band,
            direction,
            tick_size=tick_size,
            board_segment=board_segment,
        )
        if value == previous:
            value = round_to_tick(
                Decimal(str(previous)) + direction * Decimal(str(tick_size)),
                tick_size,
            )
        bounds[name] = max(tick_size, value)
    return bounds


def resolve_bar_price_limits(
    dataset: str,
    row: Mapping[str, object],
    *,
    master_limit_pct: float | None = None,
) -> tuple[float | None, float | None]:
    """
    Resolve unadjusted exchange price limits ``(limit_up, limit_down)`` for one bar.

    Prefers persisted ``up_limit`` / ``down_limit`` columns on both
    ``eq_bar_daily`` and ``etf_bar_daily``. For ETF bars lacking persisted limits,
    derives tick-rounded bounds from ``pre_close`` using ``price_limit_rate`` or
    ``master_limit_pct`` (falling back to the canonical 10% main-board ETF rate).
    """
    up_lim = _optional_limit_number(row.get("up_limit"))
    down_lim = _optional_limit_number(row.get("down_limit"))
    if dataset == "eq_bar_daily" or (up_lim is not None and down_lim is not None):
        return up_lim, down_lim
    pre_close = _optional_limit_number(row.get("pre_close"))
    if pre_close is None:
        return None, None
    return _etf_price_limits(pre_close, row.get("price_limit_rate"), master_limit_pct)
