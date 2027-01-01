"""Unit tests for Track 1 vectorized backtest engine and 2D parameter sweep."""

from __future__ import annotations

import math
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
    close = np.asarray(10.0 * np.cumprod(1.0 + rets, axis=0), dtype=np.float64)
    open_p = np.asarray(
        close * (1.0 + rng.normal(0.0, 0.002, size=(t_len, n_len))), dtype=np.float64
    )
    vwap = np.asarray(0.5 * (open_p + close), dtype=np.float64)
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

    @pytest.mark.parametrize(
        ("lot", "price", "cash"), [(1, 9.15, 210.45), (100, 9.05, 20815.0)]
    )
    @pytest.mark.parametrize(("shortfall", "lots"), [(0.0, 23), (0.01, 22)])
    def test_integer_lot_cent_boundary(
        self, lot: int, price: float, cash: float, shortfall: float, lots: int
    ) -> None:
        """Exactly funded buys fill all lots, one cent short never rounds up."""
        panel, _ = _make_panel(t_len=3, n_len=2)
        panel.open[:] = price
        panel.close[:] = price + 1
        panel.vwap[:] = price
        result = VectorizedBacktestEngine().run(
            panel,
            target_weights=np.tile([1.0, 0.0], (3, 1)),
            config=VectorizedBacktestConfig(
                initial_cash=cash - shortfall,
                lot_size=lot,
                price_mode="next_vwap",
                rebalance_freq="daily",
                signal_lag=1,
                commission_rate=0,
                stamp_duty_rate=0,
                transfer_fee_rate=0,
                base_slippage_bps=0,
                impact_model="none",
                max_adv_participation=0.0,
            ),
        )
        assert result.nav[0] == pytest.approx(cash - shortfall, abs=1e-9)
        assert result.nav[1] == pytest.approx(cash - shortfall + lot * lots, abs=1e-9)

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
        assert res.cost_drag_rate == pytest.approx(
            (res.total_fees + res.total_slippage) / 1_000_000.0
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
        assert res_large.cost_drag_rate > res_small.cost_drag_rate
        assert res_large.total_return < res_small.total_return

    def test_mid_window_listing_nan_prices_keep_cost_drag_and_nav_finite(self) -> None:
        """Mid-window newly listed columns with NaN prices must never yield NaN fees."""
        panel, signals = _make_panel(t_len=24, n_len=3, seed=7)
        open_p = panel.open.copy()
        close_p = panel.close.copy()
        vwap_p = panel.vwap.copy()
        adv_p = panel.adv_20d.copy()
        open_p[:12, 2] = np.nan
        close_p[:12, 2] = np.nan
        vwap_p[:12, 2] = np.nan
        adv_p[:12, 2] = np.nan
        mid_list_panel = VectorizedMarketPanel(
            dates=panel.dates,
            instrument_ids=panel.instrument_ids,
            open=open_p,
            close=close_p,
            vwap=vwap_p,
            is_suspended=panel.is_suspended,
            is_one_word_limit=panel.is_one_word_limit,
            is_limit_up=panel.is_limit_up,
            is_limit_down=panel.is_limit_down,
            adv_20d=adv_p,
            volatility_20d=panel.volatility_20d,
        )
        res = VectorizedBacktestEngine().run(
            mid_list_panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                initial_cash=500_000.0,
                rebalance_freq="weekly",
                top_k=2,
                lot_size=100,
                price_mode="next_open",
            ),
        )
        assert math.isfinite(res.total_fees)
        assert math.isfinite(res.total_slippage)
        assert math.isfinite(res.cost_drag_rate)
        assert all(math.isfinite(v) and v > 0 for v in res.nav)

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

    def test_next_open_uses_adjusted_open_matching_adj_close_scale(self) -> None:
        """Regression #1: never mix adj_close with raw unadjusted open."""
        rows = [
            {
                "trade_date": date(2025, 1, 2) + timedelta(days=t),
                "instrument_id": 1,
                "open": 10.0,
                "close": 10.0,
                "adj_close": 50.0,
                "eq.open": 50.0,
                "eq.vwap": 50.0,
                "adv_20d": 1e8,
                "sig": 1.0 if t % 2 == 0 else -1.0,
            }
            for t in range(10)
        ]
        panel, sig = build_panel_from_dataframe(pl.DataFrame(rows), signal_col="sig")
        res = VectorizedBacktestEngine().run(
            panel,
            signals=sig,
            config=VectorizedBacktestConfig(
                initial_cash=1_000_000.0,
                rebalance_freq="daily",
                price_mode="next_open",
                top_k=1,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_y=0.0,
                is_etf=True,
            ),
        )
        assert all(abs(nav - 1_000_000.0) < 1e-6 for nav in res.nav)

    def test_extreme_low_adv_sell_slippage_capped_and_inf_weight_sanitized(
        self,
    ) -> None:
        """Regression #9: sell slippage capped non-negative; inf weights finite."""
        panel, _ = _make_panel(t_len=6, n_len=2)
        low_adv_panel = VectorizedMarketPanel(
            dates=panel.dates,
            instrument_ids=panel.instrument_ids,
            open=panel.open,
            close=panel.close,
            vwap=panel.vwap,
            is_suspended=panel.is_suspended,
            is_one_word_limit=panel.is_one_word_limit,
            is_limit_up=panel.is_limit_up,
            is_limit_down=panel.is_limit_down,
            adv_20d=np.full_like(panel.adv_20d, 20.0),
            volatility_20d=np.full_like(panel.volatility_20d, 0.05),
        )
        weights = np.array(
            [[1.0, 0.0], [0.0, 0.0], [1.0, 0.0], [0.0, 0.0], [np.inf, 0.0], [0.0, 0.0]]
        )
        res = VectorizedBacktestEngine().run(
            low_adv_panel,
            target_weights=weights,
            config=VectorizedBacktestConfig(
                initial_cash=1_000_000.0,
                rebalance_freq="daily",
                price_mode="close",
                max_adv_participation=0.0,
                impact_y=0.5,
                is_etf=True,
            ),
        )
        assert all(np.isfinite(nav) and nav >= 0.0 for nav in res.nav)
        assert np.isfinite(res.total_slippage)

    def test_next_open_is_not_blocked_by_eod_close_limit_flags(self) -> None:
        """Regression #19: next_open ignores EOD close limit flags if not one-word."""
        panel, _ = _make_panel(t_len=5, n_len=2)
        eod_limit_panel = VectorizedMarketPanel(
            dates=panel.dates,
            instrument_ids=panel.instrument_ids,
            open=panel.open,
            close=panel.close,
            vwap=panel.vwap,
            is_suspended=panel.is_suspended,
            is_one_word_limit=np.zeros_like(panel.is_one_word_limit),
            is_limit_up=np.ones_like(panel.is_limit_up),
            is_limit_down=np.ones_like(panel.is_limit_down),
            adv_20d=panel.adv_20d,
            volatility_20d=panel.volatility_20d,
        )
        weights = np.array([[1.0, 0.0], [1.0, 0.0], [0.0, 0.0], [0.0, 0.0], [0.0, 0.0]])
        res = VectorizedBacktestEngine().run(
            eod_limit_panel,
            target_weights=weights,
            config=VectorizedBacktestConfig(
                initial_cash=100_000.0,
                rebalance_freq="daily",
                price_mode="next_open",
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_y=0.0,
                is_etf=True,
            ),
        )
        assert res.blocked_buys == 0
        assert res.blocked_sells == 0
        assert res.total_turnover > 0.0

    def test_parameter_sweep_helper_edge_branches(self) -> None:
        from ditto_backtest.vectorized.parameter_sweep import (
            _compute_plateau_smoothness,
            _downsample_nav,
            apply_named_param,
        )

        # Downsampling longer NAV series trims to exact requested count
        long_nav = tuple(float(i) for i in range(100))
        sampled = _downsample_nav(long_nav, max_points=10)
        assert len(sampled) == 10
        assert sampled[0] == 0.0
        assert sampled[-1] == 99.0

        # Plateau smoothness handles empty, singleton, constant, and NaN grids
        assert _compute_plateau_smoothness(np.empty((0, 0), dtype=np.float64)) == 0.0
        assert _compute_plateau_smoothness(np.array([[1.5]])) == 1.0
        assert _compute_plateau_smoothness(np.full((2, 2), 2.0)) == 1.0
        assert (
            _compute_plateau_smoothness(np.array([[1.0, np.nan], [np.nan, 2.0]])) == 1.0
        )

        # apply_named_param handles slippage, impact_y, and unknown axis safely
        base = VectorizedBacktestConfig()
        assert (
            apply_named_param(base, "base_slippage_bps", 7.5).base_slippage_bps == 7.5
        )
        assert apply_named_param(base, "impact_y", 0.25).impact_y == 0.25
        assert apply_named_param(base, "unknown_axis", 42) == base


class TestTrack1FiveBlockAlignment:
    """Verify Track 1 enforces Block 3 & Block 4 constraints consistently."""

    def test_max_single_weight_cap_redistributes_or_retains_cash_and_changes_nav(
        self,
    ) -> None:
        from ditto_backtest.vectorized.engine import apply_weight_constraints

        # 1) Uncapped stocks absorb clipped excess up to investable=0.90
        raw = np.array([0.60, 0.15, 0.15, 0.10], dtype=np.float64)
        capped, clips, min_drops = apply_weight_constraints(
            raw, investable=0.90, max_single_weight=0.30, min_weight=0.0
        )
        assert clips == 1
        assert min_drops == 0
        assert capped[0] == pytest.approx(0.30)
        assert float(np.sum(capped)) == pytest.approx(0.90)
        assert all(w <= 0.30 + 1e-12 for w in capped)

        # 2) When all chosen stocks hit cap (3 * 0.05 = 0.15 < 1.0), surplus stays cash
        capped_all, clips_all, _ = apply_weight_constraints(
            np.array([1.0, 1.0, 1.0], dtype=np.float64),
            investable=1.0,
            max_single_weight=0.05,
            min_weight=0.0,
        )
        assert clips_all == 3
        assert np.allclose(capped_all, [0.05, 0.05, 0.05])

        # 3) Engine NAV with 5% cap vs 25% cap differs materially on trending panel
        panel, signals = _make_panel(t_len=30, n_len=4, seed=7)
        eng = VectorizedBacktestEngine()
        res_25 = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="weekly",
                top_k=2,
                max_single_weight=0.25,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        res_05 = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="weekly",
                top_k=2,
                max_single_weight=0.05,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        assert res_05.single_weight_cap_clips > 0
        assert res_25.single_weight_cap_clips > 0
        assert res_05.nav[-1] != pytest.approx(res_25.nav[-1], rel=1e-4)
        # 5% cap invests <=10% total vs 50% total, so total return magnitude is smaller
        assert abs(res_05.total_return) < abs(res_25.total_return)

    def test_allocation_methods_cash_target_and_min_weight_take_effect(self) -> None:
        t_len = 40
        dates = tuple(
            (date(2025, 1, 2) + timedelta(days=i)).isoformat() for i in range(t_len)
        )
        # Asset 0: steady +0.4%/day (low vol); Asset 1: volatile alternating -2%/+2.2%
        c0 = 10.0 * np.cumprod(np.full(t_len, 1.004))
        alt = np.where(np.arange(t_len) % 2 == 0, 1.025, 0.980)
        c1 = 10.0 * np.cumprod(alt)
        close = np.column_stack([c0, c1])
        false_b = np.zeros((t_len, 2), dtype=np.bool_)
        vol = np.column_stack([np.full(t_len, 0.005), np.full(t_len, 0.04)])
        panel = VectorizedMarketPanel(
            dates=dates,
            instrument_ids=(1, 2),
            open=close.copy(),
            close=close,
            vwap=close.copy(),
            is_suspended=false_b.copy(),
            is_one_word_limit=false_b.copy(),
            is_limit_up=false_b.copy(),
            is_limit_down=false_b.copy(),
            adv_20d=np.full((t_len, 2), 1e9),
            volatility_20d=vol,
        )
        signals = np.tile(np.array([1.0, 2.0]), (t_len, 1))
        eng = VectorizedBacktestEngine()

        res_eq = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="weekly",
                top_k=2,
                allocation_method="equal_weight",
                cash_target=0.0,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        res_inv = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="weekly",
                top_k=2,
                allocation_method="inverse_vol",
                cash_target=0.0,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        res_rp = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="weekly",
                top_k=2,
                allocation_method="risk_parity",
                cash_target=0.2,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        res_minw = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="weekly",
                top_k=2,
                allocation_method="score_weight",
                min_weight=0.45,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        assert res_inv.nav[-1] != pytest.approx(res_eq.nav[-1], rel=1e-4)
        assert res_rp.nav[-1] != pytest.approx(res_eq.nav[-1], rel=1e-4)
        assert res_minw.min_weight_drops > 0

    def test_block3_regime_overlays_and_trailing_stop_trigger_counts(self) -> None:
        # Build 30-day panel spanning March 20 -> April 18, 2025
        t_len = 30
        dates = tuple(
            (date(2025, 3, 20) + timedelta(days=i)).isoformat() for i in range(t_len)
        )
        # Stock 0 rises 15 days then drops 12% (triggers trailing stop + breadth < 100%)
        c0 = np.array(
            [10.0 * (1.01**i) for i in range(15)]
            + [10.0 * (1.01**14) * (0.985 ** (i - 14)) for i in range(15, t_len)],
            dtype=np.float64,
        )
        # Stock 1 monotonically declines so breadth is never 100% once MA20 warms up
        c1 = np.array([10.0 * (0.995**i) for i in range(t_len)], dtype=np.float64)
        close = np.column_stack([c0, c1])
        false_b = np.zeros((t_len, 2), dtype=np.bool_)
        panel = VectorizedMarketPanel(
            dates=dates,
            instrument_ids=(1, 2),
            open=close.copy(),
            close=close,
            vwap=close.copy(),
            is_suspended=false_b.copy(),
            is_one_word_limit=false_b.copy(),
            is_limit_up=false_b.copy(),
            is_limit_down=false_b.copy(),
            adv_20d=np.full((t_len, 2), 1e9),
            volatility_20d=np.full((t_len, 2), 0.02),
        )
        signals = np.tile(np.array([2.0, 1.0]), (t_len, 1))
        eng = VectorizedBacktestEngine()

        # 1) defensive_cash stays 100% cash
        res_def = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="daily",
                top_k=1,
                macro_regime_filter="defensive_cash",
            ),
        )
        assert res_def.macro_defensive_days > 0
        assert all(v == pytest.approx(1_000_000.0) for v in res_def.nav)

        # 2) breadth_min_ratio=1.0 gates out buys once MA20 has >=5 samples
        res_breadth = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="daily",
                top_k=1,
                breadth_min_ratio=1.0,
            ),
        )
        assert res_breadth.breadth_de_risk_days > 0

        # 3) april_small_cap_empty liquidates during April
        res_april = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="daily",
                top_k=1,
                april_small_cap_empty=True,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        assert res_april.april_empty_days > 0
        april_indices = [i for i, d in enumerate(dates) if d[5:7] == "04"]
        # After first April execution day, portfolio is 100% cash -> flat NAV in April
        assert res_april.nav[april_indices[-1]] == pytest.approx(
            res_april.nav[april_indices[1]], rel=1e-9
        )

        # 4) benchmark_ma_window triggers when equal-weight index drops below MA5
        res_bma = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="daily",
                top_k=1,
                benchmark_ma_window=5,
            ),
        )
        assert res_bma.benchmark_ma_off_days > 0

        # 5) trailing_stop_rate exits Stock 0 on non-rebalance day when drawdown >= 5%
        res_stop = eng.run(
            panel,
            signals=signals,
            config=VectorizedBacktestConfig(
                rebalance_freq="monthly",
                top_k=1,
                trailing_stop_rate=0.05,
                commission_rate=0.0,
                stamp_duty_rate=0.0,
                transfer_fee_rate=0.0,
                base_slippage_bps=0.0,
                impact_model="none",
            ),
        )
        assert res_stop.trailing_stop_exits >= 1

    @pytest.mark.pit
    def test_track1_block3_block4_no_future_lookahead_sentinel(self) -> None:
        """Future sentinel: mutating bars after T_cut never changes NAV[0..T_cut]."""
        panel, signals = _make_panel(t_len=35, n_len=5, seed=99)
        t_cut = 20
        close_mut = panel.close.copy()
        open_mut = panel.open.copy()
        vwap_mut = panel.vwap.copy()
        close_mut[t_cut + 1 :] *= 5.0
        open_mut[t_cut + 1 :] *= 5.0
        vwap_mut[t_cut + 1 :] *= 5.0
        sig_mut = signals.copy()
        sig_mut[t_cut + 1 :] = -999.0

        mutated = VectorizedMarketPanel(
            dates=panel.dates,
            instrument_ids=panel.instrument_ids,
            open=open_mut,
            close=close_mut,
            vwap=vwap_mut,
            is_suspended=panel.is_suspended,
            is_one_word_limit=panel.is_one_word_limit,
            is_limit_up=panel.is_limit_up,
            is_limit_down=panel.is_limit_down,
            adv_20d=panel.adv_20d,
            volatility_20d=panel.volatility_20d,
        )
        cfg = VectorizedBacktestConfig(
            rebalance_freq="weekly",
            top_k=3,
            allocation_method="risk_parity",
            max_single_weight=0.25,
            cash_target=0.1,
            breadth_min_ratio=0.40,
            benchmark_ma_window=5,
            trailing_stop_rate=0.05,
        )
        eng = VectorizedBacktestEngine()
        base_res = eng.run(panel, signals=signals, config=cfg)
        mut_res = eng.run(mutated, signals=sig_mut, config=cfg)
        assert base_res.nav[: t_cut + 1] == pytest.approx(
            mut_res.nav[: t_cut + 1], rel=1e-12
        )

    def test_2d_sweep_supports_new_block4_config_fields(self) -> None:
        panel, signals = _make_panel(t_len=30, n_len=5, seed=11)
        sweep = run_parameter_sweep_2d(
            panel,
            x_axis=ParameterAxis("top_k", (2, 4)),
            y_axis=ParameterAxis("max_single_weight", (0.05, 0.25)),
            base_config=VectorizedBacktestConfig(
                allocation_method="inverse_vol",
                cash_target=0.05,
            ),
            base_signals=signals,
        )
        assert len(sweep.cells) == 4
        assert len({round(c.annual_return, 6) for c in sweep.cells}) > 1

    @pytest.mark.pit
    def test_track1_pit_industry_per_rebalance_date_zero_future_leak(self) -> None:
        """Regression (#7): Track 1 CVXPY industry cap uses PIT per-date industries."""
        from ditto_backtest.vectorized.engine import build_panel_from_dataframe

        # 3 stocks over 12 dates; Stock 1 is "房地产" on dates 0..5, then reclassified
        # on dates 6..11 to either "计算机" (baseline) or "银行" (future sentinel).
        # Stocks 2 & 3 are "计算机" throughout.
        def _build_df(future_ind_stock1: str) -> pl.DataFrame:
            rows: list[dict[str, object]] = []
            for t in range(12):
                d = (date(2025, 1, 2) + timedelta(days=t)).isoformat()
                ind1 = "房地产" if t < 6 else future_ind_stock1
                specs = [
                    (1, ind1, 10.0 * (1.03**t), 3.0),
                    (2, "计算机", 10.0 * (1.01**t), 2.5),
                    (3, "计算机", 10.0 * (0.99**t), 2.0),
                ]
                for iid, ind, px, sig in specs:
                    rows.append(
                        {
                            "trade_date": d,
                            "instrument_id": iid,
                            "open": px,
                            "close": px,
                            "vwap": px,
                            "adv_20d": 1e9,
                            "is_suspended": False,
                            "is_one_word_limit": False,
                            "is_limit_up": False,
                            "is_limit_down": False,
                            "industry": ind,
                            "signal": sig,
                        }
                    )
            return pl.DataFrame(rows)

        p_base, sig_base = build_panel_from_dataframe(
            _build_df("计算机"), signal_col="signal"
        )
        p_sentinel, sig_sentinel = build_panel_from_dataframe(
            _build_df("银行"), signal_col="signal"
        )
        cfg = VectorizedBacktestConfig(
            rebalance_freq="weekly",
            top_k=3,
            allocation_method="cvxpy_turnover_penalized",
            max_single_weight=0.50,
            max_industry_weight=0.40,
            turnover_penalty_lambda=0.001,
            commission_rate=0.0,
            stamp_duty_rate=0.0,
            transfer_fee_rate=0.0,
            base_slippage_bps=0.0,
            impact_model="none",
        )
        eng = VectorizedBacktestEngine()
        res_base = eng.run(p_base, signals=sig_base, config=cfg)
        res_sentinel = eng.run(p_sentinel, signals=sig_sentinel, config=cfg)

        # Future industry reclassification on day 6+ MUST NOT alter NAV on days 0..5!
        assert res_base.nav[:6] == pytest.approx(res_sentinel.nav[:6], rel=1e-12)
        # On day 0, Stock 1 is "房地产" (not sharing the 0.40 "计算机" cap with 2 & 3),
        # so total invested weight on day 0 is ~0.80 (0.40 + 0.40), NOT capped to 0.40!
        assert res_base.nav[5] > 1.0 + 0.04
