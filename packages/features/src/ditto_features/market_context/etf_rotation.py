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
    "latest_visible_etf_nav",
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


def latest_visible_etf_nav(
    history: Sequence[Mapping[str, object]],
    *,
    clock: QueryClock | None = None,
) -> tuple[date | None, float | None]:
    """Reverse-scan ETF NAV/bar rows for latest visible ``(nav_date, nav)``."""
    for row in reversed(history):
        nav_d = row.get("nav_as_of_date") or row.get("trade_date")
        unit_nav = _safe_float(row.get("unit_nav"))
        if clock is not None:
            avail_d = row.get("available_date")
            nav_avail = row.get("nav_available_date")
            if isinstance(avail_d, date) and avail_d > clock.as_of_date:
                continue
            if (
                avail_d is None
                and isinstance(nav_avail, date)
                and nav_avail >= clock.as_of_date
            ):
                continue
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


def build_consistent_etf_price_series(
    history: Sequence[Mapping[str, object]],
) -> list[tuple[date, float]]:
    """Build contiguous adjusted-close suffix (or raw-close series if unadjusted)."""
    valid_rows: list[tuple[date, float, float | None]] = []
    for row in history:
        td = row.get("trade_date")
        c_v = _safe_float(row.get("close"))
        adj_v = _safe_float(row.get("adj_factor"))
        if not isinstance(td, date) or c_v is None or c_v <= 0.0:
            continue
        pos_adj = adj_v if (adj_v is not None and adj_v > 0.0) else None
        valid_rows.append((td, c_v, pos_adj))
    if not valid_rows:
        return []
    if all(adj is None for _, _, adj in valid_rows):
        return [(td, c_v) for td, c_v, _ in valid_rows]
    suffix: list[tuple[date, float]] = []
    for td, c_v, adj_v in reversed(valid_rows):
        if adj_v is None:
            break
        suffix.append((td, c_v * adj_v))
    suffix.reverse()
    return suffix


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
    latest = history[-1] if history else None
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
        str(r.get("adj_status") or "") == _ADJ_QUARANTINED_STATUS for r in history
    )

    dated_adj_prices = (
        build_consistent_etf_price_series(history) if not is_quarantined else []
    )
    prices_only = [p for _, p in dated_adj_prices]

    share_vals: list[float] = []
    flow_vals: list[float] = []
    prev_share: float | None = None
    for r in nav_history:
        sh = _safe_float(r.get("fund_shares"))
        if sh is None:
            continue
        if prev_share is not None:
            delta = sh - prev_share
            share_vals.append(delta)
            nav_v = _safe_float(r.get("unit_nav"))
            if nav_v is not None and nav_v > 0.0:
                flow_vals.append(delta * nav_v)
        prev_share = sh
    flow_vals = flow_vals[-_ETF_FLOW_WINDOW:]
    share_vals = share_vals[-_ETF_FLOW_WINDOW:]

    nav_as_of_date, lagged_prem = resolve_lagged_etf_premium(
        nav_history,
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
            nav_history
            and nav_as_of_date is not None
            and trade_date is not None
            and nav_as_of_date == trade_date
            and close_v is not None
        ):
            latest_nav = _safe_float(nav_history[-1].get("unit_nav"))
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
