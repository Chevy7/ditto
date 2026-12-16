"""Unit and Hypothesis property tests for 6-style Carino attribution."""

from __future__ import annotations

import math

import pytest
from ditto_analysis.review_cockpit.brinson import (
    StyleAttributionPeriodInput,
    compute_style_attribution,
)
from hypothesis import given, settings
from hypothesis import strategies as st

_STYLES = ("size", "beta", "momentum", "volatility", "value", "liquidity")


def test_style_attribution_empty_and_single_period_worked_example() -> None:
    empty = compute_style_attribution(())
    assert empty.periods_count == 0
    assert empty.excess_return == 0.0
    assert empty.styles == ()

    # Single period: rp=5%, rb=2% => excess=3%.
    # industry=+0.5%, styles sum=+1.6% => specific must be +0.9%.
    period = StyleAttributionPeriodInput(
        period_label="2025-01-10",
        portfolio_return=0.05,
        benchmark_return=0.02,
        industry_contribution=0.005,
        style_contributions={
            "size": 0.008,
            "beta": 0.004,
            "momentum": 0.006,
            "volatility": -0.003,
            "value": 0.002,
            "liquidity": -0.001,
        },
        style_active_exposures={
            "size": -0.6,
            "beta": 0.3,
            "momentum": 0.5,
            "volatility": -0.2,
            "value": 0.4,
            "liquidity": -0.1,
        },
    )
    rep = compute_style_attribution([period])
    assert rep.periods_count == 1
    assert rep.portfolio_return == pytest.approx(0.05, abs=1e-12)
    assert rep.benchmark_return == pytest.approx(0.02, abs=1e-12)
    assert rep.excess_return == pytest.approx(0.03, abs=1e-12)
    assert rep.industry_contribution == pytest.approx(0.005, abs=1e-12)
    assert rep.style_total_contribution == pytest.approx(0.016, abs=1e-12)
    assert rep.specific_contribution == pytest.approx(0.009, abs=1e-12)
    assert rep.residual_error <= 1e-10
    assert [s.style for s in rep.styles] == list(_STYLES)
    size_item = next(s for s in rep.styles if s.style == "size")
    assert size_item.avg_active_exposure == pytest.approx(-0.6, abs=1e-12)
    assert size_item.contribution == pytest.approx(0.008, abs=1e-12)


@given(
    st.lists(
        st.tuples(
            st.floats(
                min_value=-0.09, max_value=0.09, allow_nan=False, allow_infinity=False
            ),
            st.floats(
                min_value=-0.09, max_value=0.09, allow_nan=False, allow_infinity=False
            ),
            st.floats(
                min_value=-0.03, max_value=0.03, allow_nan=False, allow_infinity=False
            ),
            st.lists(
                st.floats(
                    min_value=-0.02,
                    max_value=0.02,
                    allow_nan=False,
                    allow_infinity=False,
                ),
                min_size=6,
                max_size=6,
            ),
            st.lists(
                st.floats(
                    min_value=-2.0, max_value=2.0, allow_nan=False, allow_infinity=False
                ),
                min_size=6,
                max_size=6,
            ),
        ),
        min_size=1,
        max_size=15,
    )
)
@settings(max_examples=60)
def test_style_attribution_multi_period_carino_closure_property(
    raw_periods: list[tuple[float, float, float, list[float], list[float]]],
) -> None:
    """Carino linking closes industry + 6 styles + specific == R_p - R_b."""
    periods = [
        StyleAttributionPeriodInput(
            period_label=f"P{idx}",
            portfolio_return=rp,
            benchmark_return=rb,
            industry_contribution=ind_c,
            style_contributions=dict(zip(_STYLES, sc_vals, strict=True)),
            style_active_exposures=dict(zip(_STYLES, exp_vals, strict=True)),
        )
        for idx, (rp, rb, ind_c, sc_vals, exp_vals) in enumerate(raw_periods)
    ]
    rep = compute_style_attribution(periods)

    expected_rp = math.prod(1.0 + rp for rp, *_ in raw_periods) - 1.0
    expected_rb = math.prod(1.0 + rb for _, rb, *_ in raw_periods) - 1.0
    expected_excess = expected_rp - expected_rb

    assert rep.portfolio_return == pytest.approx(expected_rp, abs=1e-11)
    assert rep.benchmark_return == pytest.approx(expected_rb, abs=1e-11)
    assert rep.excess_return == pytest.approx(expected_excess, abs=1e-11)
    assert rep.style_total_contribution == pytest.approx(
        sum(s.contribution for s in rep.styles), abs=1e-12
    )
    total_attributed = (
        rep.industry_contribution
        + rep.style_total_contribution
        + rep.specific_contribution
    )
    assert abs(total_attributed - expected_excess) <= 1e-10
    assert rep.residual_error <= 1e-10
