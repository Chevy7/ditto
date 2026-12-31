"""Hypothesis property tests for Brinson-Fachler closure and exact 1R trade replay."""

from __future__ import annotations

import math
from datetime import date, timedelta

import pytest
from ditto_analysis.review_cockpit.brinson import (
    BrinsonBucketInput,
    BrinsonPeriodInput,
    compute_brinson_attribution,
)
from ditto_analysis.review_cockpit.trade_replay import (
    OhlcBar,
    TradeReplayInput,
    compute_trade_replay_metrics,
)
from hypothesis import given, settings
from hypothesis import strategies as st

_BUCKETS = ("电子", "银行", "医药生物", "食品饮料")


@st.composite
def _brinson_periods(draw: st.DrawFn) -> list[BrinsonPeriodInput]:
    n_periods = draw(st.integers(min_value=1, max_value=4))
    periods: list[BrinsonPeriodInput] = []
    for idx in range(n_periods):
        p_raw = [
            draw(
                st.floats(
                    min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False
                )
            )
            for _ in _BUCKETS
        ]
        b_raw = [
            draw(
                st.floats(
                    min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False
                )
            )
            for _ in _BUCKETS
        ]
        p_sum = sum(p_raw)
        b_sum = sum(b_raw)
        # Allow partial investment (auto-filled with Cash) or full normalization
        p_scale = draw(
            st.floats(
                min_value=0.3, max_value=1.0, allow_nan=False, allow_infinity=False
            )
        )
        b_scale = 1.0
        p_weights = (
            [w / p_sum * p_scale for w in p_raw]
            if p_sum > 1e-6
            else [0.0] * len(_BUCKETS)
        )
        b_weights = (
            [w / b_sum * b_scale for w in b_raw]
            if b_sum > 1e-6
            else [0.25] * len(_BUCKETS)
        )

        p_items = tuple(
            BrinsonBucketInput(
                bucket=name,
                weight=w,
                period_return=draw(
                    st.floats(
                        min_value=-0.4,
                        max_value=0.6,
                        allow_nan=False,
                        allow_infinity=False,
                    )
                ),
            )
            for name, w in zip(_BUCKETS, p_weights, strict=True)
        )
        b_items = tuple(
            BrinsonBucketInput(
                bucket=name,
                weight=w,
                period_return=draw(
                    st.floats(
                        min_value=-0.4,
                        max_value=0.6,
                        allow_nan=False,
                        allow_infinity=False,
                    )
                ),
            )
            for name, w in zip(_BUCKETS, b_weights, strict=True)
        )
        periods.append(
            BrinsonPeriodInput(
                period_label=f"P{idx + 1}",
                portfolio=p_items,
                benchmark=b_items,
            )
        )
    return periods


@settings(max_examples=40, deadline=None)
@given(periods=_brinson_periods())
def test_brinson_fachler_carino_closure_and_bucket_sum_conservation(
    periods: list[BrinsonPeriodInput],
) -> None:
    report = compute_brinson_attribution(periods)

    assert report.periods_count == len(periods)
    assert math.isfinite(report.portfolio_return)
    assert math.isfinite(report.benchmark_return)
    assert report.residual_error <= 1e-10
    total_asi = (
        report.total_allocation + report.total_selection + report.total_interaction
    )
    assert abs(total_asi - (report.portfolio_return - report.benchmark_return)) <= 1e-10
    assert abs(sum(b.total_effect for b in report.buckets) - total_asi) <= 1e-10
    for bucket in report.buckets:
        assert (
            abs(
                (
                    bucket.allocation_effect
                    + bucket.selection_effect
                    + bucket.interaction_effect
                )
                - bucket.total_effect
            )
            <= 1e-12
        )


@settings(max_examples=30, deadline=None)
@given(periods=_brinson_periods())
def test_brinson_identical_portfolio_and_benchmark_has_zero_effects(
    periods: list[BrinsonPeriodInput],
) -> None:
    mirrored = [
        BrinsonPeriodInput(
            period_label=p.period_label,
            portfolio=p.benchmark,
            benchmark=p.benchmark,
        )
        for p in periods
    ]
    report = compute_brinson_attribution(mirrored)
    assert abs(report.excess_return) <= 1e-12
    assert abs(report.total_allocation) <= 1e-12
    assert abs(report.total_selection) <= 1e-12
    assert abs(report.total_interaction) <= 1e-12


@pytest.mark.pit
@settings(max_examples=40, deadline=None)
@given(
    entry_price=st.floats(
        min_value=2.0, max_value=200.0, allow_nan=False, allow_infinity=False
    ),
    exit_mult=st.floats(
        min_value=0.5, max_value=2.0, allow_nan=False, allow_infinity=False
    ),
    quantity=st.floats(
        min_value=100.0, max_value=10_000.0, allow_nan=False, allow_infinity=False
    ),
    fees=st.floats(
        min_value=0.0, max_value=50.0, allow_nan=False, allow_infinity=False
    ),
    tax=st.floats(min_value=0.0, max_value=50.0, allow_nan=False, allow_infinity=False),
    risk_1r=st.one_of(
        st.none(),
        st.floats(
            min_value=-100.0, max_value=0.0, allow_nan=False, allow_infinity=False
        ),
        st.floats(
            min_value=10.0, max_value=50_000.0, allow_nan=False, allow_infinity=False
        ),
    ),
    holding_days=st.integers(min_value=1, max_value=6),
    future_shock=st.floats(
        min_value=0.1, max_value=5.0, allow_nan=False, allow_infinity=False
    ),
)
def test_trade_replay_1r_denominator_conservation_and_pit_future_isolation(
    entry_price: float,
    exit_mult: float,
    quantity: float,
    fees: float,
    tax: float,
    risk_1r: float | None,
    holding_days: int,
    future_shock: float,
) -> None:
    entry_date = date(2026, 3, 2)
    as_of_date = entry_date + timedelta(days=holding_days)
    exit_date = as_of_date + timedelta(days=2)  # strictly after as_of_date (open trade)
    exit_price = entry_price * exit_mult

    base_bars = [
        OhlcBar(
            trade_date=entry_date + timedelta(days=d),
            open=entry_price,
            high=entry_price * (1.0 + 0.03 * (d + 1)),
            low=max(0.1, entry_price * (1.0 - 0.02 * (d + 1))),
            close=entry_price * (1.0 + 0.01 * d),
            volume=100_000.0,
        )
        for d in range(holding_days + 1)
    ]
    future_sentinel = OhlcBar(
        trade_date=as_of_date + timedelta(days=1),
        open=entry_price * future_shock,
        high=entry_price * (future_shock + 3.0),
        low=0.01,
        close=entry_price * (future_shock + 2.0),
        volume=9_999_999.0,
    )
    trade = TradeReplayInput(
        trade_id="t-prop",
        instrument_id=1,
        ticker="600519.SH",
        name="TEST",
        entry_date=entry_date,
        entry_price=entry_price,
        exit_date=exit_date,
        exit_price=exit_price,
        quantity=quantity,
        fees=fees,
        tax=tax,
        risk_1r=risk_1r,
    )

    m_base = compute_trade_replay_metrics(trade, base_bars, as_of_date=as_of_date)
    m_with_future = compute_trade_replay_metrics(
        trade, [*base_bars, future_sentinel], as_of_date=as_of_date
    )
    assert m_base == m_with_future
    assert not m_base.is_closed
    assert m_base.mae_rate is not None
    assert m_base.mfe_rate is not None
    assert m_base.mae_rate <= 1e-12
    assert m_base.mfe_rate >= -1e-12

    if risk_1r is None or risk_1r <= 0.0:
        assert (m_base.mae_r, m_base.mfe_r, m_base.realized_r) == (None, None, None)
    else:
        assert m_base.mae_r is not None
        assert m_base.mfe_r is not None
        assert m_base.realized_r is not None
        assert m_base.net_pnl is not None
        assert m_base.mae_r <= 1e-12
        assert m_base.mfe_r >= -1e-12
        assert math.isclose(
            m_base.realized_r * risk_1r, m_base.net_pnl, rel_tol=1e-9, abs_tol=1e-6
        )
