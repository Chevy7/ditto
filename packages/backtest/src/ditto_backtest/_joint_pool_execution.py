"""Pool execution, microstructure, corporate actions & futures overlay accounting."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from ditto_kernel.microstructure import (
    AssetClassKind,
    InstrumentMicrostructure,
    round_order_quantity,
)
from ditto_kernel.order import OrderSide
from ditto_strategy.trade_fees import historical_stamp_duty_rate

from ditto_backtest.multi_asset import (
    FuturesBarPoint,
    FuturesHedgeConfig,
    estimate_causal_beta,
)

_ZERO_TOL: float = 1e-12
_LIMIT_EPS: float = 1e-6


@dataclass(frozen=True, slots=True)
class JointBarQuote:
    """Unadjusted real-price daily bar quote for joint-cash Track 2 matching."""

    open: float
    close: float
    up_limit: float | None = None
    down_limit: float | None = None
    is_suspended: bool = False


@dataclass(frozen=True, slots=True)
class JointCorporateAction:
    """PIT-active ex-date corporate action (cash dividend / bonus / split)."""

    instrument_id: int
    ex_date: str
    cash_div_per_share: float = 0.0
    share_ratio: float = 0.0
    asset_class: Literal["stock", "etf"] = "stock"


@dataclass(frozen=True, slots=True)
class MarginCallEvent:
    """Daily MTM maintenance margin breach recorded during futures hedging."""

    trade_date: str
    product: str
    contract_count: int
    required_margin_cny: float
    maintenance_margin_cny: float
    available_cash_cny: float
    shortfall_cny: float


@dataclass(frozen=True, slots=True)
class FeeSchedule:
    """Execution friction rates for one joint-cash simulation."""

    commission_rate: float
    min_commission_cny: float
    transfer_fee_rate: float
    slippage_bps: float
    lot_size: int
    use_historical_stamp_duty: bool
    stamp_duty_override: float | None
    enforce_t_plus_1: bool


@dataclass(frozen=True, slots=True)
class PoolRebalanceContext:
    """Per-day pre-open quotes, fee schedule & microstructure for rebalancing."""

    exec_prices: Mapping[int, float]
    mark_prices: Mapping[int, float]
    day_bars: Mapping[int, JointBarQuote]
    trade_date: str
    fee: FeeSchedule
    microstructures: Mapping[int, InstrumentMicrostructure] | None


@dataclass(slots=True)
class PoolBook:
    """Mutable cash + position + T+1 available-share + deferred-target state."""

    cash: float
    shares: dict[int, int] = field(default_factory=dict)
    available_shares: dict[int, int] = field(default_factory=dict)
    pending_target_weights: dict[int, float] | None = None
    cash_dividends_cny: float = 0.0
    blocked_limit_order_count: int = 0
    deferred_suspended_order_count: int = 0

    def thaw_all(self) -> None:
        """Mark all carried overnight shares as settled/available at session start."""
        self.available_shares = {
            iid: qty for iid, qty in self.shares.items() if qty > 0
        }

    def equity(self, mark_prices: Mapping[int, float]) -> float:
        """Mark-to-market total equity (cash + positions)."""
        return self.cash + sum(
            qty * mark_prices[iid]
            for iid, qty in self.shares.items()
            if qty > 0 and iid in mark_prices and mark_prices[iid] > _ZERO_TOL
        )

    def stock_value(self, mark_prices: Mapping[int, float]) -> float:
        """Mark-to-market position value excluding cash."""
        return sum(
            qty * mark_prices[iid]
            for iid, qty in self.shares.items()
            if qty > 0 and iid in mark_prices and mark_prices[iid] > _ZERO_TOL
        )


@dataclass(slots=True)
class FuturesPoolState:
    """Integrated single-pool index-futures hedge position, margin & MTM state."""

    config: FuturesHedgeConfig
    contracts: int = 0
    current_ratio: float = 0.0
    locked_margin_cny: float = 0.0
    total_futures_pnl_cny: float = 0.0
    total_roll_cost_cny: float = 0.0
    total_roll_basis_spread_cny: float = 0.0
    roll_count: int = 0
    margin_sum_cny: float = 0.0
    margin_days: int = 0
    peak_locked_margin_cny: float = 0.0
    margin_call_today: bool = False
    margin_call_events: list[MarginCallEvent] = field(default_factory=list)
    prev_bar: FuturesBarPoint | None = None
    unhedged_rets: list[float] = field(default_factory=list)
    hedged_rets: list[float] = field(default_factory=list)
    spot_rets: list[float] = field(default_factory=list)


def resolve_asset_class(
    iid: int,
    microstructures: Mapping[int, InstrumentMicrostructure] | None,
) -> AssetClassKind:
    """Return authoritative asset class for ``iid`` (defaults to ``stock``)."""
    if microstructures is not None and iid in microstructures:
        return microstructures[iid].asset_class
    return "stock"


def order_cost_cny(
    notional: float,
    *,
    is_sell: bool,
    trade_date: str,
    fee: FeeSchedule,
    asset_class: AssetClassKind = "stock",
) -> float:
    """Compute commission + transfer fee + slippage + asset-class stamp duty."""
    if notional <= _ZERO_TOL:
        return 0.0
    comm = max(fee.min_commission_cny, notional * fee.commission_rate)
    is_exempt = asset_class in {"etf", "cb"}
    transfer = 0.0 if is_exempt else notional * fee.transfer_fee_rate
    slip = notional * (fee.slippage_bps / 10_000.0)
    if not is_sell or is_exempt:
        stamp = 0.0
    else:
        if fee.stamp_duty_override is not None:
            stamp_rate = fee.stamp_duty_override
        elif fee.use_historical_stamp_duty:
            stamp_rate = historical_stamp_duty_rate(trade_date, asset_class="stock")
        else:
            stamp_rate = 0.0005
        stamp = notional * stamp_rate
    return comm + transfer + slip + stamp


def round_target_buy_qty(
    raw_qty: int,
    iid: int,
    *,
    fee: FeeSchedule,
    microstructures: Mapping[int, InstrumentMicrostructure] | None,
) -> int:
    """Round desired buy quantity using ``InstrumentMicrostructure`` when present."""
    if raw_qty <= 0:
        return 0
    if microstructures is not None and iid in microstructures:
        return round_order_quantity(OrderSide.BUY, raw_qty, 0, microstructures[iid])
    lot = max(1, int(fee.lot_size))
    return (raw_qty // lot) * lot


def round_sell_qty(
    sell_qty: int,
    *,
    sellable_qty: int,
    iid: int,
    fee: FeeSchedule,
    microstructures: Mapping[int, InstrumentMicrostructure] | None,
) -> int:
    """Round sell quantity against settled ``sellable_qty`` (odd-lot clearance ok)."""
    if sell_qty <= 0 or sellable_qty <= 0:
        return 0
    capped = min(sell_qty, sellable_qty)
    if capped == sellable_qty:
        return capped
    if microstructures is not None and iid in microstructures:
        return round_order_quantity(
            OrderSide.SELL, capped, sellable_qty, microstructures[iid]
        )
    lot = max(1, int(fee.lot_size))
    if capped < lot:
        return 0
    return (capped // lot) * lot


def apply_corporate_actions_to_pool(
    pool: PoolBook,
    actions: Sequence[JointCorporateAction],
) -> None:
    """Credit ex-date cash dividends and bonus/split shares to ``pool``."""
    for action in actions:
        qty = pool.shares.get(action.instrument_id, 0)
        if qty <= 0:
            continue
        if action.cash_div_per_share > _ZERO_TOL:
            div_cash = float(qty) * float(action.cash_div_per_share)
            pool.cash += div_cash
            pool.cash_dividends_cny += div_cash
        if action.share_ratio > _ZERO_TOL:
            extra = math.floor(float(qty) * float(action.share_ratio))
            if extra > 0:
                pool.shares[action.instrument_id] = qty + extra
                pool.available_shares[action.instrument_id] = (
                    pool.available_shares.get(action.instrument_id, 0) + extra
                )


def _is_limit_up(bar: JointBarQuote | None, exec_px: float) -> bool:
    return (
        bar is not None
        and bar.up_limit is not None
        and math.isfinite(bar.up_limit)
        and bar.up_limit > _ZERO_TOL
        and exec_px >= bar.up_limit - _LIMIT_EPS
    )


def _is_limit_down(bar: JointBarQuote | None, exec_px: float) -> bool:
    return (
        bar is not None
        and bar.down_limit is not None
        and math.isfinite(bar.down_limit)
        and bar.down_limit > _ZERO_TOL
        and exec_px <= bar.down_limit + _LIMIT_EPS
    )


def _settlement_days(
    iid: int,
    microstructures: Mapping[int, InstrumentMicrostructure] | None,
) -> int:
    if microstructures is not None and iid in microstructures:
        return microstructures[iid].settlement_days
    return 1


def rebalance_pool_realistic(
    pool: PoolBook,
    target_weights: Mapping[int, float],
    ctx: PoolRebalanceContext,
    *,
    locked_cash_cny: float = 0.0,
) -> tuple[float, float, int]:
    """Rebalance one pool with unadjusted real prices, T+1, limits & deferral."""
    equity = pool.equity(ctx.mark_prices)
    if equity <= _ZERO_TOL:
        return 0.0, 0.0, 0
    investable_equity = max(0.0, equity - max(0.0, locked_cash_cny))

    all_iids = sorted(set(pool.shares.keys()) | set(target_weights.keys()))
    desired: dict[int, int] = {}
    for iid in all_iids:
        px = ctx.exec_prices.get(iid, ctx.mark_prices.get(iid, 0.0))
        w = max(0.0, float(target_weights.get(iid, 0.0)))
        if px > _ZERO_TOL and w > _ZERO_TOL:
            raw = math.floor((investable_equity * w) / px)
            desired[iid] = round_target_buy_qty(
                raw, iid, fee=ctx.fee, microstructures=ctx.microstructures
            )
        else:
            desired[iid] = 0

    sell_notional, sell_cost, sell_orders, sell_deferred = _execute_sells(
        pool, desired, ctx
    )
    buy_notional, buy_cost, buy_orders, buy_deferred = _execute_buys(
        pool, desired, ctx, locked_cash_cny=locked_cash_cny
    )
    if sell_deferred or buy_deferred:
        pool.pending_target_weights = {
            int(k): float(v) for k, v in target_weights.items() if float(v) > _ZERO_TOL
        }
    else:
        pool.pending_target_weights = None
    turnover = (sell_notional + buy_notional) / equity
    return turnover, sell_cost + buy_cost, sell_orders + buy_orders


def _check_tradable_px(
    pool: PoolBook,
    iid: int,
    ctx: PoolRebalanceContext,
) -> tuple[JointBarQuote | None, float, bool]:
    bar = ctx.day_bars.get(iid)
    if bar is None or bar.is_suspended:
        pool.deferred_suspended_order_count += 1
        return bar, 0.0, True
    px = ctx.exec_prices.get(iid, 0.0)
    if px <= _ZERO_TOL:
        pool.deferred_suspended_order_count += 1
        return bar, 0.0, True
    return bar, px, False


def _try_sell_one(
    pool: PoolBook,
    iid: int,
    tgt_qty: int,
    ctx: PoolRebalanceContext,
) -> tuple[float, float, int, bool]:
    cur_qty = pool.shares.get(iid, 0)
    if tgt_qty >= cur_qty:
        return 0.0, 0.0, 0, False
    bar, px, deferred = _check_tradable_px(pool, iid, ctx)
    if deferred:
        return 0.0, 0.0, 0, True
    if _is_limit_down(bar, px):
        pool.blocked_limit_order_count += 1
        return 0.0, 0.0, 0, True
    sellable_qty = (
        pool.available_shares.get(iid, 0) if ctx.fee.enforce_t_plus_1 else cur_qty
    )
    raw_sell = cur_qty - tgt_qty
    t1_blocked = raw_sell > sellable_qty
    sell_qty = round_sell_qty(
        min(raw_sell, sellable_qty),
        sellable_qty=sellable_qty,
        iid=iid,
        fee=ctx.fee,
        microstructures=ctx.microstructures,
    )
    if sell_qty <= 0:
        return 0.0, 0.0, 0, t1_blocked
    asset_class = resolve_asset_class(iid, ctx.microstructures)
    notional = sell_qty * px
    cost = order_cost_cny(
        notional,
        is_sell=True,
        trade_date=ctx.trade_date,
        fee=ctx.fee,
        asset_class=asset_class,
    )
    if cost > notional and pool.cash + notional - cost < 0.0:
        return 0.0, 0.0, 0, False
    pool.cash += notional - cost
    new_qty = cur_qty - sell_qty
    if new_qty == 0:
        pool.shares.pop(iid, None)
        pool.available_shares.pop(iid, None)
    else:
        pool.shares[iid] = new_qty
        pool.available_shares[iid] = max(
            0, pool.available_shares.get(iid, 0) - sell_qty
        )
    return notional, cost, 1, t1_blocked


def _execute_sells(
    pool: PoolBook,
    desired: Mapping[int, int],
    ctx: PoolRebalanceContext,
) -> tuple[float, float, int, bool]:
    traded = 0.0
    cost_sum = 0.0
    orders = 0
    any_deferred = False
    for iid in sorted(desired.keys()):
        n, c, o, deferred = _try_sell_one(pool, iid, desired[iid], ctx)
        traded += n
        cost_sum += c
        orders += o
        any_deferred = any_deferred or deferred
    return traded, cost_sum, orders, any_deferred


def _affordable_buy(
    *,
    iid: int,
    want_qty: int,
    px: float,
    free_cash: float,
    asset_class: AssetClassKind,
    ctx: PoolRebalanceContext,
) -> tuple[int, float, float]:
    buy_qty = round_target_buy_qty(
        want_qty, iid, fee=ctx.fee, microstructures=ctx.microstructures
    )
    if buy_qty <= 0:
        return 0, 0.0, 0.0
    notional = buy_qty * px
    cost = order_cost_cny(
        notional,
        is_sell=False,
        trade_date=ctx.trade_date,
        fee=ctx.fee,
        asset_class=asset_class,
    )
    if notional + cost <= free_cash:
        return buy_qty, notional, cost
    transfer_r = 0.0 if asset_class in {"etf", "cb"} else ctx.fee.transfer_fee_rate
    per_share_mult = (
        1.0 + ctx.fee.commission_rate + transfer_r + (ctx.fee.slippage_bps / 10_000.0)
    )
    affordable = max(0.0, free_cash - ctx.fee.min_commission_cny) / per_share_mult
    buy_qty = round_target_buy_qty(
        math.floor(affordable / px),
        iid,
        fee=ctx.fee,
        microstructures=ctx.microstructures,
    )
    if buy_qty <= 0:
        return 0, 0.0, 0.0
    notional = buy_qty * px
    cost = order_cost_cny(
        notional,
        is_sell=False,
        trade_date=ctx.trade_date,
        fee=ctx.fee,
        asset_class=asset_class,
    )
    if notional + cost > free_cash:
        return 0, 0.0, 0.0
    return buy_qty, notional, cost


def _try_buy_one(
    pool: PoolBook,
    iid: int,
    tgt_qty: int,
    ctx: PoolRebalanceContext,
    *,
    locked_cash_cny: float,
) -> tuple[float, float, int, bool]:
    cur_qty = pool.shares.get(iid, 0)
    if tgt_qty <= cur_qty:
        return 0.0, 0.0, 0, False
    bar, px, deferred = _check_tradable_px(pool, iid, ctx)
    if deferred:
        return 0.0, 0.0, 0, True
    if _is_limit_up(bar, px):
        pool.blocked_limit_order_count += 1
        return 0.0, 0.0, 0, True
    free_cash = max(0.0, pool.cash - max(0.0, locked_cash_cny))
    asset_class = resolve_asset_class(iid, ctx.microstructures)
    buy_qty, notional, cost = (
        _affordable_buy(
            iid=iid,
            want_qty=tgt_qty - cur_qty,
            px=px,
            free_cash=free_cash,
            asset_class=asset_class,
            ctx=ctx,
        )
        if free_cash > _ZERO_TOL
        else (0, 0.0, 0.0)
    )
    if buy_qty <= 0:
        return 0.0, 0.0, 0, False
    pool.cash -= notional + cost
    pool.shares[iid] = cur_qty + buy_qty
    if not ctx.fee.enforce_t_plus_1 or _settlement_days(iid, ctx.microstructures) == 0:
        pool.available_shares[iid] = pool.available_shares.get(iid, 0) + buy_qty
    return notional, cost, 1, False


def _execute_buys(
    pool: PoolBook,
    desired: Mapping[int, int],
    ctx: PoolRebalanceContext,
    *,
    locked_cash_cny: float,
) -> tuple[float, float, int, bool]:
    traded = 0.0
    cost_sum = 0.0
    orders = 0
    any_deferred = False
    for iid in sorted(desired.keys()):
        n, c, o, deferred = _try_buy_one(
            pool, iid, desired[iid], ctx, locked_cash_cny=locked_cash_cny
        )
        traded += n
        cost_sum += c
        orders += o
        any_deferred = any_deferred or deferred
    return traded, cost_sum, orders, any_deferred


def step_futures_mtm_and_margin(
    fut: FuturesPoolState,
    pool: PoolBook,
    *,
    cur_bar: FuturesBarPoint | None,
    trade_date: str,
) -> float | None:
    """Settle EOD futures MTM & roll fees into ``pool.cash``, returning spot_ret."""
    fut.margin_call_today = False
    if cur_bar is None:
        return None
    cfg = fut.config
    mult = cfg.effective_multiplier
    prev = fut.prev_bar
    spot_ret: float | None = None

    if (
        prev is not None
        and prev.futures_close > _ZERO_TOL
        and prev.spot_close > _ZERO_TOL
    ):
        spot_ret = cur_bar.spot_close / prev.spot_close - 1.0
        if fut.contracts > 0:
            _settle_futures_day(
                fut,
                pool,
                prev=prev,
                cur=cur_bar,
                spot_ret=spot_ret,
                mult=mult,
            )

    contract_notional = cur_bar.futures_close * mult
    fut.locked_margin_cny = fut.contracts * contract_notional * cfg.margin_ratio
    effective_maint_ratio = min(
        cfg.maintenance_margin_ratio, cfg.margin_ratio * (2.0 / 3.0)
    )
    maint_margin = fut.contracts * contract_notional * effective_maint_ratio
    if fut.contracts > 0 and pool.cash < maint_margin:
        fut.margin_call_today = True
        fut.margin_call_events.append(
            MarginCallEvent(
                trade_date=trade_date,
                product=cfg.product,
                contract_count=fut.contracts,
                required_margin_cny=fut.locked_margin_cny,
                maintenance_margin_cny=maint_margin,
                available_cash_cny=pool.cash,
                shortfall_cny=max(0.0, fut.locked_margin_cny - pool.cash),
            )
        )
    return spot_ret


def _settle_futures_day(
    fut: FuturesPoolState,
    pool: PoolBook,
    *,
    prev: FuturesBarPoint,
    cur: FuturesBarPoint,
    spot_ret: float,
    mult: float,
) -> None:
    cfg = fut.config
    is_roll = cur.is_roll_day or (cur.contract_code != prev.contract_code)
    if not is_roll:
        mtm_pnl = -fut.contracts * mult * (cur.futures_close - prev.futures_close)
        pool.cash += mtm_pnl
        fut.total_futures_pnl_cny += mtm_pnl
        return

    fut.roll_count += 1
    roll_tx_cost = (
        fut.contracts
        * mult
        * cur.futures_close
        * ((2.0 * cfg.commission_bps + cfg.roll_slippage_bps) / 10_000.0)
    )
    has_pre_settle = (
        cur.pre_settle is not None
        and math.isfinite(cur.pre_settle)
        and cur.pre_settle > _ZERO_TOL
    )
    if has_pre_settle and cur.pre_settle is not None:
        # Pure calendar spread at prior close (isolated from day-t intraday move)
        calendar_spread_pts = prev.futures_close - cur.pre_settle
        mtm_pnl = -fut.contracts * mult * (cur.futures_close - cur.pre_settle)
    else:
        prev_basis = (
            prev.basis
            if prev.basis is not None and math.isfinite(prev.basis)
            else (prev.futures_close - prev.spot_close)
        )
        cur_basis = (
            cur.basis
            if cur.basis is not None and math.isfinite(cur.basis)
            else (cur.futures_close - cur.spot_close)
        )
        calendar_spread_pts = prev_basis - cur_basis
        mtm_pnl = -fut.contracts * mult * (prev.futures_close * spot_ret)

    fut.total_roll_basis_spread_cny += fut.contracts * mult * calendar_spread_pts
    # Cash reconciles 100%: MTM settles into cash, roll_tx_cost is realized cash fee;
    # the new contract's basis discount realizes cleanly via subsequent daily MTM.
    pool.cash += mtm_pnl - roll_tx_cost
    fut.total_futures_pnl_cny += mtm_pnl
    fut.total_roll_cost_cny += roll_tx_cost


def size_and_lock_futures_hedge(
    fut: FuturesPoolState,
    pool: PoolBook,
    *,
    cur_bar: FuturesBarPoint | None,
    target_equity_basis: float,
) -> None:
    """Size short futures contracts causally, deleverage on margin call & lock."""
    if cur_bar is None or cur_bar.futures_close <= _ZERO_TOL:
        return
    cfg = fut.config
    mult = cfg.effective_multiplier
    contract_notional = cur_bar.futures_close * mult
    if contract_notional <= _ZERO_TOL:
        return

    est_beta = estimate_causal_beta(
        fut.unhedged_rets[-cfg.lookback_days :],
        fut.spot_rets[-cfg.lookback_days :],
        default_beta=1.0,
    )
    desired_ratio = max(0.0, min(cfg.max_hedge_ratio, est_beta - cfg.target_beta))
    actual_ratio = (
        (fut.contracts * contract_notional) / target_equity_basis
        if target_equity_basis > _ZERO_TOL
        else (float("inf") if fut.contracts > 0 else 0.0)
    )
    should_rebalance = (
        fut.margin_call_today
        or (fut.contracts > 0 and target_equity_basis <= _ZERO_TOL)
        or (
            fut.contracts == 0
            and desired_ratio > _ZERO_TOL
            and target_equity_basis > _ZERO_TOL
        )
        or abs(desired_ratio - actual_ratio) >= cfg.rebalance_band
    )
    if should_rebalance:
        target_notional = max(0.0, target_equity_basis) * desired_ratio
        raw_contracts = round(target_notional / contract_notional)
        margin_per_contract = contract_notional * cfg.margin_ratio
        max_affordable = (
            math.floor(max(0.0, pool.cash) / margin_per_contract)
            if margin_per_contract > _ZERO_TOL
            else raw_contracts
        )
        new_contracts = max(0, min(raw_contracts, max_affordable))
        delta = abs(new_contracts - fut.contracts)
        if delta > 0:
            trade_fee = delta * contract_notional * (cfg.commission_bps / 10_000.0)
            pool.cash -= trade_fee
            fut.total_roll_cost_cny += trade_fee
        fut.contracts = new_contracts

    fut.current_ratio = (
        (fut.contracts * contract_notional) / target_equity_basis
        if target_equity_basis > _ZERO_TOL
        else 0.0
    )
    fut.locked_margin_cny = fut.contracts * contract_notional * cfg.margin_ratio
    fut.peak_locked_margin_cny = max(fut.peak_locked_margin_cny, fut.locked_margin_cny)
    fut.margin_sum_cny += fut.locked_margin_cny
    fut.margin_days += 1
    fut.prev_bar = cur_bar
