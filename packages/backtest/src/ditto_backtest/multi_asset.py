"""
Multi-asset SOTA quant analytics & simulation primitives (Stage A4B).

Covers:
1. Convertible Bond (``cb_daily``): conversion value, conversion premium rate,
   double-low (双低值), strictly causal rolling 15/30-day forced-redemption
   (强赎) counter & warning tier, and PIT-safe double-low screening.
2. GC001 Idle-Cash Repo Yield (204001.SH): causal prev-day annualized repo rate,
   100,000 CNY integer lot floor, actual calendar-day occupancy (captures
   Thursday 3-day weekend / pre-holiday accrual), and 0.001% repo commission.
3. Index-Futures Beta-Neutral Hedge (``IF`` / ``IC`` / ``IM`` / ``IH``):
   strictly causal rolling OLS portfolio Beta vs spot index, short futures MTM
   capturing basis convergence/discount carry, contract roll slippage, and
   margin utilization accounting.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

import numpy as np
import polars as pl

__all__ = [
    "CB_DAILY_REQUIRED_COLUMNS",
    "FUTURES_CONTRACT_MULTIPLIERS",
    "FuturesBarPoint",
    "FuturesHedgeConfig",
    "FuturesHedgeProduct",
    "FuturesHedgeResult",
    "Gc001RepoConfig",
    "compute_convertible_bond_metrics",
    "compute_gc001_daily_repo_income",
    "estimate_causal_beta",
    "estimate_ols_beta",
    "screen_double_low_convertible_bonds",
    "simulate_beta_neutral_futures_hedge",
]

type FuturesHedgeProduct = Literal["IF", "IC", "IM", "IH"]

CB_DAILY_REQUIRED_COLUMNS: Final[tuple[str, ...]] = (
    "ts_code",
    "trade_date",
    "bond_price",
    "underlying_close",
    "convert_price",
)

FUTURES_CONTRACT_MULTIPLIERS: Final[dict[FuturesHedgeProduct, float]] = {
    "IF": 300.0,
    "IH": 300.0,
    "IC": 200.0,
    "IM": 200.0,
}

_ZERO_TOL: Final[float] = 1e-12
_TRADING_DAYS_PER_YEAR: Final[float] = 244.0
_MIN_BETA_OBS: Final[int] = 10
_MIN_SERIES_LEN: Final[int] = 2


# ── 1. Convertible Bond (cb_daily) Analytics ─────────────────────────


def compute_convertible_bond_metrics(
    frame: pl.DataFrame,
    *,
    default_call_trigger_ratio: float = 1.30,
    call_window_days: int = 30,
    call_required_days: int = 15,
    call_warning_days: int = 10,
) -> pl.DataFrame:
    """Compute PIT-causal convertible bond metrics on a ``cb_daily`` DataFrame."""
    missing = [c for c in CB_DAILY_REQUIRED_COLUMNS if c not in frame.columns]
    if missing:
        raise ValueError(f"cb_daily frame missing required columns: {missing}")
    if frame.is_empty():
        return frame.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("conv_value"),
            pl.lit(None, dtype=pl.Float64).alias("conv_premium_rate"),
            pl.lit(None, dtype=pl.Float64).alias("double_low"),
            pl.lit(False, dtype=pl.Boolean).alias("is_call_trigger_day"),
            pl.lit(0, dtype=pl.Int64).alias("call_trigger_days_30d"),
            pl.lit("SAFE", dtype=pl.String).alias("call_warning_level"),
        )

    df = frame.sort(["ts_code", "trade_date"])
    bond_px = pl.col("bond_price").cast(pl.Float64, strict=False)
    und_px = pl.col("underlying_close").cast(pl.Float64, strict=False)
    conv_px = pl.col("convert_price").cast(pl.Float64, strict=False)
    ratio = (
        pl.col("call_trigger_ratio")
        .cast(pl.Float64, strict=False)
        .fill_null(default_call_trigger_ratio)
        if "call_trigger_ratio" in df.columns
        else pl.lit(float(default_call_trigger_ratio))
    )
    announced = (
        pl.col("has_announced_call").cast(pl.Boolean, strict=False).fill_null(False)
        if "has_announced_call" in df.columns
        else pl.lit(False)
    )

    valid_conv = (
        und_px.is_finite() & (und_px > 0.0) & conv_px.is_finite() & (conv_px > 0.0)
    )
    conv_value_expr = pl.when(valid_conv).then(100.0 * und_px / conv_px).otherwise(None)

    df = df.with_columns(
        conv_value_expr.alias("conv_value"),
        (valid_conv & (und_px >= conv_px * ratio)).alias("is_call_trigger_day"),
    )

    valid_prem = (
        bond_px.is_finite()
        & (bond_px > 0.0)
        & pl.col("conv_value").is_not_null()
        & (pl.col("conv_value") > _ZERO_TOL)
    )
    prem_expr = (
        pl.when(valid_prem).then(bond_px / pl.col("conv_value") - 1.0).otherwise(None)
    )
    df = df.with_columns(
        prem_expr.alias("conv_premium_rate"),
        pl.col("is_call_trigger_day")
        .cast(pl.Int64)
        .rolling_sum(window_size=max(1, int(call_window_days)), min_samples=1)
        .over("ts_code")
        .alias("call_trigger_days_30d"),
    )

    double_low_expr = (
        pl.when(bond_px.is_finite() & pl.col("conv_premium_rate").is_not_null())
        .then(bond_px + 100.0 * pl.col("conv_premium_rate"))
        .otherwise(None)
    )
    warning_expr = (
        pl.when(announced)
        .then(pl.lit("ANNOUNCED"))
        .when(pl.col("call_trigger_days_30d") >= int(call_required_days))
        .then(pl.lit("CRITICAL"))
        .when(pl.col("call_trigger_days_30d") >= int(call_warning_days))
        .then(pl.lit("WARNING"))
        .otherwise(pl.lit("SAFE"))
    )
    return df.with_columns(
        double_low_expr.alias("double_low"),
        warning_expr.alias("call_warning_level"),
    )


def screen_double_low_convertible_bonds(
    frame: pl.DataFrame,
    *,
    as_of_date: date,
    top_k: int = 20,
    max_double_low: float | None = 135.0,
    exclude_call_risk: bool = True,
) -> pl.DataFrame:
    """PIT-safe convertible bond double-low screener truncated at ``as_of_date``."""
    pit = frame.filter(pl.col("trade_date") <= pl.lit(as_of_date))
    if pit.is_empty():
        return compute_convertible_bond_metrics(pit)
    enriched = compute_convertible_bond_metrics(pit)
    latest_date = enriched["trade_date"].max()
    cross = enriched.filter(
        (pl.col("trade_date") == pl.lit(latest_date))
        & pl.col("double_low").is_not_null()
        & pl.col("double_low").is_finite()
    )
    if exclude_call_risk:
        cross = cross.filter(
            ~pl.col("call_warning_level").is_in(["ANNOUNCED", "CRITICAL"])
        )
    if max_double_low is not None:
        cross = cross.filter(pl.col("double_low") <= float(max_double_low))
    return cross.sort(["double_low", "ts_code"]).head(max(1, int(top_k)))


# ── 2. GC001 Idle-Cash Repo Yield Accounting ─────────────────────────


@dataclass(frozen=True, slots=True)
class Gc001RepoConfig:
    """SSE GC001 (204001.SH) overnight reverse-repo accounting rules."""

    enabled: bool = True
    min_idle_cash_cny: float = 100_000.0
    lot_size_cny: float = 100_000.0
    annual_day_count: int = 365
    commission_rate: float = 0.00001
    default_annual_rate: float = 0.018


def compute_gc001_daily_repo_income(
    idle_cash_cny: float,
    *,
    prev_day_annual_rate: float | None = None,
    calendar_days_held: int = 1,
    config: Gc001RepoConfig | None = None,
) -> float:
    """Compute strictly causal net CNY interest earned by sweeping idle cash."""
    cfg = config if config is not None else Gc001RepoConfig()
    if not cfg.enabled or not math.isfinite(idle_cash_cny):
        return 0.0
    if idle_cash_cny < cfg.min_idle_cash_cny or cfg.lot_size_cny <= 0.0:
        return 0.0
    rate = (
        float(prev_day_annual_rate)
        if prev_day_annual_rate is not None and math.isfinite(prev_day_annual_rate)
        else cfg.default_annual_rate
    )
    if rate <= 0.0:
        return 0.0
    days = max(1, int(calendar_days_held))
    principal = math.floor(idle_cash_cny / cfg.lot_size_cny) * cfg.lot_size_cny
    gross_interest = principal * rate * (days / float(max(1, cfg.annual_day_count)))
    commission = principal * max(0.0, cfg.commission_rate)
    return max(0.0, gross_interest - commission)


# ── 3. Index-Futures Beta-Neutral Hedging (IF / IC / IM / IH) ────────


@dataclass(frozen=True, slots=True)
class FuturesBarPoint:
    """One daily observation from ``fut_index_basis_daily`` for a dominant contract."""

    trade_date: str
    contract_code: str
    futures_close: float
    spot_close: float
    annualized_basis_rate: float = 0.0
    futures_settle: float | None = None
    pre_settle: float | None = None
    basis: float | None = None
    is_roll_day: bool = False


@dataclass(frozen=True, slots=True)
class FuturesHedgeConfig:
    """Parameters for strictly causal index-futures Beta-neutral hedging."""

    product: FuturesHedgeProduct = "IC"
    target_beta: float = 0.0
    lookback_days: int = 60
    margin_ratio: float = 0.15
    maintenance_margin_ratio: float = 0.10
    contract_multiplier: float | None = None
    commission_bps: float = 0.25
    roll_slippage_bps: float = 1.0
    rebalance_band: float = 0.05
    max_hedge_ratio: float = 1.50

    @property
    def effective_multiplier(self) -> float:
        """Authoritative contract multiplier (reference override or CFFEX default)."""
        if (
            self.contract_multiplier is not None
            and math.isfinite(self.contract_multiplier)
            and self.contract_multiplier > 0.0
        ):
            return float(self.contract_multiplier)
        return float(FUTURES_CONTRACT_MULTIPLIERS[self.product])


@dataclass(frozen=True, slots=True)
class FuturesHedgeResult:
    """Daily hedged NAV series, futures MTM/roll breakdown & realized Beta."""

    product: FuturesHedgeProduct
    dates: tuple[str, ...]
    unhedged_nav_series: tuple[tuple[str, float], ...]
    hedged_nav_series: tuple[tuple[str, float], ...]
    hedge_ratios: tuple[tuple[str, float], ...]
    total_futures_pnl_cny: float
    total_roll_and_fee_cost_cny: float
    realized_unhedged_beta: float
    realized_hedged_beta: float
    hedged_total_return: float
    hedged_sharpe: float
    hedged_max_drawdown: float
    roll_count: int


def estimate_ols_beta(
    port_rets: Sequence[float],
    spot_rets: Sequence[float],
    *,
    default_beta: float = 0.0,
) -> float:
    """Unclamped OLS Beta Cov(r_p, r_m) / Var(r_m) for honest reporting."""
    return _estimate_ols_beta(port_rets, spot_rets, default_beta=default_beta)


def estimate_causal_beta(
    port_rets: Sequence[float],
    spot_rets: Sequence[float],
    *,
    default_beta: float = 1.0,
) -> float:
    """Clamped [0.0, 2.5] causal OLS Beta used strictly for hedge-ratio sizing."""
    return _estimate_causal_beta(port_rets, spot_rets, default_beta=default_beta)


def _estimate_ols_beta(
    port_rets: Sequence[float],
    spot_rets: Sequence[float],
    *,
    default_beta: float = 0.0,
) -> float:
    """Unclamped OLS Beta Cov(r_p, r_m) / Var(r_m) for honest reporting."""
    n = min(len(port_rets), len(spot_rets))
    if n < _MIN_BETA_OBS:
        return default_beta
    p = np.asarray(port_rets[-n:], dtype=np.float64)
    s = np.asarray(spot_rets[-n:], dtype=np.float64)
    mask = np.isfinite(p) & np.isfinite(s)
    if int(np.sum(mask)) < _MIN_BETA_OBS:
        return default_beta
    p_v = p[mask]
    s_v = s[mask]
    s_var = float(np.var(s_v, ddof=1))
    if s_var <= _ZERO_TOL:
        return default_beta
    cov = float(np.cov(p_v, s_v, ddof=1)[0, 1])
    beta = cov / s_var
    return float(beta) if math.isfinite(beta) else default_beta


def _estimate_causal_beta(
    port_rets: Sequence[float],
    spot_rets: Sequence[float],
    *,
    default_beta: float = 1.0,
) -> float:
    """Clamped [0.0, 2.5] causal OLS Beta used strictly for hedge-ratio sizing."""
    raw = _estimate_ols_beta(port_rets, spot_rets, default_beta=default_beta)
    return float(max(0.0, min(2.5, raw)))


def _compute_sharpe_and_mdd(
    daily_rets: Sequence[float],
    navs: Sequence[float],
) -> tuple[float, float]:
    if len(daily_rets) < _MIN_SERIES_LEN:
        return 0.0, 0.0
    arr = np.asarray(daily_rets, dtype=np.float64)
    std = float(np.std(arr, ddof=1))
    sharpe = (
        float(np.mean(arr) / std * math.sqrt(_TRADING_DAYS_PER_YEAR))
        if std > _ZERO_TOL
        else 0.0
    )
    nav_arr = np.asarray(navs, dtype=np.float64)
    peaks = np.maximum.accumulate(nav_arr)
    dd = (nav_arr - peaks) / np.maximum(peaks, _ZERO_TOL)
    return sharpe, float(np.min(dd)) if dd.size > 0 else 0.0


def _compute_futures_leg_return(
    cur_bar: FuturesBarPoint | None,
    prev_bar: FuturesBarPoint | None,
    current_ratio: float,
    cfg: FuturesHedgeConfig,
) -> tuple[float, float, float, int]:
    """Return ``(spot_ret, fut_ret, roll_cost_ret, rolled_flag)`` for one day."""
    if (
        cur_bar is None
        or prev_bar is None
        or prev_bar.futures_close <= _ZERO_TOL
        or prev_bar.spot_close <= _ZERO_TOL
    ):
        return 0.0, 0.0, 0.0, 0
    spot_ret = cur_bar.spot_close / prev_bar.spot_close - 1.0
    is_roll = cur_bar.is_roll_day or (cur_bar.contract_code != prev_bar.contract_code)
    if is_roll:
        roll_cost = current_ratio * (
            (2.0 * cfg.commission_bps + cfg.roll_slippage_bps) / 10_000.0
        )
        if (
            cur_bar.pre_settle is not None
            and math.isfinite(cur_bar.pre_settle)
            and cur_bar.pre_settle > _ZERO_TOL
        ):
            fut_ret = cur_bar.futures_close / cur_bar.pre_settle - 1.0
        else:
            fut_ret = spot_ret
        return spot_ret, fut_ret, roll_cost, 1
    fut_ret = cur_bar.futures_close / prev_bar.futures_close - 1.0
    return spot_ret, fut_ret, 0.0, 0


def simulate_beta_neutral_futures_hedge(
    *,
    unhedged_nav_series: Sequence[tuple[str, float]],
    futures_bars: Mapping[str, FuturesBarPoint],
    config: FuturesHedgeConfig | None = None,
    initial_capital_cny: float = 1_000_000.0,
) -> FuturesHedgeResult:
    """Overlay a strictly causal index-futures short hedge onto a NAV series."""
    cfg = config if config is not None else FuturesHedgeConfig()
    if len(unhedged_nav_series) < _MIN_SERIES_LEN:
        nav0 = unhedged_nav_series[0][1] if unhedged_nav_series else 1.0
        d0 = (unhedged_nav_series[0][0],) if unhedged_nav_series else ()
        return FuturesHedgeResult(
            product=cfg.product,
            dates=d0,
            unhedged_nav_series=tuple(unhedged_nav_series),
            hedged_nav_series=((d0[0], nav0),) if d0 else (),
            hedge_ratios=((d0[0], 0.0),) if d0 else (),
            total_futures_pnl_cny=0.0,
            total_roll_and_fee_cost_cny=0.0,
            realized_unhedged_beta=0.0,
            realized_hedged_beta=0.0,
            hedged_total_return=0.0,
            hedged_sharpe=0.0,
            hedged_max_drawdown=0.0,
            roll_count=0,
        )

    dates = tuple(d for d, _ in unhedged_nav_series)
    unhedged_vals = [float(v) for _, v in unhedged_nav_series]
    hedged_navs: list[float] = [unhedged_vals[0]]
    hedge_ratios: list[float] = [0.0]
    port_rets_hist: list[float] = []
    hedged_rets_hist: list[float] = []
    spot_rets_hist: list[float] = []

    current_ratio = max(0.0, min(cfg.max_hedge_ratio, 1.0 - cfg.target_beta))
    prev_bar = futures_bars.get(dates[0])
    total_fut_pnl_cny = 0.0
    total_cost_cny = 0.0
    roll_count = 0

    for idx in range(1, len(dates)):
        d_cur = dates[idx]
        p_ret = unhedged_vals[idx] / max(unhedged_vals[idx - 1], _ZERO_TOL) - 1.0
        cur_bar = futures_bars.get(d_cur)

        est_beta = _estimate_causal_beta(
            port_rets_hist[-cfg.lookback_days :],
            spot_rets_hist[-cfg.lookback_days :],
            default_beta=1.0,
        )
        desired_ratio = max(0.0, min(cfg.max_hedge_ratio, est_beta - cfg.target_beta))
        trade_cost_ret = 0.0
        if abs(desired_ratio - current_ratio) >= cfg.rebalance_band:
            trade_cost_ret = abs(desired_ratio - current_ratio) * (
                cfg.commission_bps / 10_000.0
            )
            current_ratio = desired_ratio

        spot_ret, fut_ret, roll_cost_ret, rolled = _compute_futures_leg_return(
            cur_bar, prev_bar, current_ratio, cfg
        )
        roll_count += rolled

        prev_h_nav = hedged_navs[-1]
        fut_pnl_ret = -current_ratio * fut_ret
        day_cost_ret = trade_cost_ret + roll_cost_ret
        h_ret = p_ret + fut_pnl_ret - day_cost_ret
        hedged_navs.append(max(_ZERO_TOL, prev_h_nav * (1.0 + h_ret)))
        hedge_ratios.append(current_ratio)
        total_fut_pnl_cny += prev_h_nav * initial_capital_cny * fut_pnl_ret
        total_cost_cny += prev_h_nav * initial_capital_cny * day_cost_ret
        port_rets_hist.append(p_ret)
        hedged_rets_hist.append(h_ret)
        spot_rets_hist.append(spot_ret)
        if cur_bar is not None:
            prev_bar = cur_bar

    h_sharpe, h_mdd = _compute_sharpe_and_mdd(hedged_rets_hist, hedged_navs)
    return FuturesHedgeResult(
        product=cfg.product,
        dates=dates,
        unhedged_nav_series=tuple(zip(dates, unhedged_vals, strict=True)),
        hedged_nav_series=tuple(zip(dates, hedged_navs, strict=True)),
        hedge_ratios=tuple(zip(dates, hedge_ratios, strict=True)),
        total_futures_pnl_cny=total_fut_pnl_cny,
        total_roll_and_fee_cost_cny=total_cost_cny,
        realized_unhedged_beta=_estimate_ols_beta(
            port_rets_hist, spot_rets_hist, default_beta=0.0
        ),
        realized_hedged_beta=_estimate_ols_beta(
            hedged_rets_hist, spot_rets_hist, default_beta=0.0
        ),
        hedged_total_return=hedged_navs[-1] / max(hedged_navs[0], _ZERO_TOL) - 1.0,
        hedged_sharpe=h_sharpe,
        hedged_max_drawdown=h_mdd,
        roll_count=roll_count,
    )
