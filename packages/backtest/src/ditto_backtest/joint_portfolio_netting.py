"""
True Joint-Cash Multi-Strategy Track 2 Netting Backtest Engine.

Executes multiple strategy sleeves over ONE shared cash and position pool on
every rebalance date using unadjusted real market prices, A-share/ETF/CB
``InstrumentMicrostructure`` lot rounding, T+1 sell freeze, limit-up/down
rejection, suspension deferral with resumption retry, PIT-active corporate
actions, causal 60-day rolling ``inverse_vol`` / ``risk_parity`` member
weighting, SSE GC001 idle-cash reverse repo on free cash, and integrated CFFEX
index-futures Beta hedging with real initial margin lockup, daily MTM
margin-call detection & deleveraging, and roll-day basis accounting.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final, Literal

import numpy as np
from ditto_kernel.microstructure import InstrumentMicrostructure
from ditto_portfolio.strategy_portfolio_netting import (
    StrategyWeightingMode,
    compute_strategy_member_weights,
)
from ditto_strategy.trade_fees import historical_stamp_duty_rate

from ditto_backtest._joint_pool_execution import (
    FeeSchedule,
    FuturesPoolState,
    JointBarQuote,
    JointCorporateAction,
    MarginCallEvent,
    PoolBook,
    PoolRebalanceContext,
    apply_corporate_actions_to_pool,
    rebalance_pool_realistic,
    size_and_lock_futures_hedge,
    step_futures_mtm_and_margin,
)
from ditto_backtest.multi_asset import (
    FuturesBarPoint,
    FuturesHedgeConfig,
    Gc001RepoConfig,
    compute_gc001_daily_repo_income,
    estimate_ols_beta,
)

__all__ = [
    "JointBarQuote",
    "JointCashBacktestConfig",
    "JointCashBacktestResult",
    "JointCorporateAction",
    "JointMarketData",
    "JointSignalSource",
    "MarginCallEvent",
    "RebalanceSyncMode",
    "historical_a_share_stamp_duty_rate",
    "simulate_joint_cash_multi_strategy",
]

type RebalanceSyncMode = Literal["unified", "independent"]
type JointSignalSource = Literal["persisted_packages", "pit_generated", "hybrid"]

_ZERO_TOL: Final[float] = 1e-12
_TRADING_DAYS_PER_YEAR: Final[float] = 244.0
_MIN_SERIES_LEN: Final[int] = 2
_THURSDAY_WEEKDAY: Final[int] = 3
_THURSDAY_OCCUPANCY_DAYS: Final[int] = 3


def historical_a_share_stamp_duty_rate(trade_date: str) -> float:
    """Return authoritative A-share sell-side stamp duty rate for ``trade_date``."""
    return historical_stamp_duty_rate(trade_date, asset_class="stock")


@dataclass(frozen=True, slots=True)
class JointMarketData:
    """Optional unadjusted bars, microstructure, corporate actions & warmup returns."""

    bars_by_date: Mapping[str, Mapping[int, JointBarQuote]] | None = None
    microstructures: Mapping[int, InstrumentMicrostructure] | None = None
    corporate_actions_by_date: Mapping[str, Sequence[JointCorporateAction]] | None = (
        None
    )
    member_return_history: Mapping[str, Mapping[str, float]] | None = None
    signal_source: JointSignalSource = "persisted_packages"


@dataclass(frozen=True, slots=True)
class JointCashBacktestConfig:
    """Execution friction and multi-asset overlay settings for joint-cash backtest."""

    initial_cash_cny: float = 1_000_000.0
    commission_rate: float = 0.00025
    min_commission_cny: float = 5.0
    transfer_fee_rate: float = 0.00001
    slippage_bps: float = 5.0
    lot_size: int = 100
    use_historical_stamp_duty: bool = True
    stamp_duty_override: float | None = None
    gc001: Gc001RepoConfig | None = None
    futures_hedge: FuturesHedgeConfig | None = None
    weighting_mode: StrategyWeightingMode = "fixed"
    rebalance_sync_mode: RebalanceSyncMode = "independent"
    weighting_lookback_days: int = 60
    enforce_t_plus_1: bool = True
    market_data: JointMarketData | None = None

    def to_fee_schedule(self) -> FeeSchedule:
        """Build immutable execution fee schedule."""
        return FeeSchedule(
            commission_rate=self.commission_rate,
            min_commission_cny=self.min_commission_cny,
            transfer_fee_rate=self.transfer_fee_rate,
            slippage_bps=self.slippage_bps,
            lot_size=self.lot_size,
            use_historical_stamp_duty=self.use_historical_stamp_duty,
            stamp_duty_override=self.stamp_duty_override,
            enforce_t_plus_1=self.enforce_t_plus_1,
        )


@dataclass(frozen=True, slots=True)
class JointCashBacktestResult:
    """Exact realized joint-cash netted vs un-netted separate-sleeve outcomes."""

    strategy_ids: tuple[str, ...]
    member_weights: dict[str, float]
    dates: tuple[str, ...]
    netted_nav_series: tuple[tuple[str, float], ...]
    unnetted_nav_series: tuple[tuple[str, float], ...]
    hedged_nav_series: tuple[tuple[str, float], ...]
    gross_turnover: float
    net_turnover: float
    saved_turnover: float
    netting_efficiency_pct: float
    unnetted_total_cost_cny: float
    netted_total_cost_cny: float
    realized_netting_savings_cny: float
    gc001_repo_income_cny: float
    futures_hedge_pnl_cny: float
    futures_roll_cost_cny: float
    realized_unhedged_beta: float | None
    realized_hedged_beta: float | None
    netted_total_return: float
    unnetted_total_return: float
    netting_alpha_bps: float
    netted_sharpe: float
    netted_max_drawdown: float
    netted_order_count: int
    unnetted_order_count: int
    peak_locked_futures_margin_cny: float = 0.0
    avg_locked_futures_margin_cny: float = 0.0
    futures_roll_basis_spread_cny: float = 0.0
    margin_call_events: tuple[MarginCallEvent, ...] = ()
    futures_roll_count: int = 0
    signal_source: JointSignalSource = "persisted_packages"
    weighting_mode: StrategyWeightingMode = "fixed"
    rebalance_sync_mode: RebalanceSyncMode = "independent"
    blocked_limit_order_count: int = 0
    deferred_suspended_order_count: int = 0
    cash_dividends_cny: float = 0.0
    gc001_real_rate_coverage_ratio: float = 0.0


def _calendar_days_between(prev_iso: str, cur_iso: str) -> int:
    try:
        delta = (date.fromisoformat(cur_iso) - date.fromisoformat(prev_iso)).days
        return max(1, delta)
    except ValueError:
        return 1


def _nav_metrics(nav_series: Sequence[tuple[str, float]]) -> tuple[float, float, float]:
    if len(nav_series) < _MIN_SERIES_LEN:
        return 0.0, 0.0, 0.0
    vals = np.asarray([v for _, v in nav_series], dtype=np.float64)
    rets = vals[1:] / np.maximum(vals[:-1], _ZERO_TOL) - 1.0
    total_ret = float(vals[-1] / max(vals[0], _ZERO_TOL) - 1.0)
    std = float(np.std(rets, ddof=1)) if rets.size >= _MIN_SERIES_LEN else 0.0
    sharpe = (
        float(np.mean(rets) / std * math.sqrt(_TRADING_DAYS_PER_YEAR))
        if std > _ZERO_TOL
        else 0.0
    )
    peaks = np.maximum.accumulate(vals)
    dd = (vals - peaks) / np.maximum(peaks, _ZERO_TOL)
    return total_ret, sharpe, float(np.min(dd)) if dd.size > 0 else 0.0


def _combine_net_target_weights(
    sids: tuple[str, ...],
    member_weights: Mapping[str, float],
    sleeve_targets: Mapping[str, Mapping[int, float]],
) -> dict[int, float]:
    combined: dict[int, float] = {}
    for s in sids:
        s_tgt = sleeve_targets.get(s)
        if not s_tgt:
            continue
        w_s = member_weights[s]
        for iid, w_i in s_tgt.items():
            if w_i > _ZERO_TOL:
                combined[int(iid)] = combined.get(int(iid), 0.0) + w_s * float(w_i)
    return combined


def _drifted_sleeve_weights(
    pool: PoolBook,
    mark_prices: Mapping[int, float],
) -> dict[int, float]:
    eq = pool.equity(mark_prices)
    if eq <= _ZERO_TOL:
        return {}
    return {
        iid: (qty * mark_prices[iid]) / eq
        for iid, qty in pool.shares.items()
        if qty > 0 and iid in mark_prices and mark_prices[iid] > _ZERO_TOL
    }


def _sse_gc001_occupancy_days(
    *,
    prev_date: str,
    cur_date: str,
    next_date: str | None,
) -> int:
    if next_date is not None:
        return _calendar_days_between(cur_date, next_date)
    return (
        _THURSDAY_OCCUPANCY_DAYS
        if date.fromisoformat(prev_date).weekday() == _THURSDAY_WEEKDAY
        else 1
    )


@dataclass(slots=True)
class _JointSimState:
    sids: tuple[str, ...]
    cfg: JointCashBacktestConfig
    fee: FeeSchedule
    market: JointMarketData
    net_pool: PoolBook
    sleeve_pools: dict[str, PoolBook]
    current_member_weights: dict[str, float]
    base_member_weights: dict[str, float]
    sleeve_daily_returns: dict[str, list[float]]
    sleeve_prev_equity: dict[str, float]
    hedged_pool: PoolBook | None = None
    futures_state: FuturesPoolState | None = None
    net_total_cost: float = 0.0
    net_turnover_sum: float = 0.0
    net_order_count: int = 0
    gc001_income_net: float = 0.0
    gc001_income_hedged: float = 0.0
    unnetted_total_cost: float = 0.0
    gross_turnover_sum: float = 0.0
    unnetted_order_count: int = 0
    active_sleeve_targets: dict[str, Mapping[int, float]] = field(default_factory=dict)
    netted_nav: list[tuple[str, float]] = field(default_factory=list)
    unnetted_nav: list[tuple[str, float]] = field(default_factory=list)
    hedged_nav: list[tuple[str, float]] = field(default_factory=list)
    last_close: dict[int, float] = field(default_factory=dict)
    prev_date: str | None = None
    prev_gc001_rate: float | None = None
    gc001_real_rate_days: int = 0
    gc001_total_rate_days: int = 0
    prev_net_eq: float = 0.0
    prev_hedged_eq: float = 0.0


def _credit_gc001_interest(
    state: _JointSimState,
    *,
    cur_date: str,
    next_date: str | None,
) -> None:
    gc = state.cfg.gc001
    if state.prev_date is None or gc is None or not gc.enabled:
        return
    state.gc001_total_rate_days += 1
    if state.prev_gc001_rate is not None:
        state.gc001_real_rate_days += 1
    cal_days = _sse_gc001_occupancy_days(
        prev_date=state.prev_date, cur_date=cur_date, next_date=next_date
    )
    repo_inc = compute_gc001_daily_repo_income(
        state.net_pool.cash,
        prev_day_annual_rate=state.prev_gc001_rate,
        calendar_days_held=cal_days,
        config=gc,
    )
    state.net_pool.cash += repo_inc
    state.gc001_income_net += repo_inc

    if state.hedged_pool is not None and state.futures_state is not None:
        free_cash = max(
            0.0, state.hedged_pool.cash - state.futures_state.locked_margin_cny
        )
        hedged_inc = compute_gc001_daily_repo_income(
            free_cash,
            prev_day_annual_rate=state.prev_gc001_rate,
            calendar_days_held=cal_days,
            config=gc,
        )
        state.hedged_pool.cash += hedged_inc
        state.gc001_income_hedged += hedged_inc

    for s in state.sids:
        state.sleeve_pools[s].cash += compute_gc001_daily_repo_income(
            state.sleeve_pools[s].cash,
            prev_day_annual_rate=state.prev_gc001_rate,
            calendar_days_held=cal_days,
            config=gc,
        )


def _update_causal_member_weights(state: _JointSimState) -> None:
    if state.cfg.weighting_mode == "fixed":
        return
    win = max(_MIN_SERIES_LEN, int(state.cfg.weighting_lookback_days))
    causal_series = {s: state.sleeve_daily_returns[s][-win:] for s in state.sids}
    state.current_member_weights = compute_strategy_member_weights(
        state.sids,
        weighting_mode=state.cfg.weighting_mode,
        fixed_weights=state.base_member_weights,
        return_series=causal_series,
    )


def _resolve_effective_targets(
    state: _JointSimState,
    day_targets: Mapping[str, Mapping[int, float]],
    pre_open_prices: Mapping[int, float],
) -> dict[str, Mapping[int, float]]:
    effective: dict[str, Mapping[int, float]] = {}
    for s in state.sids:
        if s in day_targets:
            state.active_sleeve_targets[s] = day_targets[s]
            effective[s] = day_targets[s]
            continue
        if state.cfg.rebalance_sync_mode == "independent":
            drifted = _drifted_sleeve_weights(state.sleeve_pools[s], pre_open_prices)
            if drifted:
                effective[s] = drifted
                continue
        if s in state.active_sleeve_targets:
            effective[s] = state.active_sleeve_targets[s]
    return effective


def _project_futures_margin_lock(
    fut: FuturesPoolState,
    pool: PoolBook,
    *,
    combined: Mapping[int, float],
    pre_open_prices: Mapping[int, float],
    cur_fut_bar: FuturesBarPoint | None,
) -> float:
    """Estimate pre-open futures margin reservation strictly from causal prices."""
    ref_fut_px = 0.0
    if (
        cur_fut_bar is not None
        and cur_fut_bar.pre_settle is not None
        and math.isfinite(cur_fut_bar.pre_settle)
        and cur_fut_bar.pre_settle > _ZERO_TOL
    ):
        ref_fut_px = float(cur_fut_bar.pre_settle)
    elif fut.prev_bar is not None and fut.prev_bar.futures_close > _ZERO_TOL:
        ref_fut_px = float(fut.prev_bar.futures_close)
    elif cur_fut_bar is not None and cur_fut_bar.futures_close > _ZERO_TOL:
        # Day-0 bootstrap before any prev_bar exists
        ref_fut_px = float(cur_fut_bar.futures_close)
    if ref_fut_px <= _ZERO_TOL:
        return fut.locked_margin_cny
    exposure_w = min(1.0, sum(max(0.0, w) for w in combined.values()))
    if exposure_w <= _ZERO_TOL:
        return 0.0
    eq = pool.equity(pre_open_prices)
    contract_notional = ref_fut_px * fut.config.effective_multiplier
    if contract_notional <= _ZERO_TOL:
        return fut.locked_margin_cny
    desired_ratio = max(
        0.0,
        min(fut.config.max_hedge_ratio, 1.0 - fut.config.target_beta),
    )
    ratio = fut.current_ratio if fut.contracts > 0 else desired_ratio
    est_contracts = max(
        fut.contracts,
        round((eq * exposure_w * ratio) / contract_notional),
    )
    return est_contracts * contract_notional * fut.config.margin_ratio


def _step_rebalance_day(
    state: _JointSimState,
    *,
    day_targets: Mapping[str, Mapping[int, float]],
    rebal_ctx: PoolRebalanceContext,
    cur_fut_bar: FuturesBarPoint | None,
) -> None:
    _update_causal_member_weights(state)
    effective_targets = _resolve_effective_targets(
        state, day_targets, rebal_ctx.mark_prices
    )
    combined = _combine_net_target_weights(
        state.sids, state.current_member_weights, effective_targets
    )
    net_to, net_cost, net_orders = rebalance_pool_realistic(
        state.net_pool, combined, rebal_ctx, locked_cash_cny=0.0
    )
    state.net_turnover_sum += net_to
    state.net_total_cost += net_cost
    state.net_order_count += net_orders

    if state.hedged_pool is not None and state.futures_state is not None:
        projected_lock = _project_futures_margin_lock(
            state.futures_state,
            state.hedged_pool,
            combined=combined,
            pre_open_prices=rebal_ctx.mark_prices,
            cur_fut_bar=cur_fut_bar,
        )
        rebalance_pool_realistic(
            state.hedged_pool, combined, rebal_ctx, locked_cash_cny=projected_lock
        )

    unnetted_eq_before = sum(
        state.sleeve_pools[s].equity(rebal_ctx.mark_prices) for s in state.sids
    )
    day_gross_notional = 0.0
    for s in state.sids:
        s_tgt = (
            effective_targets.get(s)
            if state.cfg.rebalance_sync_mode == "unified"
            else day_targets.get(s)
        )
        if s_tgt is None:
            continue
        s_eq_before = state.sleeve_pools[s].equity(rebal_ctx.mark_prices)
        s_to, s_cost, s_orders = rebalance_pool_realistic(
            state.sleeve_pools[s], s_tgt, rebal_ctx, locked_cash_cny=0.0
        )
        day_gross_notional += s_to * s_eq_before
        state.unnetted_total_cost += s_cost
        state.unnetted_order_count += s_orders
    if unnetted_eq_before > _ZERO_TOL:
        state.gross_turnover_sum += day_gross_notional / unnetted_eq_before


def _retry_deferred_orders(
    state: _JointSimState,
    *,
    rebal_ctx: PoolRebalanceContext,
    cur_fut_bar: FuturesBarPoint | None,
) -> None:
    """Retry any orders previously deferred by suspension, price limits, or T+1."""
    if state.net_pool.pending_target_weights is not None:
        net_to, net_cost, net_orders = rebalance_pool_realistic(
            state.net_pool,
            state.net_pool.pending_target_weights,
            rebal_ctx,
            locked_cash_cny=0.0,
        )
        state.net_turnover_sum += net_to
        state.net_total_cost += net_cost
        state.net_order_count += net_orders

    if (
        state.hedged_pool is not None
        and state.futures_state is not None
        and state.hedged_pool.pending_target_weights is not None
    ):
        projected_lock = _project_futures_margin_lock(
            state.futures_state,
            state.hedged_pool,
            combined=state.hedged_pool.pending_target_weights,
            pre_open_prices=rebal_ctx.mark_prices,
            cur_fut_bar=cur_fut_bar,
        )
        rebalance_pool_realistic(
            state.hedged_pool,
            state.hedged_pool.pending_target_weights,
            rebal_ctx,
            locked_cash_cny=projected_lock,
        )

    unnetted_eq_before = sum(
        state.sleeve_pools[s].equity(rebal_ctx.mark_prices) for s in state.sids
    )
    day_gross_notional = 0.0
    for s in state.sids:
        pending = state.sleeve_pools[s].pending_target_weights
        if pending is None:
            continue
        s_eq_before = state.sleeve_pools[s].equity(rebal_ctx.mark_prices)
        s_to, s_cost, s_orders = rebalance_pool_realistic(
            state.sleeve_pools[s], pending, rebal_ctx, locked_cash_cny=0.0
        )
        day_gross_notional += s_to * s_eq_before
        state.unnetted_total_cost += s_cost
        state.unnetted_order_count += s_orders
    if unnetted_eq_before > _ZERO_TOL and day_gross_notional > _ZERO_TOL:
        state.gross_turnover_sum += day_gross_notional / unnetted_eq_before


def _extract_day_quotes(
    trade_date: str,
    *,
    bars_by_date: Mapping[str, Mapping[int, JointBarQuote]] | None,
    prices_by_date: Mapping[str, Mapping[int, float]],
    last_close: dict[int, float],
) -> tuple[
    dict[int, JointBarQuote], dict[int, float], dict[int, float], dict[int, float]
]:
    """
    Return ``(day_bars, exec_prices, pre_open_prices, eod_mark_prices)``.

    - ``exec_prices`` contains strictly tradable day-``t`` open prices (never
      stale prior closes, preventing ghost fills on missing/suspended bars).
    - ``pre_open_prices`` combines prior close with day-``t`` open (never future
      15:00 close) for PIT-safe open rebalance equity valuation.
    - ``eod_mark_prices`` updates ``last_close`` with day-``t`` close for EOD NAV.
    """
    day_bars: dict[int, JointBarQuote] = {}
    exec_prices: dict[int, float] = {}
    pre_open_prices: dict[int, float] = dict(last_close)

    if bars_by_date is not None and trade_date in bars_by_date:
        for iid, bar in bars_by_date[trade_date].items():
            key = int(iid)
            day_bars[key] = bar
            if not bar.is_suspended:
                if math.isfinite(bar.open) and bar.open > _ZERO_TOL:
                    exec_prices[key] = float(bar.open)
                    pre_open_prices[key] = float(bar.open)
                elif math.isfinite(bar.close) and bar.close > _ZERO_TOL:
                    exec_prices[key] = float(bar.close)
                    pre_open_prices[key] = float(bar.close)
                if math.isfinite(bar.close) and bar.close > _ZERO_TOL:
                    last_close[key] = float(bar.close)
            elif key not in last_close and math.isfinite(bar.close) and bar.close > 0:
                last_close[key] = float(bar.close)
                pre_open_prices[key] = float(bar.close)
    else:
        for iid, px in prices_by_date.get(trade_date, {}).items():
            if math.isfinite(px) and px > _ZERO_TOL:
                key = int(iid)
                px_f = float(px)
                day_bars[key] = JointBarQuote(open=px_f, close=px_f)
                exec_prices[key] = px_f
                pre_open_prices[key] = px_f
                last_close[key] = px_f

    return day_bars, exec_prices, pre_open_prices, dict(last_close)


def _init_member_return_history(
    sids: tuple[str, ...],
    first_date: str,
    member_return_history: Mapping[str, Mapping[str, float]] | None,
) -> dict[str, list[float]]:
    if not member_return_history:
        return {s: [] for s in sids}
    date_sets = [
        {
            d
            for d, v in member_return_history.get(s, {}).items()
            if d < first_date and math.isfinite(float(v))
        }
        for s in sids
    ]
    common = sorted(set.intersection(*date_sets)) if all(date_sets) else []
    if common:
        return {s: [float(member_return_history[s][d]) for d in common] for s in sids}
    return {
        s: [
            float(member_return_history.get(s, {})[d])
            for d in sorted(member_return_history.get(s, {}))
            if d < first_date and math.isfinite(float(member_return_history[s][d]))
        ]
        for s in sids
    }


def _thaw_and_apply_actions(state: _JointSimState, trade_date: str) -> None:
    state.net_pool.thaw_all()
    if state.hedged_pool is not None:
        state.hedged_pool.thaw_all()
    for s in state.sids:
        state.sleeve_pools[s].thaw_all()

    actions_map = state.market.corporate_actions_by_date
    day_actions = actions_map.get(trade_date, ()) if actions_map else ()
    if not day_actions:
        return
    apply_corporate_actions_to_pool(state.net_pool, day_actions)
    if state.hedged_pool is not None:
        apply_corporate_actions_to_pool(state.hedged_pool, day_actions)
    for s in state.sids:
        apply_corporate_actions_to_pool(state.sleeve_pools[s], day_actions)


def _record_eod_metrics(
    state: _JointSimState,
    *,
    idx: int,
    trade_date: str,
    eod_mark_prices: Mapping[int, float],
    spot_ret: float | None,
) -> None:
    denom = max(state.cfg.initial_cash_cny, _ZERO_TOL)
    net_eq = state.net_pool.equity(eod_mark_prices)
    unnet_eq = sum(state.sleeve_pools[s].equity(eod_mark_prices) for s in state.sids)
    state.netted_nav.append((trade_date, net_eq / denom))
    state.unnetted_nav.append((trade_date, unnet_eq / denom))

    for s in state.sids:
        s_eq = state.sleeve_pools[s].equity(eod_mark_prices)
        if idx > 0 and state.sleeve_prev_equity[s] > _ZERO_TOL:
            state.sleeve_daily_returns[s].append(
                s_eq / state.sleeve_prev_equity[s] - 1.0
            )
        state.sleeve_prev_equity[s] = s_eq

    if state.hedged_pool is not None and state.futures_state is not None:
        hedged_eq = state.hedged_pool.equity(eod_mark_prices)
        state.hedged_nav.append((trade_date, hedged_eq / denom))
        if idx > 0:
            if (
                spot_ret is not None
                and state.prev_net_eq > _ZERO_TOL
                and state.prev_hedged_eq > _ZERO_TOL
            ):
                state.futures_state.unhedged_rets.append(
                    net_eq / state.prev_net_eq - 1.0
                )
                state.futures_state.hedged_rets.append(
                    hedged_eq / state.prev_hedged_eq - 1.0
                )
                state.futures_state.spot_rets.append(spot_ret)
            else:
                state.futures_state.unhedged_rets.append(math.nan)
                state.futures_state.hedged_rets.append(math.nan)
                state.futures_state.spot_rets.append(math.nan)
        state.prev_hedged_eq = hedged_eq
    state.prev_net_eq = net_eq


def _build_result(
    state: _JointSimState,
    *,
    ordered_dates: tuple[str, ...],
    hedge_active: bool,
) -> JointCashBacktestResult:
    saved_turnover = max(0.0, state.gross_turnover_sum - state.net_turnover_sum)
    efficiency_pct = (
        (saved_turnover / state.gross_turnover_sum) * 100.0
        if state.gross_turnover_sum > _ZERO_TOL
        else 0.0
    )
    net_ret, net_sharpe, net_mdd = _nav_metrics(state.netted_nav)
    unnet_ret, _, _ = _nav_metrics(state.unnetted_nav)
    fut = state.futures_state
    avg_margin = (
        fut.margin_sum_cny / float(fut.margin_days)
        if fut is not None and fut.margin_days > 0
        else 0.0
    )
    primary_pool = (
        state.hedged_pool if state.hedged_pool is not None else state.net_pool
    )
    return JointCashBacktestResult(
        strategy_ids=state.sids,
        member_weights=dict(state.current_member_weights),
        dates=ordered_dates,
        netted_nav_series=tuple(state.netted_nav),
        unnetted_nav_series=tuple(state.unnetted_nav),
        hedged_nav_series=tuple(state.hedged_nav),
        gross_turnover=state.gross_turnover_sum,
        net_turnover=state.net_turnover_sum,
        saved_turnover=saved_turnover,
        netting_efficiency_pct=efficiency_pct,
        unnetted_total_cost_cny=state.unnetted_total_cost,
        netted_total_cost_cny=state.net_total_cost,
        realized_netting_savings_cny=state.unnetted_total_cost - state.net_total_cost,
        gc001_repo_income_cny=(
            state.gc001_income_hedged if hedge_active else state.gc001_income_net
        ),
        futures_hedge_pnl_cny=fut.total_futures_pnl_cny if fut is not None else 0.0,
        futures_roll_cost_cny=fut.total_roll_cost_cny if fut is not None else 0.0,
        realized_unhedged_beta=(
            estimate_ols_beta(fut.unhedged_rets, fut.spot_rets, default_beta=0.0)
            if fut is not None
            else None
        ),
        realized_hedged_beta=(
            estimate_ols_beta(fut.hedged_rets, fut.spot_rets, default_beta=0.0)
            if fut is not None
            else None
        ),
        netted_total_return=net_ret,
        unnetted_total_return=unnet_ret,
        netting_alpha_bps=(net_ret - unnet_ret) * 10_000.0,
        netted_sharpe=net_sharpe,
        netted_max_drawdown=net_mdd,
        netted_order_count=state.net_order_count,
        unnetted_order_count=state.unnetted_order_count,
        peak_locked_futures_margin_cny=(
            fut.peak_locked_margin_cny if fut is not None else 0.0
        ),
        avg_locked_futures_margin_cny=avg_margin,
        futures_roll_basis_spread_cny=(
            fut.total_roll_basis_spread_cny if fut is not None else 0.0
        ),
        margin_call_events=tuple(fut.margin_call_events) if fut is not None else (),
        futures_roll_count=fut.roll_count if fut is not None else 0,
        signal_source=state.market.signal_source,
        weighting_mode=state.cfg.weighting_mode,
        rebalance_sync_mode=state.cfg.rebalance_sync_mode,
        blocked_limit_order_count=primary_pool.blocked_limit_order_count,
        deferred_suspended_order_count=primary_pool.deferred_suspended_order_count,
        cash_dividends_cny=primary_pool.cash_dividends_cny,
        gc001_real_rate_coverage_ratio=(
            state.gc001_real_rate_days / float(state.gc001_total_rate_days)
            if state.gc001_total_rate_days > 0
            else 0.0
        ),
    )


def simulate_joint_cash_multi_strategy(
    *,
    dates: Sequence[str],
    member_weights: Mapping[str, float],
    sleeve_targets_by_date: Mapping[str, Mapping[str, Mapping[int, float]]],
    prices_by_date: Mapping[str, Mapping[int, float]],
    config: JointCashBacktestConfig | None = None,
    gc001_rates_by_date: Mapping[str, float] | None = None,
    futures_bars: Mapping[str, FuturesBarPoint] | None = None,
) -> JointCashBacktestResult:
    """Simulate joint-cash multi-strategy netting vs separate-sleeve baseline."""
    cfg = config if config is not None else JointCashBacktestConfig()
    market = cfg.market_data if cfg.market_data is not None else JointMarketData()
    sids = tuple(sorted(member_weights.keys()))
    raw_sum = sum(max(0.0, float(member_weights[s])) for s in sids)
    if not sids or raw_sum <= _ZERO_TOL:
        raise ValueError("member_weights must contain at least one positive weight")
    norm_weights = {s: max(0.0, float(member_weights[s])) / raw_sum for s in sids}
    ordered_dates = tuple(dates)
    if not ordered_dates:
        raise ValueError("dates must be non-empty")

    hedge_active = cfg.futures_hedge is not None and bool(futures_bars)
    init_hist = _init_member_return_history(
        sids, ordered_dates[0], market.member_return_history
    )
    init_weights = (
        compute_strategy_member_weights(
            sids,
            weighting_mode=cfg.weighting_mode,
            fixed_weights=norm_weights,
            return_series={
                s: init_hist[s][-max(_MIN_SERIES_LEN, cfg.weighting_lookback_days) :]
                for s in sids
            },
        )
        if cfg.weighting_mode != "fixed" and all(init_hist[s] for s in sids)
        else dict(norm_weights)
    )
    initial_cash = float(cfg.initial_cash_cny)
    state = _JointSimState(
        sids=sids,
        cfg=cfg,
        fee=cfg.to_fee_schedule(),
        market=market,
        net_pool=PoolBook(cash=initial_cash),
        sleeve_pools={s: PoolBook(cash=initial_cash * init_weights[s]) for s in sids},
        current_member_weights=dict(init_weights),
        base_member_weights=dict(norm_weights),
        sleeve_daily_returns=init_hist,
        sleeve_prev_equity={s: initial_cash * init_weights[s] for s in sids},
        hedged_pool=PoolBook(cash=initial_cash) if hedge_active else None,
        futures_state=(
            FuturesPoolState(config=cfg.futures_hedge)
            if hedge_active and cfg.futures_hedge is not None
            else None
        ),
        prev_net_eq=initial_cash,
        prev_hedged_eq=initial_cash,
    )

    for idx, d in enumerate(ordered_dates):
        day_bars, exec_prices, pre_open_prices, eod_mark_prices = _extract_day_quotes(
            d,
            bars_by_date=market.bars_by_date,
            prices_by_date=prices_by_date,
            last_close=state.last_close,
        )
        # 1. Credit overnight GC001 repo interest strictly on prior settled free cash
        next_date = ordered_dates[idx + 1] if idx + 1 < len(ordered_dates) else None
        _credit_gc001_interest(state, cur_date=d, next_date=next_date)
        # 2. Thaw T+1 shares & apply morning ex-date corporate actions
        _thaw_and_apply_actions(state, d)

        # 3. 09:30 Open rebalance (or retry deferred orders) using pre_open_prices
        cur_fut_bar = futures_bars.get(d) if futures_bars else None
        rebal_ctx = PoolRebalanceContext(
            exec_prices=exec_prices,
            mark_prices=pre_open_prices,
            day_bars=day_bars,
            trade_date=d,
            fee=state.fee,
            microstructures=market.microstructures,
        )
        day_targets = sleeve_targets_by_date.get(d)
        if day_targets:
            _step_rebalance_day(
                state,
                day_targets=day_targets,
                rebal_ctx=rebal_ctx,
                cur_fut_bar=cur_fut_bar,
            )
        else:
            _retry_deferred_orders(state, rebal_ctx=rebal_ctx, cur_fut_bar=cur_fut_bar)

        # 4. 15:00 EOD futures MTM, margin-call detection & causal hedge sizing
        spot_ret: float | None = None
        if state.hedged_pool is not None and state.futures_state is not None:
            spot_ret = step_futures_mtm_and_margin(
                state.futures_state,
                state.hedged_pool,
                cur_bar=cur_fut_bar,
                trade_date=d,
            )
            size_and_lock_futures_hedge(
                state.futures_state,
                state.hedged_pool,
                cur_bar=cur_fut_bar,
                target_equity_basis=state.hedged_pool.stock_value(eod_mark_prices),
            )

        # 5. EOD mark-to-market NAV & causal returns
        _record_eod_metrics(
            state,
            idx=idx,
            trade_date=d,
            eod_mark_prices=eod_mark_prices,
            spot_ret=spot_ret,
        )
        state.prev_date = d
        if gc001_rates_by_date is not None and d in gc001_rates_by_date:
            state.prev_gc001_rate = float(gc001_rates_by_date[d])
        else:
            state.prev_gc001_rate = None

    return _build_result(state, ordered_dates=ordered_dates, hedge_active=hedge_active)
