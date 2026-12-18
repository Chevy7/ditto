"""Factor Lab forward returns stay causal under next_open entry (local-201 S1B)."""

from __future__ import annotations

from datetime import date, timedelta

import polars as pl
import pytest
from ditto_features.errors import EvaluationError
from ditto_features.evaluation.practical_diagnostics import (
    PracticalDiagnosticsConfig,
    compute_practical_factor_diagnostics,
    effective_holding_horizons,
)
from ditto_features.evaluation.research_labels import build_forward_return_labels

_LIMIT_TOL = 1e-6
_FLAT = (10.0, 10.0, 11.0)


def _sessions(count: int) -> list[date]:
    days: list[date] = []
    cur = date(2025, 1, 2)
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _panel(
    specs: list[tuple[float, float, float]],
    *,
    daily_drift: float = 1.0,
    days: list[date] | None = None,
    factors: list[float] | None = None,
) -> pl.DataFrame:
    """One (open, close, up_limit) per instrument; factor = id unless tied."""
    sessions = days or _sessions(30)
    values = factors or [float(i + 1) for i in range(len(specs))]
    return (
        pl.DataFrame(
            {
                "instrument_id": [i + 1 for i in range(len(specs)) for _ in sessions],
                "trade_date": [d for _ in specs for d in sessions],
                "factor_value": [value for value in values for _ in sessions],
                "adj_open": [
                    open_ * daily_drift**d
                    for open_, _, _ in specs
                    for d in range(len(sessions))
                ],
                "adj_close": [
                    close * daily_drift**d
                    for _, close, _ in specs
                    for d in range(len(sessions))
                ],
                "up_limit": [
                    limit * daily_drift**d
                    for _, _, limit in specs
                    for d in range(len(sessions))
                ],
            }
        )
        .with_columns(
            pl.col("adj_open").alias("open"),
            pl.col("adj_close").alias("close"),
        )
        .with_columns(
            (pl.col("close") >= pl.col("up_limit") - _LIMIT_TOL).alias("is_limit_up"),
            (pl.col("open") >= pl.col("up_limit") - _LIMIT_TOL).alias(
                "is_open_at_limit_up"
            ),
            pl.lit(False).alias("is_one_word_limit"),
        )
    )


def _last_two(panel: pl.DataFrame) -> pl.DataFrame:
    return panel.filter(pl.col("instrument_id") > 10)


@pytest.mark.unit
@pytest.mark.pit
def test_one_day_horizon_exits_at_t_plus_two_not_the_entry_session_close() -> None:
    """h=1 under next_open books no open-to-close T+0 return (A-share T+1 rule)."""
    # X gains 10% every session from open to close, then gaps down 15% at the
    # next open: +10% on the illegal T+0 path, -6.5% on the legal T+1 path.
    # Y is flat and the factor ranks X below Y, so X is the bottom quantile.
    panel = _panel(
        [(10.0, 11.0, 20.0)] * 5 + [_FLAT] * 5,
        daily_drift=0.85,
        factors=[1.0] * 5 + [2.0] * 5,
    )
    diag = compute_practical_factor_diagnostics(
        panel,
        config=PracticalDiagnosticsConfig(
            holding_period=1, decay_horizons=(1, 2), n_quantiles=2
        ),
    )

    assert diag.mean_rank_ic == pytest.approx(-1.0)
    assert diag.quantiles[0].mean_period_return == pytest.approx(1.1 * 0.85 - 1.0)
    # 1d is not a legal next_open holding: it is a 2-session hold throughout, so
    # the decay curve starts at 2 and annualisation divides by two sessions.
    assert [point.horizon for point in diag.horizon_decay] == [2]
    assert diag.horizon_decay[0].mean_ic == pytest.approx(-1.0)
    assert diag.quantiles[0].annual_return == pytest.approx(
        (1.1 * 0.85 - 1.0) * 244 / 2
    )


@pytest.mark.unit
@pytest.mark.pit
def test_entry_session_limit_up_close_never_removes_an_open_entry() -> None:
    """A 15:00 limit-up close is unknown at the 09:30 entry and cannot drop it."""
    # Instruments 11 and 12 close 10% above their open every session; the limit
    # price only decides whether that close sits at limit-up.
    below_limit = _panel([_FLAT] * 10 + [(10.0, 11.0, 12.0)] * 2)
    at_limit = _panel([_FLAT] * 10 + [(10.0, 11.0, 11.0)] * 2)
    assert _last_two(at_limit)["is_limit_up"].all()
    assert not at_limit["is_open_at_limit_up"].any()
    config = PracticalDiagnosticsConfig(holding_period=5, n_quantiles=3)

    kept = compute_practical_factor_diagnostics(at_limit, config=config)

    # Top quantile = instruments 9..12: two flat, two +10%.
    assert kept.quantiles[-1].mean_period_return == pytest.approx(0.05)
    assert kept.quantiles[-1].avg_count == pytest.approx(4.0)
    assert (
        kept.quantiles
        == compute_practical_factor_diagnostics(below_limit, config=config).quantiles
    )


@pytest.mark.unit
@pytest.mark.pit
def test_open_at_limit_up_is_unfillable_even_when_the_close_breaks_the_seal() -> None:
    """A sealed limit-up open cannot be bought, whatever the close does later."""
    # Instruments 11 and 12 open at their limit price and close 9.1% lower.
    sealed = _panel([_FLAT] * 10 + [(11.0, 10.0, 11.0)] * 2)
    assert not sealed["is_limit_up"].any()
    assert _last_two(sealed)["is_open_at_limit_up"].all()

    diag = compute_practical_factor_diagnostics(
        sealed, config=PracticalDiagnosticsConfig(holding_period=5, n_quantiles=3)
    )

    # Only the two flat instruments 9 and 10 remain in the top quantile.
    assert diag.quantiles[-1].mean_period_return == pytest.approx(0.0)
    assert diag.quantiles[-1].avg_count == pytest.approx(2.0)


@pytest.mark.unit
@pytest.mark.pit
def test_five_day_forward_returns_match_the_verified_research_labels() -> None:
    """The fused pipeline prices next_open returns exactly like research_labels v1."""
    days = _sessions(30)
    # Distinct intraday gains and a common daily drift make every entry/exit
    # session offset visible in the return.
    panel = _panel(
        [(10.0, 10.0 * (1.0 + 0.02 * i), 30.0) for i in range(1, 11)],
        daily_drift=0.99,
        days=days,
    )
    diag = compute_practical_factor_diagnostics(
        panel,
        config=PracticalDiagnosticsConfig(
            holding_period=5, n_quantiles=2, decay_horizons=(5,), autocorr_lags=(1,)
        ),
    )
    labels = build_forward_return_labels(
        panel.select(
            pl.col("instrument_id").cast(pl.String),
            pl.col("trade_date").alias("session"),
            "open",
            "close",
            pl.lit(1.0).alias("adj_factor"),
            pl.lit(True).alias("buy_fillable_open"),
            pl.lit(True).alias("sell_fillable_close"),
            pl.lit(0, dtype=pl.Int64).alias("session_close_known_at_epoch_us"),
        ),
        days,
    ).frame

    for quantile in diag.quantiles:
        members = labels.filter(
            pl.col("instrument_id")
            .cast(pl.Int64)
            .is_between(5 * (quantile.quantile - 1) + 1, 5 * quantile.quantile)
        )
        expected = members["label_value"].mean()
        assert quantile.mean_period_return == pytest.approx(expected)


@pytest.mark.unit
@pytest.mark.pit
def test_open_entry_without_the_open_limit_flag_fails_closed() -> None:
    """Without is_open_at_limit_up no open can be rejected: refuse, never admit all."""
    panel = _panel([_FLAT] * 10).drop("is_open_at_limit_up")

    with pytest.raises(EvaluationError, match="is_open_at_limit_up"):
        compute_practical_factor_diagnostics(
            panel, config=PracticalDiagnosticsConfig(holding_period=5, n_quantiles=2)
        )

    # A close entry needs no open flag at all.
    compute_practical_factor_diagnostics(
        panel,
        config=PracticalDiagnosticsConfig(
            holding_period=5, n_quantiles=2, entry_price_mode="close"
        ),
    )


@pytest.mark.unit
@pytest.mark.pit
def test_result_reports_the_horizons_it_was_computed_over() -> None:
    """A 1d open-entry request is answered as 2 sessions and says so."""
    config = PracticalDiagnosticsConfig(
        holding_period=1, decay_horizons=(1, 5, 20), n_quantiles=2
    )
    panel = _panel([(10.0, 10.0 * (1.0 + 0.02 * i), 30.0) for i in range(1, 11)])

    diag = compute_practical_factor_diagnostics(panel, config=config)

    assert (diag.holding_period, diag.decay_horizons) == (2, (2, 5, 20))
    assert effective_holding_horizons(config, has_open_col=True) == (2, (2, 5, 20))
    assert effective_holding_horizons(config, has_open_col=False) == (1, (1, 5, 20))
    empty = compute_practical_factor_diagnostics(
        panel.filter(pl.col("instrument_id") < 0), config=config
    )
    assert (empty.holding_period, empty.decay_horizons) == (2, (2, 5, 20))


@pytest.mark.unit
@pytest.mark.pit
def test_benchmark_is_the_only_excess_base_once_given() -> None:
    """No horizon silently falls back to the universe base, and no day does either."""
    panel = _panel([(10.0, 10.0 * (1.0 + 0.02 * i), 30.0) for i in range(1, 11)])
    config = PracticalDiagnosticsConfig(
        holding_period=2, decay_horizons=(2, 5), n_quantiles=2
    )
    dates = panel["trade_date"].unique().sort().to_list()
    full = pl.DataFrame(
        {
            "trade_date": dates,
            "benchmark_return": [0.01] * len(dates),
            "bench_2": [0.02] * len(dates),
            "bench_5": [0.05] * len(dates),
        }
    )

    with pytest.raises(EvaluationError, match=r"\[5\]"):
        compute_practical_factor_diagnostics(
            panel, config=config, benchmark_returns=full.drop("bench_5")
        )

    # Excess against a real benchmark is not the universe-relative excess.
    against_bench = compute_practical_factor_diagnostics(
        panel, config=config, benchmark_returns=full
    )
    against_universe = compute_practical_factor_diagnostics(panel, config=config)
    assert against_bench.long_only_excess_annual != pytest.approx(
        against_universe.long_only_excess_annual
    )

    # A benchmark that carries no values leaves no excess to report.
    blank = full.with_columns(
        pl.lit(None, dtype=pl.Float64).alias(name)
        for name in ("benchmark_return", "bench_2", "bench_5")
    )
    unpriced = compute_practical_factor_diagnostics(
        panel, config=config, benchmark_returns=blank
    )
    assert unpriced.long_only_excess_annual == 0.0
    assert [point.long_only_excess_annual for point in unpriced.horizon_decay] == [
        0.0,
        0.0,
    ]
