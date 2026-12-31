"""Pure zero-I/O backtest multi-run first-divergence-day & 4-item cost analyzer."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from typing import Literal

__all__ = [
    "BacktestCostBreakdown",
    "BacktestCostComparison",
    "BacktestDivergenceAnalysis",
    "ComparisonStatus",
    "DailyHoldingImpactInput",
    "DivergencePointSeriesItem",
    "NavPointInput",
    "Post5dImpactContributor",
    "TradeCostInput",
    "analyze_backtest_divergence",
]

type ComparisonStatus = Literal[
    "incomparable_no_overlap",
    "coincident",
    "divergent_short_window",
    "divergent",
]

_ZERO_TOL = 1e-9
_MIN_COMMON_DATES = 2


@dataclass(frozen=True, slots=True)
class NavPointInput:
    """Single trading-day NAV observation."""

    trade_date: str
    nav: float


@dataclass(frozen=True, slots=True)
class TradeCostInput:
    """Single backtest trade/fill record with 4-item itemized fees."""

    trade_date: str
    instrument_id: int
    symbol: str | None
    direction: str
    quantity: int
    price: float
    pnl: float
    commission: float = 0.0
    stamp_duty: float = 0.0
    transfer_fee: float = 0.0
    slippage: float = 0.0


@dataclass(frozen=True, slots=True)
class DailyHoldingImpactInput:
    """Per-instrument daily return-impact difference (variant minus baseline, in pp)."""

    trade_date: str
    instrument_id: int
    symbol: str | None
    name: str | None
    return_impact_pp: float
    weight_diff: float = 0.0


@dataclass(frozen=True, slots=True)
class BacktestCostBreakdown:
    """4-item execution cost breakdown (CNY)."""

    commission: float
    stamp_duty: float
    transfer_fee: float
    slippage: float
    total_cost: float


@dataclass(frozen=True, slots=True)
class BacktestCostComparison:
    """Baseline vs variant 4-item cost breakdown and variant - baseline delta."""

    baseline: BacktestCostBreakdown
    variant: BacktestCostBreakdown
    delta: BacktestCostBreakdown


@dataclass(frozen=True, slots=True)
class Post5dImpactContributor:
    """Per-instrument post-5d impact strictly excluding divergence day."""

    instrument_id: int
    symbol: str | None
    name: str | None
    impact_pp: float
    weight_diff: float
    window_start_date: str
    window_end_date: str
    includes_divergence_day: bool = False


@dataclass(frozen=True, slots=True)
class DivergencePointSeriesItem:
    """Aligned daily comparison point on common trading dates."""

    trade_date: str
    baseline_nav: float
    variant_nav: float
    baseline_daily_return_rate: float
    variant_daily_return_rate: float
    daily_return_diff_pp: float
    cumulative_gap_pp: float


@dataclass(frozen=True, slots=True)
class BacktestDivergenceAnalysis:
    """Complete multi-run divergence analysis separating D0 from post-5d impact."""

    is_coincident: bool
    summary_sentence: str
    first_divergence_date: str | None
    same_day_return_diff_pp: float | None
    post_5d_window_dates: tuple[str, ...]
    post_5d_cumulative_diff_pp: float | None
    post_5d_impact_contributors: tuple[Post5dImpactContributor, ...]
    cost_breakdown: BacktestCostComparison | None
    aligned_series: tuple[DivergencePointSeriesItem, ...]
    comparison_status: ComparisonStatus = "coincident"
    common_date_count: int = 0
    post_window_observed_days: int = 0
    missing_trading_days: tuple[str, ...] = ()
    unexplained_return_diff_pp: float | None = None
    """Residual pp after subtracting holding-impact contributors from post_5d diff.

    ``None`` when no comparable pp attribution basis exists (never invents an
    attribution from raw CNY costs against normalized unit NAV).
    """


def _summarize_costs(trades: Sequence[TradeCostInput]) -> BacktestCostBreakdown:
    commission = sum(t.commission for t in trades if math.isfinite(t.commission))
    stamp_duty = sum(t.stamp_duty for t in trades if math.isfinite(t.stamp_duty))
    transfer_fee = sum(t.transfer_fee for t in trades if math.isfinite(t.transfer_fee))
    slippage = sum(t.slippage for t in trades if math.isfinite(t.slippage))
    total = commission + stamp_duty + transfer_fee + slippage
    return BacktestCostBreakdown(
        commission=round(commission, 4),
        stamp_duty=round(stamp_duty, 4),
        transfer_fee=round(transfer_fee, 4),
        slippage=round(slippage, 4),
        total_cost=round(total, 4),
    )


def _aggregate_holding_impacts(
    post_set: set[str],
    holding_impacts: Sequence[DailyHoldingImpactInput],
) -> tuple[
    dict[int, float], dict[int, float], dict[int, tuple[str | None, str | None]]
]:
    agg_pp: dict[int, float] = {}
    agg_w: dict[int, float] = {}
    meta: dict[int, tuple[str | None, str | None]] = {}
    for row in holding_impacts:
        if row.trade_date not in post_set:
            continue
        iid = row.instrument_id
        agg_pp[iid] = agg_pp.get(iid, 0.0) + row.return_impact_pp
        agg_w[iid] = agg_w.get(iid, 0.0) + row.weight_diff
        meta.setdefault(iid, (row.symbol, row.name))
    return agg_pp, agg_w, meta


def _aggregate_trade_impacts(
    post_set: set[str],
    baseline_trades: Sequence[TradeCostInput],
    variant_trades: Sequence[TradeCostInput],
    denom: float,
) -> tuple[
    dict[int, float], dict[int, float], dict[int, tuple[str | None, str | None]]
]:
    agg_pp: dict[int, float] = {}
    meta: dict[int, tuple[str | None, str | None]] = {}
    for sign, trades in ((1.0, variant_trades), (-1.0, baseline_trades)):
        for trade in trades:
            if trade.trade_date not in post_set:
                continue
            iid = trade.instrument_id
            agg_pp[iid] = agg_pp.get(iid, 0.0) + sign * (trade.pnl / denom) * 100.0
            meta.setdefault(iid, (trade.symbol, None))
    return agg_pp, {}, meta


def _derive_post_5d_contributors(
    *,
    post_dates: tuple[str, ...],
    first_divergence_date: str,
    holding_impacts: Sequence[DailyHoldingImpactInput],
    baseline_trades: Sequence[TradeCostInput],
    variant_trades: Sequence[TradeCostInput],
    baseline_nav_on_d0: float,
) -> tuple[Post5dImpactContributor, ...]:
    if not post_dates:
        return ()
    post_set = set(post_dates)
    post_set.discard(first_divergence_date)
    if not post_set:
        return ()

    if holding_impacts:
        agg_pp, agg_w, meta = _aggregate_holding_impacts(post_set, holding_impacts)
    else:
        denom = baseline_nav_on_d0 if baseline_nav_on_d0 > 0.0 else 1.0
        agg_pp, agg_w, meta = _aggregate_trade_impacts(
            post_set, baseline_trades, variant_trades, denom
        )

    contributors = [
        Post5dImpactContributor(
            instrument_id=iid,
            symbol=meta[iid][0],
            name=meta[iid][1],
            impact_pp=round(impact_pp, 6),
            weight_diff=round(agg_w.get(iid, 0.0), 8),
            window_start_date=post_dates[0],
            window_end_date=post_dates[-1],
            includes_divergence_day=False,
        )
        for iid, impact_pp in agg_pp.items()
        if abs(impact_pp) > _ZERO_TOL
    ]
    contributors.sort(key=lambda c: (-abs(c.impact_pp), c.instrument_id))
    return tuple(contributors)


def _signed_pp(value: float) -> str:
    return f"{value:+.3g}" if 0 < abs(value) < 0.005 else f"{value:+.2f}"


def _build_aligned_series(
    common_dates: list[str],
    base_map: dict[str, float],
    var_map: dict[str, float],
    significance_threshold_pp: float,
) -> tuple[list[DivergencePointSeriesItem], int | None]:
    # NAV is recorded in decimal units. Compare the two exact ratios, before
    # rendering, so an inclusive boundary stays distinct from either neighbour.
    threshold = Fraction(str(significance_threshold_pp))
    b0 = b_prev = Fraction(str(base_map[common_dates[0]]))
    v0 = v_prev = Fraction(str(var_map[common_dates[0]]))
    aligned: list[DivergencePointSeriesItem] = []
    first_div_idx: int | None = None
    for idx, dt in enumerate(common_dates):
        b_cur = Fraction(str(base_map[dt]))
        v_cur = Fraction(str(var_map[dt]))
        b_ret_rate = b_cur / b_prev - 1
        v_ret_rate = v_cur / v_prev - 1
        diff_pp = (v_ret_rate - b_ret_rate) * 100
        if first_div_idx is None and diff_pp and abs(diff_pp) >= threshold:
            first_div_idx = idx
        b_prev, v_prev = b_cur, v_cur
        aligned.append(
            DivergencePointSeriesItem(
                trade_date=dt,
                baseline_nav=base_map[dt],
                variant_nav=var_map[dt],
                baseline_daily_return_rate=float(b_ret_rate),
                variant_daily_return_rate=float(v_ret_rate),
                daily_return_diff_pp=float(diff_pp),
                cumulative_gap_pp=float((v_cur / v0 - b_cur / b0) * 100),
            )
        )
    return aligned, first_div_idx


def _validate_nav_series(
    points: Sequence[NavPointInput], label: str
) -> dict[str, float]:
    out: dict[str, float] = {}
    for pt in points:
        if not math.isfinite(pt.nav) or pt.nav <= 0.0:
            raise ValueError(
                f"{label} contains non-positive or non-finite NAV on {pt.trade_date}"
            )
        if pt.trade_date in out:
            raise ValueError(f"{label} contains duplicate trade_date: {pt.trade_date}")
        out[pt.trade_date] = pt.nav
    return out


def analyze_backtest_divergence(
    *,
    baseline_nav: Sequence[NavPointInput],
    variant_nav: Sequence[NavPointInput],
    baseline_trades: Sequence[TradeCostInput] = (),
    variant_trades: Sequence[TradeCostInput] = (),
    holding_impacts: Sequence[DailyHoldingImpactInput] = (),
    significance_threshold_pp: float = 0.15,
    post_window_days: int = 5,
    expected_trading_days: Sequence[str] | None = None,
) -> BacktestDivergenceAnalysis:
    """Scan two NAV curves for first divergence day & separate D0 vs post-5d impact."""
    if not math.isfinite(significance_threshold_pp) or significance_threshold_pp < 0.0:
        raise ValueError("significance_threshold_pp must be finite and >= 0")
    if post_window_days != 5:
        raise ValueError("post_window_days must be 5")

    base_map = _validate_nav_series(baseline_nav, "baseline_nav")
    var_map = _validate_nav_series(variant_nav, "variant_nav")
    common_dates = sorted(set(base_map) & set(var_map))
    missing_days: tuple[str, ...] = ()
    if len(common_dates) >= _MIN_COMMON_DATES:
        lo, hi = common_dates[0], common_dates[-1]
        missing = base_map.keys() ^ var_map.keys()
        if expected_trading_days is not None:
            missing.update(set(expected_trading_days).difference(common_dates))
        missing_days = tuple(sorted(d for d in missing if lo < d < hi))

    base_costs = _summarize_costs(baseline_trades)
    var_costs = _summarize_costs(variant_trades)
    cost_cmp = BacktestCostComparison(
        baseline=base_costs,
        variant=var_costs,
        delta=BacktestCostBreakdown(
            commission=round(var_costs.commission - base_costs.commission, 4),
            stamp_duty=round(var_costs.stamp_duty - base_costs.stamp_duty, 4),
            transfer_fee=round(var_costs.transfer_fee - base_costs.transfer_fee, 4),
            slippage=round(var_costs.slippage - base_costs.slippage, 4),
            total_cost=round(var_costs.total_cost - base_costs.total_cost, 4),
        ),
    )

    if len(common_dates) < _MIN_COMMON_DATES:
        msg = (
            "两版回测缺少共同交易日净值序列, 暂无法定位分歧日。"
            if not common_dates
            else (
                f"两版回测仅有 {len(common_dates)} 个共同交易日 "
                f"({common_dates[0]}), 至少需要 2 个交易日方可计算收益分歧。"
            )
        )
        return BacktestDivergenceAnalysis(
            is_coincident=False,
            summary_sentence=msg,
            first_divergence_date=None,
            same_day_return_diff_pp=None,
            post_5d_window_dates=(),
            post_5d_cumulative_diff_pp=None,
            post_5d_impact_contributors=(),
            cost_breakdown=cost_cmp,
            aligned_series=(),
            comparison_status="incomparable_no_overlap",
            common_date_count=len(common_dates),
            post_window_observed_days=0,
            missing_trading_days=missing_days,
        )

    if missing_days:
        return BacktestDivergenceAnalysis(
            is_coincident=False,
            summary_sentence=(
                f"共同区间 {common_dates[0]} 至 {common_dates[-1]} 内部缺少 "
                f"{len(missing_days)} 个必要交易日 ({missing_days[0]} 等), "
                "禁止跨缺失日压缩计算单日收益, 暂不可比较。"
            ),
            first_divergence_date=None,
            same_day_return_diff_pp=None,
            post_5d_window_dates=(),
            post_5d_cumulative_diff_pp=None,
            post_5d_impact_contributors=(),
            cost_breakdown=cost_cmp,
            aligned_series=(),
            comparison_status="incomparable_no_overlap",
            common_date_count=len(common_dates),
            post_window_observed_days=0,
            missing_trading_days=missing_days,
        )

    aligned, first_div_idx = _build_aligned_series(
        common_dates, base_map, var_map, significance_threshold_pp
    )
    if first_div_idx is None:
        thresh_label = (
            "单日收益差均为零"
            if significance_threshold_pp == 0.0
            else f"单日收益差绝对值均小于 {significance_threshold_pp} 个百分点"
        )
        return BacktestDivergenceAnalysis(
            is_coincident=True,
            summary_sentence=(
                f"共同区间 {common_dates[0]} 至 {common_dates[-1]} 无显著分歧"
                f"。{thresh_label}。"
            ),
            first_divergence_date=None,
            same_day_return_diff_pp=None,
            post_5d_window_dates=(),
            post_5d_cumulative_diff_pp=None,
            post_5d_impact_contributors=(),
            cost_breakdown=cost_cmp,
            aligned_series=tuple(aligned),
            comparison_status="coincident",
            common_date_count=len(common_dates),
            post_window_observed_days=0,
            missing_trading_days=(),
        )

    div_item = aligned[first_div_idx]
    div_date = div_item.trade_date
    same_day_diff_pp = div_item.daily_return_diff_pp
    post_slice = aligned[first_div_idx + 1 : first_div_idx + 1 + post_window_days]
    post_dates = tuple(item.trade_date for item in post_slice)
    is_full_window = len(post_dates) >= post_window_days

    if is_full_window:
        b_ratio = Fraction(str(base_map[post_dates[-1]])) / Fraction(
            str(base_map[div_date])
        )
        v_ratio = Fraction(str(var_map[post_dates[-1]])) / Fraction(
            str(var_map[div_date])
        )
        post_5d_cum_diff_pp: float | None = float((v_ratio - b_ratio) * 100)
    else:
        post_5d_cum_diff_pp = None

    contributors = _derive_post_5d_contributors(
        post_dates=post_dates,
        first_divergence_date=div_date,
        holding_impacts=holding_impacts,
        baseline_trades=baseline_trades,
        variant_trades=variant_trades,
        baseline_nav_on_d0=base_map[div_date],
    )
    status: ComparisonStatus = (
        "divergent" if is_full_window else "divergent_short_window"
    )
    summary = (
        f"首个显著分歧日为 {div_date}。"
        f"当日收益差 {_signed_pp(same_day_diff_pp)} 个百分点。"
    )
    if post_5d_cum_diff_pp is not None:
        summary += (
            f"后续 {len(post_dates)} 个交易日复合收益差 "
            f"{_signed_pp(post_5d_cum_diff_pp)} 个百分点。不含分歧当日。"
        )
    else:
        summary += (
            f"后续只有 {len(post_dates)}/{post_window_days} 个完整交易日。"
            "暂不计算五日收益差。"
        )
    unexplained_return_diff_pp: float | None = (
        round(
            post_5d_cum_diff_pp - sum(c.impact_pp for c in contributors),
            6,
        )
        if post_5d_cum_diff_pp is not None and contributors
        else None
    )
    return BacktestDivergenceAnalysis(
        is_coincident=False,
        summary_sentence=summary,
        first_divergence_date=div_date,
        same_day_return_diff_pp=same_day_diff_pp,
        post_5d_window_dates=post_dates,
        post_5d_cumulative_diff_pp=post_5d_cum_diff_pp,
        post_5d_impact_contributors=contributors,
        cost_breakdown=cost_cmp,
        aligned_series=tuple(aligned),
        comparison_status=status,
        common_date_count=len(common_dates),
        post_window_observed_days=len(post_dates),
        missing_trading_days=(),
        unexplained_return_diff_pp=unexplained_return_diff_pp,
    )
