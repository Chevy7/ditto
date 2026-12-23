"""
True Joint-Cash Multi-Strategy Track 2 Netting Backtest Engine (Stage A4B).

Executes multiple strategy sleeves over ONE shared cash and position pool on
every rebalance date, netting opposing buy/sell orders across sleeves BEFORE
applying A-share 100-share lot rounding, commission (with 5 CNY min), historical
sell-side stamp duty (0.10% pre-2023-08-28 -> 0.05% post-2023-08-28), and
slippage. Also runs an identical un-netted separate-sleeve baseline so realized
turnover reduction and CNY friction savings are verified directly in NAV.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Final

import numpy as np
from ditto_strategy.trade_fees import historical_stamp_duty_rate

from ditto_backtest.multi_asset import (
    FuturesBarPoint,
    FuturesHedgeConfig,
    FuturesHedgeResult,
    Gc001RepoConfig,
    compute_gc001_daily_repo_income,
    simulate_beta_neutral_futures_hedge,
)

__all__ = [
    "JointCashBacktestConfig",
    "JointCashBacktestResult",
    "historical_a_share_stamp_duty_rate",
    "simulate_joint_cash_multi_strategy",
]

_ZERO_TOL: Final[float] = 1e-12
_TRADING_DAYS_PER_YEAR: Final[float] = 244.0
_STAMP_CUTOFF_DATE: Final[str] = "2023-08-28"
_MIN_SERIES_LEN: Final[int] = 2
_THURSDAY_WEEKDAY: Final[int] = 3
_THURSDAY_OCCUPANCY_DAYS: Final[int] = 3


def historical_a_share_stamp_duty_rate(trade_date: str) -> float:
    """Return authoritative A-share sell-side stamp duty rate for ``trade_date``."""
    return historical_stamp_duty_rate(trade_date, asset_class="stock")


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


def _order_cost_cny(
    notional: float,
    *,
    is_sell: bool,
    trade_date: str,
    cfg: JointCashBacktestConfig,
) -> float:
    if notional <= _ZERO_TOL:
        return 0.0
    comm = max(cfg.min_commission_cny, notional * cfg.commission_rate)
    transfer = notional * cfg.transfer_fee_rate
    slip = notional * (cfg.slippage_bps / 10_000.0)
    stamp_rate = (
        cfg.stamp_duty_override
        if cfg.stamp_duty_override is not None
        else (
            historical_a_share_stamp_duty_rate(trade_date)
            if cfg.use_historical_stamp_duty
            else 0.0005
        )
    )
    stamp = notional * stamp_rate if is_sell else 0.0
    return comm + transfer + slip + stamp


def _pool_equity(
    cash: float,
    shares: Mapping[int, int],
    prices: Mapping[int, float],
) -> float:
    return cash + sum(
        qty * prices[iid]
        for iid, qty in shares.items()
        if qty > 0 and iid in prices and prices[iid] > _ZERO_TOL
    )


def _execute_pool_sells(
    *,
    cash: float,
    shares: dict[int, int],
    desired: Mapping[int, int],
    prices: Mapping[int, float],
    trade_date: str,
    cfg: JointCashBacktestConfig,
) -> tuple[float, float, float, int]:
    traded = 0.0
    cost_sum = 0.0
    orders = 0
    for iid in sorted(desired.keys()):
        cur_qty = shares.get(iid, 0)
        tgt_qty = desired[iid]
        px = prices.get(iid, 0.0)
        if tgt_qty >= cur_qty or px <= _ZERO_TOL:
            continue
        notional = (cur_qty - tgt_qty) * px
        cost = _order_cost_cny(notional, is_sell=True, trade_date=trade_date, cfg=cfg)
        cash += notional - cost
        if tgt_qty == 0:
            shares.pop(iid, None)
        else:
            shares[iid] = tgt_qty
        traded += notional
        cost_sum += cost
        orders += 1
    return cash, traded, cost_sum, orders


def _execute_pool_buys(
    *,
    cash: float,
    shares: dict[int, int],
    desired: Mapping[int, int],
    prices: Mapping[int, float],
    trade_date: str,
    cfg: JointCashBacktestConfig,
) -> tuple[float, float, float, int]:
    lot = max(1, int(cfg.lot_size))
    per_share_mult = (
        1.0
        + cfg.commission_rate
        + cfg.transfer_fee_rate
        + (cfg.slippage_bps / 10_000.0)
    )
    traded = 0.0
    cost_sum = 0.0
    orders = 0
    for iid in sorted(desired.keys()):
        cur_qty = shares.get(iid, 0)
        tgt_qty = desired[iid]
        px = prices.get(iid, 0.0)
        if tgt_qty <= cur_qty or px <= _ZERO_TOL:
            continue
        buy_qty = tgt_qty - cur_qty
        notional = buy_qty * px
        cost = _order_cost_cny(notional, is_sell=False, trade_date=trade_date, cfg=cfg)
        if notional + cost > cash:
            affordable = max(0.0, cash - cfg.min_commission_cny) / per_share_mult
            buy_qty = int(math.floor(affordable / (px * lot)) * lot)
            if buy_qty <= 0:
                continue
            notional = buy_qty * px
            cost = _order_cost_cny(
                notional, is_sell=False, trade_date=trade_date, cfg=cfg
            )
            if notional + cost > cash:
                continue
        cash -= notional + cost
        shares[iid] = cur_qty + buy_qty
        traded += notional
        cost_sum += cost
        orders += 1
    return cash, traded, cost_sum, orders


def _rebalance_single_pool(
    *,
    cash: float,
    shares: dict[int, int],
    target_weights: Mapping[int, float],
    prices: Mapping[int, float],
    trade_date: str,
    cfg: JointCashBacktestConfig,
) -> tuple[float, float, float, int]:
    """Rebalance one cash/position pool (sells before buys)."""
    equity = _pool_equity(cash, shares, prices)
    if equity <= _ZERO_TOL:
        return cash, 0.0, 0.0, 0

    lot = max(1, int(cfg.lot_size))
    all_iids = sorted(set(shares.keys()) | set(target_weights.keys()))
    desired: dict[int, int] = {}
    for iid in all_iids:
        px = prices.get(iid, 0.0)
        w = max(0.0, float(target_weights.get(iid, 0.0)))
        desired[iid] = (
            int(math.floor(((equity * w) / px) / lot) * lot)
            if px > _ZERO_TOL and w > _ZERO_TOL
            else 0
        )

    cash, sell_notional, sell_cost, sell_n = _execute_pool_sells(
        cash=cash,
        shares=shares,
        desired=desired,
        prices=prices,
        trade_date=trade_date,
        cfg=cfg,
    )
    cash, buy_notional, buy_cost, buy_n = _execute_pool_buys(
        cash=cash,
        shares=shares,
        desired=desired,
        prices=prices,
        trade_date=trade_date,
        cfg=cfg,
    )
    turnover = (sell_notional + buy_notional) / equity
    return cash, turnover, sell_cost + buy_cost, sell_n + buy_n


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
    norm_weights: Mapping[str, float],
    day_targets: Mapping[str, Mapping[int, float]],
) -> dict[int, float]:
    combined: dict[int, float] = {}
    for s in sids:
        s_tgt = day_targets.get(s)
        if not s_tgt:
            continue
        w_s = norm_weights[s]
        for iid, w_i in s_tgt.items():
            if w_i > _ZERO_TOL:
                combined[int(iid)] = combined.get(int(iid), 0.0) + w_s * float(w_i)
    return combined


@dataclass(slots=True)
class _JointSimState:
    net_cash: float
    net_shares: dict[int, int]
    sleeve_cash: dict[str, float]
    sleeve_shares: dict[str, dict[int, int]]
    net_total_cost: float = 0.0
    net_turnover_sum: float = 0.0
    net_order_count: int = 0
    gc001_income_total: float = 0.0
    unnetted_total_cost: float = 0.0
    gross_turnover_sum: float = 0.0
    unnetted_order_count: int = 0
    active_sleeve_targets: dict[str, Mapping[int, float]] = field(default_factory=dict)


def _sse_gc001_occupancy_days(
    *,
    prev_date: str,
    cur_date: str,
    next_date: str | None,
) -> int:
    """
    SSE GC001 T+1 occupancy days paired with ``prev_date``'s lending rate.

    Under SSE T+1 settlement rules, lending on day ``t-1`` (``prev_date``) settles
    on day ``t`` (``cur_date``) and earns interest through day ``t+1`` (``next_date``):
    Thursday's rate occupies Fri-Sun (3 days), Friday's rate occupies Mon (1 day).
    """
    if next_date is not None:
        return _calendar_days_between(cur_date, next_date)
    return (
        _THURSDAY_OCCUPANCY_DAYS
        if date.fromisoformat(prev_date).weekday() == _THURSDAY_WEEKDAY
        else 1
    )


def _credit_gc001_interest(
    state: _JointSimState,
    *,
    sids: tuple[str, ...],
    prev_date: str | None,
    cur_date: str,
    next_date: str | None,
    prev_rate: float | None,
    cfg: JointCashBacktestConfig,
) -> None:
    if prev_date is None or cfg.gc001 is None or not cfg.gc001.enabled:
        return
    cal_days = _sse_gc001_occupancy_days(
        prev_date=prev_date, cur_date=cur_date, next_date=next_date
    )
    repo_inc = compute_gc001_daily_repo_income(
        state.net_cash,
        prev_day_annual_rate=prev_rate,
        calendar_days_held=cal_days,
        config=cfg.gc001,
    )
    state.net_cash += repo_inc
    state.gc001_income_total += repo_inc
    for s in sids:
        state.sleeve_cash[s] += compute_gc001_daily_repo_income(
            state.sleeve_cash[s],
            prev_day_annual_rate=prev_rate,
            calendar_days_held=cal_days,
            config=cfg.gc001,
        )


def _step_rebalance_day(
    state: _JointSimState,
    *,
    sids: tuple[str, ...],
    norm_weights: Mapping[str, float],
    day_targets: Mapping[str, Mapping[int, float]],
    last_prices: Mapping[int, float],
    trade_date: str,
    cfg: JointCashBacktestConfig,
) -> None:
    # Carry forward non-rebalancing sleeves' last active targets so staggered
    # rebalance schedules (e.g. weekly + monthly) retain non-rebalancing holdings
    # identically to the separate-sleeve baseline instead of liquidating them.
    for s, s_tgt in day_targets.items():
        if s in norm_weights:
            state.active_sleeve_targets[s] = s_tgt
    combined = _combine_net_target_weights(
        sids, norm_weights, state.active_sleeve_targets
    )
    state.net_cash, net_to, net_cost, net_orders = _rebalance_single_pool(
        cash=state.net_cash,
        shares=state.net_shares,
        target_weights=combined,
        prices=last_prices,
        trade_date=trade_date,
        cfg=cfg,
    )
    state.net_turnover_sum += net_to
    state.net_total_cost += net_cost
    state.net_order_count += net_orders

    unnetted_eq_before = sum(
        _pool_equity(state.sleeve_cash[s], state.sleeve_shares[s], last_prices)
        for s in sids
    )
    day_gross_notional = 0.0
    for s in sids:
        s_tgt = day_targets.get(s)
        if s_tgt is None:
            continue
        s_eq_before = _pool_equity(
            state.sleeve_cash[s], state.sleeve_shares[s], last_prices
        )
        s_cash_new, s_to, s_cost, s_orders = _rebalance_single_pool(
            cash=state.sleeve_cash[s],
            shares=state.sleeve_shares[s],
            target_weights=s_tgt,
            prices=last_prices,
            trade_date=trade_date,
            cfg=cfg,
        )
        state.sleeve_cash[s] = s_cash_new
        day_gross_notional += s_to * s_eq_before
        state.unnetted_total_cost += s_cost
        state.unnetted_order_count += s_orders
    if unnetted_eq_before > _ZERO_TOL:
        state.gross_turnover_sum += day_gross_notional / unnetted_eq_before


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
    sids = tuple(sorted(member_weights.keys()))
    raw_sum = sum(max(0.0, float(member_weights[s])) for s in sids)
    if not sids or raw_sum <= _ZERO_TOL:
        raise ValueError("member_weights must contain at least one positive weight")
    norm_weights = {s: max(0.0, float(member_weights[s])) / raw_sum for s in sids}
    ordered_dates = tuple(dates)
    if not ordered_dates:
        raise ValueError("dates must be non-empty")

    state = _JointSimState(
        net_cash=float(cfg.initial_cash_cny),
        net_shares={},
        sleeve_cash={s: float(cfg.initial_cash_cny) * norm_weights[s] for s in sids},
        sleeve_shares={s: {} for s in sids},
    )
    netted_nav: list[tuple[str, float]] = []
    unnetted_nav: list[tuple[str, float]] = []
    last_prices: dict[int, float] = {}
    prev_date: str | None = None
    prev_gc001_rate: float | None = None

    for idx, d in enumerate(ordered_dates):
        for iid, px in prices_by_date.get(d, {}).items():
            if math.isfinite(px) and px > _ZERO_TOL:
                last_prices[int(iid)] = float(px)

        next_date = ordered_dates[idx + 1] if idx + 1 < len(ordered_dates) else None
        _credit_gc001_interest(
            state,
            sids=sids,
            prev_date=prev_date,
            cur_date=d,
            next_date=next_date,
            prev_rate=prev_gc001_rate,
            cfg=cfg,
        )
        day_targets = sleeve_targets_by_date.get(d)
        if day_targets:
            _step_rebalance_day(
                state,
                sids=sids,
                norm_weights=norm_weights,
                day_targets=day_targets,
                last_prices=last_prices,
                trade_date=d,
                cfg=cfg,
            )

        net_eq = _pool_equity(state.net_cash, state.net_shares, last_prices)
        unnet_eq = sum(
            _pool_equity(state.sleeve_cash[s], state.sleeve_shares[s], last_prices)
            for s in sids
        )
        denom = max(cfg.initial_cash_cny, _ZERO_TOL)
        netted_nav.append((d, net_eq / denom))
        unnetted_nav.append((d, unnet_eq / denom))
        prev_date = d
        if gc001_rates_by_date is not None and d in gc001_rates_by_date:
            prev_gc001_rate = float(gc001_rates_by_date[d])

    hedge_res: FuturesHedgeResult | None = None
    if cfg.futures_hedge is not None and futures_bars:
        hedge_res = simulate_beta_neutral_futures_hedge(
            unhedged_nav_series=netted_nav,
            futures_bars=futures_bars,
            config=cfg.futures_hedge,
            initial_capital_cny=cfg.initial_cash_cny,
        )

    saved_turnover = max(0.0, state.gross_turnover_sum - state.net_turnover_sum)
    efficiency_pct = (
        (saved_turnover / state.gross_turnover_sum) * 100.0
        if state.gross_turnover_sum > _ZERO_TOL
        else 0.0
    )
    net_ret, net_sharpe, net_mdd = _nav_metrics(netted_nav)
    unnet_ret, _, _ = _nav_metrics(unnetted_nav)
    return JointCashBacktestResult(
        strategy_ids=sids,
        member_weights=norm_weights,
        dates=ordered_dates,
        netted_nav_series=tuple(netted_nav),
        unnetted_nav_series=tuple(unnetted_nav),
        hedged_nav_series=hedge_res.hedged_nav_series if hedge_res is not None else (),
        gross_turnover=state.gross_turnover_sum,
        net_turnover=state.net_turnover_sum,
        saved_turnover=saved_turnover,
        netting_efficiency_pct=efficiency_pct,
        unnetted_total_cost_cny=state.unnetted_total_cost,
        netted_total_cost_cny=state.net_total_cost,
        realized_netting_savings_cny=state.unnetted_total_cost - state.net_total_cost,
        gc001_repo_income_cny=state.gc001_income_total,
        futures_hedge_pnl_cny=(
            hedge_res.total_futures_pnl_cny if hedge_res is not None else 0.0
        ),
        futures_roll_cost_cny=(
            hedge_res.total_roll_and_fee_cost_cny if hedge_res is not None else 0.0
        ),
        realized_unhedged_beta=(
            hedge_res.realized_unhedged_beta if hedge_res is not None else None
        ),
        realized_hedged_beta=(
            hedge_res.realized_hedged_beta if hedge_res is not None else None
        ),
        netted_total_return=net_ret,
        unnetted_total_return=unnet_ret,
        netting_alpha_bps=(net_ret - unnet_ret) * 10_000.0,
        netted_sharpe=net_sharpe,
        netted_max_drawdown=net_mdd,
        netted_order_count=state.net_order_count,
        unnetted_order_count=state.unnetted_order_count,
    )
