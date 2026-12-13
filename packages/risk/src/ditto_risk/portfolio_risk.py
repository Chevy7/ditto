"""Pure zero-I/O live portfolio risk concentration, exposure & tail-risk math."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

__all__ = [
    "MarketCapBucketThresholds",
    "PortfolioConcentrationSummary",
    "PortfolioExposureBar",
    "PortfolioRiskSnapshotMetrics",
    "PortfolioTailRiskSummary",
    "PositionRiskInput",
    "classify_market_cap_cny",
    "compute_exposure_bars",
    "compute_portfolio_concentration",
    "compute_portfolio_tail_risk",
]

_EPS: Final[float] = 1e-6
_MIN_VOL_DAYS: Final[int] = 2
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
    """Historical holding-weighted drawdown, annualized vol & 95% daily VaR."""

    max_drawdown_pct: float
    annualized_volatility_pct: float
    var_95_daily_pct: float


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


def compute_portfolio_tail_risk(
    *,
    weights_by_instrument: Mapping[int, float],
    adjusted_closes_by_instrument: Mapping[int, Sequence[tuple[date, float]]],
) -> PortfolioTailRiskSummary:
    """
    Compute holding-weighted max drawdown, annualized volatility & 95% daily VaR.

    ``adjusted_closes_by_instrument`` must supply split-adjusted positive close
    series sorted (or sortable) by ``trade_date`` strictly ``<= as_of_date``.
    Zero, negative, or non-finite prices are skipped fail-safe so no ``Inf`` or
    ``NaN`` can poison metrics.
    """
    if not weights_by_instrument:
        return PortfolioTailRiskSummary(
            max_drawdown_pct=0.0,
            annualized_volatility_pct=0.0,
            var_95_daily_pct=0.0,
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
            max_drawdown_pct=0.0,
            annualized_volatility_pct=0.0,
            var_95_daily_pct=0.0,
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
    idx_5 = max(0, math.floor(0.05 * len(sorted_r)) - 1)
    var_95 = sorted_r[idx_5] * 100.0
    return PortfolioTailRiskSummary(
        max_drawdown_pct=round(max_dd * 100.0, 2),
        annualized_volatility_pct=round(ann_vol, 2),
        var_95_daily_pct=round(var_95, 2),
    )
