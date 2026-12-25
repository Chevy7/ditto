"""
Authoritative A-share & ETF unadjusted price-limit fallback derivation rules.

Single source of truth shared by execution-reality validation
(``ditto_execution.reality.ordinary_equity``), historical backtest lake loading
(``ditto_application.processes.backtest_lake``), and live Wave 2 / Paper
auto-follow execution bars.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from ditto_kernel.microstructure import etf_limit_pct as _etf_limit_pct

from ditto_execution.reality.price import round_to_tick

__all__ = [
    "compute_price_limit_bounds",
    "resolve_bar_price_limits",
]

_ETF_TICK_SIZE: float = 0.001


def _optional_limit_number(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        val = float(value)
        if math.isfinite(val) and val > 0.0:
            return val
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
    if not (math.isfinite(previous) and previous > 0.0):
        raise ValueError(
            f"previous close must be finite and positive, got {previous!r}"
        )
    if not (math.isfinite(limit_rate) and limit_rate > 0.0):
        raise ValueError(f"limit_rate must be finite and positive, got {limit_rate!r}")
    if not (math.isfinite(tick_size) and tick_size > 0.0):
        raise ValueError(f"tick_size must be finite and positive, got {tick_size!r}")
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
    master_limit_rate: float | None = None,
) -> tuple[float | None, float | None]:
    """
    Resolve unadjusted exchange price limits ``(limit_up, limit_down)`` for one bar.

    Prefers finite positive ``up_limit`` / ``down_limit`` columns on both
    ``eq_bar_daily`` and ``etf_bar_daily``. For ETF bars lacking valid persisted
    limits, derives tick-rounded bounds from ``pre_close`` through
    ``compute_price_limit_bounds`` using ``price_limit_rate`` or
    ``master_limit_rate`` (falling back to the canonical 10% main-board ETF rate).
    """
    up_lim = _optional_limit_number(row.get("up_limit"))
    down_lim = _optional_limit_number(row.get("down_limit"))
    if dataset == "eq_bar_daily" or (up_lim is not None and down_lim is not None):
        return up_lim, down_lim
    pre_close = _optional_limit_number(row.get("pre_close"))
    if pre_close is None:
        return None, None
    resolved_rate = _etf_limit_pct(row.get("price_limit_rate"), master_limit_rate)
    bounds = compute_price_limit_bounds(
        pre_close,
        resolved_rate,
        tick_size=_ETF_TICK_SIZE,
    )
    return bounds["limit_up"], bounds["limit_down"]
