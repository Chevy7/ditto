"""
Pure zero-I/O ETF asset-class rotation momentum, volatility, flow & NAV math.

Powers ``GET /api/v1/markets/etf-rotation`` and per-ETF lagged NAV premium
resolution over PIT-visible bar and NAV rows.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.etf_taxonomy import (
    ETFAssetClassGroup,
    classify_etf_record,
    resolve_etf_asset_class_group,
)
from ditto_kernel.query_clock import QueryClock
from ditto_kernel.reference import InstrumentMasterRow

__all__ = [
    "ETFRotationItemMetrics",
    "build_consistent_etf_price_series",
    "compute_annualized_vol_20d",
    "compute_etf_rotation_item_metrics",
    "compute_log_ols_slope_r2",
    "compute_trailing_return",
    "compute_ytd_return",
    "etf_ranking_bars",
    "etf_ranking_candidates",
    "latest_visible_etf_nav",
    "latest_visible_unit_nav_for_date",
    "resolve_lagged_etf_premium",
]

_ADJ_QUARANTINED_STATUS: Final[str] = "SUSPECT_JUMP"
_RET_5D_LOOKBACK: Final[int] = 5
_RET_20D_LOOKBACK: Final[int] = 20
_RET_60D_LOOKBACK: Final[int] = 60
_SLOPE_WINDOW: Final[int] = 20
_VOL_WINDOW: Final[int] = 20
_TRADING_DAYS_PER_YEAR: Final[float] = 252.0
_ETF_FLOW_WINDOW: Final[int] = 5
_MIN_YTD_POINTS: Final[int] = 2
_VARIANCE_EPS: Final[float] = 1e-18


def _safe_float(value: object) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        converted = float(value)
        return converted if math.isfinite(converted) else None
    return None


def _safe_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _post_close_date_visible(day: date, clock: QueryClock) -> bool:
    return (
        day <= clock.as_of_date
        if clock.phase == "POST_CLOSE"
        else day < clock.as_of_date
    )


def _bar_row_visible_at_clock(
    row: Mapping[str, object],
    clock: QueryClock | None,
) -> bool:
    if clock is None:
        return True
    td = row.get("trade_date")
    return _post_close_date_visible(td, clock) if isinstance(td, date) else True


def _nav_row_visible_at_clock(
    row: Mapping[str, object],
    clock: QueryClock | None,
) -> bool:
    if clock is None:
        return True
    nav_d = row.get("nav_as_of_date") or row.get("trade_date")
    if isinstance(nav_d, date) and not _post_close_date_visible(nav_d, clock):
        return False
    avail_d = row.get("available_date")
    if isinstance(avail_d, date) and avail_d > clock.as_of_date:
        return False
    nav_avail = row.get("nav_available_date")
    return not (
        avail_d is None
        and isinstance(nav_avail, date)
        and nav_avail >= clock.as_of_date
    )


def _share_visible_at_clock(
    row: Mapping[str, object],
    clock: QueryClock | None,
) -> bool:
    if clock is None:
        return True
    share_avail = row.get("share_available_date")
    return not (isinstance(share_avail, date) and share_avail > clock.as_of_date)


def _sorted_visible_nav_rows(
    history: Sequence[Mapping[str, object]],
    clock: QueryClock | None,
) -> list[Mapping[str, object]]:
    visible = [
        (idx, row)
        for idx, row in enumerate(history)
        if _nav_row_visible_at_clock(row, clock)
    ]
    has_dates = any(
        isinstance(r.get("nav_as_of_date") or r.get("trade_date"), date)
        for _, r in visible
    )
    if has_dates:

        def _sort_key(
            item: tuple[int, Mapping[str, object]],
        ) -> tuple[date, date, int]:
            idx, row = item
            raw_nav_d = row.get("nav_as_of_date") or row.get("trade_date")
            nav_d = raw_nav_d if isinstance(raw_nav_d, date) else date.min
            raw_avail = row.get("available_date") or row.get("nav_available_date")
            avail_d = raw_avail if isinstance(raw_avail, date) else date.min
            return (nav_d, avail_d, idx)

        visible.sort(key=_sort_key)
    return [row for _, row in visible]


def _latest_unit_nav_for_date(
    visible_nav_history: Sequence[Mapping[str, object]],
    target_date: date,
) -> float | None:
    for row in reversed(visible_nav_history):
        nav_d = row.get("nav_as_of_date") or row.get("trade_date")
        if nav_d != target_date:
            continue
        unit_nav = _safe_float(row.get("unit_nav"))
        if unit_nav is not None and unit_nav > 0.0:
            return unit_nav
    return None


def _coalesce_nav_share_rows(
    visible_nav_history: Sequence[Mapping[str, object]],
    *,
    clock: QueryClock | None,
) -> list[tuple[float | None, float | None]]:
    has_dates = any(
        isinstance(r.get("nav_as_of_date") or r.get("trade_date"), date)
        for r in visible_nav_history
    )
    if not has_dates:
        out: list[tuple[float | None, float | None]] = []
        for r in visible_nav_history:
            sh = (
                _safe_float(r.get("fund_shares"))
                if _share_visible_at_clock(r, clock)
                else None
            )
            nav_v = _safe_float(r.get("unit_nav"))
            out.append((sh, nav_v if (nav_v is not None and nav_v > 0.0) else None))
        return out
    by_date: dict[date, tuple[float | None, float | None]] = {}
    for r in visible_nav_history:
        nav_d = r.get("nav_as_of_date") or r.get("trade_date")
        if not isinstance(nav_d, date):
            continue
        prev_sh, prev_nav = by_date.get(nav_d, (None, None))
        sh = (
            _safe_float(r.get("fund_shares"))
            if _share_visible_at_clock(r, clock)
            else None
        )
        nav_v = _safe_float(r.get("unit_nav"))
        next_sh = sh if sh is not None else prev_sh
        next_nav = nav_v if (nav_v is not None and nav_v > 0.0) else prev_nav
        by_date[nav_d] = (next_sh, next_nav)
    return [by_date[d] for d in sorted(by_date)]


def latest_visible_unit_nav_for_date(
    history: Sequence[Mapping[str, object]],
    target_date: date,
    *,
    clock: QueryClock | None = None,
) -> float | None:
    """Return latest PIT-visible positive ``unit_nav`` matching ``target_date``."""
    return _latest_unit_nav_for_date(
        _sorted_visible_nav_rows(history, clock), target_date
    )


def latest_visible_etf_nav(
    history: Sequence[Mapping[str, object]],
    *,
    clock: QueryClock | None = None,
) -> tuple[date | None, float | None]:
    """Scan ETF NAV/bar rows for latest visible ``(nav_date, nav)``."""
    for row in reversed(_sorted_visible_nav_rows(history, clock)):
        nav_d = row.get("nav_as_of_date") or row.get("trade_date")
        unit_nav = _safe_float(row.get("unit_nav"))
        if isinstance(nav_d, date) and unit_nav is not None and unit_nav > 0.0:
            return nav_d, unit_nav
    return None, None


def resolve_lagged_etf_premium(
    history: Sequence[Mapping[str, object]],
    *,
    latest_close: float | None,
    latest_trade_date: date | None,
    existing_lagged_premium: float | None,
    clock: QueryClock | None = None,
) -> tuple[date | None, float | None]:
    """Resolve ``(nav_as_of_date, lagged_premium_rate)`` from PIT-visible ETF bars."""
    nav_as_of, latest_unit_nav = latest_visible_etf_nav(history, clock=clock)
    lagged_prem = existing_lagged_premium
    if (
        lagged_prem is None
        and latest_close is not None
        and latest_unit_nav is not None
        and latest_unit_nav > 0.0
        and nav_as_of is not None
        and latest_trade_date is not None
        and nav_as_of < latest_trade_date
    ):
        lagged_prem = (latest_close - latest_unit_nav) / latest_unit_nav
    return nav_as_of, lagged_prem


def compute_log_ols_slope_r2(prices: Sequence[float]) -> float | None:
    """Compute 20-day log-price OLS ``slope * R^2`` trend quality score."""
    if len(prices) < _SLOPE_WINDOW:
        return None
    window = prices[-_SLOPE_WINDOW:]
    if any(p <= 0.0 for p in window):
        return None
    y_vals = [math.log(p) for p in window]
    n = float(len(y_vals))
    x_mean = (n - 1.0) / 2.0
    y_mean = sum(y_vals) / n
    sxx = sum((i - x_mean) ** 2 for i in range(len(y_vals)))
    sxy = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(y_vals))
    syy = sum((y - y_mean) ** 2 for y in y_vals)
    if sxx <= _VARIANCE_EPS:
        return None
    slope = sxy / sxx
    if syy <= _VARIANCE_EPS:
        return 0.0
    r2 = (sxy * sxy) / (sxx * syy)
    return slope * r2


def compute_annualized_vol_20d(prices: Sequence[float]) -> float | None:
    """Compute 20-day annualized return volatility (252 trading-day convention)."""
    if len(prices) < _VOL_WINDOW + 1:
        return None
    window = prices[-(_VOL_WINDOW + 1) :]
    if any(p <= 0.0 for p in window):
        return None
    rets = [(window[i] / window[i - 1]) - 1.0 for i in range(1, len(window))]
    mean_r = sum(rets) / len(rets)
    variance = sum((r - mean_r) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(variance) * math.sqrt(_TRADING_DAYS_PER_YEAR)


def compute_trailing_return(prices: Sequence[float], lookback: int) -> float | None:
    """Compute ``lookback``-session trailing cumulative return."""
    if len(prices) <= lookback:
        return None
    base = prices[-(lookback + 1)]
    curr = prices[-1]
    if base <= 0.0 or curr <= 0.0:
        return None
    return (curr / base) - 1.0


def compute_ytd_return(dated_prices: Sequence[tuple[date, float]]) -> float | None:
    """Compute YTD return anchored to the last prior-year close when present."""
    if not dated_prices:
        return None
    latest_date, curr_price = dated_prices[-1]
    if curr_price <= 0.0:
        return None
    prev_year_prices = [
        p for d, p in dated_prices if d.year < latest_date.year and p > 0.0
    ]
    if prev_year_prices:
        return (curr_price / prev_year_prices[-1]) - 1.0
    curr_year_prices = [
        p for d, p in dated_prices if d.year == latest_date.year and p > 0.0
    ]
    if len(curr_year_prices) >= _MIN_YTD_POINTS:
        return (curr_price / curr_year_prices[0]) - 1.0
    return None


def etf_ranking_bars(bars: pl.DataFrame) -> pl.DataFrame:
    """
    Bound the first pass to ranking inputs from PIT-visible ETF bars.

    The last quote controls eligibility, even if invalid. Keep the last 21
    usable closes for 20-session return and slope, plus evidence of any older
    adjustment or jump. Losing either could admit a spurious raw-price trend.
    Full metrics for the selected instruments still require the original bars.
    """
    if bars.is_empty():
        return bars
    ordered = bars.sort(["instrument_id", "trade_date"], maintain_order=True)
    close = pl.col("close")
    factor = pl.col("adj_factor")
    usable = close.is_finite() & (close > 0)
    adjusted = usable & factor.is_finite() & (factor > 0)
    jump = pl.col("adj_status") == _ADJ_QUARANTINED_STATUS
    window = max(_RET_20D_LOOKBACK + 1, _SLOPE_WINDOW)
    row = pl.col("_row")
    positions = (
        ordered.with_row_index("_row")
        .group_by("instrument_id")
        .agg(
            row.filter(usable).tail(window).alias("prices"),
            row.filter(adjusted).last().alias("basis"),
            row.filter(jump).last().alias("jump"),
            row.last().alias("quote"),
        )
    )
    keep = (
        positions.select(
            pl.concat_list("prices", "basis", "jump", "quote").alias("rows")
        )
        .get_column("rows")
        .explode()
        .drop_nulls()
        .unique()
        .sort()
    )
    return ordered[keep]


def _consistent_prices(
    closes: list[float], adjustments: list[float | None]
) -> list[float]:
    """Use raw closes only if no usable close ever had an adjustment."""
    if all(adj is None for adj in adjustments):
        return closes
    suffix: list[float] = []
    for close, adj in zip(reversed(closes), reversed(adjustments), strict=True):
        if adj is None:
            break
        suffix.append(close * adj)
    suffix.reverse()
    return suffix


def etf_ranking_candidates(
    ranked: pl.DataFrame, day: date, *, limit: int
) -> tuple[int, set[int]]:
    """
    Count current quotes and retain every possible winner including ties.

    Input is the chronological PIT window from etf_ranking_bars. Only the
    original rotation calculation resolves ties by group, slope, amount and ID.
    """
    close = pl.col("close")
    factor = pl.col("adj_factor")
    usable = close.is_finite() & (close > 0) & pl.col("trade_date").is_not_null()
    current = (
        ranked.group_by("instrument_id")
        .agg(
            ((pl.col("trade_date") == day) & usable).last().alias("quoted"),
            (pl.col("adj_status").cast(pl.String).fill_null("") != "OK")
            .any()
            .alias("bad_adj"),
            close.filter(usable).alias("closes"),
            pl.when(factor.is_finite() & (factor > 0))
            .then(factor)
            .filter(usable)
            .alias("factors"),
        )
        .filter("quoted")
    )
    scores: dict[int, float] = {}
    for iid, _, bad_adj, closes, factors in current.iter_rows():
        rate = (
            None
            if bad_adj
            else compute_trailing_return(
                _consistent_prices(closes, factors), _RET_20D_LOOKBACK
            )
        )
        if rate is not None and math.isfinite(rate):
            scores[iid] = rate
    if len(scores) <= limit:
        return current.height, set(scores)
    cutoff = sorted(scores.values(), reverse=True)[limit - 1]
    return current.height, {iid for iid, rate in scores.items() if rate >= cutoff}


def build_consistent_etf_price_series(
    history: Sequence[Mapping[str, object]],
) -> list[tuple[date, float]]:
    """Build contiguous adjusted-close suffix (or raw-close series if unadjusted)."""
    days: list[date] = []
    closes: list[float] = []
    adjustments: list[float | None] = []
    for row in history:
        td = row.get("trade_date")
        c_v = _safe_float(row.get("close"))
        adj_v = _safe_float(row.get("adj_factor"))
        if not isinstance(td, date) or c_v is None or c_v <= 0.0:
            continue
        pos_adj = adj_v if (adj_v is not None and adj_v > 0.0) else None
        days.append(td)
        closes.append(c_v)
        adjustments.append(pos_adj)
    prices = _consistent_prices(closes, adjustments)
    return list(zip(days[len(days) - len(prices) :], prices, strict=True))


@dataclass(frozen=True, slots=True)
class ETFRotationItemMetrics:
    """Computed per-ETF rotation metrics ready for view DTO projection."""

    instrument_id: int
    ticker: str
    name: str
    asset_class_group: ETFAssetClassGroup
    raw_etf_category: str | None
    trade_date: date | None
    close: float | None
    daily_return_rate: float | None
    amount: float | None
    return_5d: float | None
    return_20d: float | None
    return_60d: float | None
    return_ytd: float | None
    slope_r2_20d: float | None
    vol_20d: float | None
    net_flow_5d_cny: float | None
    share_change_5d: float | None
    nav_premium_rate: float | None
    lagged_premium_rate: float | None
    nav_lag_days: int
    nav_as_of_date: date | None
    settlement_cycle: int | None
    price_limit_rate: float | None
    adj_status: str | None


def compute_etf_rotation_item_metrics(
    *,
    instrument_id: int,
    meta: InstrumentMasterRow | None,
    history: Sequence[Mapping[str, object]],
    nav_history: Sequence[Mapping[str, object]] = (),
    clock: QueryClock | None = None,
) -> ETFRotationItemMetrics:
    """Compute momentum, slope*R^2, vol, 5D share flow & NAV premium for one ETF."""
    visible_history = (
        [r for r in history if _bar_row_visible_at_clock(r, clock)]
        if clock is not None
        else list(history)
    )
    visible_nav_history = _sorted_visible_nav_rows(nav_history, clock)
    latest = visible_history[-1] if visible_history else None
    code = (
        meta.vendor_code
        if meta is not None
        else (
            str(latest["ticker"])
            if latest and latest.get("ticker")
            else str(instrument_id)
        )
    )
    name = meta.name if meta is not None else code
    raw_cat = (
        meta.etf_category
        if meta is not None and meta.etf_category
        else (
            str(latest["etf_category"])
            if latest and latest.get("etf_category")
            else None
        )
    )
    asset_group = resolve_etf_asset_class_group(raw_cat, ticker=code, name=name)
    inferred = classify_etf_record(ticker=code, name=name)

    latest_cycle = (
        _safe_int(latest.get("settlement_cycle")) if latest is not None else None
    )
    settlement_cycle = (
        latest_cycle
        if latest_cycle is not None
        else (
            meta.settlement_cycle
            if meta is not None and meta.settlement_cycle is not None
            else inferred.settlement_cycle
        )
    )
    price_limit_rate = (
        _safe_float(latest.get("price_limit_rate"))
        if latest and latest.get("price_limit_rate") is not None
        else (
            meta.price_limit_rate
            if meta is not None and meta.price_limit_rate is not None
            else inferred.price_limit_rate
        )
    )
    nav_lag_days = (
        meta.nav_lag_days
        if meta is not None and meta.nav_lag_days is not None
        else inferred.nav_lag_days
    )

    if latest is None:
        return ETFRotationItemMetrics(
            instrument_id=instrument_id,
            ticker=code,
            name=name,
            asset_class_group=asset_group,
            raw_etf_category=raw_cat,
            trade_date=None,
            close=None,
            daily_return_rate=None,
            amount=None,
            return_5d=None,
            return_20d=None,
            return_60d=None,
            return_ytd=None,
            slope_r2_20d=None,
            vol_20d=None,
            net_flow_5d_cny=None,
            share_change_5d=None,
            nav_premium_rate=None,
            lagged_premium_rate=None,
            nav_lag_days=nav_lag_days,
            nav_as_of_date=None,
            settlement_cycle=settlement_cycle,
            price_limit_rate=price_limit_rate,
            adj_status=None,
        )

    td_raw = latest.get("trade_date")
    trade_date = td_raw if isinstance(td_raw, date) else None
    close_v = _safe_float(latest.get("close"))
    pre_v = _safe_float(latest.get("pre_close"))
    daily_return_rate = (
        ((close_v - pre_v) / pre_v)
        if (close_v is not None and pre_v is not None and pre_v > 0.0)
        else None
    )
    amt_v = _safe_float(latest.get("amount"))
    adj_status = (
        str(latest["adj_status"]) if latest.get("adj_status") is not None else None
    )
    is_quarantined = any(
        str(r.get("adj_status") or "") == _ADJ_QUARANTINED_STATUS
        for r in visible_history
    )
    has_non_ok_adj = any(
        str(r.get("adj_status") or "") != "OK" for r in visible_history
    )

    dated_adj_prices = (
        build_consistent_etf_price_series(visible_history)
        if not is_quarantined and not has_non_ok_adj
        else []
    )
    prices_only = [p for _, p in dated_adj_prices]

    share_vals: list[float] = []
    flow_vals: list[float] = []
    prev_share: float | None = None
    for sh, nav_v in _coalesce_nav_share_rows(visible_nav_history, clock=clock):
        if sh is None:
            continue
        if prev_share is not None:
            delta = sh - prev_share
            share_vals.append(delta)
            if nav_v is not None and nav_v > 0.0:
                flow_vals.append(delta * nav_v)
        prev_share = sh
    flow_vals = flow_vals[-_ETF_FLOW_WINDOW:]
    share_vals = share_vals[-_ETF_FLOW_WINDOW:]

    nav_as_of_date, lagged_prem = resolve_lagged_etf_premium(
        visible_nav_history,
        latest_close=close_v,
        latest_trade_date=trade_date,
        existing_lagged_premium=None,
        clock=clock,
    )
    nav_prem: float | None = None
    if nav_lag_days == 0:
        if lagged_prem is not None:
            nav_prem = lagged_prem
            lagged_prem = None
        elif (
            visible_nav_history
            and nav_as_of_date is not None
            and trade_date is not None
            and nav_as_of_date == trade_date
            and close_v is not None
        ):
            latest_nav = _latest_unit_nav_for_date(visible_nav_history, nav_as_of_date)
            if latest_nav is not None and latest_nav > 0.0:
                nav_prem = (close_v - latest_nav) / latest_nav

    return ETFRotationItemMetrics(
        instrument_id=instrument_id,
        ticker=code,
        name=name,
        asset_class_group=asset_group,
        raw_etf_category=raw_cat,
        trade_date=trade_date,
        close=close_v,
        daily_return_rate=daily_return_rate,
        amount=amt_v,
        return_5d=compute_trailing_return(prices_only, _RET_5D_LOOKBACK),
        return_20d=compute_trailing_return(prices_only, _RET_20D_LOOKBACK),
        return_60d=compute_trailing_return(prices_only, _RET_60D_LOOKBACK),
        return_ytd=compute_ytd_return(dated_adj_prices),
        slope_r2_20d=compute_log_ols_slope_r2(prices_only),
        vol_20d=compute_annualized_vol_20d(prices_only),
        net_flow_5d_cny=sum(flow_vals) if flow_vals else None,
        share_change_5d=sum(share_vals) if share_vals else None,
        nav_premium_rate=nav_prem,
        lagged_premium_rate=lagged_prem,
        nav_lag_days=nav_lag_days,
        nav_as_of_date=nav_as_of_date,
        settlement_cycle=settlement_cycle,
        price_limit_rate=price_limit_rate,
        adj_status=_ADJ_QUARANTINED_STATUS if is_quarantined else adj_status,
    )
