"""Extended tearsheet analytics: drawdowns, monthly, rolling, capacity, regimes."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

import numpy as np
import numpy.typing as npt

from ditto_backtest._constants import TRADING_DAYS_PER_YEAR
from ditto_backtest.vectorized.engine import VectorizedBacktestEngine
from ditto_backtest.vectorized.models import (
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)

__all__ = [
    "DEFAULT_CAPACITY_LEVELS",
    "CapacityCurvePoint",
    "DrawdownAnatomyEntry",
    "MonthlyReturnRow",
    "RegimePerformanceRow",
    "RollingMetricPoint",
    "TearsheetAnalytics",
    "build_tearsheet_analytics",
    "compute_capacity_curve",
    "compute_monthly_return_matrix",
    "compute_regime_performance",
    "compute_rolling_metrics",
    "compute_top_drawdowns",
]

DEFAULT_CAPACITY_LEVELS: tuple[float, ...] = (500_000.0, 5_000_000.0, 20_000_000.0)
_ZERO_TOL = 1e-12
_MIN_SERIES_LEN = 2
_SHORT_ROLL = 60
_LONG_ROLL = 120
_REGIME_WINDOW = 20
_BULL_CUTOFF = 0.05
_BEAR_CUTOFF = -0.05


@dataclass(frozen=True, slots=True)
class DrawdownAnatomyEntry:
    """Single top drawdown episode with peak, trough, recovery, and worst drag."""

    rank: int
    peak_date: str
    trough_date: str
    recovery_date: str | None
    depth_pct: float
    underwater_days: int
    top_drag_instrument: str | None = None


@dataclass(frozen=True, slots=True)
class MonthlyReturnRow:
    """Calendar year row of monthly returns (%) plus compounded YTD (%)."""

    year: int
    months: dict[int, float | None]
    ytd_pct: float


@dataclass(frozen=True, slots=True)
class RollingMetricPoint:
    """Rolling 60d/120d Sharpe and optional 60d Beta / annualized excess (%)."""

    trade_date: str
    rolling_sharpe_60d: float | None
    rolling_sharpe_120d: float | None
    rolling_beta_60d: float | None
    rolling_excess_60d_pct: float | None


@dataclass(frozen=True, slots=True)
class CapacityCurvePoint:
    """Performance and impact degradation at one capital tier."""

    capital_cny: float
    annual_return_pct: float
    sharpe: float
    max_drawdown_pct: float
    cost_drag_pct: float
    adv_capped_orders: int


@dataclass(frozen=True, slots=True)
class RegimePerformanceRow:
    """Strategy performance segmented by market or macro regime."""

    regime: str
    days: int
    annual_return_pct: float
    annual_volatility_pct: float
    sharpe: float
    max_drawdown_pct: float
    win_rate_pct: float


@dataclass(frozen=True, slots=True)
class TearsheetAnalytics:
    """Aggregated extended tearsheet analytics attached to backtest detail views."""

    top_drawdowns: tuple[DrawdownAnatomyEntry, ...]
    monthly_returns: tuple[MonthlyReturnRow, ...]
    rolling_metrics: tuple[RollingMetricPoint, ...]
    regime_performance: tuple[RegimePerformanceRow, ...]
    capacity_curve: tuple[CapacityCurvePoint, ...] = ()


def compute_top_drawdowns(
    nav_series: Sequence[tuple[str, float]],
    *,
    top_n: int = 5,
    drag_by_period: Mapping[tuple[str, str], str] | None = None,
) -> tuple[DrawdownAnatomyEntry, ...]:
    """Identify Top-N non-overlapping peak-to-trough drawdown episodes."""
    if len(nav_series) < _MIN_SERIES_LEN or top_n <= 0:
        return ()

    episodes: list[tuple[float, str, str, str | None, int]] = []
    peak_val = nav_series[0][1]
    peak_date = nav_series[0][0]
    trough_val = peak_val
    trough_date = peak_date
    in_dd = False
    underwater = 0

    for dt, nav in nav_series[1:]:
        if nav >= peak_val:
            if in_dd and peak_val > _ZERO_TOL:
                depth = (trough_val - peak_val) / peak_val * 100.0
                episodes.append((depth, peak_date, trough_date, dt, underwater))
            peak_val = nav
            peak_date = dt
            trough_val = nav
            trough_date = dt
            in_dd = False
            underwater = 0
        else:
            in_dd = True
            underwater += 1
            if nav < trough_val:
                trough_val = nav
                trough_date = dt

    if in_dd and peak_val > _ZERO_TOL:
        depth = (trough_val - peak_val) / peak_val * 100.0
        episodes.append((depth, peak_date, trough_date, None, underwater))

    episodes.sort(key=lambda item: item[0])
    drag_map = drag_by_period or {}
    return tuple(
        DrawdownAnatomyEntry(
            rank=idx + 1,
            peak_date=pk,
            trough_date=tr,
            recovery_date=rec,
            depth_pct=depth,
            underwater_days=uw,
            top_drag_instrument=drag_map.get((pk, tr)),
        )
        for idx, (depth, pk, tr, rec, uw) in enumerate(episodes[:top_n])
    )


def compute_monthly_return_matrix(
    nav_series: Sequence[tuple[str, float]],
    *,
    initial_cash: float | None = None,
) -> tuple[MonthlyReturnRow, ...]:
    """Build calendar year x month compounded return (%) matrix with YTD."""
    if not nav_series:
        return ()

    by_ym: dict[tuple[int, int], tuple[float, float]] = {}
    prev_nav = (
        initial_cash
        if initial_cash is not None and initial_cash > _ZERO_TOL
        else nav_series[0][1]
    )
    for dt, nav in nav_series:
        year = int(dt[:4])
        month = int(dt[5:7])
        key = (year, month)
        if key not in by_ym:
            by_ym[key] = (prev_nav, nav)
        else:
            by_ym[key] = (by_ym[key][0], nav)
        prev_nav = nav

    years = sorted({y for y, _ in by_ym})
    rows: list[MonthlyReturnRow] = []
    for year in years:
        months: dict[int, float | None] = {}
        ytd_factor = 1.0
        for m in range(1, 13):
            bounds = by_ym.get((year, m))
            if bounds is None or bounds[0] <= _ZERO_TOL:
                months[m] = None
            else:
                ret = bounds[1] / bounds[0] - 1.0
                months[m] = ret * 100.0
                ytd_factor *= 1.0 + ret
        rows.append(
            MonthlyReturnRow(
                year=year,
                months=months,
                ytd_pct=(ytd_factor - 1.0) * 100.0,
            )
        )
    return tuple(rows)


def _window_sharpe(arr: npt.NDArray[np.float64]) -> float | None:
    if arr.size < _MIN_SERIES_LEN:
        return None
    std = float(np.std(arr, ddof=1))
    if std <= _ZERO_TOL:
        return 0.0
    return float(math.sqrt(TRADING_DAYS_PER_YEAR) * float(np.mean(arr)) / std)


def compute_rolling_metrics(
    nav_series: Sequence[tuple[str, float]],
    benchmark_series: Sequence[tuple[str, float]] | None = None,
) -> tuple[RollingMetricPoint, ...]:
    """Compute rolling 60d/120d Sharpe and optional 60d Beta & excess return (%)."""
    n = len(nav_series)
    if n < _MIN_SERIES_LEN:
        return ()

    dates = [dt for dt, _ in nav_series]
    navs = np.array([val for _, val in nav_series], dtype=np.float64)
    rets = np.where(navs[:-1] > _ZERO_TOL, navs[1:] / navs[:-1] - 1.0, 0.0)

    bench_map = dict(benchmark_series) if benchmark_series else {}
    bench_rets: npt.NDArray[np.float64] | None = None
    if bench_map and all(dt in bench_map for dt in dates):
        b_navs = np.array([bench_map[dt] for dt in dates], dtype=np.float64)
        bench_rets = np.where(
            b_navs[:-1] > _ZERO_TOL, b_navs[1:] / b_navs[:-1] - 1.0, 0.0
        )

    points: list[RollingMetricPoint] = []
    for idx in range(rets.size):
        dt = dates[idx + 1]
        s60 = (
            _window_sharpe(rets[idx - _SHORT_ROLL + 1 : idx + 1])
            if idx + 1 >= _SHORT_ROLL
            else None
        )
        s120 = (
            _window_sharpe(rets[idx - _LONG_ROLL + 1 : idx + 1])
            if idx + 1 >= _LONG_ROLL
            else None
        )
        beta60: float | None = None
        ex60: float | None = None
        if bench_rets is not None and idx + 1 >= _SHORT_ROLL:
            p_win = rets[idx - _SHORT_ROLL + 1 : idx + 1]
            b_win = bench_rets[idx - _SHORT_ROLL + 1 : idx + 1]
            var_b = float(np.var(b_win, ddof=1))
            if var_b > _ZERO_TOL:
                cov = float(np.cov(p_win, b_win, ddof=1)[0, 1])
                beta60 = cov / var_b
            else:
                beta60 = 0.0
            p_cum = float(np.prod(1.0 + p_win) - 1.0)
            b_cum = float(np.prod(1.0 + b_win) - 1.0)
            ex60 = (p_cum - b_cum) * 100.0
        points.append(
            RollingMetricPoint(
                trade_date=dt,
                rolling_sharpe_60d=s60,
                rolling_sharpe_120d=s120,
                rolling_beta_60d=beta60,
                rolling_excess_60d_pct=ex60,
            )
        )
    return tuple(points)


def compute_capacity_curve(
    panel: VectorizedMarketPanel,
    *,
    signals: npt.NDArray[np.float64] | None = None,
    target_weights: npt.NDArray[np.float64] | None = None,
    base_config: VectorizedBacktestConfig | None = None,
    capital_levels: Sequence[float] = DEFAULT_CAPACITY_LEVELS,
) -> tuple[CapacityCurvePoint, ...]:
    """Evaluate strategy capacity across capital tiers (500k / 5M / 20M CNY)."""
    cfg = base_config if base_config is not None else VectorizedBacktestConfig()
    engine = VectorizedBacktestEngine()
    points: list[CapacityCurvePoint] = []
    for cap in capital_levels:
        tier_cfg = replace(cfg, initial_cash=float(cap))
        res = engine.run(
            panel,
            signals=signals,
            target_weights=target_weights,
            config=tier_cfg,
        )
        points.append(
            CapacityCurvePoint(
                capital_cny=float(cap),
                annual_return_pct=res.annual_return * 100.0,
                sharpe=res.sharpe,
                max_drawdown_pct=res.max_drawdown * 100.0,
                cost_drag_pct=res.cost_drag_pct,
                adv_capped_orders=res.adv_capped_orders,
            )
        )
    return tuple(points)


def compute_regime_performance(
    nav_series: Sequence[tuple[str, float]],
    *,
    benchmark_series: Sequence[tuple[str, float]] = (),
    regime_by_date: Mapping[str, str] | None = None,
) -> tuple[RegimePerformanceRow, ...]:
    """Segment performance by macro/market regime (bull/sideways/bear default)."""
    if len(nav_series) < _MIN_SERIES_LEN:
        return ()

    dates = [dt for dt, _ in nav_series]
    navs = np.array([val for _, val in nav_series], dtype=np.float64)
    rets = np.where(navs[:-1] > _ZERO_TOL, navs[1:] / navs[:-1] - 1.0, 0.0)
    ret_dates = dates[1:]

    labels: list[str] = []
    if regime_by_date is not None:
        labels = [regime_by_date.get(dt, "unknown") for dt in ret_dates]
    else:
        ref_navs = navs
        use_benchmark = bool(benchmark_series) and len(benchmark_series) == len(
            nav_series
        )
        if use_benchmark:
            ref_navs = np.array([val for _, val in benchmark_series], dtype=np.float64)
        ref_rets = np.where(
            ref_navs[:-1] > _ZERO_TOL, ref_navs[1:] / ref_navs[:-1] - 1.0, 0.0
        )
        for i in range(ref_rets.size):
            # When classifying without an external benchmark, lag by 1 session
            # ([i - window, i)) so day i's own strategy return never labels day i.
            end_excl = i + 1 if use_benchmark else i
            start = max(0, end_excl - _REGIME_WINDOW)
            window = ref_rets[start:end_excl]
            cum = float(np.prod(1.0 + window) - 1.0) if window.size > 0 else 0.0
            if cum >= _BULL_CUTOFF:
                labels.append("bull")
            elif cum <= _BEAR_CUTOFF:
                labels.append("bear")
            else:
                labels.append("sideways")

    seen_order = list(dict.fromkeys(labels))
    rows: list[RegimePerformanceRow] = []
    for regime in seen_order:
        r_vals = np.array(
            [rets[i] for i, lbl in enumerate(labels) if lbl == regime],
            dtype=np.float64,
        )
        days = int(r_vals.size)
        if days == 0:
            continue
        mean_r = float(np.mean(r_vals))
        std_r = float(np.std(r_vals, ddof=1)) if days > 1 else 0.0
        ann_ret = mean_r * TRADING_DAYS_PER_YEAR * 100.0
        ann_vol = std_r * math.sqrt(TRADING_DAYS_PER_YEAR) * 100.0
        sharpe = (
            float(math.sqrt(TRADING_DAYS_PER_YEAR) * mean_r / std_r)
            if std_r > _ZERO_TOL
            else 0.0
        )
        cum = np.cumprod(1.0 + r_vals)
        peak = np.maximum.accumulate(np.maximum(cum, 1.0))
        max_dd = float(np.min((cum - peak) / peak)) * 100.0
        win_rate = float(np.mean(r_vals > 0.0)) * 100.0
        rows.append(
            RegimePerformanceRow(
                regime=regime,
                days=days,
                annual_return_pct=ann_ret,
                annual_volatility_pct=ann_vol,
                sharpe=sharpe,
                max_drawdown_pct=max_dd,
                win_rate_pct=win_rate,
            )
        )
    return tuple(rows)


def build_tearsheet_analytics(
    nav_series: Sequence[tuple[str, float]],
    *,
    benchmark_series: Sequence[tuple[str, float]] = (),
    regime_by_date: Mapping[str, str] | None = None,
    top_n_drawdowns: int = 5,
    initial_cash: float | None = None,
) -> TearsheetAnalytics:
    """Build complete TearsheetAnalytics from NAV and optional benchmark/regimes."""
    return TearsheetAnalytics(
        top_drawdowns=compute_top_drawdowns(nav_series, top_n=top_n_drawdowns),
        monthly_returns=compute_monthly_return_matrix(
            nav_series,
            initial_cash=initial_cash,
        ),
        rolling_metrics=compute_rolling_metrics(nav_series, benchmark_series),
        regime_performance=compute_regime_performance(
            nav_series,
            benchmark_series=benchmark_series,
            regime_by_date=regime_by_date,
        ),
    )
