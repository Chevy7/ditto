"""Stage A4C tests: fat-tail CVaR/Cornish-Fisher VaR, crowding & OTel no-op."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from ditto_platform.foundation.config.environment import Environment
from ditto_platform.foundation.observability.config import ObservabilityConfig
from ditto_platform.foundation.observability.tracing import (
    _state,
    configure_tracing,
    reset_tracing,
    traced,
)
from ditto_risk.portfolio_risk import (
    FactorIcDecayInput,
    HoldingsCorrelationMatrix,
    compute_portfolio_tail_risk,
    evaluate_factor_crowding_alerts,
)


@pytest.mark.unit
def test_fat_tail_cvar_cornish_fisher_var_and_crowding_alerts() -> None:
    """Verify CVaR <= VaR, Cornish-Fisher fat-tail adjustment, and crowding alerts."""
    start = date(2025, 1, 2)
    closes: list[tuple[date, float]] = []
    px = 100.0
    # 100-day series with calm moves plus 4 extreme A-share limit-down (-9.5%) shocks
    for i in range(100):
        td = start + timedelta(days=i)
        if i > 0:
            if i in (20, 45, 70, 90):
                px *= 0.905  # fat left tail!
            elif i % 3 == 0:
                px *= 1.004
            else:
                px *= 0.999
        closes.append((td, px))

    tail = compute_portfolio_tail_risk(
        weights_by_instrument={101: 1.0},
        adjusted_closes_by_instrument={101: closes},
        window_days=120,
    )
    assert tail.var_95_daily_pct is not None
    assert tail.cvar_95_daily_pct is not None
    assert tail.var_99_daily_pct is not None
    assert tail.cvar_99_daily_pct is not None
    assert tail.cornish_fisher_var_95_pct is not None
    assert tail.return_skewness is not None
    assert tail.return_excess_kurtosis is not None

    # Expected Shortfall (CVaR) must be <= VaR (more severe left tail)
    assert tail.cvar_95_daily_pct <= tail.var_95_daily_pct
    assert tail.cvar_99_daily_pct <= tail.var_99_daily_pct
    assert tail.return_skewness < -1.0
    assert tail.return_excess_kurtosis > 3.0
    # Fat-tail Cornish-Fisher VaR is more severe than naive -1.645 * sigma
    assert tail.cornish_fisher_var_95_pct < -3.0

    # Crowding alerts fire across correlation, fat-tail kurtosis, and IC inversion
    corr = HoldingsCorrelationMatrix(
        window_days=120,
        sample_days=90,
        instrument_ids=(101, 102, 103),
        symbols=("600001.SH", "600002.SH", "600003.SH"),
        names=("A", "B", "C"),
        matrix=(
            (1.0, 0.82, 0.78),
            (0.82, 1.0, 0.75),
            (0.78, 0.75, 1.0),
        ),
        top_pairs=(),
    )
    alerts = evaluate_factor_crowding_alerts(
        tail=tail,
        correlation_matrix=corr,
        factor_ic_items=(
            FactorIcDecayInput(
                strategy_id="strat-mom",
                factor_name="mom_20d",
                rolling_20d_ic=-0.025,
                rolling_60d_ic=0.048,
                evaluation_status="decay",
            ),
            FactorIcDecayInput(
                strategy_id="strat-val",
                factor_name="ep_ttm",
                rolling_20d_ic=0.015,
                rolling_60d_ic=0.050,
                evaluation_status="warning",
            ),
        ),
    )
    codes = {a.code for a in alerts}
    assert "PORTFOLIO_CORRELATION_CROWDING" in codes
    assert "FAT_TAIL_KURTOSIS_WARNING" in codes
    assert "FACTOR_IC_INVERSION_CROWDING" in codes
    assert "FACTOR_IC_DECAY_CROWDING" in codes


@pytest.mark.unit
def test_traced_decorator_is_true_zero_span_noop_when_tracing_disabled() -> None:
    """In production with tracing_enabled=False, @traced allocates zero SpanContext."""
    reset_tracing()
    try:
        tracer = configure_tracing(
            ObservabilityConfig(
                environment=Environment.PRODUCTION,
                pytest_running=False,
                tracing_enabled=False,
            )
        )
        assert tracer is not None
        assert _state.tracer is None

        @traced("hot_loop_op")
        def compute(x: int) -> int:
            return x * 3

        with patch("ditto_platform.foundation.observability.tracing.span") as mock_span:
            assert compute(7) == 21
            mock_span.assert_not_called()
    finally:
        reset_tracing()
