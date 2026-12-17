"""Unit & PIT tests for Track 1 Block 3/4 defense enhancements."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import numpy as np
import pytest
from ditto_backtest.vectorized.engine import VectorizedBacktestEngine
from ditto_backtest.vectorized.models import (
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)


def _trading_dates(start: date, count: int) -> tuple[str, ...]:
    out: list[str] = []
    cur = start
    while len(out) < count:
        if cur.weekday() < 5:
            out.append(cur.isoformat())
        cur += timedelta(days=1)
    return tuple(out)


def _panel_from_ohlc(
    dates: tuple[str, ...],
    instrument_ids: tuple[int, ...],
    close: np.ndarray,
    *,
    open_arr: np.ndarray | None = None,
    high: np.ndarray | None = None,
    low: np.ndarray | None = None,
    industries: tuple[str, ...] | None = None,
    is_etf_mask: np.ndarray | None = None,
) -> VectorizedMarketPanel:
    t_len, n_len = close.shape
    op = open_arr if open_arr is not None else close.copy()
    hi = high if high is not None else close * 1.005
    lo = low if low is not None else close * 0.995
    zeros_b = np.zeros((t_len, n_len), dtype=np.bool_)
    adv = np.full((t_len, n_len), 1e10, dtype=np.float64)
    vol = np.full((t_len, n_len), 0.02, dtype=np.float64)
    return VectorizedMarketPanel(
        dates=dates,
        instrument_ids=instrument_ids,
        open=op.astype(np.float64),
        close=close.astype(np.float64),
        vwap=close.astype(np.float64),
        is_suspended=zeros_b,
        is_one_word_limit=zeros_b,
        is_limit_up=zeros_b,
        is_limit_down=zeros_b,
        adv_20d=adv,
        volatility_20d=vol,
        high=hi.astype(np.float64),
        low=lo.astype(np.float64),
        industries=industries,
        is_etf_mask=is_etf_mask,
    )


def test_hwm_trailing_stop_exits_on_drawdown_from_post_entry_peak_above_cost() -> None:
    """HWM stop exits when price drops 15% from peak 20->17 despite +70% vs cost 10."""
    # Day 0: signal; Day 1: enter at 10; Day 2..5: rally to 20; Day 6: pullback to 17;
    # Day 7: exit at open=17; Day 8..10: crash to 8.
    closes = np.array(
        [[10.0], [10.0], [12.0], [15.0], [18.0], [20.0], [17.0], [17.0], [12.0], [8.0]],
        dtype=np.float64,
    )
    opens = np.array(
        [[10.0], [10.0], [12.0], [15.0], [18.0], [20.0], [19.0], [17.0], [12.0], [8.0]],
        dtype=np.float64,
    )
    dates = _trading_dates(date(2025, 1, 2), len(closes))
    panel = _panel_from_ohlc(dates, (101,), closes, open_arr=opens)
    signals = np.ones_like(closes)

    base_cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="monthly",
        price_mode="next_open",
        top_k=1,
        commission_rate=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=1.0,
    )
    no_stop = VectorizedBacktestEngine().run(panel, signals=signals, config=base_cfg)
    hwm_cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="monthly",
        price_mode="next_open",
        top_k=1,
        trailing_stop_mode="hwm_pct",
        trailing_stop_value=0.10,
        commission_rate=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=1.0,
    )
    with_hwm = VectorizedBacktestEngine().run(panel, signals=signals, config=hwm_cfg)

    assert with_hwm.trailing_stop_exits >= 1
    assert with_hwm.nav[-1] == pytest.approx(1_700_000.0, rel=1e-4)
    assert no_stop.nav[-1] == pytest.approx(800_000.0, rel=1e-4)


@pytest.mark.pit
def test_atr_multiple_stop_triggers_causally_with_future_sentinel() -> None:
    """ATR_20 dynamic stop triggers at peak - k*ATR and ignores future volatility."""
    # Warmup 20 stable days with high-low = 1.0 (ATR_20 == 1.0), then rally to 110,
    # pullback to 107.5 (2.5 drop from peak -> triggers k=2.0, not k=4.0), then crash.
    t_len = 28
    close = np.full((t_len, 1), 100.0, dtype=np.float64)
    close[20] = 105.0
    close[21] = 110.0
    close[22] = 107.5
    close[23:] = 90.0
    high = close + 0.5
    low = close - 0.5
    # Keep true range exactly 1.0 during warmup; on day 20..22 compute tight high/low
    opens = close.copy()
    opens[23] = 107.5  # Day 23 open before crash to 90

    dates = _trading_dates(date(2025, 1, 2), t_len)
    panel = _panel_from_ohlc(dates, (101,), close, open_arr=opens, high=high, low=low)
    signals = np.ones_like(close)

    base_cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="monthly",
        price_mode="next_open",
        top_k=1,
        commission_rate=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=1.0,
    )
    tight = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(
            base_cfg,
            trailing_stop_mode="atr_multiple",
            trailing_stop_value=1.5,
        ),
    )
    wide = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(
            base_cfg,
            trailing_stop_mode="atr_multiple",
            trailing_stop_value=10.0,
        ),
    )
    assert tight.trailing_stop_exits >= 1
    assert tight.nav[23] > wide.nav[23]

    # PIT future-sentinel: explode volatility on day 24+ -> NAV[0..23] identical
    high_mut = high.copy()
    low_mut = low.copy()
    close_mut = close.copy()
    high_mut[24:] = 500.0
    low_mut[24:] = 1.0
    close_mut[24:] = 250.0
    panel_mut = _panel_from_ohlc(
        dates, (101,), close_mut, open_arr=opens, high=high_mut, low=low_mut
    )
    tight_mut = VectorizedBacktestEngine().run(
        panel_mut,
        signals=signals,
        config=replace(
            base_cfg,
            trailing_stop_mode="atr_multiple",
            trailing_stop_value=1.5,
        ),
    )
    assert tight_mut.nav[:24] == pytest.approx(tight.nav[:24], rel=1e-12)


def test_vol_targeting_scales_exposure_and_routes_freed_weight_to_defensive_etf() -> (
    None
):
    """Vol targeting cuts realized vol; defensive ETF earns carry on freed weight."""
    t_len = 60
    dates = _trading_dates(date(2025, 1, 2), t_len)
    # High-vol oscillating stock (~38% ann vol) + steady rising bond ETF (+0.1%/day)
    stock = np.empty(t_len, dtype=np.float64)
    etf = np.empty(t_len, dtype=np.float64)
    p_s, p_e = 10.0, 100.0
    for i in range(t_len):
        ret_s = 0.025 if i % 2 == 0 else -0.023
        p_s *= 1.0 + ret_s
        p_e *= 1.001
        stock[i] = p_s
        etf[i] = p_e

    close = np.column_stack([stock, etf])
    panel = _panel_from_ohlc(
        dates,
        (101, 9001),
        close,
        is_etf_mask=np.array([False, True], dtype=np.bool_),
    )
    # Signal only scores stock 101; defensive ETF 9001 is NaN in alpha signals.
    signals = np.column_stack([np.ones(t_len), np.full(t_len, np.nan)])

    base_cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="weekly",
        price_mode="next_open",
        top_k=1,
        commission_rate=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=1.0,
    )
    unscaled = VectorizedBacktestEngine().run(panel, signals=signals, config=base_cfg)
    vt_cash = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(base_cfg, target_vol_annual=0.12),
    )
    vt_etf = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(
            base_cfg,
            target_vol_annual=0.12,
            defensive_asset_instrument_id=9001,
        ),
    )

    assert vt_cash.vol_target_de_risk_days > 0
    assert vt_cash.annual_volatility < unscaled.annual_volatility * 0.75
    assert vt_etf.vol_target_de_risk_days > 0
    # Freed weight invested in rising bond ETF outperforms 0% cash.
    assert vt_etf.nav[-1] > vt_cash.nav[-1] * 1.01


def test_april_regime_gate_switches_to_defensive_etf_and_rotates_back_in_may() -> None:
    """April empty switches equity to defensive ETF (zero stamp duty), back in May."""
    dates = _trading_dates(date(2025, 3, 20), 40)  # spans Mar, Apr, May
    t_len = len(dates)
    stock = np.empty(t_len, dtype=np.float64)
    etf = np.empty(t_len, dtype=np.float64)
    ps, pe = 10.0, 100.0
    for i, d_str in enumerate(dates):
        if d_str[5:7] == "04":
            ps *= 0.995  # equity falls in April
            pe *= 1.003  # defensive treasury ETF rises in April
        elif d_str[5:7] == "05":
            ps *= 1.008  # equity rallies strongly in May
            pe *= 1.000
        stock[i] = ps
        etf[i] = pe

    close = np.column_stack([stock, etf])
    panel = _panel_from_ohlc(
        dates,
        (101, 9001),
        close,
        is_etf_mask=np.array([False, True], dtype=np.bool_),
    )
    signals = np.column_stack([np.ones(t_len), np.full(t_len, np.nan)])
    base_cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="weekly",
        price_mode="next_open",
        top_k=1,
        april_small_cap_empty=True,
        commission_rate=0.0,
        stamp_duty_rate=0.0005,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=1.0,
    )
    cash_res = VectorizedBacktestEngine().run(panel, signals=signals, config=base_cfg)
    etf_res = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(base_cfg, defensive_asset_instrument_id=9001),
    )

    assert etf_res.april_empty_days > 0
    # During April, ETF-defensive outperforms cash-defensive substantially
    apr_indices = [i for i, d in enumerate(dates) if d[5:7] == "04"]
    last_apr = apr_indices[-1]
    assert etf_res.nav[last_apr] > cash_res.nav[last_apr] * 1.04
    # In May, strategy rotates back into rising equity (NAV grows after April!)
    assert etf_res.nav[-1] > etf_res.nav[last_apr] * 1.03
    # ETF trades incur zero stamp duty, so total fees equal stock-only stamp duty
    assert etf_res.total_fees == pytest.approx(cash_res.total_fees, rel=0.05)


def test_track1_cvxpy_turnover_penalized_respects_lambda_and_industry_cap() -> None:
    """CVXPY turnover-penalized mode reduces turnover with higher lambda in Track 1."""
    t_len = 45
    dates = _trading_dates(date(2025, 1, 2), t_len)
    rng = np.random.default_rng(7)
    rets = rng.normal(0.0005, 0.015, size=(t_len, 4))
    close = 10.0 * np.cumprod(1.0 + rets, axis=0)
    panel = _panel_from_ohlc(
        dates,
        (1, 2, 3, 4),
        close,
        industries=("电子", "电子", "电子", "银行"),
    )
    # Oscillating alpha rankings every week
    signals = np.zeros((t_len, 4), dtype=np.float64)
    for t in range(t_len):
        if (t // 5) % 2 == 0:
            signals[t] = [3.0, 2.0, 1.0, -1.0]
        else:
            signals[t] = [-1.0, 1.0, 2.0, 3.0]

    base_cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="weekly",
        price_mode="next_open",
        top_k=4,
        allocation_method="cvxpy_turnover_penalized",
        max_single_weight=0.45,
        max_industry_weight=0.60,
        commission_rate=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=1.0,
    )
    low_lam = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(base_cfg, turnover_penalty_lambda=0.0),
    )
    high_lam = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(base_cfg, turnover_penalty_lambda=0.03),
    )
    assert high_lam.total_turnover < low_lam.total_turnover * 0.5


def test_non_cvxpy_allocation_enforces_max_industry_weight_cap() -> None:
    """D2/N4-3: Equal-weight rows enforce SW L1 max_industry_weight cap."""
    t_len = 25
    dates = _trading_dates(date(2025, 1, 2), t_len)
    elec = 10.0 * (1.02 ** np.arange(t_len))
    bank = np.full(t_len, 10.0, dtype=np.float64)
    close = np.column_stack([elec, elec, elec, bank])
    panel = _panel_from_ohlc(
        dates,
        (1, 2, 3, 4),
        close,
        industries=("电子", "电子", "电子", "银行"),
    )
    signals = np.tile(np.array([4.0, 3.0, 2.0, 1.0]), (t_len, 1))
    base_cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="weekly",
        price_mode="next_open",
        top_k=4,
        allocation_method="equal_weight",
        max_single_weight=0.50,
        commission_rate=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=1.0,
    )
    uncapped = VectorizedBacktestEngine().run(panel, signals=signals, config=base_cfg)
    capped = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(base_cfg, max_industry_weight=0.30),
    )
    assert capped.single_weight_cap_clips > 0
    assert capped.nav[-1] < uncapped.nav[-1] * 0.85


def test_non_rebalance_day_trailing_stop_rotates_freed_cash_into_defensive_etf() -> (
    None
):
    """D2: Mid-month trailing-stop exit rotates freed cash into defensive ETF."""
    t_len = 22
    dates = _trading_dates(date(2025, 1, 2), t_len)
    stock = np.full(t_len, 10.0, dtype=np.float64)
    stock[3:] = 8.0
    etf = 100.0 * (1.01 ** np.arange(t_len))
    close = np.column_stack([stock, etf])
    panel = _panel_from_ohlc(
        dates,
        (101, 9001),
        close,
        is_etf_mask=np.array([False, True], dtype=np.bool_),
    )
    signals = np.column_stack([np.ones(t_len), np.full(t_len, np.nan)])
    base_cfg = VectorizedBacktestConfig(
        initial_cash=1_000_000.0,
        rebalance_freq="monthly",
        price_mode="next_open",
        top_k=1,
        trailing_stop_mode="hwm_pct",
        trailing_stop_value=0.10,
        commission_rate=0.0,
        stamp_duty_rate=0.0,
        transfer_fee_rate=0.0,
        base_slippage_bps=0.0,
        impact_model="none",
        max_adv_participation=1.0,
    )
    cash_stop = VectorizedBacktestEngine().run(panel, signals=signals, config=base_cfg)
    etf_stop = VectorizedBacktestEngine().run(
        panel,
        signals=signals,
        config=replace(base_cfg, defensive_asset_instrument_id=9001),
    )
    assert cash_stop.trailing_stop_exits >= 1
    assert etf_stop.trailing_stop_exits >= 1
    assert etf_stop.nav[-1] > cash_stop.nav[-1] * 1.10


def test_industry_cap_helpers_cover_panel_modes_and_zero_weights() -> None:
    """Cover _resolve_chosen_industries panel modes and zero-weight cap rows."""
    from ditto_backtest.vectorized.engine import (
        _apply_row_industry_cap,
        _resolve_chosen_industries,
    )

    chosen = np.array([0, 1, 2], dtype=np.intp)
    assert _resolve_chosen_industries(None, 0, chosen) is None

    dates = _trading_dates(date(2025, 1, 2), 2)
    close = np.full((2, 3), 10.0, dtype=np.float64)
    panel_no_ind = _panel_from_ohlc(dates, (1, 2, 3), close)
    assert _resolve_chosen_industries(panel_no_ind, 0, chosen) is None

    panel_by_date = replace(
        panel_no_ind,
        industries_by_date=(("电子", "银行", "医药"), ("银行", "银行", "电子")),
    )
    assert _resolve_chosen_industries(panel_by_date, 1, chosen) == (
        "银行",
        "银行",
        "电子",
    )

    weights = np.array([0.0, 0.45, 0.45], dtype=np.float64)
    clips = _apply_row_industry_cap(weights, ("电子", "电子", "电子"), 0.50)
    assert clips >= 1
    assert weights[0] == 0.0
    assert float(weights[1] + weights[2]) == pytest.approx(0.50, abs=1e-9)
