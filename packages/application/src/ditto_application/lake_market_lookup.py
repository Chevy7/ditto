"""Shared fail-closed Lake v2 market metadata and price lookups for Application."""

from __future__ import annotations

import bisect
import math
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "latest_series_value_on_or_before",
    "load_adjusted_close_series",
    "load_close_prices_on",
    "load_index_weights_history",
    "load_industry_history_intervals",
    "load_industry_map",
    "load_market_cap_cny_map",
    "load_raw_close_series",
    "resolve_industry_on",
]


def _clamp_sub_days(day: date, days: int) -> date:
    if days <= 0:
        return day
    ord_val = max(date.min.toordinal(), day.toordinal() - days)
    return date.fromordinal(ord_val)


def latest_series_value_on_or_before[T](
    series: Sequence[tuple[date, T]],
    target_date: date,
) -> T | None:
    """Return latest value with ``trade_date <= target_date`` from a sorted series."""
    if not series:
        return None
    idx = bisect.bisect_right(series, target_date, key=lambda pair: pair[0]) - 1
    return series[idx][1] if idx >= 0 else None


def load_close_prices_on(
    lake_query: LakeQueryService,
    as_of_date: date,
    *,
    lookback_days: int = 10,
) -> dict[InstrumentId, Decimal]:
    """Read latest PIT-visible close prices on or before ``as_of_date``."""
    clock = QueryClock.post_close(as_of_date)
    start = _clamp_sub_days(as_of_date, lookback_days)
    prices: dict[InstrumentId, Decimal] = {}
    for dataset in ("equity_daily", "etf_daily"):
        df = lake_query.query(
            dataset,
            clock=clock,
            start_date=start,
            end_date=as_of_date,
        )
        if df.is_empty() or "close" not in df.columns:
            continue
        latest = (
            df.filter(pl.col("close").is_not_null() & (pl.col("close") > 0.0))
            .sort(["instrument_id", "trade_date"])
            .group_by("instrument_id", maintain_order=True)
            .tail(1)
        )
        for row in latest.select("instrument_id", "close").iter_rows(named=True):
            raw_px = row["close"]
            if raw_px is None:
                continue
            val_px = float(raw_px)
            if math.isfinite(val_px) and val_px > 0.0:
                prices[InstrumentId(int(row["instrument_id"]))] = Decimal(
                    f"{val_px:.4f}"
                )
    return prices


def load_industry_map(
    lake_query: LakeQueryService,
    as_of_date: date,
) -> dict[int, str]:
    """Read PIT-visible Shenwan L1 industry labels as of ``as_of_date``."""
    df = lake_query.query(
        "ref_industry_member",
        clock=QueryClock.post_close(as_of_date),
    )
    if df.is_empty() or "instrument_id" not in df.columns:
        return {}
    col = "l1_name" if "l1_name" in df.columns else "industry_name"
    if col not in df.columns:
        return {}
    return {
        int(r["instrument_id"]): str(r[col] or "Unclassified")
        for r in df.select("instrument_id", col).iter_rows(named=True)
        if r["instrument_id"] is not None
    }


def load_industry_history_intervals(
    lake_query: LakeQueryService,
    *,
    end_date: date,
    instrument_ids: Sequence[int] | None = None,
) -> dict[int, list[tuple[date, date | None, str]]]:
    """Read PIT-visible half-open SW L1 industry intervals up to ``end_date``."""
    df = lake_query.query_industry_history(
        clock=QueryClock.post_close(end_date),
        instrument_ids=instrument_ids,
    )
    if df.is_empty() or "instrument_id" not in df.columns:
        return {}
    name_col = "l1_name" if "l1_name" in df.columns else "industry_name"
    if name_col not in df.columns or "effective_from" not in df.columns:
        return {}
    has_eff_to = "effective_to" in df.columns
    cols = ["instrument_id", "effective_from", name_col]
    if has_eff_to:
        cols.append("effective_to")
    ordered = df.select(cols).sort(["instrument_id", "effective_from"])
    out: dict[int, list[tuple[date, date | None, str]]] = {}
    for row in ordered.iter_rows(named=True):
        raw_iid = row["instrument_id"]
        raw_from = row["effective_from"]
        if raw_iid is None or raw_from is None:
            continue
        eff_from = (
            raw_from
            if isinstance(raw_from, date)
            else date.fromisoformat(str(raw_from))
        )
        raw_to = row.get("effective_to") if has_eff_to else None
        eff_to = (
            None
            if raw_to is None
            else (
                raw_to if isinstance(raw_to, date) else date.fromisoformat(str(raw_to))
            )
        )
        label = str(row[name_col] or "Unclassified").strip() or "Unclassified"
        out.setdefault(int(raw_iid), []).append((eff_from, eff_to, label))
    return out


def resolve_industry_on(
    intervals: Mapping[int, Sequence[tuple[date, date | None, str]]],
    instrument_id: int,
    on_date: date,
) -> str:
    """Resolve PIT half-open Shenwan L1 industry label active on ``on_date``."""
    rows = intervals.get(instrument_id)
    if not rows:
        return "Unclassified"
    chosen = "Unclassified"
    for eff_from, eff_to, label in rows:
        if eff_from <= on_date and (eff_to is None or eff_to > on_date):
            chosen = label
    return chosen


def load_index_weights_history(
    lake_query: LakeQueryService,
    *,
    index_code: str,
    end_date: date,
) -> dict[date, dict[int, float]]:
    """
    Read PIT-visible ``index_weights`` baskets for ``index_code`` up to ``end_date``.

    Intentionally passes ``start_date=None`` so prior-month and prior-year baskets
    (e.g. Dec 31 carried into Jan) are never truncated by year-partition filtering.
    """
    normalized_code = index_code.strip().upper()
    if not normalized_code:
        return {}
    df = lake_query.query(
        "index_weights",
        clock=QueryClock.post_close(end_date),
        start_date=None,
        end_date=None,
    )
    if (
        df.is_empty()
        or "index_code" not in df.columns
        or "obs_date" not in df.columns
        or "instrument_id" not in df.columns
        or "weight" not in df.columns
    ):
        return {}
    filtered = df.filter(pl.col("index_code").str.to_uppercase() == normalized_code)
    if filtered.is_empty():
        return {}
    out: dict[date, dict[int, float]] = {}
    for row in filtered.select("obs_date", "instrument_id", "weight").iter_rows(
        named=True
    ):
        raw_obs = row["obs_date"]
        raw_iid = row["instrument_id"]
        raw_w = row["weight"]
        if raw_obs is None or raw_iid is None or raw_w is None:
            continue
        w = float(raw_w)
        if not math.isfinite(w) or w <= 0.0:
            continue
        obs_d = (
            raw_obs if isinstance(raw_obs, date) else date.fromisoformat(str(raw_obs))
        )
        basket = out.setdefault(obs_d, {})
        iid = int(raw_iid)
        basket[iid] = basket.get(iid, 0.0) + w
    return out


def load_market_cap_cny_map(
    lake_query: LakeQueryService,
    as_of_date: date,
    *,
    lookback_days: int = 10,
) -> dict[int, float]:
    """Read PIT-visible total market cap in RMB yuan (Lake v2 native unit)."""
    df = lake_query.query(
        "equity_daily_basic",
        clock=QueryClock.post_close(as_of_date),
        start_date=_clamp_sub_days(as_of_date, lookback_days),
        end_date=as_of_date,
    )
    if df.is_empty() or "total_mv" not in df.columns:
        return {}
    latest = (
        df.sort(["instrument_id", "trade_date"])
        .group_by("instrument_id", maintain_order=True)
        .tail(1)
    )
    out: dict[int, float] = {}
    for row in latest.select("instrument_id", "total_mv").iter_rows(named=True):
        raw = row.get("total_mv")
        if raw is None:
            continue
        val = float(raw)
        if math.isfinite(val) and val > 0.0:
            out[int(row["instrument_id"])] = val
    return out


def load_raw_close_series(
    lake_query: LakeQueryService,
    *,
    instrument_ids: Sequence[int] | None,
    start_date: date,
    end_date: date,
) -> dict[int, list[tuple[date, Decimal]]]:
    """Read raw daily close series strictly ``<= end_date`` for ledger valuation."""
    if instrument_ids is not None and not instrument_ids:
        return {}
    clock = QueryClock.post_close(end_date)
    out: dict[int, list[tuple[date, Decimal]]] = {}
    for dataset in ("equity_daily", "etf_daily"):
        df = lake_query.query(
            dataset,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
        )
        if df.is_empty() or "close" not in df.columns:
            continue
        ordered = df.select("instrument_id", "trade_date", "close").sort(
            ["instrument_id", "trade_date"]
        )
        for row in ordered.iter_rows(named=True):
            raw_close = row["close"]
            if raw_close is None:
                continue
            px = float(raw_close)
            if not math.isfinite(px) or px <= 0.0:
                continue
            raw_d = row["trade_date"]
            parsed_d = (
                raw_d if isinstance(raw_d, date) else date.fromisoformat(str(raw_d))
            )
            out.setdefault(int(row["instrument_id"]), []).append(
                (parsed_d, Decimal(f"{px:.4f}"))
            )
    return out


def load_adjusted_close_series(
    lake_query: LakeQueryService,
    *,
    instrument_ids: Sequence[int] | None,
    start_date: date,
    end_date: date,
) -> dict[int, list[tuple[date, float]]]:
    """
    Read split-adjusted daily close series strictly ``<= end_date``.

    Uses ``close * adj_factor`` whenever positive ``adj_factor`` is present so
    stock splits do not fabricate spurious drawdowns or VaR shocks.
    Pass ``instrument_ids=None`` to read all visible instruments in range.
    """
    if instrument_ids is not None and not instrument_ids:
        return {}
    clock = QueryClock.post_close(end_date)
    out: dict[int, list[tuple[date, float]]] = {}
    for dataset in ("equity_daily", "etf_daily"):
        df = lake_query.query(
            dataset,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
        )
        if df.is_empty() or "close" not in df.columns:
            continue
        has_adj = "adj_factor" in df.columns
        cols = ["instrument_id", "trade_date", "close"]
        if has_adj:
            cols.append("adj_factor")
        ordered = df.select(cols).sort(["instrument_id", "trade_date"])
        for row in ordered.iter_rows(named=True):
            raw_close = row["close"]
            if raw_close is None:
                continue
            px = float(raw_close)
            if not math.isfinite(px) or px <= 0.0:
                continue
            if has_adj and row["adj_factor"] is not None:
                adj = float(row["adj_factor"])
                if math.isfinite(adj) and adj > 0.0:
                    px *= adj
            raw_d = row["trade_date"]
            parsed_d = (
                raw_d if isinstance(raw_d, date) else date.fromisoformat(str(raw_d))
            )
            out.setdefault(int(row["instrument_id"]), []).append((parsed_d, px))
    return out
