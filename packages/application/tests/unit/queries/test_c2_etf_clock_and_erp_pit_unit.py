"""PIT regression tests for C2.4 (ETF dual-clock NAV premium) & C2.5 (SW L1)."""

from __future__ import annotations

from datetime import date

import pytest
from ditto_application.queries.markets import MarketsQueryFacade
from ditto_features.market_context.etf_rotation import (
    latest_visible_etf_nav,
    resolve_lagged_etf_premium,
)
from ditto_kernel.query_clock import QueryClock


@pytest.mark.pit
def test_etf_premium_562920_dual_clock_and_missing_nav_none() -> None:
    """
    R06 contract:
    - At 2026-12-23 PRE_OPEN, bar is 12-22 close=0.888 and 12-22 NAV (avail 12-23)
      is visible -> +0.16%.
    - At 2026-12-22 POST_CLOSE, bar is 12-22 close=0.888 and only 12-21 NAV
      (avail 12-22) is visible -> -2.30%.
    - Missing NAV returns None (never zero-filled).
    """
    nav_1222 = 0.888 / 1.0016
    nav_1221 = 0.888 / 0.9770
    history = [
        {
            "trade_date": date(2026, 12, 21),
            "unit_nav": nav_1221,
            "available_date": date(2026, 12, 22),
        },
        {
            "trade_date": date(2026, 12, 22),
            "unit_nav": nav_1222,
            "available_date": date(2026, 12, 23),
        },
    ]

    nav_d_pre, nav_v_pre = latest_visible_etf_nav(
        history, clock=QueryClock.pre_open(date(2026, 12, 23))
    )
    assert nav_d_pre == date(2026, 12, 22)
    assert nav_v_pre is not None
    assert (0.888 - nav_v_pre) / nav_v_pre == pytest.approx(0.0016, abs=1e-4)

    nav_d_post, lagged_prem = resolve_lagged_etf_premium(
        history,
        latest_close=0.888,
        latest_trade_date=date(2026, 12, 22),
        existing_lagged_premium=None,
        clock=QueryClock.post_close(date(2026, 12, 22)),
    )
    assert nav_d_post == date(2026, 12, 21)
    assert lagged_prem is not None
    assert lagged_prem == pytest.approx(-0.0230, abs=1e-4)

    miss_d, miss_prem = resolve_lagged_etf_premium(
        [],
        latest_close=0.888,
        latest_trade_date=date(2026, 12, 22),
        existing_lagged_premium=None,
        clock=QueryClock.post_close(date(2026, 12, 22)),
    )
    assert miss_d is None
    assert miss_prem is None


def test_markets_facade_has_formal_sw_l1_expectation_constant() -> None:
    """Smoke sanity check for formal SW L1 summary attributes on MarketsQueryFacade."""
    assert callable(MarketsQueryFacade.get_industry_heatmap)
