"""Pure zero-I/O backtest multi-run first-divergence-day & 4-item cost analyzer."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

__all__ = [
    "BacktestCostBreakdown",
    "BacktestCostComparison",
    "BacktestDivergenceAnalysis",
    "DailyHoldingImpactInput",
    "DivergencePointSeriesItem",
    "NavPointInput",
    "Post5dImpactContributor",
    "TradeCostInput",
    "analyze_backtest_divergence",
]

_ZERO_TOL = 1e-9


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
    same_day_return_diff_pp: float
    post_5d_window_dates: tuple[str, ...]
    post_5d_cumulative_diff_pp: float
    post_5d_impact_contributors: tuple[Post5dImpactContributor, ...]
    cost_breakdown: BacktestCostComparison
    aligned_series: tuple[DivergencePointSeriesItem, ...]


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


def _build_aligned_series(
    common_dates: list[str],
    base_map: dict[str, float],
    var_map: dict[str, float],
    significance_threshold_pp: float,
) -> tuple[list[DivergencePointSeriesItem], int | None]:
    b0 = base_map[common_dates[0]]
    v0 = var_map[common_dates[0]]
    aligned: list[DivergencePointSeriesItem] = []
    first_div_idx: int | None = None
    for idx, dt in enumerate(common_dates):
        b_cur = base_map[dt]
        v_cur = var_map[dt]
        if idx == 0:
            b_ret_rate = 0.0
            v_ret_rate = 0.0
        else:
            b_prev = base_map[common_dates[idx - 1]]
            v_prev = var_map[common_dates[idx - 1]]
            b_ret_rate = ((b_cur - b_prev) / b_prev) if b_prev > 0.0 else 0.0
            v_ret_rate = ((v_cur - v_prev) / v_prev) if v_prev > 0.0 else 0.0
        diff_pp = (v_ret_rate - b_ret_rate) * 100.0
        b_cum = ((b_cur / b0) - 1.0) * 100.0 if b0 > 0.0 else 0.0
        v_cum = ((v_cur / v0) - 1.0) * 100.0 if v0 > 0.0 else 0.0
        if first_div_idx is None and abs(diff_pp) >= significance_threshold_pp:
            first_div_idx = idx
        aligned.append(
            DivergencePointSeriesItem(
                trade_date=dt,
                baseline_nav=round(b_cur, 6),
                variant_nav=round(v_cur, 6),
                baseline_daily_return_rate=round(b_ret_rate, 8),
                variant_daily_return_rate=round(v_ret_rate, 8),
                daily_return_diff_pp=round(diff_pp, 6),
                cumulative_gap_pp=round(v_cum - b_cum, 6),
            )
        )
    return aligned, first_div_idx


def analyze_backtest_divergence(
    *,
    baseline_nav: Sequence[NavPointInput],
    variant_nav: Sequence[NavPointInput],
    baseline_trades: Sequence[TradeCostInput] = (),
    variant_trades: Sequence[TradeCostInput] = (),
    holding_impacts: Sequence[DailyHoldingImpactInput] = (),
    significance_threshold_pp: float = 0.15,
    post_window_days: int = 5,
) -> BacktestDivergenceAnalysis:
    """Scan two NAV curves for first divergence day & separate D0 vs post-5d impact."""
    if significance_threshold_pp < 0.0:
        raise ValueError("significance_threshold_pp must be >= 0")
    if post_window_days < 1:
        raise ValueError("post_window_days must be >= 1")

    base_map = {p.trade_date: p.nav for p in baseline_nav if math.isfinite(p.nav)}
    var_map = {p.trade_date: p.nav for p in variant_nav if math.isfinite(p.nav)}
    common_dates = sorted(set(base_map) & set(var_map))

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

    if not common_dates:
        return BacktestDivergenceAnalysis(
            is_coincident=True,
            summary_sentence="两版回测缺少共同交易日净值序列, 暂无法定位分歧日。",
            first_divergence_date=None,
            same_day_return_diff_pp=0.0,
            post_5d_window_dates=(),
            post_5d_cumulative_diff_pp=0.0,
            post_5d_impact_contributors=(),
            cost_breakdown=cost_cmp,
            aligned_series=(),
        )

    aligned, first_div_idx = _build_aligned_series(
        common_dates, base_map, var_map, significance_threshold_pp
    )
    if first_div_idx is None:
        return BacktestDivergenceAnalysis(
            is_coincident=True,
            summary_sentence=(
                f"共同区间 {common_dates[0]} 至 {common_dates[-1]} 净值走势高度重合"
                f" (单日收益差均小于 {significance_threshold_pp:.2f} pp)。"
            ),
            first_divergence_date=None,
            same_day_return_diff_pp=0.0,
            post_5d_window_dates=(),
            post_5d_cumulative_diff_pp=0.0,
            post_5d_impact_contributors=(),
            cost_breakdown=cost_cmp,
            aligned_series=tuple(aligned),
        )

    div_item = aligned[first_div_idx]
    div_date = div_item.trade_date
    same_day_diff_pp = div_item.daily_return_diff_pp
    post_slice = aligned[first_div_idx + 1 : first_div_idx + 1 + post_window_days]
    post_dates = tuple(item.trade_date for item in post_slice)

    if post_slice:
        b_start, v_start = base_map[div_date], var_map[div_date]
        b_end, v_end = base_map[post_dates[-1]], var_map[post_dates[-1]]
        b_post = ((b_end / b_start) - 1.0) * 100.0 if b_start > 0.0 else 0.0
        v_post = ((v_end / v_start) - 1.0) * 100.0 if v_start > 0.0 else 0.0
        post_5d_cum_diff_pp = round(v_post - b_post, 6)
    else:
        post_5d_cum_diff_pp = 0.0

    contributors = _derive_post_5d_contributors(
        post_dates=post_dates,
        first_divergence_date=div_date,
        holding_impacts=holding_impacts,
        baseline_trades=baseline_trades,
        variant_trades=variant_trades,
        baseline_nav_on_d0=base_map[div_date],
    )
    summary = (
        f"首个显著分歧日为 {div_date}: 分歧当日收益差 {same_day_diff_pp:+.2f} pp"
        f" (后续 {len(post_dates)} 个交易日独立累计差 {post_5d_cum_diff_pp:+.2f} pp, "
        "口径严格分离、不可直接相加)。"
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
    )
