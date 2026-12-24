"""Unit tests for authoritative exchange price-limit derivation rules."""

from __future__ import annotations

import math

import pytest
from ditto_execution.reality.price_limits import (
    compute_price_limit_bounds,
    resolve_bar_price_limits,
)


@pytest.mark.unit
def test_compute_price_limit_bounds_rounding_floors_and_bse() -> None:
    # Main-board stock (10%, 0.01 tick, half-up)
    assert compute_price_limit_bounds(10.0, 0.10, tick_size=0.01) == {
        "limit_up": 11.0,
        "limit_down": 9.0,
    }
    # BSE stock (30%, 0.01 tick, floor on up / ceil on down)
    assert compute_price_limit_bounds(
        10.01, 0.30, tick_size=0.01, board_segment="bse"
    ) == {"limit_up": 13.01, "limit_down": 7.01}
    # Tiny price enforces >= 1-tick movement and positive tick_size floor
    assert compute_price_limit_bounds(0.001, 0.10, tick_size=0.001) == {
        "limit_up": 0.002,
        "limit_down": 0.001,
    }
    # ETF half-tick rounding parity (0.205 * 0.90 = 0.1845 -> 0.185)
    assert compute_price_limit_bounds(0.205, 0.10, tick_size=0.001) == {
        "limit_up": 0.226,
        "limit_down": 0.185,
    }


@pytest.mark.unit
@pytest.mark.parametrize(
    ("previous", "limit_rate", "tick_size"),
    [
        (0.0, 0.10, 0.01),
        (-5.0, 0.10, 0.01),
        (math.nan, 0.10, 0.01),
        (math.inf, 0.10, 0.01),
        (10.0, 0.0, 0.01),
        (10.0, math.nan, 0.01),
        (10.0, 0.10, 0.0),
        (10.0, 0.10, math.nan),
    ],
)
def test_compute_price_limit_bounds_rejects_non_finite_or_non_positive(
    previous: float,
    limit_rate: float,
    tick_size: float,
) -> None:
    with pytest.raises(ValueError):
        compute_price_limit_bounds(previous, limit_rate, tick_size=tick_size)


@pytest.mark.unit
def test_resolve_bar_price_limits_rejects_nan_or_zero_persisted_values() -> None:
    # ETF row with NaN/zero persisted limits falls back cleanly to pre_close + rate
    up, down = resolve_bar_price_limits(
        "etf_bar_daily",
        {
            "up_limit": math.nan,
            "down_limit": 0.0,
            "pre_close": 0.205,
            "price_limit_rate": 0.10,
        },
    )
    assert (up, down) == (0.226, 0.185)

    # ETF row with master_limit_rate override (20%)
    up20, down20 = resolve_bar_price_limits(
        "etf_bar_daily",
        {"pre_close": 2.0},
        master_limit_rate=0.20,
    )
    assert (up20, down20) == (2.4, 1.6)

    # Non-positive / NaN pre_close fails closed to (None, None)
    assert resolve_bar_price_limits(
        "etf_bar_daily",
        {"up_limit": math.nan, "down_limit": math.nan, "pre_close": math.nan},
    ) == (None, None)
    assert resolve_bar_price_limits(
        "etf_bar_daily",
        {"pre_close": 0.0},
    ) == (None, None)
    # Equity row with NaN persisted limit returns None (never passes NaN to matcher)
    assert resolve_bar_price_limits(
        "eq_bar_daily",
        {"up_limit": math.nan, "down_limit": 0.0, "pre_close": 10.0},
    ) == (None, None)
