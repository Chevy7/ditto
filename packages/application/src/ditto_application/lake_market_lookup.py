"""Shared fail-closed Lake v2 market metadata and price lookups for Application."""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import Decimal

import polars as pl
from ditto_data.lake.query_service import LakeQueryService
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock

__all__ = [
    "load_adjusted_close_series",
    "load_close_prices_on",
    "load_industry_map",
    "load_market_cap_cny_map",
]


def load_close_prices_on(
    lake_query: LakeQueryService,
    as_of_date: date,
    *,
    lookback_days: int = 10,
) -> dict[InstrumentId, Decimal]:
    """Read latest PIT-visible close prices on or before ``as_of_date``."""
    clock = QueryClock.post_close(as_of_date)
    start = as_of_date - timedelta(days=lookback_days)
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
        start_date=as_of_date - timedelta(days=lookback_days),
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


def load_adjusted_close_series(
    lake_query: LakeQueryService,
    *,
    instrument_ids: list[int],
    start_date: date,
    end_date: date,
) -> dict[int, list[tuple[date, float]]]:
    """
    Read split-adjusted daily close series strictly ``<= end_date``.

    Uses ``close * adj_factor`` whenever positive ``adj_factor`` is present so
    stock splits do not fabricate spurious drawdowns or VaR shocks.
    """
    if not instrument_ids:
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
