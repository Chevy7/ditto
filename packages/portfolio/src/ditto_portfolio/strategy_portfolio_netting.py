"""Pure zero-I/O multi-strategy weighting, analytics & cross-strategy netting engine."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

import numpy as np
import numpy.typing as npt

__all__ = [
    "CombinedPerformanceMetrics",
    "MemberSymbolContribution",
    "NettedSymbolDetail",
    "PortfolioAnalyticsResult",
    "RollingCorrelationPoint",
    "StrategyPortfolioNettingResult",
    "StrategyWeightingMode",
    "compute_portfolio_analytics",
    "compute_strategy_member_weights",
    "net_strategy_targets",
]

type StrategyWeightingMode = Literal["fixed", "inverse_vol", "risk_parity"]

_ZERO_TOL: Final[float] = 1e-12
_CONVERGENCE_TOL: Final[float] = 1e-10
_VOL_FLOOR: Final[float] = 1e-6
_FALLBACK_DAILY_VOL: Final[float] = 0.01
_MIN_STD_SAMPLES: Final[int] = 2
_MIN_COV_OBS: Final[int] = 5
_RISK_PARITY_ITERS: Final[int] = 60
_DEFAULT_ANNUAL_DAYS: Final[int] = 244


@dataclass(frozen=True, slots=True)
class RollingCorrelationPoint:
    """Strictly causal rolling pairwise correlation observation."""

    trade_date: str
    strategy_a: str
    strategy_b: str
    correlation: float


@dataclass(frozen=True, slots=True)
class CombinedPerformanceMetrics:
    """Synthetic combined portfolio performance & diversification metrics."""

    total_return: float
    annual_return: float
    annual_volatility: float
    sharpe: float
    max_drawdown: float
    calmar: float
    diversification_ratio: float
    nav_series: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class PortfolioAnalyticsResult:
    """Complete multi-strategy weighting, correlation matrix & combined analytics."""

    strategy_ids: tuple[str, ...]
    member_weights: dict[str, float]
    correlation_matrix: tuple[tuple[float, ...], ...]
    rolling_correlations: tuple[RollingCorrelationPoint, ...]
    combined: CombinedPerformanceMetrics
    dates: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MemberSymbolContribution:
    """One member strategy's contribution to a symbol's net target & delta."""

    strategy_id: str
    strategy_weight: float
    strategy_current_weight: float
    strategy_target_weight: float
    weighted_current_weight: float
    weighted_target_weight: float
    weighted_delta_weight: float


@dataclass(frozen=True, slots=True)
class NettedSymbolDetail:
    """Per-instrument cross-strategy netting breakdown and offset savings."""

    instrument_id: int
    current_net_weight: float
    target_net_weight: float
    net_delta_weight: float
    gross_buy_weight: float
    gross_sell_weight: float
    offset_weight: float
    gross_turnover_weight: float
    net_turnover_weight: float
    saved_turnover_weight: float
    saved_notional_cny: float
    contributions: tuple[MemberSymbolContribution, ...]


@dataclass(frozen=True, slots=True)
class StrategyPortfolioNettingResult:
    """Unified multi-strategy netted target weights and turnover savings summary."""

    member_weights: dict[str, float]
    net_target_weights: dict[int, float]
    current_net_weights: dict[int, float]
    gross_turnover: float
    net_turnover: float
    saved_turnover: float
    netting_saved_cny: float
    netting_efficiency_pct: float
    total_capital_cny: float
    symbol_details: tuple[NettedSymbolDetail, ...]
    netting_saved_cost_cny: float = 0.0


def _clean_return_matrix(
    strategy_ids: Sequence[str],
    return_series: Mapping[str, Sequence[float]] | None,
) -> npt.NDArray[np.float64]:
    n = len(strategy_ids)
    if n == 0 or not return_series:
        return np.empty((0, n), dtype=np.float64)
    lengths = [len(return_series.get(sid, ())) for sid in strategy_ids]
    min_len = min(lengths) if lengths else 0
    if min_len == 0:
        return np.empty((0, n), dtype=np.float64)
    cols: list[npt.NDArray[np.float64]] = []
    for sid in strategy_ids:
        arr = np.asarray(return_series[sid][-min_len:], dtype=np.float64)
        arr = np.where(np.isfinite(arr), arr, 0.0)
        cols.append(arr)
    return np.column_stack(cols)


def _inverse_vol_weights(
    ret_mat: npt.NDArray[np.float64], n: int
) -> npt.NDArray[np.float64]:
    if ret_mat.shape[0] < _MIN_STD_SAMPLES:
        return np.full(n, 1.0 / float(n), dtype=np.float64)
    vols = np.std(ret_mat, axis=0, ddof=1)
    safe = np.where(np.isfinite(vols) & (vols > _VOL_FLOOR), vols, _FALLBACK_DAILY_VOL)
    inv = 1.0 / safe
    return inv / float(np.sum(inv))


def _risk_parity_weights(
    ret_mat: npt.NDArray[np.float64], n: int
) -> npt.NDArray[np.float64]:
    if n == 1:
        return np.ones(1, dtype=np.float64)
    if ret_mat.shape[0] < _MIN_COV_OBS:
        return _inverse_vol_weights(ret_mat, n)
    cov = np.atleast_2d(np.cov(ret_mat, rowvar=False)).astype(np.float64)
    cov = np.where(np.isfinite(cov), cov, 0.0)
    cov = 0.5 * (cov + cov.T) + np.eye(n, dtype=np.float64) * 1e-8
    w = _inverse_vol_weights(ret_mat, n)
    target_rc = 1.0 / float(n)
    for _ in range(_RISK_PARITY_ITERS):
        marginal = cov @ w
        port_var = float(w @ marginal)
        if not math.isfinite(port_var) or port_var <= _ZERO_TOL:
            break
        rc = (w * marginal) / port_var
        safe_rc = np.maximum(rc, _VOL_FLOOR)
        # Damped multiplicative update converges smoothly to exact ERC.
        w_next = w * np.power(target_rc / safe_rc, 0.5)
        w_next = np.maximum(w_next, _VOL_FLOOR)
        w_next = w_next / float(np.sum(w_next))
        if float(np.max(np.abs(w_next - w))) < _CONVERGENCE_TOL:
            w = w_next
            break
        w = w_next
    return w / float(np.sum(w))


def compute_strategy_member_weights(
    strategy_ids: Sequence[str],
    *,
    weighting_mode: StrategyWeightingMode,
    fixed_weights: Mapping[str, float] | None = None,
    return_series: Mapping[str, Sequence[float]] | None = None,
) -> dict[str, float]:
    """Compute normalized member strategy weights summing to 1.0."""
    ids = tuple(strategy_ids)
    n = len(ids)
    if n == 0:
        return {}
    if weighting_mode == "fixed":
        if fixed_weights:
            raw = np.asarray(
                [max(0.0, float(fixed_weights.get(sid, 0.0))) for sid in ids],
                dtype=np.float64,
            )
            total = float(np.sum(raw))
            if total > _ZERO_TOL:
                norm = raw / total
                return {sid: float(w) for sid, w in zip(ids, norm, strict=True)}
        return {sid: 1.0 / float(n) for sid in ids}

    ret_mat = _clean_return_matrix(ids, return_series)
    if weighting_mode == "inverse_vol":
        w_vec = _inverse_vol_weights(ret_mat, n)
    else:
        w_vec = _risk_parity_weights(ret_mat, n)
    return {sid: float(w) for sid, w in zip(ids, w_vec, strict=True)}


def _pairwise_corr(x: npt.NDArray[np.float64], y: npt.NDArray[np.float64]) -> float:
    if x.size < _MIN_STD_SAMPLES or y.size < _MIN_STD_SAMPLES:
        return 0.0
    sx = float(np.std(x, ddof=1))
    sy = float(np.std(y, ddof=1))
    if (
        not math.isfinite(sx)
        or not math.isfinite(sy)
        or sx <= _ZERO_TOL
        or sy <= _ZERO_TOL
    ):
        return 0.0
    cov = float(np.cov(x, y, ddof=1)[0, 1])
    corr = cov / (sx * sy)
    if not math.isfinite(corr):
        return 0.0
    return float(max(-1.0, min(1.0, corr)))


def compute_portfolio_analytics(
    *,
    strategy_ids: Sequence[str],
    weighting_mode: StrategyWeightingMode,
    aligned_dates: Sequence[str],
    return_series: Mapping[str, Sequence[float]],
    fixed_weights: Mapping[str, float] | None = None,
    rolling_window: int = 20,
    annualization_days: int = _DEFAULT_ANNUAL_DAYS,
) -> PortfolioAnalyticsResult:
    """Compute member weights, correlation matrix, rolling correlations & NAV."""
    ids = tuple(strategy_ids)
    n = len(ids)
    weights = compute_strategy_member_weights(
        ids,
        weighting_mode=weighting_mode,
        fixed_weights=fixed_weights,
        return_series=return_series,
    )
    ret_mat = _clean_return_matrix(ids, return_series)
    t_len = ret_mat.shape[0]
    dates = tuple(aligned_dates[-t_len:]) if t_len > 0 else ()

    # Symmetric N x N correlation matrix
    corr_rows: list[tuple[float, ...]] = []
    for i in range(n):
        row_vals: list[float] = []
        for j in range(n):
            if i == j:
                row_vals.append(1.0)
            elif t_len >= _MIN_STD_SAMPLES:
                row_vals.append(_pairwise_corr(ret_mat[:, i], ret_mat[:, j]))
            else:
                row_vals.append(0.0)
        corr_rows.append(tuple(row_vals))

    # Strictly causal rolling pairwise correlations (uses [t - window + 1 .. t])
    win = max(_MIN_STD_SAMPLES, int(rolling_window))
    rolling_pts: list[RollingCorrelationPoint] = []
    if t_len >= win and n >= _MIN_STD_SAMPLES:
        for t in range(win - 1, t_len):
            day_s = dates[t]
            sl = slice(t - win + 1, t + 1)
            for i in range(n):
                for j in range(i + 1, n):
                    rolling_pts.append(
                        RollingCorrelationPoint(
                            trade_date=day_s,
                            strategy_a=ids[i],
                            strategy_b=ids[j],
                            correlation=_pairwise_corr(ret_mat[sl, i], ret_mat[sl, j]),
                        )
                    )

    # Combined synthetic portfolio performance
    if t_len == 0 or n == 0:
        combined = CombinedPerformanceMetrics(
            total_return=0.0,
            annual_return=0.0,
            annual_volatility=0.0,
            sharpe=0.0,
            max_drawdown=0.0,
            calmar=0.0,
            diversification_ratio=1.0,
            nav_series=(),
        )
        return PortfolioAnalyticsResult(
            strategy_ids=ids,
            member_weights=weights,
            correlation_matrix=tuple(corr_rows),
            rolling_correlations=tuple(rolling_pts),
            combined=combined,
            dates=dates,
        )

    w_vec = np.asarray([weights[sid] for sid in ids], dtype=np.float64)
    port_rets = ret_mat @ w_vec
    nav_arr = np.cumprod(1.0 + port_rets)
    nav_series = tuple(
        (d, float(v)) for d, v in zip(dates, nav_arr.tolist(), strict=True)
    )
    total_ret = float(nav_arr[-1] - 1.0)
    ann_ret = (
        float(
            math.pow(max(float(nav_arr[-1]), _ZERO_TOL), annualization_days / t_len)
            - 1.0
        )
        if t_len > 0
        else 0.0
    )
    daily_std = float(np.std(port_rets, ddof=1)) if t_len >= _MIN_STD_SAMPLES else 0.0
    ann_vol = daily_std * math.sqrt(annualization_days)
    mean_r = float(np.mean(port_rets))
    sharpe = (
        (mean_r / daily_std) * math.sqrt(annualization_days)
        if daily_std > _ZERO_TOL
        else 0.0
    )
    running_max = np.maximum.accumulate(np.concatenate(([1.0], nav_arr)))[1:]
    drawdowns = (nav_arr - running_max) / np.maximum(running_max, _ZERO_TOL)
    max_dd = float(np.min(drawdowns)) if drawdowns.size > 0 else 0.0
    calmar = float(ann_ret / abs(max_dd)) if max_dd < -_ZERO_TOL else 0.0

    # Diversification ratio = (sum w_i * sigma_i) / sigma_p
    member_vols = (
        np.std(ret_mat, axis=0, ddof=1)
        if t_len >= _MIN_STD_SAMPLES
        else np.zeros(n, dtype=np.float64)
    )
    weighted_avg_vol = float(w_vec @ member_vols)
    div_ratio = (
        float(weighted_avg_vol / daily_std)
        if daily_std > _ZERO_TOL and weighted_avg_vol > _ZERO_TOL
        else 1.0
    )

    combined = CombinedPerformanceMetrics(
        total_return=total_ret,
        annual_return=ann_ret,
        annual_volatility=ann_vol,
        sharpe=sharpe,
        max_drawdown=max_dd,
        calmar=calmar,
        diversification_ratio=div_ratio,
        nav_series=nav_series,
    )
    return PortfolioAnalyticsResult(
        strategy_ids=ids,
        member_weights=weights,
        correlation_matrix=tuple(corr_rows),
        rolling_correlations=tuple(rolling_pts),
        combined=combined,
        dates=dates,
    )


def net_strategy_targets(
    *,
    member_weights: Mapping[str, float],
    strategy_target_weights: Mapping[str, Mapping[int, float]],
    strategy_current_weights: Mapping[str, Mapping[int, float]] | None = None,
    total_capital_cny: float = 1_000_000.0,
) -> StrategyPortfolioNettingResult:
    """
    Compute cross-strategy netted target weights & exact turnover offset savings.

    Invariant:
    - ``net_target_weights[i] == sum_s w_s * target_{s, i}``
    - ``gross_turnover == sum_i sum_s |w_s * (target_{s,i} - current_{s,i})|``
    - ``net_turnover == sum_i |sum_s w_s * (target_{s,i} - current_{s,i})|``
    - ``gross_turnover - net_turnover == 2 * sum_i offset_weight_i``
    """
    if not math.isfinite(total_capital_cny) or total_capital_cny < 0.0:
        raise ValueError("total_capital_cny must be finite and >= 0")

    ordered_sids = tuple(sorted(member_weights.keys()))
    raw_total = sum(max(0.0, float(member_weights[sid])) for sid in ordered_sids)
    norm_weights = (
        {sid: max(0.0, float(member_weights[sid])) / raw_total for sid in ordered_sids}
        if raw_total > _ZERO_TOL
        else dict.fromkeys(ordered_sids, 0.0)
    )
    cur_by_strat = strategy_current_weights or {}

    all_symbols: set[int] = set()
    for sid in ordered_sids:
        all_symbols.update(int(i) for i in strategy_target_weights.get(sid, {}))
        all_symbols.update(int(i) for i in cur_by_strat.get(sid, {}))

    net_targets: dict[int, float] = {}
    cur_nets: dict[int, float] = {}
    details: list[NettedSymbolDetail] = []
    gross_turnover = 0.0
    net_turnover = 0.0

    for iid in sorted(all_symbols):
        cur_net_w = 0.0
        tgt_net_w = 0.0
        gross_buy = 0.0
        gross_sell = 0.0
        contributions: list[MemberSymbolContribution] = []

        for sid in ordered_sids:
            w_s = norm_weights[sid]
            s_cur = float(cur_by_strat.get(sid, {}).get(iid, 0.0))
            s_tgt = float(strategy_target_weights.get(sid, {}).get(iid, 0.0))
            wc = w_s * s_cur
            wt = w_s * s_tgt
            wd = wt - wc
            cur_net_w += wc
            tgt_net_w += wt
            if wd > 0.0:
                gross_buy += wd
            elif wd < 0.0:
                gross_sell += -wd
            if abs(wc) > _ZERO_TOL or abs(wt) > _ZERO_TOL or abs(wd) > _ZERO_TOL:
                contributions.append(
                    MemberSymbolContribution(
                        strategy_id=sid,
                        strategy_weight=w_s,
                        strategy_current_weight=s_cur,
                        strategy_target_weight=s_tgt,
                        weighted_current_weight=wc,
                        weighted_target_weight=wt,
                        weighted_delta_weight=wd,
                    )
                )

        if cur_net_w > _ZERO_TOL:
            cur_nets[iid] = cur_net_w
        if tgt_net_w > _ZERO_TOL:
            net_targets[iid] = tgt_net_w

        offset = min(gross_buy, gross_sell)
        net_delta = gross_buy - gross_sell
        sym_gross = gross_buy + gross_sell
        sym_net = abs(net_delta)
        sym_saved = max(0.0, sym_gross - sym_net)
        gross_turnover += sym_gross
        net_turnover += sym_net

        details.append(
            NettedSymbolDetail(
                instrument_id=iid,
                current_net_weight=cur_net_w,
                target_net_weight=tgt_net_w,
                net_delta_weight=net_delta,
                gross_buy_weight=gross_buy,
                gross_sell_weight=gross_sell,
                offset_weight=offset,
                gross_turnover_weight=sym_gross,
                net_turnover_weight=sym_net,
                saved_turnover_weight=sym_saved,
                saved_notional_cny=sym_saved * total_capital_cny,
                contributions=tuple(contributions),
            )
        )

    saved_turnover = max(0.0, gross_turnover - net_turnover)
    saved_cny = saved_turnover * total_capital_cny
    # Blended A-share one-way netting cost savings rate:
    # Eliminating matched buy+sell saves notional * (comm + 0.5*stamp + slip).
    # Canonical 2.5 bps comm + 5 bps sell stamp + 5 bps slip => 10 bps (0.0010).
    saved_cost_cny = round(saved_cny * 0.0010, 4)
    efficiency_pct = (
        (saved_turnover / gross_turnover) * 100.0 if gross_turnover > _ZERO_TOL else 0.0
    )

    return StrategyPortfolioNettingResult(
        member_weights=norm_weights,
        net_target_weights=net_targets,
        current_net_weights=cur_nets,
        gross_turnover=gross_turnover,
        net_turnover=net_turnover,
        saved_turnover=saved_turnover,
        netting_saved_cny=saved_cny,
        netting_efficiency_pct=efficiency_pct,
        total_capital_cny=total_capital_cny,
        symbol_details=tuple(details),
        netting_saved_cost_cny=saved_cost_cny,
    )
