"""Track 1 vectorized fast-screening engine (<3s 10y full market, <0.5s ETF)."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from datetime import date as _date

import numpy as np
import numpy.typing as npt
import polars as pl

from ditto_backtest.vectorized.models import (
    TRADING_DAYS_PER_YEAR,
    BoolArray2D,
    FloatArray2D,
    PriceMode,
    RebalanceFreq,
    VectorizedBacktestConfig,
    VectorizedBacktestResult,
    VectorizedMarketPanel,
)

__all__ = [
    "VectorizedBacktestEngine",
    "build_panel_from_dataframe",
    "select_rebalance_mask",
    "signals_to_target_weights",
]

type FloatArray1D = npt.NDArray[np.float64]
type BoolArray1D = npt.NDArray[np.bool_]

_ZERO_TOL = 1e-12
_BPS_DIVISOR = 10_000.0
_WEEKLY_DAYS = 5
_MONTHLY_DAYS = 21


def _weekly_rebalance_mask(dates: tuple[str, ...]) -> BoolArray1D:
    mask = np.zeros(len(dates), dtype=np.bool_)
    prev_yw: tuple[int, int] | None = None
    try:
        for idx, dt_str in enumerate(dates):
            iso = _date.fromisoformat(dt_str[:10]).isocalendar()
            yw = (iso.year, iso.week)
            if yw != prev_yw:
                mask[idx] = True
                prev_yw = yw
    except ValueError:
        mask[::_WEEKLY_DAYS] = True
    return mask


def select_rebalance_mask(
    dates: tuple[str, ...],
    freq: RebalanceFreq,
    interval_days: int | None = None,
) -> BoolArray1D:
    """Return boolean vector of length ``T`` marking rebalance execution days."""
    t_len = len(dates)
    mask = np.zeros(t_len, dtype=np.bool_)
    if t_len == 0:
        return mask
    if interval_days is not None and interval_days >= 1:
        mask[::interval_days] = True
        return mask
    if freq == "daily":
        mask[:] = True
        return mask
    if freq == "weekly":
        return _weekly_rebalance_mask(dates)
    # Monthly: first trading day of each calendar month (or fallback every 21 days)
    prev_ym = ""
    for idx, dt_str in enumerate(dates):
        ym = dt_str[:7]
        if ym != prev_ym:
            mask[idx] = True
            prev_ym = ym
    if not mask.any():
        mask[::_MONTHLY_DAYS] = True
    return mask


def _select_buffered_row(
    *,
    finite_idx: npt.NDArray[np.intp],
    vals: FloatArray1D,
    prev_held: set[int],
    k: int,
    k2: int,
) -> tuple[npt.NDArray[np.int64], set[int]]:
    order = np.lexsort((finite_idx, -vals))
    ranked_cols = finite_idx[order]
    rank_by_col = {int(col): r + 1 for r, col in enumerate(ranked_cols.tolist())}
    retained = [
        col
        for col in sorted(prev_held, key=lambda c: (rank_by_col.get(c, 10**9), c))
        if rank_by_col.get(col, 10**9) <= k2
    ]
    retained_set = set(retained)
    open_slots = max(0, k - len(retained))
    entered = [
        int(col_np) for col_np in ranked_cols[:k] if int(col_np) not in retained_set
    ][:open_slots]
    chosen_list = retained + entered
    return np.asarray(chosen_list, dtype=np.int64), set(chosen_list)


def _assign_row_weights(
    weights: FloatArray2D,
    *,
    row_idx: int,
    chosen_idx: npt.NDArray[np.intp] | npt.NDArray[np.int64],
    chosen_vals: FloatArray1D,
    weight_scheme: str,
) -> None:
    take = chosen_idx.size
    if weight_scheme == "score_weighted":
        min_val = float(chosen_vals.min().item())
        shifted = chosen_vals - min_val + 1e-6
        total = float(shifted.sum().item())
        if total > _ZERO_TOL:
            weights[row_idx, chosen_idx] = shifted / total
            return
    weights[row_idx, chosen_idx] = 1.0 / float(take)


def signals_to_target_weights(
    signals: FloatArray2D,
    *,
    top_k: int,
    exit_rank: int | None = None,
    weight_scheme: str = "equal",
    active_rows: BoolArray1D | None = None,
) -> FloatArray2D:
    """Convert raw ``[T x N]`` signals into non-negative long-only target weights."""
    t_len, n_len = signals.shape
    weights = np.zeros((t_len, n_len), dtype=np.float64)
    if t_len == 0 or n_len == 0 or top_k <= 0:
        return weights

    k = min(top_k, n_len)
    use_buffer = exit_rank is not None and exit_rank > k
    k2 = min(exit_rank, n_len) if use_buffer and exit_rank is not None else k
    prev_held: set[int] = set()
    row_indices = (
        np.flatnonzero(active_rows) if active_rows is not None else range(t_len)
    )
    for t in row_indices:
        row = signals[t]
        finite_idx = np.flatnonzero(np.isfinite(row))
        if finite_idx.size == 0:
            prev_held = set()
            continue
        vals = row[finite_idx]
        if use_buffer:
            chosen_idx, prev_held = _select_buffered_row(
                finite_idx=finite_idx, vals=vals, prev_held=prev_held, k=k, k2=k2
            )
            if chosen_idx.size == 0:
                continue
            chosen_vals = row[chosen_idx]
        else:
            take = min(k, finite_idx.size)
            part = (
                np.argpartition(vals, -take)[-take:]
                if take < finite_idx.size
                else slice(None)
            )
            chosen_idx = finite_idx[part]
            chosen_vals = vals[part]
        _assign_row_weights(
            weights,
            row_idx=int(t),
            chosen_idx=chosen_idx,
            chosen_vals=chosen_vals,
            weight_scheme=weight_scheme,
        )
    return weights


def _select_execution_prices(
    panel: VectorizedMarketPanel,
    price_mode: PriceMode,
) -> FloatArray2D:
    if price_mode == "next_open":
        return panel.open
    if price_mode == "next_vwap":
        return panel.vwap
    return panel.close


def _slippage_rate_vec(
    abs_notional: FloatArray1D,
    adv_row: FloatArray1D,
    vol_row: FloatArray1D,
    *,
    base_bps: float,
    impact_model: str,
    impact_y: float,
) -> FloatArray1D:
    """Calibrated square-root market impact slippage rate (decimal)."""
    bps = np.full(abs_notional.shape, max(0.0, base_bps), dtype=np.float64)
    if impact_model == "square_root" and impact_y > 0.0:
        valid_adv = np.isfinite(adv_row) & (adv_row > _ZERO_TOL)
        safe_adv = np.where(valid_adv, adv_row, 1.0)
        part = np.where(valid_adv, np.maximum(abs_notional, 0.0) / safe_adv, 0.0)
        sigma_bps = np.where(
            np.isfinite(vol_row) & (vol_row > 0.0),
            vol_row * _BPS_DIVISOR,
            0.0,
        )
        bps = bps + impact_y * sigma_bps * np.sqrt(part)
    return bps / _BPS_DIVISOR


def _compute_metrics(
    nav_arr: FloatArray1D,
    initial_cash: float,
    total_notional: float,
    total_fees: float,
    total_slippage: float,
) -> tuple[float, float, float, float, float, float, float, float, FloatArray1D]:
    t_len = nav_arr.size
    if t_len == 0 or initial_cash <= 0.0:
        empty = np.zeros(0, dtype=np.float64)
        return 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, empty

    prev_nav = np.empty(t_len, dtype=np.float64)
    prev_nav[0] = initial_cash
    if t_len > 1:
        prev_nav[1:] = nav_arr[:-1]
    daily_rets = np.where(prev_nav > _ZERO_TOL, (nav_arr - prev_nav) / prev_nav, 0.0)

    total_ret = float(nav_arr[-1] / initial_cash - 1.0)
    if total_ret > -1.0:
        ann_ret = float(
            (1.0 + total_ret) ** (TRADING_DAYS_PER_YEAR / float(t_len)) - 1.0
        )
    else:
        ann_ret = -1.0

    ann_vol = (
        float(np.std(daily_rets, ddof=1) * math.sqrt(TRADING_DAYS_PER_YEAR))
        if t_len > 1
        else 0.0
    )
    mean_ret = float(np.mean(daily_rets))
    std_ret = float(np.std(daily_rets, ddof=1)) if t_len > 1 else 0.0
    sharpe = (
        float(math.sqrt(TRADING_DAYS_PER_YEAR) * mean_ret / std_ret)
        if std_ret > _ZERO_TOL
        else 0.0
    )

    running_max = np.maximum.accumulate(np.maximum(nav_arr, initial_cash))
    drawdowns = np.where(
        running_max > _ZERO_TOL, (nav_arr - running_max) / running_max, 0.0
    )
    max_dd = float(np.min(drawdowns)) if drawdowns.size > 0 else 0.0
    calmar = float(ann_ret / abs(max_dd)) if max_dd < -_ZERO_TOL else 0.0

    avg_nav = float(np.mean(nav_arr))
    total_turnover = float(total_notional / avg_nav) if avg_nav > _ZERO_TOL else 0.0
    cost_drag_pct = float((total_fees + total_slippage) / initial_cash * 100.0)
    return (
        total_ret,
        ann_ret,
        ann_vol,
        sharpe,
        max_dd,
        calmar,
        total_turnover,
        cost_drag_pct,
        daily_rets,
    )


@dataclass(frozen=True, slots=True)
class _DayContext:
    delta_val: FloatArray1D
    exec_p: FloatArray1D
    valid_exec: BoolArray1D
    mtm_exec: FloatArray1D
    adv_row: FloatArray1D
    vol_row: FloatArray1D


@dataclass(slots=True)
class _SimState:
    shares: FloatArray1D
    bought_today: FloatArray1D
    last_valid_close: FloatArray1D
    cash: float
    comm_rate: float
    stamp_rate: float
    transfer_rate: float
    t_plus_1: bool
    total_notional: float = 0.0
    total_fees: float = 0.0
    total_slippage: float = 0.0
    blocked_buys: int = 0
    blocked_sells: int = 0
    adv_capped: int = 0


def _cap_by_adv(
    order_val: FloatArray1D,
    adv_row: FloatArray1D,
    max_participation: float,
) -> tuple[FloatArray1D, int]:
    if max_participation <= 0.0:
        return order_val, 0
    valid_adv = np.isfinite(adv_row) & (adv_row > _ZERO_TOL)
    cap = np.where(valid_adv, max_participation * adv_row, np.inf)
    capped = int(np.count_nonzero(order_val > cap + _ZERO_TOL))
    return np.minimum(order_val, cap), capped


class VectorizedBacktestEngine:
    """Fast vectorized portfolio simulator with A-share/ETF microstructure masks."""

    def run(
        self,
        panel: VectorizedMarketPanel,
        *,
        signals: FloatArray2D | None = None,
        target_weights: FloatArray2D | None = None,
        config: VectorizedBacktestConfig | None = None,
    ) -> VectorizedBacktestResult:
        """Simulate portfolio over ``panel`` using signals or target weights."""
        t0 = time.perf_counter()
        cfg = config if config is not None else VectorizedBacktestConfig()
        t_len = len(panel.dates)
        n_len = len(panel.instrument_ids)
        if t_len == 0 or n_len == 0:
            return VectorizedBacktestResult(
                dates=panel.dates,
                nav=(),
                daily_returns=(),
                total_return=0.0,
                annual_return=0.0,
                annual_volatility=0.0,
                sharpe=0.0,
                max_drawdown=0.0,
                calmar=0.0,
                total_turnover=0.0,
                total_fees=0.0,
                total_slippage=0.0,
                cost_drag_pct=0.0,
                blocked_buys=0,
                blocked_sells=0,
                adv_capped_orders=0,
                elapsed_ms=(time.perf_counter() - t0) * 1000.0,
            )

        rebal_mask = select_rebalance_mask(
            panel.dates, cfg.rebalance_freq, cfg.rebalance_interval_days
        )
        weights_mat = self._resolve_weights(
            panel, signals, target_weights, cfg, active_rows=rebal_mask
        )
        exec_prices = _select_execution_prices(panel, cfg.price_mode)

        state = _SimState(
            shares=np.zeros(n_len, dtype=np.float64),
            bought_today=np.zeros(n_len, dtype=np.float64),
            last_valid_close=np.zeros(n_len, dtype=np.float64),
            cash=float(cfg.initial_cash),
            comm_rate=max(0.0, cfg.commission_rate),
            stamp_rate=0.0 if cfg.is_etf else max(0.0, cfg.stamp_duty_rate),
            transfer_rate=0.0 if cfg.is_etf else max(0.0, cfg.transfer_fee_rate),
            t_plus_1=cfg.enforce_t_plus_1 and not cfg.is_etf,
        )
        nav_arr = np.empty(t_len, dtype=np.float64)

        for t in range(t_len):
            state.bought_today.fill(0.0)
            close_t = panel.close[t]
            valid_close = np.isfinite(close_t) & (close_t > _ZERO_TOL)
            state.last_valid_close = np.where(
                valid_close, close_t, state.last_valid_close
            )

            sig_idx = t - cfg.signal_lag
            if sig_idx >= 0 and rebal_mask[sig_idx]:
                self._execute_rebalance_day(
                    panel=panel,
                    t=t,
                    target_w=weights_mat[sig_idx],
                    exec_p=exec_prices[t],
                    state=state,
                    cfg=cfg,
                )

            mtm_prices = np.where(valid_close, close_t, state.last_valid_close)
            nav_arr[t] = state.cash + float(np.dot(state.shares, mtm_prices))

        (
            total_ret,
            ann_ret,
            ann_vol,
            sharpe,
            max_dd,
            calmar,
            total_turnover,
            cost_drag_pct,
            daily_rets,
        ) = _compute_metrics(
            nav_arr,
            cfg.initial_cash,
            state.total_notional,
            state.total_fees,
            state.total_slippage,
        )
        return VectorizedBacktestResult(
            dates=panel.dates,
            nav=tuple(float(v) for v in nav_arr),
            daily_returns=tuple(float(v) for v in daily_rets),
            total_return=total_ret,
            annual_return=ann_ret,
            annual_volatility=ann_vol,
            sharpe=sharpe,
            max_drawdown=max_dd,
            calmar=calmar,
            total_turnover=total_turnover,
            total_fees=state.total_fees,
            total_slippage=state.total_slippage,
            cost_drag_pct=cost_drag_pct,
            blocked_buys=state.blocked_buys,
            blocked_sells=state.blocked_sells,
            adv_capped_orders=state.adv_capped,
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    def _resolve_weights(
        self,
        panel: VectorizedMarketPanel,
        signals: FloatArray2D | None,
        target_weights: FloatArray2D | None,
        cfg: VectorizedBacktestConfig,
        *,
        active_rows: BoolArray1D | None = None,
    ) -> FloatArray2D:
        if target_weights is not None:
            if target_weights.shape != panel.close.shape:
                msg = (
                    f"target_weights shape {target_weights.shape} "
                    f"does not match panel shape {panel.close.shape}"
                )
                raise ValueError(msg)
            return target_weights
        if signals is None:
            msg = (
                "VectorizedBacktestEngine.run requires either signals or target_weights"
            )
            raise ValueError(msg)
        if signals.shape != panel.close.shape:
            msg = (
                f"signals shape {signals.shape} "
                f"does not match panel shape {panel.close.shape}"
            )
            raise ValueError(msg)
        return signals_to_target_weights(
            signals,
            top_k=cfg.top_k,
            exit_rank=cfg.exit_rank,
            weight_scheme=cfg.weight_scheme,
            active_rows=active_rows,
        )

    def _execute_rebalance_day(
        self,
        *,
        panel: VectorizedMarketPanel,
        t: int,
        target_w: FloatArray1D,
        exec_p: FloatArray1D,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
    ) -> None:
        valid_exec = np.isfinite(exec_p) & (exec_p > _ZERO_TOL)
        mtm_exec = np.where(valid_exec, exec_p, state.last_valid_close)
        current_val = state.shares * mtm_exec
        equity = state.cash + float(np.sum(current_val))
        if equity <= _ZERO_TOL:
            return

        target_w = np.where(np.isfinite(target_w), target_w, 0.0)
        if cfg.lot_size > 0:
            lot = float(cfg.lot_size)
            target_shares = np.where(
                valid_exec,
                np.floor((np.maximum(target_w, 0.0) * equity) / (exec_p * lot)) * lot,
                state.shares,
            )
            delta_val = (target_shares - state.shares) * mtm_exec
        else:
            delta_val = np.maximum(target_w, 0.0) * equity - current_val
        # For next_open execution, closing-price limit flags are not yet known at
        # market open; only suspension and one-word limit-locks block the open.
        if cfg.price_mode == "next_open":
            blocked_buy = (
                (~valid_exec) | panel.is_suspended[t] | panel.is_one_word_limit[t]
            )
            blocked_sell = (
                (~valid_exec) | panel.is_suspended[t] | panel.is_one_word_limit[t]
            )
        else:
            blocked_buy = (
                (~valid_exec)
                | panel.is_suspended[t]
                | panel.is_one_word_limit[t]
                | panel.is_limit_up[t]
            )
            blocked_sell = (
                (~valid_exec)
                | panel.is_suspended[t]
                | panel.is_one_word_limit[t]
                | panel.is_limit_down[t]
            )
        want_buy = delta_val > _ZERO_TOL
        want_sell = delta_val < -_ZERO_TOL
        state.blocked_buys += int(np.count_nonzero(want_buy & blocked_buy))
        state.blocked_sells += int(np.count_nonzero(want_sell & blocked_sell))

        day = _DayContext(
            delta_val=delta_val,
            exec_p=exec_p,
            valid_exec=valid_exec,
            mtm_exec=mtm_exec,
            adv_row=panel.adv_20d[t],
            vol_row=panel.volatility_20d[t],
        )
        self._apply_sells(day, want_sell & (~blocked_sell), state, cfg)
        self._apply_buys(day, want_buy & (~blocked_buy), state, cfg)

    def _apply_sells(
        self,
        day: _DayContext,
        sell_mask: BoolArray1D,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
    ) -> None:
        sell_val = np.where(sell_mask, -day.delta_val, 0.0)
        if state.t_plus_1:
            sellable = np.maximum(state.shares - state.bought_today, 0.0)
            sell_val = np.minimum(sell_val, sellable * day.mtm_exec)
        else:
            sell_val = np.minimum(sell_val, state.shares * day.mtm_exec)

        sell_val, capped = _cap_by_adv(sell_val, day.adv_row, cfg.max_adv_participation)
        state.adv_capped += capped

        sell_slip = _slippage_rate_vec(
            sell_val,
            day.adv_row,
            day.vol_row,
            base_bps=cfg.base_slippage_bps,
            impact_model=cfg.impact_model,
            impact_y=cfg.impact_y,
        )
        sell_shares = np.where(
            day.valid_exec & (sell_val > _ZERO_TOL), sell_val / day.exec_p, 0.0
        )
        if cfg.lot_size > 0:
            lot = float(cfg.lot_size)
            sell_shares = np.floor((sell_shares * (1.0 + _ZERO_TOL)) / lot) * lot
        sell_shares = np.minimum(sell_shares, state.shares)
        actual_val = sell_shares * day.exec_p
        fee_rate = state.comm_rate + state.stamp_rate + state.transfer_rate
        # Sell execution price cannot fall below zero: cap sell slippage so net
        # sell proceeds (actual_val - fees - slip_cost) are strictly non-negative.
        capped_sell_slip = np.minimum(sell_slip, max(0.0, 1.0 - fee_rate))
        fees = float(np.sum(actual_val * fee_rate))
        slip_cost = float(np.sum(actual_val * capped_sell_slip))
        state.shares -= sell_shares
        state.cash += float(np.sum(actual_val)) - fees - slip_cost
        state.total_notional += float(np.sum(actual_val))
        state.total_fees += fees
        state.total_slippage += slip_cost

    def _apply_buys(
        self,
        day: _DayContext,
        buy_mask: BoolArray1D,
        state: _SimState,
        cfg: VectorizedBacktestConfig,
    ) -> None:
        buy_val = np.where(buy_mask, day.delta_val, 0.0)
        buy_val, capped = _cap_by_adv(buy_val, day.adv_row, cfg.max_adv_participation)
        state.adv_capped += capped

        buy_slip = _slippage_rate_vec(
            buy_val,
            day.adv_row,
            day.vol_row,
            base_bps=cfg.base_slippage_bps,
            impact_model=cfg.impact_model,
            impact_y=cfg.impact_y,
        )
        fee_rate = state.comm_rate + state.transfer_rate
        required = float(np.sum(buy_val * (1.0 + fee_rate + buy_slip)))
        if required > state.cash and required > _ZERO_TOL:
            buy_val = buy_val * max(0.0, state.cash / required)
            buy_slip = _slippage_rate_vec(
                buy_val,
                day.adv_row,
                day.vol_row,
                base_bps=cfg.base_slippage_bps,
                impact_model=cfg.impact_model,
                impact_y=cfg.impact_y,
            )

        buy_shares = np.where(
            day.valid_exec & (buy_val > _ZERO_TOL), buy_val / day.exec_p, 0.0
        )
        if cfg.lot_size > 0:
            lot = float(cfg.lot_size)
            buy_shares = np.floor((buy_shares * (1.0 + _ZERO_TOL)) / lot) * lot
        actual_val = buy_shares * day.exec_p
        fees = float(np.sum(actual_val * fee_rate))
        slip_cost = float(np.sum(actual_val * buy_slip))
        outflow = float(np.sum(actual_val)) + fees + slip_cost
        if outflow > state.cash + _ZERO_TOL and outflow > _ZERO_TOL:
            trim = max(0.0, state.cash / outflow)
            buy_shares *= trim
            if cfg.lot_size > 0:
                lot = float(cfg.lot_size)
                buy_shares = np.floor(buy_shares / lot) * lot
            actual_val = buy_shares * day.exec_p
            fees = float(np.sum(actual_val * fee_rate))
            slip_cost = float(np.sum(actual_val * buy_slip))
            outflow = float(np.sum(actual_val)) + fees + slip_cost

        state.shares += buy_shares
        state.bought_today += buy_shares
        state.cash = max(0.0, state.cash - outflow)
        state.total_notional += float(np.sum(actual_val))
        state.total_fees += fees
        state.total_slippage += slip_cost


def build_panel_from_dataframe(
    frame: pl.DataFrame,
    *,
    signal_col: str | None = None,
) -> tuple[VectorizedMarketPanel, FloatArray2D | None]:
    """Pivot a long Polars market panel into contiguous ``[T x N]`` Track 1 matrices."""
    if frame.is_empty():
        empty_f = np.zeros((0, 0), dtype=np.float64)
        empty_b = np.zeros((0, 0), dtype=np.bool_)
        return (
            VectorizedMarketPanel(
                dates=(),
                instrument_ids=(),
                open=empty_f,
                close=empty_f,
                vwap=empty_f,
                is_suspended=empty_b,
                is_one_word_limit=empty_b,
                is_limit_up=empty_b,
                is_limit_down=empty_b,
                adv_20d=empty_f,
                volatility_20d=empty_f,
            ),
            empty_f if signal_col is not None else None,
        )

    ordered = frame.sort(["trade_date", "instrument_id"])
    dates_raw = ordered["trade_date"].unique(maintain_order=True).to_list()
    inst_raw = ordered["instrument_id"].unique().sort().to_list()
    dates = tuple(str(d) for d in dates_raw)
    inst_ids = tuple(int(i) for i in inst_raw)
    date_to_idx = {d: i for i, d in enumerate(dates_raw)}
    inst_to_idx = {inst: j for j, inst in enumerate(inst_raw)}

    t_len = len(dates)
    n_len = len(inst_ids)

    row_t = np.fromiter(
        (date_to_idx[d] for d in ordered["trade_date"].to_list()),
        dtype=np.intp,
        count=ordered.height,
    )
    row_i = np.fromiter(
        (inst_to_idx[i] for i in ordered["instrument_id"].to_list()),
        dtype=np.intp,
        count=ordered.height,
    )

    def _fill_float(
        col_name: str, fallback: FloatArray2D | None = None
    ) -> FloatArray2D:
        out = (
            fallback.copy()
            if fallback is not None
            else np.full((t_len, n_len), np.nan, dtype=np.float64)
        )
        if col_name in ordered.columns:
            vals = (
                ordered[col_name]
                .cast(pl.Float64, strict=False)
                .fill_null(float("nan"))
                .to_numpy()
            )
            out[row_t, row_i] = vals
        return out

    def _fill_bool(col_name: str, default: bool = False) -> BoolArray2D:
        out = np.full((t_len, n_len), default, dtype=np.bool_)
        if col_name in ordered.columns:
            vals = (
                ordered[col_name]
                .cast(pl.Boolean, strict=False)
                .fill_null(default)
                .to_numpy()
            )
            out[row_t, row_i] = vals
        return out

    close_col = "adj_close" if "adj_close" in ordered.columns else "close"
    if close_col == "adj_close":
        open_col = (
            "adj_open"
            if "adj_open" in ordered.columns
            else (
                "eq.open"
                if "eq.open" in ordered.columns
                else ("etf.open" if "etf.open" in ordered.columns else "open")
            )
        )
        vwap_col = (
            "adj_vwap"
            if "adj_vwap" in ordered.columns
            else (
                "eq.vwap"
                if "eq.vwap" in ordered.columns
                else ("etf.vwap" if "etf.vwap" in ordered.columns else "vwap")
            )
        )
    else:
        open_col = "open"
        vwap_col = "vwap"
    adv_col = "adv_20d" if "adv_20d" in ordered.columns else "eq.adv_20d"

    if "volatility_20d" not in ordered.columns and close_col in ordered.columns:
        ordered = (
            ordered.sort(["instrument_id", "trade_date"])
            .with_columns(
                pl.col(close_col)
                .cast(pl.Float64, strict=False)
                .pct_change()
                .rolling_std(window_size=20, min_samples=2)
                .shift(1)
                .over("instrument_id")
                .fill_null(0.02)
                .alias("volatility_20d")
            )
            .sort(["trade_date", "instrument_id"])
        )

    close_mat = _fill_float(close_col)
    open_mat = _fill_float(open_col, fallback=close_mat)
    vwap_mat = _fill_float(vwap_col, fallback=close_mat)
    adv_mat = _fill_float(adv_col)
    vol_mat = _fill_float("volatility_20d")
    vol_mat = np.where(np.isfinite(vol_mat), vol_mat, 0.02)

    panel = VectorizedMarketPanel(
        dates=dates,
        instrument_ids=inst_ids,
        open=open_mat,
        close=close_mat,
        vwap=vwap_mat,
        is_suspended=_fill_bool("is_suspended", default=False),
        is_one_word_limit=_fill_bool("is_one_word_limit", default=False),
        is_limit_up=_fill_bool("is_limit_up", default=False),
        is_limit_down=_fill_bool("is_limit_down", default=False),
        adv_20d=adv_mat,
        volatility_20d=vol_mat,
    )
    sig_mat = _fill_float(signal_col) if signal_col is not None else None
    return panel, sig_mat
