"""Regression and PIT tests for Stage A1 Batch A1C quant math upgrades."""

from __future__ import annotations

import itertools
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import numpy as np
import polars as pl
import pytest
from ditto_analysis.intraday.models import IntradayBar
from ditto_analysis.intraday.tca import (
    IntradayTcaTradeInput,
    IntradayTradeMarketData,
    aggregate_period_intraday_tca,
    compute_trade_intraday_tca,
)
from ditto_analysis.validation.cscv_pbo import compute_cscv_pbo
from ditto_analysis.validation.deflated_sharpe import (
    compute_deflated_sharpe,
    estimate_effective_trials,
)
from ditto_analysis.validation.walk_forward import build_walk_forward_splits
from ditto_application.queries._review_brinson import _build_day_portfolio_buckets
from ditto_application.queries._review_cockpit_attribution import (
    _portfolio_day_weights_and_return,
)
from ditto_backtest.vectorized.engine import (
    VectorizedBacktestEngine,
    build_panel_from_dataframe,
)
from ditto_backtest.vectorized.models import VectorizedBacktestConfig
from ditto_features.evaluation.practical_diagnostics import (
    PracticalDiagnosticsConfig,
    combine_factors_with_drop_one,
    compute_practical_factor_diagnostics,
)
from ditto_features.risk_estimation.cne6_lite import (
    CNE6LiteConfig,
    estimate_cne6_lite_model,
)
from ditto_kernel.identity import InstrumentId
from ditto_portfolio.account_ledger import (
    AccountEvent,
    AccountEventSource,
    AccountEventType,
    AccountKind,
)
from ditto_portfolio.account_projection import (
    CashSnapshot,
    PortfolioPositionSnapshot,
    PortfolioSnapshot,
)
from ditto_portfolio.rebalancing.turnover_optimizer import (
    TurnoverOptimizationInput,
    estimate_causal_covariance,
    extract_causal_return_scenarios,
    solve_turnover_penalized_weights,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


@pytest.mark.unit
@pytest.mark.pit
def test_factor_lab_overlapping_mtm_nav_and_causal_icir_no_future_leak() -> None:
    """Mutating future prices/returns must not move earlier MTM NAV or ICIR scores."""
    rng = np.random.default_rng(7)
    n_days = 45
    n_stocks = 12
    dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(n_days)]

    def _build_panel(shock_after: int | None = None) -> pl.DataFrame:
        rows: list[dict[str, object]] = []
        for s in range(1, n_stocks + 1):
            px = 10.0 + s * 0.5
            for t, d in enumerate(dates):
                ret = 0.002 * (s - 6) + float(rng.normal(0.0, 0.01))
                if shock_after is not None and t >= shock_after:
                    ret = -0.09 if s > 6 else 0.09
                open_px = px * (1.0 + ret * 0.2)
                px = max(1.0, px * (1.0 + ret))
                rows.append(
                    {
                        "trade_date": d,
                        "instrument_id": s,
                        "adj_open": open_px,
                        "adj_close": px,
                        "factor_value": float(s),
                        "f1": float(s),
                        "f2": float(n_stocks - s),
                        "is_suspended": False,
                        "is_open_at_limit_up": False,
                    }
                )
        return pl.DataFrame(rows)

    base_panel = _build_panel(shock_after=None)
    # Copy base_panel and shock only the tail dates t >= 30
    cutoff_d = dates[30]
    shocked_panel = base_panel.with_columns(
        pl.when(pl.col("trade_date") >= cutoff_d)
        .then(pl.col("adj_close") * 3.0)
        .otherwise(pl.col("adj_close"))
        .alias("adj_close"),
        pl.when(pl.col("trade_date") >= cutoff_d)
        .then(pl.col("adj_open") * 3.0)
        .otherwise(pl.col("adj_open"))
        .alias("adj_open"),
    )

    cfg = PracticalDiagnosticsConfig(holding_period=5, n_quantiles=3)
    diag_base = compute_practical_factor_diagnostics(base_panel, config=cfg)
    diag_shock = compute_practical_factor_diagnostics(shocked_panel, config=cfg)

    # Overlapping H-tranche MTM NAV on dates strictly before shock must be identical!
    for idx in range(20):
        assert diag_base.quantile_nav[3][idx] == pytest.approx(
            diag_shock.quantile_nav[3][idx], abs=1e-12
        )

    # Causal icir_weighted combiner must not leak post-cutoff returns earlier
    fwd_base = base_panel.sort(["instrument_id", "trade_date"]).with_columns(
        (
            pl.col("adj_close").shift(-5).over("instrument_id") / pl.col("adj_close")
            - 1.0
        ).alias("forward_return")
    )
    fwd_shock = shocked_panel.sort(["instrument_id", "trade_date"]).with_columns(
        (
            pl.col("adj_close").shift(-5).over("instrument_id") / pl.col("adj_close")
            - 1.0
        ).alias("forward_return")
    )
    res_base = combine_factors_with_drop_one(
        base_panel,
        fwd_base,
        factor_names=("f1", "f2"),
        method="icir_weighted",
        holding_period=5,
        n_quantiles=3,
    )
    res_shock = combine_factors_with_drop_one(
        shocked_panel,
        fwd_shock,
        factor_names=("f1", "f2"),
        method="icir_weighted",
        holding_period=5,
        n_quantiles=3,
    )
    # On dates <= dates[20] (whose labels mature before cutoff_d = dates[30]),
    # composite values must match bit-for-bit!
    early_d = dates[20]
    b_early = res_base.composite_frame.filter(pl.col("trade_date") <= early_d).sort(
        ["trade_date", "instrument_id"]
    )
    s_early = res_shock.composite_frame.filter(pl.col("trade_date") <= early_d).sort(
        ["trade_date", "instrument_id"]
    )
    np.testing.assert_allclose(
        b_early["composite"].fill_null(0.0).to_numpy(),
        s_early["composite"].fill_null(0.0).to_numpy(),
        atol=1e-12,
    )


@pytest.mark.unit
def test_cne6_country_factor_and_zero_sum_industry_constraint() -> None:
    """CNE6-Lite must include country factor and satisfy sum(W_k * f_ind_k) == 0."""
    rng = np.random.default_rng(11)
    n_days = 45
    n_stocks = 24
    inds = ("银行", "电子", "医药生物", "食品饮料")
    dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(n_days)]
    rows: list[dict[str, object]] = []
    for s in range(1, n_stocks + 1):
        px = 10.0 + s
        mv = float(1e9 * (s**1.5))
        ind = inds[s % len(inds)]
        for _t, d in enumerate(dates):
            px = max(1.0, px * (1.0 + 0.001 + float(rng.normal(0.0, 0.015))))
            rows.append(
                {
                    "trade_date": d,
                    "instrument_id": s,
                    "adj_close": px,
                    "circ_mv": mv,
                    "industry": ind,
                    "pb": 1.5 + (s % 5) * 0.4,
                    "pe_ttm": 12.0 + (s % 7) * 3.0,
                    "turnover_rate": 0.01 + (s % 4) * 0.005,
                    "amount": 1e7 * s,
                }
            )
    panel = pl.DataFrame(rows)
    cfg = CNE6LiteConfig(
        beta_window=15,
        min_beta_obs=8,
        momentum_window=20,
        momentum_skip=3,
        min_momentum_obs=8,
        vol_window=15,
        liq_short_window=5,
        liq_long_window=10,
        min_cross_section=10,
        min_covariance_obs=8,
    )
    model = estimate_cne6_lite_model(panel, config=cfg, mask_col=None)
    assert model.factor_names[0] == "country"
    assert "country" in model.factor_returns.columns

    # Verify sum(W_k * f_ind_k) == 0 on the final cross-section!
    last_row = model.factor_returns.tail(1).to_dicts()[0]
    w_by_ind: dict[str, float] = {}
    for s in range(1, n_stocks + 1):
        ind = inds[s % len(inds)]
        w_by_ind[ind] = w_by_ind.get(ind, 0.0) + float(np.sqrt(1e9 * (s**1.5)))
    total_w = sum(w_by_ind.values())
    weighted_ind_sum = sum(
        (w_by_ind[ind] / total_w) * float(last_row[f"ind:{ind}"]) for ind in inds
    )
    assert weighted_ind_sum == pytest.approx(0.0, abs=1e-10)


@pytest.mark.unit
def test_cvxpy_ledoit_wolf_cvar_and_risk_parity_modes() -> None:
    """CVXPY optimizer supports shrunk PD cov (T < N), CVaR, and Risk Parity."""
    rng = np.random.default_rng(17)
    # T=12 < N=16: raw sample cov would be rank-deficient, LW shrinkage stays PD!
    rets = rng.normal(0.0005, 0.02, size=(12, 16))
    prices = 100.0 * np.cumprod(1.0 + rets, axis=0)
    cov = estimate_causal_covariance(prices)
    assert float(np.min(np.linalg.eigvalsh(cov))) > 0.0

    # Test cvxpy_cvar & cvxpy_risk_parity directly on 4 assets
    prices4 = 100.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.02, size=(30, 4)), axis=0)
    cov4 = estimate_causal_covariance(prices4)
    scen4 = extract_causal_return_scenarios(prices4)
    assert scen4 is not None

    for method in ("historical_cvar", "risk_parity"):
        out = solve_turnover_penalized_weights(
            TurnoverOptimizationInput(
                instrument_ids=(1, 2, 3, 4),
                scores=(2.0, 1.0, 0.0, -1.0),
                covariance=cov4,
                current_weights=(0.25, 0.25, 0.25, 0.25),
                max_single_weight=0.50,
                method=method,
                scenario_returns=scen4,
            )
        )
        assert sum(out.weights) == pytest.approx(1.0, abs=1e-4)
        assert all(0.0 <= w <= 0.50 + 1e-4 for w in out.weights)

    # Track 1 VectorizedBacktestEngine runs cvxpy_cvar & cvxpy_risk_parity cleanly
    dates = [date(2025, 1, 2) + timedelta(days=i) for i in range(15)]
    df = pl.DataFrame(
        {
            "trade_date": dates * 3,
            "instrument_id": [1] * 15 + [2] * 15 + [3] * 15,
            "adj_close": [10.0 + 0.1 * i for i in range(15)]
            + [20.0 + 0.05 * i for i in range(15)]
            + [15.0 + 0.02 * i for i in range(15)],
            "adj_open": [10.0 + 0.1 * i for i in range(15)]
            + [20.0 + 0.05 * i for i in range(15)]
            + [15.0 + 0.02 * i for i in range(15)],
            "adj_vwap": [10.0 + 0.1 * i for i in range(15)]
            + [20.0 + 0.05 * i for i in range(15)]
            + [15.0 + 0.02 * i for i in range(15)],
            "adv_20d": [1e8] * 45,
            "sig": [3.0] * 15 + [2.0] * 15 + [1.0] * 15,
        }
    )
    panel, sigs = build_panel_from_dataframe(df, signal_col="sig")
    for alloc_m in ("cvxpy_cvar", "cvxpy_risk_parity"):
        res = VectorizedBacktestEngine().run(
            panel,
            signals=sigs,
            config=VectorizedBacktestConfig(
                allocation_method=alloc_m,
                top_k=3,
                max_single_weight=0.5,
                rebalance_freq="weekly",
            ),
        )
        assert len(res.dates) == 15


@pytest.mark.unit
def test_full_rebalance_day_attribution_no_50pct_return_haircut() -> None:
    """Selling 100k of A and buying 100k of B must NOT halve daily portfolio return."""
    d_prev = date(2025, 3, 3)
    d_curr = date(2025, 3, 4)
    open_snap = PortfolioSnapshot(
        account_id="m1",
        account_kind=AccountKind.MANUAL,
        as_of=d_prev.isoformat(),
        currency="CNY",
        cash=CashSnapshot(
            available=Decimal("0"), frozen=Decimal("0"), settled=Decimal("0")
        ),
        total_value=Decimal("100000"),
        realized_pnl=Decimal("0"),
        unrealized_pnl=Decimal("0"),
        total_fees=Decimal("0"),
        event_count=1,
        ledger_hash="h0",
        valuation_complete=True,
        positions=(
            PortfolioPositionSnapshot(
                instrument_id=InstrumentId(1),
                quantity=Decimal("10000"),
                available_quantity=Decimal("10000"),
                average_cost=Decimal("10"),
                last_price=Decimal("10"),
                market_value=Decimal("100000"),
                realized_pnl=Decimal("0"),
                unrealized_pnl=Decimal("0"),
                total_fees=Decimal("0"),
            ),
        ),
    )
    # Sell A at 10.2 (+2,000 PnL), buy B with 102,000 and B closes at 104,000 (+2,000)
    # True portfolio PnL = +4,000 on 100,000 NAV => +4.0% (NOT +2.0%!)
    end_snap = PortfolioSnapshot(
        account_id="m1",
        account_kind=AccountKind.MANUAL,
        as_of=d_curr.isoformat(),
        currency="CNY",
        cash=CashSnapshot(
            available=Decimal("0"), frozen=Decimal("0"), settled=Decimal("0")
        ),
        total_value=Decimal("104000"),
        realized_pnl=Decimal("2000"),
        unrealized_pnl=Decimal("2000"),
        total_fees=Decimal("0"),
        event_count=3,
        ledger_hash="h1",
        valuation_complete=True,
        positions=(
            PortfolioPositionSnapshot(
                instrument_id=InstrumentId(2),
                quantity=Decimal("10000"),
                available_quantity=Decimal("0"),
                average_cost=Decimal("10.2"),
                last_price=Decimal("10.4"),
                market_value=Decimal("104000"),
                realized_pnl=Decimal("0"),
                unrealized_pnl=Decimal("2000"),
                total_fees=Decimal("0"),
            ),
        ),
    )
    day_events = (
        AccountEvent(
            event_id="ev-sell",
            account_id="m1",
            account_kind=AccountKind.MANUAL,
            event_type=AccountEventType.SELL,
            trade_date=d_curr.isoformat(),
            settlement_date=d_curr.isoformat(),
            recorded_at=datetime(2025, 3, 4, 10, 0, tzinfo=SHANGHAI),
            idempotency_key="ev-sell",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            currency="CNY",
            instrument_id=InstrumentId(1),
            quantity=Decimal("10000"),
            price=Decimal("10.2"),
            gross_amount=Decimal("102000"),
            fees=Decimal("0"),
            tax=Decimal("0"),
            net_cash=Decimal("102000"),
            note="",
            attachment_refs=(),
            external_reference=None,
            reverses_event_id=None,
            corrects_event_id=None,
            replacement_event_type=None,
            event_hash="eh-1",
        ),
        AccountEvent(
            event_id="ev-buy",
            account_id="m1",
            account_kind=AccountKind.MANUAL,
            event_type=AccountEventType.BUY,
            trade_date=d_curr.isoformat(),
            settlement_date=d_curr.isoformat(),
            recorded_at=datetime(2025, 3, 4, 10, 5, tzinfo=SHANGHAI),
            idempotency_key="ev-buy",
            actor="user",
            source=AccountEventSource.MANUAL_ENTRY,
            currency="CNY",
            instrument_id=InstrumentId(2),
            quantity=Decimal("10000"),
            price=Decimal("10.2"),
            gross_amount=Decimal("102000"),
            fees=Decimal("0"),
            tax=Decimal("0"),
            net_cash=Decimal("-102000"),
            note="",
            attachment_refs=(),
            external_reference=None,
            reverses_event_id=None,
            corrects_event_id=None,
            replacement_event_type=None,
            event_hash="eh-2",
        ),
    )
    ind_intervals = {
        1: [(date(2020, 1, 1), None, "银行")],
        2: [(date(2020, 1, 1), None, "电子")],
    }
    from ditto_portfolio.ledger_capital import ledger_movements

    movements = ledger_movements(
        day_events, start=d_curr.isoformat(), end=d_curr.isoformat()
    )
    buckets = _build_day_portfolio_buckets(
        open_snap=open_snap,
        end_snap=end_snap,
        day_events=movements,
        ind_intervals=ind_intervals,
        curr_d=d_curr,
    )
    assert buckets is not None
    assert sum(b.weight for b in buckets) == pytest.approx(1.0, abs=1e-9)
    assert sum(b.weight * b.period_return for b in buckets) == pytest.approx(
        0.04, abs=1e-9
    )

    style_res = _portfolio_day_weights_and_return(
        open_snap=open_snap, end_snap=end_snap, day_events=movements
    )
    assert style_res is not None
    w_p, r_p = style_res
    assert r_p == pytest.approx(0.04, abs=1e-9)
    assert sum(w_p.values()) == pytest.approx(1.0, abs=1e-9)


@pytest.mark.unit
def test_validation_and_intraday_tca_statistical_integrity() -> None:
    """Verify continuous WF OOS, CSCV purge/Spearman, DSR N_eff, and TCA clusters."""
    dates = [f"2025-D{i:03d}" for i in range(240)]
    splits = build_walk_forward_splits(
        dates, train_days=100, test_days=40, purge_days=5, embargo_days=5
    )
    assert len(splits) >= 3
    for prev_s, next_s in itertools.pairwise(splits):
        assert next_s.test_indices[0] == prev_s.test_indices[-1] + 1

    # CSCV purge & Spearman rank correlation
    rng = np.random.default_rng(23)
    mat = rng.normal(0.0005, 0.01, size=(160, 6))
    mat[:, 0] += 0.002
    pbo_purged = compute_cscv_pbo(mat, n_partitions=8, purge_days=3)
    assert 0.0 <= pbo_purged.pbo <= 1.0
    assert -1.0 <= pbo_purged.is_oos_rank_corr <= 1.0

    # DSR effective_n_trials: identical columns => N_eff == 1.0; independent => ~M
    base_col = rng.normal(0.001, 0.01, size=(200, 1))
    identical_mat = np.tile(base_col, (1, 10))
    assert estimate_effective_trials(identical_mat) == pytest.approx(1.0, abs=1e-6)
    indep_mat = rng.normal(0.0, 0.01, size=(500, 10))
    assert estimate_effective_trials(indep_mat) > 8.0
    dsr_eff = compute_deflated_sharpe(
        base_col[:, 0], n_trials=20, effective_n_trials=2.0
    )
    dsr_raw = compute_deflated_sharpe(base_col[:, 0], n_trials=20)
    assert dsr_eff.deflated_sharpe_prob >= dsr_raw.deflated_sharpe_prob

    # Intraday TCA: n==1 returns None CI (no bogus [x, x] zero-width interval)
    d1 = date(2026, 6, 1)
    d2 = date(2026, 6, 2)
    m1 = IntradayTradeMarketData(
        open_price=10.0,
        day_vwap=10.0,
        vwap_caliber="tick_exact",
        bars_5m=(
            IntradayBar(
                bar_end=datetime(2026, 6, 1, 10, 5, tzinfo=SHANGHAI),
                trade_date=d1,
                open=10.0,
                high=12.0,
                low=8.0,
                close=10.0,
                volume=1000.0,
                amount=10000.0,
            ),
            IntradayBar(
                bar_end=datetime(2026, 6, 1, 10, 10, tzinfo=SHANGHAI),
                trade_date=d1,
                open=10.0,
                high=10.2,
                low=9.9,
                close=10.1,
                volume=1000.0,
                amount=10000.0,
            ),
        ),
    )
    t1 = compute_trade_intraday_tca(
        IntradayTcaTradeInput(
            trade_id="t1",
            instrument_id=1,
            ticker="000001.SZ",
            name="A",
            trade_date=d1,
            side="buy",
            quantity=100.0,
            fill_price=10.0,
            executed_at="10:02:00",
        ),
        m1,
    )
    # 10:05 bar straddles 10:02 (low=8.0 excluded); only 10:10 bar (low=9.9) counts!
    assert t1.t0_lockin_mae_pct == pytest.approx(-0.01)
    rep1 = aggregate_period_intraday_tca([t1])
    assert rep1.equal_weighted_vs_vwap_ci95 is None
    assert rep1.value_weighted_vs_vwap_ci95 is None

    t2 = compute_trade_intraday_tca(
        IntradayTcaTradeInput(
            trade_id="t2",
            instrument_id=1,
            ticker="000001.SZ",
            name="A",
            trade_date=d2,
            side="buy",
            quantity=100.0,
            fill_price=9.9,
            executed_at="10:02:00",
        ),
        IntradayTradeMarketData(
            open_price=10.0, day_vwap=10.0, vwap_caliber="tick_exact"
        ),
    )
    rep2 = aggregate_period_intraday_tca([t1, t2])
    assert rep2.equal_weighted_vs_vwap_ci95 is not None
    assert (
        rep2.equal_weighted_vs_vwap_ci95.lower < rep2.equal_weighted_vs_vwap_ci95.upper
    )
