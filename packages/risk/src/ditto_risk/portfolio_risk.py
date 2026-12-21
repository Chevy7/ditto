"""Pure zero-I/O live portfolio risk concentration, exposure & tail-risk math."""

from __future__ import annotations

import itertools
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

import numpy as np

__all__ = [
    "DEFAULT_MACRO_STRESS_TIERS",
    "AccountEquityPoint",
    "CorrelatedPairItem",
    "FactorCrowdingAlert",
    "FactorIcDecayInput",
    "HoldingLiquidityItem",
    "HoldingsCorrelationMatrix",
    "IndustryLiquidityItem",
    "LiquidityStatus",
    "MacroStressShockTier",
    "MarketCapBucketThresholds",
    "PortfolioConcentrationSummary",
    "PortfolioExposureBar",
    "PortfolioLiquiditySummary",
    "PortfolioRiskSnapshotMetrics",
    "PortfolioTailRiskSummary",
    "PositionLiquidityInput",
    "PositionRiskInput",
    "RealizedAccountDrawdownSummary",
    "ScenarioCovarianceRiskSummary",
    "classify_market_cap_cny",
    "compute_exposure_bars",
    "compute_holdings_correlation_matrix",
    "compute_liquidity_days_to_liquidate",
    "compute_portfolio_concentration",
    "compute_portfolio_tail_risk",
    "compute_realized_account_max_drawdown",
    "compute_scenario_covariance_risk",
    "evaluate_factor_crowding_alerts",
]

type LiquidityStatus = Literal["ok", "elevated", "critical", "missing_adv"]

DEFAULT_MACRO_STRESS_TIERS: Final[tuple[tuple[str, str, float], ...]] = (
    ("mild_correction", "温和回调 (-5%)", -5.0),
    ("moderate_drawdown", "中度下跌 (-10%)", -10.0),
    ("extreme_tail_crash", "极端尾部冲击 (-20%)", -20.0),
)
_Z_SCORE_95: Final[float] = 1.6448536269514722
_MIN_MOMENT_DAYS: Final[int] = 4
_MIN_CORNISH_FISHER_DAYS: Final[int] = 20
_CROWDING_CORR_WARN: Final[float] = 0.55
_CROWDING_CORR_CRIT: Final[float] = 0.72
_FAT_TAIL_KURT_WARN: Final[float] = 3.0
_FAT_TAIL_KURT_CRIT: Final[float] = 6.0
_CVAR_VAR_RATIO_WARN: Final[float] = 1.50
_IC_DECAY_RATIO_WARN: Final[float] = 0.50
_MIN_CORR_MATRIX_DIM: Final[int] = 2
_LIQUIDITY_ELEVATED_DAYS: Final[float] = 2.0
_LIQUIDITY_CRITICAL_DAYS: Final[float] = 5.0
_MIN_CORR_OVERLAP_DEFAULT: Final[int] = 5
_CORR_ZERO_TOL: Final[float] = 1e-12

_EPS: Final[float] = 1e-6
_MIN_VOL_DAYS: Final[int] = 2
_MIN_EQUITY_POINTS: Final[int] = 2
_DEFAULT_SIMULATED_WINDOW_DAYS: Final[int] = 120
_TRADING_DAYS_PER_YEAR: Final[float] = 244.0
_CNY_PER_YI: Final[float] = 100_000_000.0


@dataclass(frozen=True, slots=True)
class MarketCapBucketThresholds:
    """CNY market-cap bucket cutoffs (default: >=500亿 large, 100-500亿 mid)."""

    large_cap_yi: float = 500.0
    mid_cap_yi: float = 100.0


@dataclass(frozen=True, slots=True)
class PositionRiskInput:
    """One held position valued at as-of market price."""

    instrument_id: int
    market_value: float
    industry: str = "Unclassified"
    market_cap_bucket: str = "未分类市值"


@dataclass(frozen=True, slots=True)
class PortfolioConcentrationSummary:
    """Top-N concentration and Herfindahl-Hirschman Index (HHI)."""

    position_count: int
    top1_weight_pct: float
    top3_weight_pct: float
    top5_weight_pct: float
    hhi: float


@dataclass(frozen=True, slots=True)
class PortfolioExposureBar:
    """Aggregated weight and count for one industry or market-cap bucket."""

    label: str
    market_value: float
    weight_pct: float
    position_count: int


@dataclass(frozen=True, slots=True)
class PortfolioTailRiskSummary:
    """Historical drawdown, vol, VaR, CVaR/ES & Cornish-Fisher fat-tail risk."""

    max_drawdown_pct: float | None
    annualized_volatility_pct: float | None
    var_95_daily_pct: float | None
    sample_days: int = 0
    window_days: int = _DEFAULT_SIMULATED_WINDOW_DAYS
    is_simulated_current_holdings: bool = True
    cvar_95_daily_pct: float | None = None
    var_99_daily_pct: float | None = None
    cvar_99_daily_pct: float | None = None
    cornish_fisher_var_95_pct: float | None = None
    return_skewness: float | None = None
    return_excess_kurtosis: float | None = None
    daily_return_rates: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class FactorIcDecayInput:
    """Minimal active factor IC summary fed to crowding/decay alert classifier."""

    strategy_id: str
    factor_name: str
    rolling_20d_ic: float | None
    rolling_60d_ic: float | None
    evaluation_status: str = "insufficient_sample"


@dataclass(frozen=True, slots=True)
class FactorCrowdingAlert:
    """Structured crowding, fat-tail kurtosis, or IC decay risk alert."""

    code: str
    severity: Literal["info", "warning", "critical"]
    title: str
    detail: str
    metric_value: float
    threshold: float


@dataclass(frozen=True, slots=True)
class AccountEquityPoint:
    """One dated account total equity observation paired with external flow."""

    trade_date: date
    total_equity: float
    net_external_flow: float = 0.0
    flow_position: Literal["start_of_day", "end_of_day", "intraday"] | None = None


@dataclass(frozen=True, slots=True)
class RealizedAccountDrawdownSummary:
    """Realized account max drawdown over flow-adjusted historical equity curve."""

    max_drawdown_pct: float | None
    peak_date: date | None
    trough_date: date | None
    observation_days: int
    method: str = "flow_adjusted_account_equity"


@dataclass(frozen=True, slots=True)
class PortfolioRiskSnapshotMetrics:
    """Complete zero-I/O live portfolio risk calculation output."""

    concentration: PortfolioConcentrationSummary
    industry_exposures: tuple[PortfolioExposureBar, ...]
    market_cap_exposures: tuple[PortfolioExposureBar, ...]
    tail_risk: PortfolioTailRiskSummary


def classify_market_cap_cny(
    total_mv_cny: float,
    *,
    thresholds: MarketCapBucketThresholds = MarketCapBucketThresholds(),
) -> str:
    """Classify total market cap in RMB yuan (Lake v2 unit) into size bucket."""
    if not math.isfinite(total_mv_cny) or total_mv_cny <= 0.0:
        return "未分类市值"
    mv_yi = total_mv_cny / _CNY_PER_YI
    if mv_yi >= thresholds.large_cap_yi:
        return "大盘 (>=500亿)"
    if mv_yi >= thresholds.mid_cap_yi:
        return "中盘 (100-500亿)"
    return "小盘 (<100亿)"


def compute_portfolio_concentration(
    positions: Sequence[PositionRiskInput],
    *,
    total_equity: float,
) -> PortfolioConcentrationSummary:
    """Compute top-1/3/5 concentration percentages and HHI over total equity."""
    if not positions or total_equity <= _EPS:
        return PortfolioConcentrationSummary(
            position_count=len(positions),
            top1_weight_pct=0.0,
            top3_weight_pct=0.0,
            top5_weight_pct=0.0,
            hhi=0.0,
        )
    weights = sorted(
        (max(0.0, p.market_value) / total_equity for p in positions),
        reverse=True,
    )
    return PortfolioConcentrationSummary(
        position_count=len(weights),
        top1_weight_pct=round(weights[0] * 100.0, 2),
        top3_weight_pct=round(sum(weights[:3]) * 100.0, 2),
        top5_weight_pct=round(sum(weights[:5]) * 100.0, 2),
        hhi=round(sum(w * w for w in weights), 6),
    )


def compute_exposure_bars(
    positions: Sequence[PositionRiskInput],
    *,
    total_equity: float,
) -> tuple[tuple[PortfolioExposureBar, ...], tuple[PortfolioExposureBar, ...]]:
    """Aggregate holdings into sorted SW L1 industry and market-cap exposure bars."""
    ind_agg: dict[str, tuple[float, int]] = {}
    cap_agg: dict[str, tuple[float, int]] = {}
    for pos in positions:
        mv = max(0.0, pos.market_value)
        p_mv, p_cnt = ind_agg.get(pos.industry, (0.0, 0))
        ind_agg[pos.industry] = (p_mv + mv, p_cnt + 1)
        c_mv, c_cnt = cap_agg.get(pos.market_cap_bucket, (0.0, 0))
        cap_agg[pos.market_cap_bucket] = (c_mv + mv, c_cnt + 1)

    denom = total_equity if total_equity > _EPS else 1.0
    industry_bars = tuple(
        PortfolioExposureBar(
            label=label,
            market_value=round(mv, 2),
            weight_pct=round((mv / denom) * 100.0, 2),
            position_count=cnt,
        )
        for label, (mv, cnt) in sorted(
            ind_agg.items(), key=lambda kv: (-kv[1][0], kv[0])
        )
    )
    cap_bars = tuple(
        PortfolioExposureBar(
            label=label,
            market_value=round(mv, 2),
            weight_pct=round((mv / denom) * 100.0, 2),
            position_count=cnt,
        )
        for label, (mv, cnt) in sorted(
            cap_agg.items(), key=lambda kv: (-kv[1][0], kv[0])
        )
    )
    return industry_bars, cap_bars


def _accumulate_instrument_returns(
    *,
    weight: float,
    raw_series: Sequence[tuple[date, float]],
    daily_port: dict[date, float],
) -> None:
    ordered = sorted(raw_series, key=lambda pair: pair[0])
    prev_px: float | None = None
    for trade_day, px in ordered:
        if not math.isfinite(px) or px <= 0.0:
            prev_px = None
            continue
        if prev_px is not None and prev_px > 0.0:
            ret = (px / prev_px) - 1.0
            if math.isfinite(ret):
                daily_port[trade_day] = daily_port.get(trade_day, 0.0) + weight * ret
        prev_px = px


def _compute_fat_tail_moments(
    series: Sequence[float],
    *,
    mean_r: float,
    std_r: float,
) -> tuple[float | None, float | None, float | None]:
    n_obs = len(series)
    if n_obs < _MIN_MOMENT_DAYS or std_r <= _CORR_ZERO_TOL:
        return None, None, None
    m3 = sum(((x - mean_r) / std_r) ** 3 for x in series) / n_obs
    m4 = sum(((x - mean_r) / std_r) ** 4 for x in series) / n_obs
    if not (math.isfinite(m3) and math.isfinite(m4)):
        return None, None, None
    skew = round(m3, 4)
    excess_kurt = round(m4 - 3.0, 4)
    cf_var_95: float | None = None
    if n_obs >= _MIN_CORNISH_FISHER_DAYS:
        z = -_Z_SCORE_95
        k_ex = m4 - 3.0
        z_cf = (
            z
            + ((z**2 - 1.0) / 6.0) * m3
            + ((z**3 - 3.0 * z) / 24.0) * k_ex
            - ((2.0 * z**3 - 5.0 * z) / 36.0) * (m3**2)
        )
        # Guard against non-monotone extreme kurtosis inversion
        eff_z = min(z, z_cf) if k_ex > 0.0 else z_cf
        cf_val = (mean_r + eff_z * std_r) * 100.0
        if math.isfinite(cf_val):
            cf_var_95 = round(cf_val, 2)
    return skew, excess_kurt, cf_var_95


def compute_portfolio_tail_risk(
    *,
    weights_by_instrument: Mapping[int, float],
    adjusted_closes_by_instrument: Mapping[int, Sequence[tuple[date, float]]],
    window_days: int = _DEFAULT_SIMULATED_WINDOW_DAYS,
) -> PortfolioTailRiskSummary:
    """
    Compute holding-weighted max drawdown, annualized volatility & 95% daily VaR.

    ``adjusted_closes_by_instrument`` must supply split-adjusted positive close
    series sorted (or sortable) by ``trade_date`` strictly ``<= as_of_date``.
    Returns ``None`` (never fabricated ``0.0``) when holdings are empty or fewer
    than two valid portfolio return observations exist.
    """
    if not weights_by_instrument:
        return PortfolioTailRiskSummary(
            max_drawdown_pct=None,
            annualized_volatility_pct=None,
            var_95_daily_pct=None,
            sample_days=0,
            window_days=window_days,
        )

    daily_port: dict[date, float] = {}
    for iid, weight in weights_by_instrument.items():
        if not math.isfinite(weight) or abs(weight) <= _EPS:
            continue
        raw_series = adjusted_closes_by_instrument.get(iid)
        if raw_series:
            _accumulate_instrument_returns(
                weight=weight,
                raw_series=raw_series,
                daily_port=daily_port,
            )

    series = [daily_port[d] for d in sorted(daily_port)]
    if len(series) < _MIN_VOL_DAYS:
        return PortfolioTailRiskSummary(
            max_drawdown_pct=None,
            annualized_volatility_pct=None,
            var_95_daily_pct=None,
            sample_days=len(series),
            window_days=window_days,
        )

    mean_r = sum(series) / len(series)
    var_r = sum((x - mean_r) ** 2 for x in series) / (len(series) - 1)
    ann_vol = math.sqrt(max(var_r, 0.0) * _TRADING_DAYS_PER_YEAR) * 100.0

    nav = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in series:
        nav *= max(0.0, 1.0 + r)
        peak = max(peak, nav)
        if peak > 0.0:
            max_dd = min(max_dd, (nav - peak) / peak)

    sorted_r = sorted(series)
    n_obs = len(sorted_r)
    idx_5 = max(0, math.floor(0.05 * n_obs) - 1)
    idx_1 = max(0, math.floor(0.01 * n_obs) - 1)
    var_95 = sorted_r[idx_5] * 100.0
    cvar_95 = (sum(sorted_r[: idx_5 + 1]) / (idx_5 + 1)) * 100.0
    var_99 = sorted_r[idx_1] * 100.0
    cvar_99 = (sum(sorted_r[: idx_1 + 1]) / (idx_1 + 1)) * 100.0

    skew, excess_kurt, cf_var_95 = _compute_fat_tail_moments(
        series, mean_r=mean_r, std_r=math.sqrt(max(var_r, 0.0))
    )

    return PortfolioTailRiskSummary(
        max_drawdown_pct=round(max_dd * 100.0, 2),
        annualized_volatility_pct=round(ann_vol, 2),
        var_95_daily_pct=round(var_95, 2),
        sample_days=n_obs,
        window_days=window_days,
        cvar_95_daily_pct=round(cvar_95, 2),
        var_99_daily_pct=round(var_99, 2),
        cvar_99_daily_pct=round(cvar_99, 2),
        cornish_fisher_var_95_pct=cf_var_95,
        return_skewness=skew,
        return_excess_kurtosis=excess_kurt,
        daily_return_rates=tuple(round(r, 6) for r in series),
    )


def _check_correlation_crowding(
    correlation_matrix: HoldingsCorrelationMatrix | None,
) -> FactorCrowdingAlert | None:
    if (
        correlation_matrix is None
        or len(correlation_matrix.matrix) < _MIN_CORR_MATRIX_DIM
    ):
        return None
    mat = correlation_matrix.matrix
    off_diag = [
        v
        for i in range(len(mat))
        for j in range(i + 1, len(mat[i]))
        if (v := mat[i][j]) is not None and math.isfinite(v)
    ]
    if not off_diag:
        return None
    mean_corr = sum(off_diag) / len(off_diag)
    if mean_corr < _CROWDING_CORR_WARN:
        return None
    sev: Literal["warning", "critical"] = (
        "critical" if mean_corr >= _CROWDING_CORR_CRIT else "warning"
    )
    return FactorCrowdingAlert(
        code="PORTFOLIO_CORRELATION_CROWDING",
        severity=sev,
        title="持仓高相关性拥挤警示",
        detail=(
            f"持仓两两平均相关系数达 {mean_corr:.2f}, "
            "分散度衰减, 存在隐性单一因子/风格拥挤暴露。"
        ),
        metric_value=round(mean_corr, 4),
        threshold=_CROWDING_CORR_WARN,
    )


def _check_fat_tail_alert(
    tail: PortfolioTailRiskSummary,
) -> FactorCrowdingAlert | None:
    if (
        tail.return_excess_kurtosis is not None
        and tail.return_excess_kurtosis >= _FAT_TAIL_KURT_WARN
    ):
        k_val = tail.return_excess_kurtosis
        sev_k: Literal["warning", "critical"] = (
            "critical" if k_val >= _FAT_TAIL_KURT_CRIT else "warning"
        )
        return FactorCrowdingAlert(
            code="FAT_TAIL_KURTOSIS_WARNING",
            severity=sev_k,
            title="收益分布显著肥尾警示",
            detail=(
                f"组合超额峰度 {k_val:.2f} (正态=0), "
                "传统高斯 VaR 低估极端跌停/流动性冲击风险, "
                "请以 CVaR 与 Cornish-Fisher VaR 为准。"
            ),
            metric_value=round(k_val, 4),
            threshold=_FAT_TAIL_KURT_WARN,
        )
    if (
        tail.cvar_95_daily_pct is not None
        and tail.var_95_daily_pct is not None
        and tail.var_95_daily_pct < -_EPS
    ):
        ratio = abs(tail.cvar_95_daily_pct) / abs(tail.var_95_daily_pct)
        if ratio >= _CVAR_VAR_RATIO_WARN:
            return FactorCrowdingAlert(
                code="FAT_TAIL_CVAR_RATIO_WARNING",
                severity="warning",
                title="尾部期望损失 (CVaR) 放大警示",
                detail=(
                    f"95% CVaR ({tail.cvar_95_daily_pct:.2f}%) 为 "
                    f"VaR ({tail.var_95_daily_pct:.2f}%) 的 {ratio:.2f} 倍, "
                    "左尾跳空风险偏高。"
                ),
                metric_value=round(ratio, 4),
                threshold=_CVAR_VAR_RATIO_WARN,
            )
    return None


def _check_ic_decay_alerts(
    factor_ic_items: Sequence[FactorIcDecayInput],
) -> list[FactorCrowdingAlert]:
    alerts: list[FactorCrowdingAlert] = []
    for item in factor_ic_items:
        ic20 = item.rolling_20d_ic
        ic60 = item.rolling_60d_ic
        if ic20 is None or ic60 is None or ic60 <= _EPS:
            continue
        if ic20 < 0.0:
            alerts.append(
                FactorCrowdingAlert(
                    code="FACTOR_IC_INVERSION_CROWDING",
                    severity="critical",
                    title=f"活跃因子 {item.factor_name} 短期 IC 反转",
                    detail=(
                        f"策略 {item.strategy_id} 因子近 20 日 IC ({ic20:+.3f}) "
                        f"相对 60 日 IC ({ic60:+.3f}) 已转负, "
                        "高度疑似因子拥挤踩踏或风格切换。"
                    ),
                    metric_value=round(ic20, 4),
                    threshold=0.0,
                )
            )
        elif (ic20 / ic60) < _IC_DECAY_RATIO_WARN:
            decay_ratio = ic20 / ic60
            alerts.append(
                FactorCrowdingAlert(
                    code="FACTOR_IC_DECAY_CROWDING",
                    severity="warning",
                    title=f"活跃因子 {item.factor_name} IC 衰减超 50%",
                    detail=(
                        f"策略 {item.strategy_id} 因子近 20 日 IC ({ic20:+.3f}) "
                        f"仅为 60 日均值 ({ic60:+.3f}) 的 {decay_ratio * 100:.0f}%。"
                    ),
                    metric_value=round(decay_ratio, 4),
                    threshold=_IC_DECAY_RATIO_WARN,
                )
            )
    return alerts


def evaluate_factor_crowding_alerts(
    *,
    tail: PortfolioTailRiskSummary,
    correlation_matrix: HoldingsCorrelationMatrix | None = None,
    factor_ic_items: Sequence[FactorIcDecayInput] = (),
) -> tuple[FactorCrowdingAlert, ...]:
    """Emit structured fat-tail kurtosis, holdings correlation & IC-decay alerts."""
    alerts: list[FactorCrowdingAlert] = []
    corr_alert = _check_correlation_crowding(correlation_matrix)
    if corr_alert is not None:
        alerts.append(corr_alert)
    tail_alert = _check_fat_tail_alert(tail)
    if tail_alert is not None:
        alerts.append(tail_alert)
    alerts.extend(_check_ic_decay_alerts(factor_ic_items))
    return tuple(alerts)


def _flow_adjusted_step_return(
    prev: AccountEquityPoint,
    curr: AccountEquityPoint,
) -> float | None:
    if not (math.isfinite(prev.total_equity) and math.isfinite(curr.total_equity)):
        return None
    flow = curr.net_external_flow if math.isfinite(curr.net_external_flow) else 0.0
    if curr.flow_position == "end_of_day":
        denom = prev.total_equity
        num = curr.total_equity - flow
    elif curr.flow_position == "start_of_day":
        denom = prev.total_equity + flow
        num = curr.total_equity
    elif flow >= 0.0:
        # Inflow added to opening basis: exact 0% for pure deposits.
        denom = prev.total_equity + flow
        num = curr.total_equity
    else:
        # Outflow removed from ending equity: exact 0% for partial/full withdrawals.
        denom = prev.total_equity
        num = curr.total_equity - flow

    if denom <= _EPS:
        return None
    ret = (num / denom) - 1.0
    return ret if math.isfinite(ret) else None


def _walk_equity_drawdown(
    active: Sequence[AccountEquityPoint],
) -> tuple[float, date, date, int]:
    nav = 1.0
    peak = 1.0
    peak_date = active[0].trade_date
    best_dd = 0.0
    best_peak = active[0].trade_date
    best_trough = active[0].trade_date
    chain_points = 1

    for prev, curr in itertools.pairwise(active):
        step_r = _flow_adjusted_step_return(prev, curr)
        if step_r is None:
            continue
        nav *= max(0.0, 1.0 + step_r)
        chain_points += 1
        if nav > peak:
            peak = nav
            peak_date = curr.trade_date
        elif peak > _EPS:
            dd = (nav - peak) / peak
            if dd < best_dd:
                best_dd = dd
                best_peak = peak_date
                best_trough = curr.trade_date
    return best_dd, best_peak, best_trough, chain_points


def compute_realized_account_max_drawdown(
    points: Sequence[AccountEquityPoint],
) -> RealizedAccountDrawdownSummary:
    """
    Compute realized account max drawdown from flow-adjusted equity observations.

    Returns ``max_drawdown_pct=None`` when fewer than two valid valued equity
    observations exist. Pure external deposits/withdrawals never fabricate fake
    drawdowns.
    """
    dedup: dict[date, AccountEquityPoint] = {
        pt.trade_date: pt for pt in points if math.isfinite(pt.total_equity)
    }
    ordered = [dedup[d] for d in sorted(dedup)]
    first_funded = next(
        (idx for idx, p in enumerate(ordered) if p.total_equity > _EPS), None
    )
    if first_funded is None:
        return RealizedAccountDrawdownSummary(
            max_drawdown_pct=None,
            peak_date=None,
            trough_date=None,
            observation_days=0,
        )
    active = ordered[first_funded:]
    if len(active) < _MIN_EQUITY_POINTS:
        return RealizedAccountDrawdownSummary(
            max_drawdown_pct=None,
            peak_date=None,
            trough_date=None,
            observation_days=len(active),
        )

    best_dd, best_peak, best_trough, chain_points = _walk_equity_drawdown(active)
    if chain_points < _MIN_EQUITY_POINTS:
        return RealizedAccountDrawdownSummary(
            max_drawdown_pct=None,
            peak_date=None,
            trough_date=None,
            observation_days=chain_points,
        )
    return RealizedAccountDrawdownSummary(
        max_drawdown_pct=round(best_dd * 100.0, 2),
        peak_date=best_peak,
        trough_date=best_trough,
        observation_days=chain_points,
    )


@dataclass(frozen=True, slots=True)
class CorrelatedPairItem:
    """One pair of holdings with highest trailing return correlation."""

    instrument_id_a: int
    symbol_a: str
    name_a: str
    instrument_id_b: int
    symbol_b: str
    name_b: str
    correlation: float
    overlap_days: int


@dataclass(frozen=True, slots=True)
class HoldingsCorrelationMatrix:
    """Trailing 120d pairwise return correlation matrix and top correlated pairs."""

    window_days: int
    sample_days: int
    instrument_ids: tuple[int, ...]
    symbols: tuple[str, ...]
    names: tuple[str, ...]
    matrix: tuple[tuple[float | None, ...], ...]
    top_pairs: tuple[CorrelatedPairItem, ...]


@dataclass(frozen=True, slots=True)
class PositionLiquidityInput:
    """Single holding valuation and trailing 20d ADV (CNY) for exit liquidity."""

    instrument_id: int
    symbol: str
    name: str
    industry: str
    position_value: float
    adv_20_cny: float | None


@dataclass(frozen=True, slots=True)
class HoldingLiquidityItem:
    """Per-holding liquidation horizon at 10% ADV participation rate."""

    instrument_id: int
    symbol: str
    name: str
    industry: str
    position_value: float
    adv_20_cny: float | None
    days_to_liquidate: float | None
    status: LiquidityStatus


@dataclass(frozen=True, slots=True)
class IndustryLiquidityItem:
    """Shenwan L1 industry aggregate liquidation horizon."""

    industry: str
    position_count: int
    total_position_value: float
    weighted_avg_days: float | None
    max_days: float | None


@dataclass(frozen=True, slots=True)
class PortfolioLiquiditySummary:
    """Portfolio-wide and Shenwan L1 industry 10% ADV liquidation horizon."""

    participation_rate: float
    adv_window_days: int
    portfolio_weighted_avg_days: float | None
    portfolio_max_days: float | None
    holdings: tuple[HoldingLiquidityItem, ...]
    by_industry: tuple[IndustryLiquidityItem, ...]


@dataclass(frozen=True, slots=True)
class MacroStressShockTier:
    """Estimated portfolio impact under one macro shock tier."""

    tier_id: str
    label: str
    market_shock_pct: float
    estimated_return_pct: float
    estimated_pnl_cny: float


@dataclass(frozen=True, slots=True)
class ScenarioCovarianceRiskSummary:
    """Parametric covariance 95% VaR and 3-tier macro shocks for one weight vector."""

    gross_exposure_pct: float
    cash_weight_pct: float
    daily_volatility_pct: float
    annualized_volatility_pct: float
    var_95_daily_pct: float
    portfolio_beta: float
    stress_shocks: tuple[MacroStressShockTier, ...]


def _series_to_daily_returns(
    raw_series: Sequence[tuple[date, float]],
    *,
    window_days: int,
) -> dict[date, float]:
    ordered = sorted(raw_series, key=lambda pair: pair[0])
    rets: list[tuple[date, float]] = []
    prev_px: float | None = None
    for td, px in ordered:
        if not math.isfinite(px) or px <= 0.0:
            prev_px = None
            continue
        if prev_px is not None and prev_px > 0.0:
            r = (px / prev_px) - 1.0
            if math.isfinite(r):
                rets.append((td, r))
        prev_px = px
    if window_days > 0 and len(rets) > window_days:
        rets = rets[-window_days:]
    return dict(rets)


def compute_holdings_correlation_matrix(
    *,
    instruments: Sequence[tuple[int, str, str]],
    adjusted_closes_by_instrument: Mapping[int, Sequence[tuple[date, float]]],
    window_days: int = _DEFAULT_SIMULATED_WINDOW_DAYS,
    top_pairs_limit: int = 3,
    min_overlap_days: int = _MIN_CORR_OVERLAP_DEFAULT,
) -> HoldingsCorrelationMatrix:
    """Compute pairwise Pearson return correlation matrix and top-3 correlated pairs."""
    n = len(instruments)
    inst_ids = tuple(item[0] for item in instruments)
    symbols = tuple(item[1] for item in instruments)
    names = tuple(item[2] for item in instruments)
    if n == 0:
        return HoldingsCorrelationMatrix(
            window_days=window_days,
            sample_days=0,
            instrument_ids=(),
            symbols=(),
            names=(),
            matrix=(),
            top_pairs=(),
        )

    ret_maps = [
        _series_to_daily_returns(
            adjusted_closes_by_instrument.get(iid, ()), window_days=window_days
        )
        for iid in inst_ids
    ]
    all_dates: set[date] = set()
    for rm in ret_maps:
        all_dates.update(rm.keys())

    mat: list[list[float | None]] = [
        [1.0 if i == j else None for j in range(n)] for i in range(n)
    ]
    pairs: list[CorrelatedPairItem] = []

    for i in range(n):
        map_i = ret_maps[i]
        for j in range(i + 1, n):
            map_j = ret_maps[j]
            common = sorted(map_i.keys() & map_j.keys())
            if len(common) < min_overlap_days:
                continue
            arr_i = np.array([map_i[d] for d in common], dtype=np.float64)
            arr_j = np.array([map_j[d] for d in common], dtype=np.float64)
            ci = arr_i - float(np.mean(arr_i))
            cj = arr_j - float(np.mean(arr_j))
            denom = float(np.linalg.norm(ci) * np.linalg.norm(cj))
            if denom <= _CORR_ZERO_TOL:
                continue
            corr = max(-1.0, min(1.0, float(np.dot(ci, cj) / denom)))
            rounded = round(corr, 4)
            mat[i][j] = rounded
            mat[j][i] = rounded
            pairs.append(
                CorrelatedPairItem(
                    instrument_id_a=inst_ids[i],
                    symbol_a=symbols[i],
                    name_a=names[i],
                    instrument_id_b=inst_ids[j],
                    symbol_b=symbols[j],
                    name_b=names[j],
                    correlation=rounded,
                    overlap_days=len(common),
                )
            )

    pairs.sort(key=lambda p: (-p.correlation, p.symbol_a, p.symbol_b))
    return HoldingsCorrelationMatrix(
        window_days=window_days,
        sample_days=len(all_dates),
        instrument_ids=inst_ids,
        symbols=symbols,
        names=names,
        matrix=tuple(tuple(row) for row in mat),
        top_pairs=tuple(pairs[: max(0, top_pairs_limit)]),
    )


def _classify_holding_liquidity(
    pos: PositionLiquidityInput,
    *,
    participation_rate: float,
) -> HoldingLiquidityItem:
    val = max(0.0, float(pos.position_value))
    adv = pos.adv_20_cny
    if val <= _EPS:
        days: float | None = 0.0
        status: LiquidityStatus = "ok"
    elif adv is None or not math.isfinite(adv) or adv <= _EPS:
        days = None
        status = "missing_adv"
    else:
        raw_days = val / (participation_rate * float(adv))
        days = round(raw_days, 4)
        if raw_days >= _LIQUIDITY_CRITICAL_DAYS - 1e-9:
            status = "critical"
        elif raw_days >= _LIQUIDITY_ELEVATED_DAYS - 1e-9:
            status = "elevated"
        else:
            status = "ok"
    clean_adv = (
        round(float(adv), 2)
        if adv is not None and math.isfinite(adv) and adv > 0.0
        else None
    )
    return HoldingLiquidityItem(
        instrument_id=pos.instrument_id,
        symbol=pos.symbol,
        name=pos.name,
        industry=pos.industry,
        position_value=round(val, 2),
        adv_20_cny=clean_adv,
        days_to_liquidate=days,
        status=status,
    )


def _summarize_liquidity_group(
    items: Sequence[HoldingLiquidityItem],
) -> tuple[float | None, float | None]:
    fin = [item for item in items if item.days_to_liquidate is not None]
    if not fin:
        return None, None
    fin_mv = sum(item.position_value for item in fin)
    wavg = (
        round(
            sum(
                item.position_value * float(item.days_to_liquidate or 0.0)
                for item in fin
            )
            / fin_mv,
            4,
        )
        if fin_mv > _EPS
        else 0.0
    )
    mx = max(float(item.days_to_liquidate or 0.0) for item in fin)
    return wavg, mx


def compute_liquidity_days_to_liquidate(
    positions: Sequence[PositionLiquidityInput],
    *,
    participation_rate: float = 0.10,
    adv_window_days: int = 20,
) -> PortfolioLiquiditySummary:
    """Compute per-holding and SW L1 exit horizon at ``participation_rate * ADV``."""
    if not math.isfinite(participation_rate) or not (0.0 < participation_rate <= 1.0):
        raise ValueError("participation_rate must be in (0, 1]")

    holding_items: list[HoldingLiquidityItem] = []
    ind_groups: dict[str, list[HoldingLiquidityItem]] = {}
    for pos in positions:
        item = _classify_holding_liquidity(pos, participation_rate=participation_rate)
        holding_items.append(item)
        ind_groups.setdefault(pos.industry, []).append(item)

    port_wavg, port_max = _summarize_liquidity_group(holding_items)
    ind_items: list[IndustryLiquidityItem] = []
    for ind_name, items in ind_groups.items():
        wavg, mx = _summarize_liquidity_group(items)
        ind_items.append(
            IndustryLiquidityItem(
                industry=ind_name,
                position_count=len(items),
                total_position_value=round(sum(i.position_value for i in items), 2),
                weighted_avg_days=wavg,
                max_days=mx,
            )
        )

    holding_items.sort(
        key=lambda h: (
            h.days_to_liquidate is None,
            -(h.days_to_liquidate if h.days_to_liquidate is not None else 0.0),
            h.instrument_id,
        )
    )
    ind_items.sort(
        key=lambda x: (
            x.max_days is None,
            -(x.max_days if x.max_days is not None else 0.0),
            x.industry,
        )
    )
    return PortfolioLiquiditySummary(
        participation_rate=participation_rate,
        adv_window_days=adv_window_days,
        portfolio_weighted_avg_days=port_wavg,
        portfolio_max_days=port_max,
        holdings=tuple(holding_items),
        by_industry=tuple(ind_items),
    )


def compute_scenario_covariance_risk(
    *,
    weights: Sequence[float],
    covariance: np.ndarray,
    total_equity: float,
    asset_betas: Sequence[float] | None = None,
    expected_returns: Sequence[float] | None = None,
    z_score_95: float = _Z_SCORE_95,
    stress_tiers: Sequence[tuple[str, str, float]] = DEFAULT_MACRO_STRESS_TIERS,
) -> ScenarioCovarianceRiskSummary:
    """Compute parametric 95% daily VaR and 3-tier macro shocks from covariance."""
    n = len(weights)
    if n == 0:
        shocks = tuple(
            MacroStressShockTier(
                tier_id=tid,
                label=label,
                market_shock_pct=shock_pct,
                estimated_return_pct=0.0,
                estimated_pnl_cny=0.0,
            )
            for tid, label, shock_pct in stress_tiers
        )
        return ScenarioCovarianceRiskSummary(
            gross_exposure_pct=0.0,
            cash_weight_pct=100.0,
            daily_volatility_pct=0.0,
            annualized_volatility_pct=0.0,
            var_95_daily_pct=0.0,
            portfolio_beta=0.0,
            stress_shocks=shocks,
        )

    sigma = np.asarray(covariance, dtype=np.float64)
    if sigma.shape != (n, n):
        raise ValueError(
            f"covariance shape {sigma.shape} does not match weights length {n}"
        )
    w = np.asarray(weights, dtype=np.float64)
    if not np.all(np.isfinite(w)) or not np.all(np.isfinite(sigma)):
        raise ValueError("weights and covariance must contain finite numbers")

    gross = float(np.sum(np.abs(w)))
    cash = max(0.0, 1.0 - float(np.sum(w)))
    daily_var = max(float(w @ sigma @ w), 0.0)
    daily_vol = math.sqrt(daily_var)
    ann_vol = daily_vol * math.sqrt(_TRADING_DAYS_PER_YEAR)

    mu = 0.0
    if expected_returns is not None:
        if len(expected_returns) != n:
            raise ValueError("expected_returns length must match weights length")
        mu = float(np.dot(w, np.asarray(expected_returns, dtype=np.float64)))
    var_95 = mu - z_score_95 * daily_vol

    if asset_betas is not None:
        if len(asset_betas) != n:
            raise ValueError("asset_betas length must match weights length")
        betas = np.asarray(asset_betas, dtype=np.float64)
    else:
        betas = np.ones(n, dtype=np.float64)
    port_beta = float(np.dot(w, betas))

    shocks = tuple(
        MacroStressShockTier(
            tier_id=tid,
            label=label,
            market_shock_pct=shock_pct,
            estimated_return_pct=round(port_beta * shock_pct, 4),
            estimated_pnl_cny=round(total_equity * (port_beta * shock_pct / 100.0), 2),
        )
        for tid, label, shock_pct in stress_tiers
    )
    return ScenarioCovarianceRiskSummary(
        gross_exposure_pct=round(gross * 100.0, 2),
        cash_weight_pct=round(cash * 100.0, 2),
        daily_volatility_pct=round(daily_vol * 100.0, 4),
        annualized_volatility_pct=round(ann_vol * 100.0, 2),
        var_95_daily_pct=round(var_95 * 100.0, 4),
        portfolio_beta=round(port_beta, 4),
        stress_shocks=shocks,
    )
