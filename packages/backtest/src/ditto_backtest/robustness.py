"""
Pure deterministic backtest robustness stress 3-pack (Stage N4C).

Provides zero-I/O quantitative robustness evaluators:
1. Circular Block Bootstrap Monte Carlo (default 10 trading days, 1,000 samples)
   preserving autocorrelation and volatility clustering for drawdown & terminal NAV CIs.
2. Cost Multiplier Sensitivity (default [1.0, 1.5, 2.0, 3.0] slippage & impact)
   with exact linear-interpolated breakeven cost multiple.
3. Rebalance-Timing Luck Matrix (5 weekday/offset slots Mon-Fri) quantifying
   rebalance-day dispersion across Sharpe, annual return, and max drawdown.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from typing import Final, Literal

import numpy as np
import numpy.typing as npt

from ditto_backtest._constants import TRADING_DAYS_PER_YEAR
from ditto_backtest.vectorized.engine import (
    VectorizedBacktestEngine,
    select_rebalance_mask,
)
from ditto_backtest.vectorized.models import (
    FloatArray2D,
    VectorizedBacktestConfig,
    VectorizedMarketPanel,
)

__all__ = [
    "DEFAULT_BLOCK_SIZE",
    "DEFAULT_BOOTSTRAP_SAMPLES",
    "DEFAULT_BOOTSTRAP_SEED",
    "DEFAULT_COST_MULTIPLIERS",
    "WEEKDAY_LABELS",
    "BlockBootstrapResult",
    "BootstrapQuantiles",
    "BreakevenStatus",
    "CostSensitivityPoint",
    "CostSensitivityResult",
    "RebalanceTimingSensitivityResult",
    "RebalanceTimingSlotResult",
    "RobustnessGrade",
    "interpolate_breakeven_multiplier",
    "run_block_bootstrap",
    "run_cost_sensitivity",
    "run_rebalance_timing_sensitivity",
]

DEFAULT_BLOCK_SIZE: Final[int] = 10
DEFAULT_BOOTSTRAP_SAMPLES: Final[int] = 1000
DEFAULT_BOOTSTRAP_SEED: Final[int] = 42
DEFAULT_COST_MULTIPLIERS: Final[tuple[float, ...]] = (1.0, 1.5, 2.0, 3.0)
WEEKDAY_LABELS: Final[tuple[str, ...]] = ("周一", "周二", "周三", "周四", "周五")

_ZERO_TOL: Final[float] = 1e-12
_NAV_PREVIEW_LEN: Final[int] = 60
_ROBUST_SHARPE_STD_MAX: Final[float] = 0.15
_ROBUST_SHARPE_RANGE_MAX: Final[float] = 0.40
_MODERATE_SHARPE_STD_MAX: Final[float] = 0.35
_MODERATE_SHARPE_RANGE_MAX: Final[float] = 0.80
_MIN_RETURNS: Final[int] = 2
_MIN_AUTOCORR_LEN: Final[int] = 3
_MIN_EXTRAP_POINTS: Final[int] = 2
_MAX_WEEKDAY_SLOT: Final[int] = 4

type BreakevenStatus = Literal[
    "interpolated", "extrapolated", "already_negative", "insensitive"
]
type RobustnessGrade = Literal["robust", "moderate", "luck_sensitive"]


@dataclass(frozen=True, slots=True)
class BootstrapQuantiles:
    """Monotonic quantile summary across Monte Carlo bootstrap realizations."""

    p01: float
    p05: float
    p50: float
    p95: float
    p99: float
    mean: float
    std: float


@dataclass(frozen=True, slots=True)
class BlockBootstrapResult:
    """Deterministic Block Bootstrap Monte Carlo stress output."""

    seed: int
    block_size: int
    effective_block_size: int
    n_samples: int
    n_observations: int
    initial_nav: float
    observed_max_drawdown_pct: float
    observed_terminal_return_pct: float
    observed_terminal_nav: float
    observed_sharpe: float
    observed_lag1_autocorr: float
    bootstrap_mean_lag1_autocorr: float
    prob_loss: float
    max_drawdown_pct: BootstrapQuantiles
    terminal_return_pct: BootstrapQuantiles
    terminal_nav: BootstrapQuantiles
    sharpe: BootstrapQuantiles


@dataclass(frozen=True, slots=True)
class CostSensitivityPoint:
    """Performance metrics at one slippage & market-impact cost multiplier."""

    multiplier: float
    base_slippage_bps: float
    impact_y: float
    total_return_pct: float
    annual_return_pct: float
    sharpe: float
    max_drawdown_pct: float
    calmar: float
    total_turnover: float
    total_fees: float
    total_slippage: float
    cost_drag_pct: float
    nav_preview: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class CostSensitivityResult:
    """Transaction cost multiplier decay curve with breakeven cost multiple."""

    points: tuple[CostSensitivityPoint, ...]
    breakeven_cost_multiple: float | None
    breakeven_status: BreakevenStatus
    baseline_sharpe: float
    worst_sharpe: float


@dataclass(frozen=True, slots=True)
class RebalanceTimingSlotResult:
    """Single weekday/offset slot performance in Rebalance-Timing Luck Matrix."""

    slot_index: int
    weekday_label: str
    annual_return_pct: float
    total_return_pct: float
    sharpe: float
    max_drawdown_pct: float
    calmar: float
    total_turnover: float
    rebalance_count: int
    nav_preview: tuple[float, ...]


@dataclass(frozen=True, slots=True)
class RebalanceTimingSensitivityResult:
    """5-slot weekday rebalance luck dispersion matrix and robustness verdict."""

    slots: tuple[RebalanceTimingSlotResult, ...]
    sharpe_mean: float
    sharpe_std: float
    sharpe_min: float
    sharpe_max: float
    sharpe_range: float
    annual_return_mean_pct: float
    annual_return_std_pct: float
    annual_return_range_pct: float
    max_drawdown_worst_pct: float
    best_slot_index: int
    worst_slot_index: int
    robustness_grade: RobustnessGrade
    assessment_note: str


def _downsample_nav(
    nav: Sequence[float], max_points: int = _NAV_PREVIEW_LEN
) -> tuple[float, ...]:
    n = len(nav)
    if n <= max_points:
        return tuple(round(float(v), 4) for v in nav)
    idx = np.linspace(0, n - 1, num=max_points, dtype=np.int64)
    return tuple(round(float(nav[int(i)]), 4) for i in idx)


def _quantiles_from_array(values: npt.NDArray[np.float64]) -> BootstrapQuantiles:
    qs = np.quantile(values, [0.01, 0.05, 0.50, 0.95, 0.99])
    return BootstrapQuantiles(
        p01=float(qs[0]),
        p05=float(qs[1]),
        p50=float(qs[2]),
        p95=float(qs[3]),
        p99=float(qs[4]),
        mean=float(np.mean(values)),
        std=float(np.std(values, ddof=1)) if values.size > 1 else 0.0,
    )


def _lag1_autocorr_1d(arr: npt.NDArray[np.float64]) -> float:
    if arr.size < _MIN_AUTOCORR_LEN:
        return 0.0
    x = arr[:-1] - float(np.mean(arr[:-1]))
    y = arr[1:] - float(np.mean(arr[1:]))
    denom = math.sqrt(float(np.dot(x, x)) * float(np.dot(y, y)))
    if denom <= _ZERO_TOL:
        return 0.0
    return float(np.dot(x, y) / denom)


def _lag1_autocorr_rows(mat: npt.NDArray[np.float64]) -> float:
    if mat.shape[1] < _MIN_AUTOCORR_LEN:
        return 0.0
    x = mat[:, :-1]
    y = mat[:, 1:]
    xc = x - np.mean(x, axis=1, keepdims=True)
    yc = y - np.mean(y, axis=1, keepdims=True)
    num = np.sum(xc * yc, axis=1)
    den = np.sqrt(np.sum(xc * xc, axis=1) * np.sum(yc * yc, axis=1))
    valid = den > _ZERO_TOL
    if not np.any(valid):
        return 0.0
    return float(np.mean(num[valid] / den[valid]))


def run_block_bootstrap(
    daily_returns: Sequence[float],
    *,
    block_size: int = DEFAULT_BLOCK_SIZE,
    n_samples: int = DEFAULT_BOOTSTRAP_SAMPLES,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
    initial_nav: float = 1.0,
) -> BlockBootstrapResult:
    """Run deterministic circular Block Bootstrap Monte Carlo over daily returns."""
    if block_size < 1:
        raise ValueError("block_size must be >= 1")
    if n_samples < 1:
        raise ValueError("n_samples must be >= 1")
    if not math.isfinite(initial_nav) or initial_nav <= 0.0:
        raise ValueError("initial_nav must be finite and positive")

    cleaned = [
        float(r)
        for r in daily_returns
        if not isinstance(r, bool) and math.isfinite(float(r))
    ]
    n_obs = len(cleaned)
    if n_obs < _MIN_RETURNS:
        raise ValueError("daily_returns must contain at least 2 finite observations")

    rets = np.asarray(cleaned, dtype=np.float64)
    eff_block = min(int(block_size), n_obs)
    n_blocks = math.ceil(n_obs / float(eff_block))

    # Observed metrics on the original return path
    obs_factors = np.maximum(1.0 + rets, 1e-9)
    obs_nav = initial_nav * np.cumprod(obs_factors)
    obs_peak = np.maximum.accumulate(np.concatenate(([initial_nav], obs_nav)))[1:]
    obs_dd_pct = float(
        np.max((obs_peak - obs_nav) / np.maximum(obs_peak, _ZERO_TOL)) * 100.0
    )
    obs_term_nav = float(obs_nav[-1])
    obs_term_ret_pct = float((obs_term_nav / initial_nav - 1.0) * 100.0)
    obs_std = float(np.std(rets, ddof=1))
    obs_sharpe = (
        float(math.sqrt(TRADING_DAYS_PER_YEAR) * float(np.mean(rets)) / obs_std)
        if obs_std > _ZERO_TOL
        else 0.0
    )
    obs_ac1 = _lag1_autocorr_1d(rets)

    # Vectorized Circular Block Bootstrap preserving serial dependence
    rng = np.random.default_rng(int(seed))
    starts = rng.integers(0, n_obs, size=(int(n_samples), n_blocks), dtype=np.int64)
    offsets = np.arange(eff_block, dtype=np.int64)
    indices = (starts[:, :, None] + offsets[None, None, :]) % n_obs
    sampled_idx = indices.reshape(int(n_samples), n_blocks * eff_block)[:, :n_obs]
    sampled_rets = rets[sampled_idx]

    factors = np.maximum(1.0 + sampled_rets, 1e-9)
    nav_paths = initial_nav * np.cumprod(factors, axis=1)
    init_col = np.full((int(n_samples), 1), initial_nav, dtype=np.float64)
    peaks = np.maximum.accumulate(
        np.concatenate((init_col, nav_paths), axis=1), axis=1
    )[:, 1:]
    dd_paths_pct = (
        np.max((peaks - nav_paths) / np.maximum(peaks, _ZERO_TOL), axis=1) * 100.0
    )

    term_navs = nav_paths[:, -1]
    term_rets_pct = (term_navs / initial_nav - 1.0) * 100.0
    row_means = np.mean(sampled_rets, axis=1)
    row_stds = np.std(sampled_rets, axis=1, ddof=1)
    sharpes = np.where(
        row_stds > _ZERO_TOL,
        math.sqrt(TRADING_DAYS_PER_YEAR)
        * row_means
        / np.where(row_stds > _ZERO_TOL, row_stds, 1.0),
        0.0,
    )
    prob_loss = float(np.mean(term_rets_pct < 0.0))
    boot_ac1 = _lag1_autocorr_rows(sampled_rets)

    return BlockBootstrapResult(
        seed=int(seed),
        block_size=int(block_size),
        effective_block_size=eff_block,
        n_samples=int(n_samples),
        n_observations=n_obs,
        initial_nav=float(initial_nav),
        observed_max_drawdown_pct=round(obs_dd_pct, 4),
        observed_terminal_return_pct=round(obs_term_ret_pct, 4),
        observed_terminal_nav=round(obs_term_nav, 6),
        observed_sharpe=round(obs_sharpe, 4),
        observed_lag1_autocorr=round(obs_ac1, 4),
        bootstrap_mean_lag1_autocorr=round(boot_ac1, 4),
        prob_loss=round(prob_loss, 4),
        max_drawdown_pct=_quantiles_from_array(dd_paths_pct),
        terminal_return_pct=_quantiles_from_array(term_rets_pct),
        terminal_nav=_quantiles_from_array(term_navs),
        sharpe=_quantiles_from_array(sharpes),
    )


def interpolate_breakeven_multiplier(
    pairs: Sequence[tuple[float, float]],
) -> tuple[float | None, BreakevenStatus]:
    """Compute exact linearly interpolated cost multiple where return crosses zero."""
    if not pairs:
        return None, "insensitive"
    ordered = sorted(pairs, key=lambda p: p[0])
    _m0, r0 = ordered[0]
    if r0 <= 0.0:
        return None, "already_negative"

    for (m_lo, r_lo), (m_hi, r_hi) in pairwise(ordered):
        if r_lo >= 0.0 >= r_hi:
            denom = r_hi - r_lo
            if abs(denom) <= _ZERO_TOL:
                return round(float(m_lo), 4), "interpolated"
            crossing = m_lo + (0.0 - r_lo) / denom * (m_hi - m_lo)
            return round(float(crossing), 4), "interpolated"

    # Still positive across all tested multipliers: extrapolate decaying tail
    if len(ordered) >= _MIN_EXTRAP_POINTS:
        m_prev, r_prev = ordered[-2]
        m_last, r_last = ordered[-1]
        slope = (
            (r_last - r_prev) / (m_last - m_prev)
            if abs(m_last - m_prev) > _ZERO_TOL
            else 0.0
        )
        if slope >= -_ZERO_TOL:
            # Try overall slope from first to last
            m_first, r_first = ordered[0]
            slope = (
                (r_last - r_first) / (m_last - m_first)
                if abs(m_last - m_first) > _ZERO_TOL
                else 0.0
            )
        if slope < -_ZERO_TOL:
            extrap = m_last + (0.0 - r_last) / slope
            if math.isfinite(extrap) and extrap > m_last:
                return round(float(extrap), 4), "extrapolated"

    return None, "insensitive"


def run_cost_sensitivity(
    panel: VectorizedMarketPanel,
    *,
    signals: FloatArray2D,
    base_config: VectorizedBacktestConfig,
    multipliers: Sequence[float] = DEFAULT_COST_MULTIPLIERS,
) -> CostSensitivityResult:
    """Evaluate strategy return/Sharpe/drawdown across slippage & impact multipliers."""
    if not multipliers:
        raise ValueError("multipliers must be non-empty")
    clean_mults: list[float] = []
    for raw_m in multipliers:
        m = float(raw_m)
        if not math.isfinite(m) or m < 0.0:
            raise ValueError(f"cost multiplier must be finite and >= 0: {raw_m}")
        clean_mults.append(m)
    ordered_mults = sorted(dict.fromkeys(clean_mults))

    engine = VectorizedBacktestEngine()
    points: list[CostSensitivityPoint] = []
    for mult in ordered_mults:
        scaled_slip = base_config.base_slippage_bps * mult
        scaled_impact = base_config.impact_y * mult
        cfg = replace(
            base_config,
            base_slippage_bps=scaled_slip,
            impact_y=scaled_impact,
        )
        res = engine.run(panel, signals=signals, config=cfg)
        points.append(
            CostSensitivityPoint(
                multiplier=mult,
                base_slippage_bps=round(scaled_slip, 4),
                impact_y=round(scaled_impact, 4),
                total_return_pct=round(res.total_return * 100.0, 4),
                annual_return_pct=round(res.annual_return * 100.0, 4),
                sharpe=round(res.sharpe, 4),
                max_drawdown_pct=round(res.max_drawdown * 100.0, 4),
                calmar=round(res.calmar, 4),
                total_turnover=round(res.total_turnover, 4),
                total_fees=round(res.total_fees, 2),
                total_slippage=round(res.total_slippage, 2),
                cost_drag_pct=round(res.cost_drag_pct, 4),
                nav_preview=_downsample_nav(res.nav),
            )
        )

    be_val, be_status = interpolate_breakeven_multiplier(
        [(p.multiplier, p.annual_return_pct) for p in points]
    )
    baseline_sharpe = points[0].sharpe
    worst_sharpe = min(p.sharpe for p in points)
    return CostSensitivityResult(
        points=tuple(points),
        breakeven_cost_multiple=be_val,
        breakeven_status=be_status,
        baseline_sharpe=baseline_sharpe,
        worst_sharpe=worst_sharpe,
    )


def _assess_timing_robustness(
    *,
    sharpe_std: float,
    sharpe_range: float,
) -> tuple[RobustnessGrade, str]:
    if (
        sharpe_std <= _ROBUST_SHARPE_STD_MAX
        and sharpe_range <= _ROBUST_SHARPE_RANGE_MAX
    ):
        return (
            "robust",
            f"5个调仓槽位夏普极差 {sharpe_range:.2f} / "
            f"标准差 {sharpe_std:.2f}, 策略对调仓日选择稳健。",
        )
    if (
        sharpe_std <= _MODERATE_SHARPE_STD_MAX
        and sharpe_range <= _MODERATE_SHARPE_RANGE_MAX
    ):
        return (
            "moderate",
            f"5个调仓槽位存在温和离散 (夏普极差 {sharpe_range:.2f} / "
            f"标准差 {sharpe_std:.2f}), 建议关注换手与滑点。",
        )
    return (
        "luck_sensitive",
        f"调仓日运气偏差显著 (夏普极差 {sharpe_range:.2f} / "
        f"标准差 {sharpe_std:.2f}), 警惕单一调仓日过拟合。",
    )


def run_rebalance_timing_sensitivity(
    panel: VectorizedMarketPanel,
    *,
    signals: FloatArray2D,
    base_config: VectorizedBacktestConfig,
    slots: Sequence[int] = (0, 1, 2, 3, 4),
) -> RebalanceTimingSensitivityResult:
    """Evaluate strategy across 5 weekday/offset rebalance slots (Mon-Fri)."""
    if not slots:
        raise ValueError("slots must be non-empty")
    clean_slots = tuple(int(s) for s in slots)
    if any(s < 0 or s > _MAX_WEEKDAY_SLOT for s in clean_slots):
        raise ValueError("rebalance timing slots must be in 0..4 (Mon..Fri)")

    engine = VectorizedBacktestEngine()
    slot_results: list[RebalanceTimingSlotResult] = []
    for s in clean_slots:
        cfg = replace(base_config, rebalance_weekday_offset=s)
        rebal_mask = select_rebalance_mask(
            panel.dates,
            cfg.rebalance_freq,
            cfg.rebalance_interval_days,
            weekday_offset=s,
        )
        res = engine.run(panel, signals=signals, config=cfg)
        slot_results.append(
            RebalanceTimingSlotResult(
                slot_index=s,
                weekday_label=WEEKDAY_LABELS[s],
                annual_return_pct=round(res.annual_return * 100.0, 4),
                total_return_pct=round(res.total_return * 100.0, 4),
                sharpe=round(res.sharpe, 4),
                max_drawdown_pct=round(res.max_drawdown * 100.0, 4),
                calmar=round(res.calmar, 4),
                total_turnover=round(res.total_turnover, 4),
                rebalance_count=int(np.count_nonzero(rebal_mask)),
                nav_preview=_downsample_nav(res.nav),
            )
        )

    sharpes = np.asarray([r.sharpe for r in slot_results], dtype=np.float64)
    ann_rets = np.asarray([r.annual_return_pct for r in slot_results], dtype=np.float64)
    sharpe_mean = float(np.mean(sharpes))
    sharpe_std = float(np.std(sharpes, ddof=1)) if sharpes.size > 1 else 0.0
    sharpe_min = float(np.min(sharpes))
    sharpe_max = float(np.max(sharpes))
    sharpe_range = sharpe_max - sharpe_min

    ann_mean = float(np.mean(ann_rets))
    ann_std = float(np.std(ann_rets, ddof=1)) if ann_rets.size > 1 else 0.0
    ann_range = float(np.max(ann_rets) - np.min(ann_rets))
    worst_dd = min(r.max_drawdown_pct for r in slot_results)

    best_slot = max(slot_results, key=lambda r: (r.sharpe, r.annual_return_pct))
    worst_slot = min(slot_results, key=lambda r: (r.sharpe, r.annual_return_pct))
    grade, note = _assess_timing_robustness(
        sharpe_std=sharpe_std,
        sharpe_range=sharpe_range,
    )
    return RebalanceTimingSensitivityResult(
        slots=tuple(slot_results),
        sharpe_mean=round(sharpe_mean, 4),
        sharpe_std=round(sharpe_std, 4),
        sharpe_min=round(sharpe_min, 4),
        sharpe_max=round(sharpe_max, 4),
        sharpe_range=round(sharpe_range, 4),
        annual_return_mean_pct=round(ann_mean, 4),
        annual_return_std_pct=round(ann_std, 4),
        annual_return_range_pct=round(ann_range, 4),
        max_drawdown_worst_pct=round(worst_dd, 4),
        best_slot_index=best_slot.slot_index,
        worst_slot_index=worst_slot.slot_index,
        robustness_grade=grade,
        assessment_note=note,
    )
