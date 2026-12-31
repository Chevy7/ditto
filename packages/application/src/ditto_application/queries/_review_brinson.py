"""Assemble a PIT Brinson comparison and disclose the benchmark actually used."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from ditto_analysis.review_cockpit.brinson import (
    BrinsonBucketInput,
    BrinsonPeriodInput,
)
from ditto_data.services.lake_market_lookup import (
    latest_series_value_on_or_before,
    load_adjusted_close_series,
    load_index_weights_history,
    load_industry_history_intervals,
    load_raw_close_series,
    resolve_industry_on,
)
from ditto_kernel.query_clock import QueryClock
from ditto_portfolio.account_projection import (
    PortfolioSnapshot,
)
from ditto_portfolio.ledger_capital import LedgerMovement

from ditto_application.queries._lake_frames import shift_date_clamped
from ditto_application.queries._review_cockpit_attribution import (
    ATTRIBUTION_EPS,
    PRICE_LOOKBACK_DAYS,
    BrinsonAssemblyContext,
    build_subperiod_pairs,
    day_external_inflow,
    index_baskets_by_visibility,
    instrument_performance,
    prices_on_day,
    visible_basket_for_day,
)

__all__ = [
    "BrinsonPeriodsResult",
    "benchmark_description",
    "build_multi_period_brinson_inputs",
]


@dataclass(frozen=True, slots=True)
class BrinsonPeriodsResult:
    """Assembled multi-period Carino inputs plus honest benchmark caliber."""

    periods: tuple[BrinsonPeriodInput, ...]
    benchmark_index_code: str
    benchmark_caliber: Literal["index_weights", "equal_weight_fallback"]
    benchmark_fallback_reason: str | None


def _build_day_portfolio_buckets(
    *,
    open_snap: PortfolioSnapshot,
    end_snap: PortfolioSnapshot,
    day_events: Sequence[LedgerMovement],
    ind_intervals: Mapping[int, Sequence[tuple[date, date | None, str]]],
    curr_d: date,
) -> tuple[BrinsonBucketInput, ...] | None:
    nav_basis = float(open_snap.total_value) + max(day_external_inflow(day_events), 0.0)
    if nav_basis <= ATTRIBUTION_EPS:
        return None
    ind_cap: dict[str, float] = {}
    ind_pnl: dict[str, float] = {}
    unallocated = 0.0
    for item in instrument_performance(open_snap, end_snap, day_events):
        if item.capital <= ATTRIBUTION_EPS:
            # Post-sale price corrections or dividends have no security return base.
            unallocated += item.pnl
            continue
        ind = resolve_industry_on(ind_intervals, item.instrument_id, curr_d)
        ind_cap[ind] = ind_cap.get(ind, 0.0) + item.capital
        ind_pnl[ind] = ind_pnl.get(ind, 0.0) + item.pnl

    sum_ind_cap = sum(ind_cap.values())
    if sum_ind_cap <= nav_basis + ATTRIBUTION_EPS:
        buckets = [
            BrinsonBucketInput(
                bucket=ind,
                weight=cap_w / nav_basis,
                period_return=ind_pnl[ind] / cap_w,
            )
            for ind, cap_w in sorted(ind_cap.items())
            if cap_w > ATTRIBUTION_EPS
        ]
    else:
        # Full/partial same-day rebalance recycles proceeds: keep exact daily
        # portfolio return (sum(w * r) == total_pnl / nav_basis) without halving!
        min_cash = max(
            0.0, min(float(open_snap.cash.total), float(end_snap.cash.total))
        )
        invested_frac = max(0.0, min(1.0, 1.0 - min_cash / nav_basis))
        if invested_frac <= ATTRIBUTION_EPS:
            invested_frac = 1.0
        buckets = []
        for ind, cap_w in sorted(ind_cap.items()):
            if cap_w <= ATTRIBUTION_EPS:
                continue
            w_ind = invested_frac * (cap_w / sum_ind_cap)
            denom = w_ind * nav_basis
            buckets.append(
                BrinsonBucketInput(
                    bucket=ind,
                    weight=w_ind,
                    period_return=(ind_pnl[ind] / denom)
                    if denom > ATTRIBUTION_EPS
                    else 0.0,
                )
            )
    cash_w = max(0.0, 1.0 - sum(b.weight for b in buckets))
    if cash_w > ATTRIBUTION_EPS:
        label = "现金及未分配损益" if abs(unallocated) > ATTRIBUTION_EPS else "Cash"
        buckets.append(
            BrinsonBucketInput(label, cash_w, unallocated / (nav_basis * cash_w))
        )
    elif abs(unallocated) > ATTRIBUTION_EPS:
        # No residual weight. Preserve NAV without attributing the adjustment
        # to a currently held security or inventing a zero-capital return.
        total_return = (sum(ind_pnl.values()) + unallocated) / nav_basis
        return (
            BrinsonBucketInput(
                "组合总收益含未分配损益 · 当日行业拆分不可用", 1.0, total_return
            ),
        )
    return tuple(buckets)


def _benchmark_change(
    series: Sequence[tuple[date, float]], prev_d: date, curr_d: date
) -> tuple[float, bool] | None:
    """Keep PIT marks, but distinguish one carried quote from two equal prints."""
    end = bisect_right(series, curr_d, key=lambda point: point[0])
    if not end:
        return None
    day, close = series[end - 1]
    if not math.isfinite(close) or close <= ATTRIBUTION_EPS:
        return None
    if day <= prev_d:
        return 0.0, False
    previous = latest_series_value_on_or_before(series, prev_d)
    if previous is None or not math.isfinite(previous) or previous <= ATTRIBUTION_EPS:
        return None
    return (close - previous) / previous, True


def _build_day_index_benchmark_buckets(
    *,
    basket: Mapping[int, float] | None,
    adj_closes: Mapping[int, Sequence[tuple[date, float]]],
    ind_intervals: Mapping[int, Sequence[tuple[date, date | None, str]]],
    prev_d: date,
    curr_d: date,
) -> tuple[tuple[BrinsonBucketInput, ...] | None, str | None, bool]:
    if not basket:
        return None, "no_pit_visible_index_weights", False
    observed = False
    ind_w: dict[str, float] = {}
    ind_wr: dict[str, float] = {}
    for iid, w in basket.items():
        if w <= ATTRIBUTION_EPS:
            continue
        change = _benchmark_change(adj_closes.get(iid, ()), prev_d, curr_d)
        if change is None:
            continue
        ret, fresh = change
        observed |= fresh
        ind = resolve_industry_on(ind_intervals, iid, curr_d)
        ind_w[ind] = ind_w.get(ind, 0.0) + w
        ind_wr[ind] = ind_wr.get(ind, 0.0) + w * ret

    covered_w = sum(ind_w.values())
    if covered_w <= ATTRIBUTION_EPS:
        return None, "index_constituent_prices_missing", False
    buckets = tuple(
        BrinsonBucketInput(
            bucket=ind,
            weight=w / covered_w,
            period_return=ind_wr[ind] / w,
        )
        for ind, w in sorted(ind_w.items())
        if w > ATTRIBUTION_EPS
    )
    return buckets, None, observed


def _build_day_equal_weight_fallback_buckets(
    *,
    adj_closes: Mapping[int, Sequence[tuple[date, float]]],
    ind_intervals: Mapping[int, Sequence[tuple[date, date | None, str]]],
    prev_d: date,
    curr_d: date,
) -> tuple[tuple[BrinsonBucketInput, ...], bool]:
    observed = False
    univ_rets: dict[str, list[float]] = {}
    for iid, series in adj_closes.items():
        change = _benchmark_change(series, prev_d, curr_d)
        if change is not None:
            ret, fresh = change
            observed |= fresh
            ind = resolve_industry_on(ind_intervals, iid, curr_d)
            univ_rets.setdefault(ind, []).append(ret)
    bench_ret = {ind: sum(vals) / len(vals) for ind, vals in univ_rets.items() if vals}
    # The benchmark depends only on observable market prices. Portfolio-only
    # cash, corrections and industries without quotes cannot provide its returns.
    bench_inds = sorted(bench_ret)
    if not bench_inds:
        return (), False
    bw = 1.0 / len(bench_inds)
    return tuple(
        BrinsonBucketInput(
            bucket=ind,
            weight=bw,
            period_return=bench_ret[ind],
        )
        for ind in bench_inds
    ), observed


def _coverage(
    total: int,
    reasons: Counter[str],
    cash: int,
    carried: int,
) -> str | None:
    """Encode mutually exclusive methods, then freshness and reasons as subsets."""
    fallback = reasons.total()
    if not fallback and not carried:
        return None
    if not cash and not carried and fallback == total and len(reasons) == 1:
        # Preserve single-reason, full-window summaries read by existing exports.
        return f"{next(iter(reasons))}({total}/{total} periods)"
    counts = (
        ("cash_proxy_missing_prices", cash),
        ("equal_weight_fallback", fallback - cash),
        ("index_weights", total - fallback),
        ("previous_prices_only", carried),
        *sorted(reasons.items()),
    )
    return "+".join(
        f"{code}({count}/{total} periods)" for code, count in counts if count
    )


def benchmark_description(caliber: str, reason: str | None) -> str:
    """Render the same composition on both Markdown report surfaces."""
    if not reason:
        return caliber
    descriptions = {
        "cash_proxy_missing_prices": "个时段以零收益现金代理 (缺少可用市场行情)",
        "equal_weight_fallback": "个时段采用行业等权",
        "index_weights": "个时段采用指数权重",
        "previous_prices_only": "个时段仅沿用前值",
        "no_pit_visible_index_weights": "个时段无当时可见的指数权重",
        "index_weights_missing": "个时段指数成分权重缺失",
        "index_constituent_prices_missing": "个时段指数成分股价格缺失",
    }
    if "+" not in reason:
        return f"{caliber} · {reason}"
    labels = []
    for part in reason.split("+"):
        code, _, detail = part.partition("(")
        if code not in descriptions:
            return f"{caliber} · {reason}"
        count = detail.removesuffix(" periods)")
        prefix = ""
        if code == "previous_prices_only":
            prefix = "其中 "
        elif code not in {
            "cash_proxy_missing_prices",
            "equal_weight_fallback",
            "index_weights",
        }:
            prefix = "降级原因 "
        labels.append(f"{prefix}{count} {descriptions[code]}")
    return " · ".join(labels)


def build_multi_period_brinson_inputs(
    ctx: BrinsonAssemblyContext,
) -> BrinsonPeriodsResult:
    """Assemble PIT multi-period Carino Brinson inputs using real index weights."""
    end_clock = QueryClock.post_close(ctx.end_date)
    ind_intervals = load_industry_history_intervals(ctx.lake_query, clock=end_clock)
    iw_history = load_index_weights_history(
        ctx.lake_query,
        index_code=ctx.benchmark_index_code,
        clock=end_clock,
    )
    visible_baskets = index_baskets_by_visibility(
        iw_history=iw_history, reference_store=ctx.reference_store
    )
    lookback_start = shift_date_clamped(ctx.start_date, -PRICE_LOOKBACK_DAYS)
    adj_closes = load_adjusted_close_series(
        ctx.lake_query,
        instrument_ids=None,
        start_date=lookback_start,
        clock=end_clock,
    )
    acct_iids = sorted(
        {
            int(e.instrument_id)
            for e in ctx.visible_events
            if e.instrument_id is not None
        }
    )
    raw_closes = (
        load_raw_close_series(
            ctx.lake_query,
            instrument_ids=acct_iids,
            start_date=lookback_start,
            clock=end_clock,
        )
        if acct_iids
        else {}
    )
    trading_days = ctx.reference_store.list_trading_days(ctx.start_date, ctx.end_date)
    pairs = build_subperiod_pairs(
        trading_days=trading_days,
        adj_closes=adj_closes,
        start_date=ctx.start_date,
        end_date=ctx.end_date,
    )

    periods: list[BrinsonPeriodInput] = []
    fallback_reasons: Counter[str] = Counter()
    cash_proxy_days = 0
    carried_days = 0
    for prev_d, curr_d in pairs:
        if ctx.valuation_series is not None:
            open_prices = ctx.valuation_series.prices_on(
                prev_d, instrument_ids=acct_iids, include_reference=False
            ).priced_map
            end_prices = ctx.valuation_series.prices_on(
                curr_d, instrument_ids=acct_iids, include_reference=False
            ).priced_map
        else:
            open_prices = prices_on_day(raw_closes, acct_iids, prev_d)
            end_prices = prices_on_day(raw_closes, acct_iids, curr_d)
        open_snap = ctx.rebuilder.rebuild(
            account=ctx.account,
            events=ctx.visible_events,
            as_of=prev_d.isoformat(),
            valuation_prices=open_prices,
        )
        end_snap = ctx.rebuilder.rebuild(
            account=ctx.account,
            events=ctx.visible_events,
            as_of=curr_d.isoformat(),
            valuation_prices=end_prices,
        )
        if not open_snap.valuation_complete or not end_snap.valuation_complete:
            continue
        day_events = ctx.movements_between(prev_d, curr_d)
        p_buckets = _build_day_portfolio_buckets(
            open_snap=open_snap,
            end_snap=end_snap,
            day_events=day_events,
            ind_intervals=ind_intervals,
            curr_d=curr_d,
        )
        if p_buckets is None:
            continue
        basket = visible_basket_for_day(visible_baskets, curr_d)
        b_buckets, fb_reason, observed = _build_day_index_benchmark_buckets(
            basket=basket,
            adj_closes=adj_closes,
            ind_intervals=ind_intervals,
            prev_d=prev_d,
            curr_d=curr_d,
        )
        if b_buckets is None:
            fallback_reasons[fb_reason or "index_weights_missing"] += 1
            b_buckets, observed = _build_day_equal_weight_fallback_buckets(
                adj_closes=adj_closes,
                ind_intervals=ind_intervals,
                prev_d=prev_d,
                curr_d=curr_d,
            )
        if not b_buckets:
            cash_proxy_days += 1
            b_buckets = (BrinsonBucketInput("Cash", 1.0, 0.0),)
        elif not observed:
            carried_days += 1
        periods.append(
            BrinsonPeriodInput(
                period_label=curr_d.isoformat(),
                portfolio=p_buckets,
                benchmark=b_buckets,
            )
        )

    if not periods:
        return BrinsonPeriodsResult(
            periods=(),
            benchmark_index_code=ctx.benchmark_index_code,
            benchmark_caliber="equal_weight_fallback",
            benchmark_fallback_reason="no_active_portfolio_periods",
        )
    reason_text = _coverage(
        len(periods), fallback_reasons, cash=cash_proxy_days, carried=carried_days
    )
    return BrinsonPeriodsResult(
        periods=tuple(periods),
        benchmark_index_code=ctx.benchmark_index_code,
        benchmark_caliber="equal_weight_fallback"
        if fallback_reasons
        else "index_weights",
        benchmark_fallback_reason=reason_text,
    )
