"""Unit tests for Track 1 vectorized backtest engine and 2D parameter sweep."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import polars as pl
import pytest
from ditto_backtest.vectorized.engine import (
    VectorizedBacktestEngine,
    build_panel_from_dataframe,
)
from ditto_backtest.vectorized.models import (
    ParameterAxis,
    PriceMode,
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)
from ditto_backtest.vectorized.parameter_sweep import run_parameter_sweep_2d


def _make_panel(
    t_len: int = 30,
    n_len: int = 6,
    *,
    seed: int = 42,
) -> tuple[VectorizedMarketPanel, np.ndarray]:
    rng = np.random.default_rng(seed)
    dates = tuple(
        (date(2024, 1, 2) + timedelta(days=i)).isoformat() for i in range(t_len)
    )
    inst_ids = tuple(range(1, n_len + 1))
    rets = rng.normal(0.0005, 0.015, size=(t_len, n_len))
    # Give instrument 0..1 slight positive drift
    rets[:, 0] += 0.003
    rets[:, 1] += 0.002
    close = 10.0 * np.cumprod(1.0 + rets, axis=0)
    open_p = close * (1.0 + rng.normal(0.0, 0.002, size=(t_len, n_len)))
    vwap = 0.5 * (open_p + close)
    false_b = np.zeros((t_len, n_len), dtype=np.bool_)
    adv = np.full((t_len, n_len), 50_000_000.0, dtype=np.float64)
    vol = np.full((t_len, n_len), 0.02, dtype=np.float64)
    panel = VectorizedMarketPanel(
        dates=dates,
        instrument_ids=inst_ids,
        open=open_p,
        close=close,
        vwap=vwap,
        is_suspended=false_b.copy(),
        is_one_word_limit=false_b.copy(),
        is_limit_up=false_b.copy(),
        is_limit_down=false_b.copy(),
        adv_20d=adv,
        volatility_20d=vol,
    )
    # Signal prefers instruments with higher drift
    signals = np.tile(np.arange(n_len, 0, -1, dtype=np.float64), (t_len, 1))
    return panel, signals


class TestVectorizedEngineMicrostructure:
    """Verify price modes, limit/suspension masks, square-root impact, and ADV cap."""

    @pytest.mark.parametrize("price_mode", ["next_open", "next_vwap", "close"])
    def test_price_modes_execute_cleanly_and_conserve_cash(
        self, price_mode: PriceMode
    ) -> None:
        panel, signals = _make_panel(t_len=25, n_len=5)
        res = VectorizedBacktestEngine().run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                initial_cash=1_000_000.0,
                rebalance_freq="weekly",
                price_mode=price_mode,
                top_k=2,
            ),
        )
        assert len(res.nav) == 25
        assert len(res.daily_returns) == 25
        assert all(v > 0 for v in res.nav)
        assert res.total_fees >= 0.0
        assert res.total_slippage >= 0.0
        assert res.cost_drag_pct == pytest.approx(
            (res.total_fees + res.total_slippage) / 1_000_000.0 * 100.0
        )

    def test_suspended_and_one_word_limit_block_buys_and_hold_sells(self) -> None:
        panel, _signals = _make_panel(t_len=10, n_len=2)
        # Day 1: buy inst 0 blocked by one-word limit up
        is_ow = panel.is_one_word_limit.copy()
        is_ow[1, 0] = True
        # Day 6: try to sell inst 1 blocked by suspension
        is_susp = panel.is_suspended.copy()
        is_susp[6, 1] = True
        blocked_panel = VectorizedMarketPanel(
            dates=panel.dates,
            instrument_ids=panel.instrument_ids,
            open=panel.open,
            close=panel.close,
            vwap=panel.vwap,
            is_suspended=is_susp,
            is_one_word_limit=is_ow,
            is_limit_up=panel.is_limit_up,
            is_limit_down=panel.is_limit_down,
            adv_20d=panel.adv_20d,
            volatility_20d=panel.volatility_20d,
        )
        # Hold inst 0+1 on days 1..5, then rotate to only inst 0 on day 6
        weights = np.zeros((10, 2), dtype=np.float64)
        weights[0:5] = [0.5, 0.5]
        weights[5:] = [1.0, 0.0]
        res = VectorizedBacktestEngine().run(
            blocked_panel,
            target_weights=weights,
            config=VectorizedBacktestConfig(
                rebalance_freq="daily",
                top_k=2,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        assert res.blocked_buys >= 1
        assert res.blocked_sells >= 1

    def test_higher_capital_and_impact_monotonically_increase_cost_drag(self) -> None:
        panel, signals = _make_panel(t_len=40, n_len=6)
        eng = VectorizedBacktestEngine()
        res_small = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                initial_cash=500_000.0,
                rebalance_freq="daily",
                top_k=2,
                impact_model="square_root",
                impact_y=0.25,
                max_adv_participation=0.0,
            ),
        )
        res_large = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                initial_cash=20_000_000.0,
                rebalance_freq="daily",
                top_k=2,
                impact_model="square_root",
                impact_y=0.25,
                max_adv_participation=0.0,
            ),
        )
        assert res_large.cost_drag_pct > res_small.cost_drag_pct
        assert res_large.total_return < res_small.total_return

    def test_adv_participation_cap_truncates_oversized_orders(self) -> None:
        panel, signals = _make_panel(t_len=15, n_len=4)
        # Tiny ADV = 100,000 CNY, 5% cap = 5,000 CNY per order vs 500,000 target
        tiny_adv = np.full_like(panel.adv_20d, 100_000.0)
        low_liq_panel = VectorizedMarketPanel(
            dates=panel.dates,
            instrument_ids=panel.instrument_ids,
            open=panel.open,
            close=panel.close,
            vwap=panel.vwap,
            is_suspended=panel.is_suspended,
            is_one_word_limit=panel.is_one_word_limit,
            is_limit_up=panel.is_limit_up,
            is_limit_down=panel.is_limit_down,
            adv_20d=tiny_adv,
            volatility_20d=panel.volatility_20d,
        )
        res = VectorizedBacktestEngine().run(
            low_liq_panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                initial_cash=1_000_000.0,
                rebalance_freq="weekly",
                top_k=2,
                max_adv_participation=0.05,
            ),
        )
        assert res.adv_capped_orders > 0

    def test_build_panel_from_dataframe_roundtrip(self) -> None:
        rows = [
            {
                "trade_date": date(2025, 1, 2) + timedelta(days=t),
                "instrument_id": i,
                "adj_close": 10.0 + 0.1 * t + i,
                "adj_open": 9.9 + 0.1 * t + i,
                "adv_20d": 1e7,
                "sig": float(i),
            }
            for t in range(10)
            for i in (1, 2, 3)
        ]
        panel, sig = build_panel_from_dataframe(pl.DataFrame(rows), signal_col="sig")
        assert panel.close.shape == (10, 3)
        assert sig is not None
        assert sig.shape == (10, 3)


class TestParameterSweep2D:
    """Verify 5x5 parameter plateau sweep and smoothness scoring."""

    def test_5x5_grid_reuses_panel_and_scores_plateau(self) -> None:
        panel, signals = _make_panel(t_len=60, n_len=10)
        sweep = run_parameter_sweep_2d(
            panel,
            x_axis=ParameterAxis("top_k", (2, 3, 4, 5, 6)),
            y_axis=ParameterAxis("rebalance_interval_days", (1, 3, 5, 10, 20)),
            base_config=VectorizedBacktestConfig(initial_cash=1_000_000.0),
            base_signals=signals,
        )
        assert sweep.trial_count == 25
        assert len(sweep.cells) == 25
        assert len(sweep.trial_sharpes) == 25
        assert 0.0 <= sweep.plateau_smoothness_score <= 1.0
        assert sweep.best_cell is not None
        assert sweep.best_cell.sharpe == max(sweep.trial_sharpes)
        assert sweep.elapsed_ms < 5_000.0
