"""Shared fail-closed Lake v2 market metadata and price lookups for Application."""

from __future__ import annotations

import bisect
import math
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal

import polars as pl
from ditto_kernel.identity import InstrumentId
from ditto_kernel.query_clock import QueryClock

from ditto_data.lake.query_service import LakeQueryService

__all__ = [
    "latest_series_value_on_or_before",
    "load_adjusted_close_series",
    "load_adv_20_cny_map",
    "load_close_prices_on",
    "load_cne6_lite_market_panel",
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
    for dataset in ("eq_bar_daily", "etf_bar_daily"):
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


def _sector_name_map(lake_query: LakeQueryService) -> dict[str, str]:
    ref = lake_query.reference_store
    if ref is None:
        return {}
    out: dict[str, str] = {}
    for tax in ("sw_2014", "sw_2021", "sw_pit"):
        for row in ref.list_taxonomy_sectors(taxonomy=tax):
            out[row.sector_code] = row.sector_name
    return out


def _resolve_industry_label_expr(
    df: pl.DataFrame, sector_names: Mapping[str, str]
) -> pl.Expr | None:
    name_cols = [c for c in ("l1_name", "industry_name") if c in df.columns]
    if name_cols:
        return (
            pl.coalesce(name_cols) if len(name_cols) > 1 else pl.col(name_cols[0])
        ).alias("_industry_label")
    if "l1_code" not in df.columns:
        return None
    code_col = pl.col("l1_code").cast(pl.String)
    if sector_names:
        return code_col.replace(dict(sector_names)).alias("_industry_label")
    return code_col.alias("_industry_label")


def load_industry_map(
    lake_query: LakeQueryService,
    as_of_date: date,
) -> dict[int, str]:
    """Read PIT-visible Shenwan L1 industry labels as of ``as_of_date``."""
    df = lake_query.query(
        "ref_industry_intervals",
        clock=QueryClock.post_close(as_of_date),
    )
    if df.is_empty() or "instrument_id" not in df.columns:
        return {}
    if "taxonomy" in df.columns:
        sw_pit = df.filter(pl.col("taxonomy") == "sw_pit")
        df = sw_pit if not sw_pit.is_empty() else df
    label_expr = _resolve_industry_label_expr(df, _sector_name_map(lake_query))
    if label_expr is None:
        return {}
    resolved = df.with_columns(label_expr)
    return {
        int(r["instrument_id"]): str(r["_industry_label"] or "Unclassified")
        for r in resolved.select("instrument_id", "_industry_label").iter_rows(
            named=True
        )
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
    label_expr = _resolve_industry_label_expr(df, _sector_name_map(lake_query))
    if label_expr is None or "effective_from" not in df.columns:
        return {}
    has_eff_to = "effective_to" in df.columns
    with_label = df.with_columns(label_expr)
    cols = ["instrument_id", "effective_from", "_industry_label"]
    if has_eff_to:
        cols.append("effective_to")
    ordered = with_label.select(cols).sort(["instrument_id", "effective_from"])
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
        label = str(row["_industry_label"] or "Unclassified").strip() or "Unclassified"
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
    Read PIT-visible ``idx_constituent_weight_monthly`` baskets up to ``end_date``.

    Intentionally passes ``start_date=None`` so prior-month and prior-year baskets
    (e.g. Dec 31 carried into Jan) are never truncated by year-partition filtering.
    """
    normalized_code = index_code.strip().upper()
    if not normalized_code:
        return {}
    df = lake_query.query(
        "idx_constituent_weight_monthly",
        clock=QueryClock.post_close(end_date),
        start_date=None,
        end_date=None,
    )
    if (
        df.is_empty()
        or "obs_date" not in df.columns
        or "instrument_id" not in df.columns
        or "weight" not in df.columns
    ):
        return {}
    if "index_code" in df.columns:
        filtered = df.filter(pl.col("index_code").str.to_uppercase() == normalized_code)
    elif "index_instrument_id" in df.columns:
        ref = lake_query.reference_store
        idx_iid = (
            ref.resolve_instrument_id(normalized_code) if ref is not None else None
        )
        if idx_iid is None:
            return {}
        filtered = df.filter(pl.col("index_instrument_id") == idx_iid)
    else:
        return {}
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
        "eq_valuation_daily",
        clock=QueryClock.post_close(as_of_date),
        start_date=_clamp_sub_days(as_of_date, lookback_days),
        end_date=as_of_date,
    )
    if df.is_empty() or "total_market_cap" not in df.columns:
        return {}
    latest = (
        df.sort(["instrument_id", "trade_date"])
        .group_by("instrument_id", maintain_order=True)
        .tail(1)
    )
    out: dict[int, float] = {}
    for row in latest.select("instrument_id", "total_market_cap").iter_rows(named=True):
        raw = row.get("total_market_cap")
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
    for dataset in ("eq_bar_daily", "etf_bar_daily"):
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


def _resolve_adj_column(dataset: str, columns: Sequence[str]) -> str | None:
    _ = dataset
    return "adj_factor" if "adj_factor" in columns else None


def _append_adjusted_dataset_rows(
    df: pl.DataFrame,
    *,
    dataset: str,
    out: dict[int, list[tuple[date, float]]],
) -> None:
    if df.is_empty() or "close" not in df.columns:
        return
    adj_col = _resolve_adj_column(dataset, df.columns)
    cols = ["instrument_id", "trade_date", "close"]
    if adj_col is not None:
        cols.append(adj_col)
    ordered = df.select(cols).sort(["instrument_id", "trade_date"])
    for row in ordered.iter_rows(named=True):
        raw_close = row["close"]
        if raw_close is None:
            continue
        px = float(raw_close)
        if not math.isfinite(px) or px <= 0.0:
            continue
        if adj_col is not None:
            adj = row[adj_col]
            # A raw price inside an adjusted series would fabricate a jump, so a
            # bar without a usable factor (a suspended valuation) is left out.
            if adj is None or not math.isfinite(adj) or adj <= 0.0:
                continue
            px *= float(adj)
        raw_d = row["trade_date"]
        parsed_d = raw_d if isinstance(raw_d, date) else date.fromisoformat(str(raw_d))
        out.setdefault(int(row["instrument_id"]), []).append((parsed_d, px))


def load_adjusted_close_series(
    lake_query: LakeQueryService,
    *,
    instrument_ids: Sequence[int] | None,
    start_date: date,
    end_date: date,
) -> dict[int, list[tuple[date, float]]]:
    """
    Read split-adjusted daily close series strictly ``<= end_date``.

    Uses ``close * adj_factor`` whenever positive
    adjustment factors are present so splits do not fabricate spurious
    drawdowns or VaR shocks. Pass ``instrument_ids=None`` to read all visible
    instruments in range.
    """
    if instrument_ids is not None and not instrument_ids:
        return {}
    clock = QueryClock.post_close(end_date)
    out: dict[int, list[tuple[date, float]]] = {}
    for dataset in ("eq_bar_daily", "etf_bar_daily"):
        df = lake_query.query(
            dataset,
            clock=clock,
            start_date=start_date,
            end_date=end_date,
            instrument_ids=instrument_ids,
        )
        _append_adjusted_dataset_rows(df, dataset=dataset, out=out)
    return out


def load_adv_20_cny_map(
    lake_query: LakeQueryService,
    as_of_date: date,
    *,
    instrument_ids: Sequence[int] | None = None,
    window_sessions: int = 20,
    lookback_calendar_days: int = 45,
) -> dict[int, float]:
    """Read PIT-visible trailing 20-session average daily traded amount (CNY)."""
    if instrument_ids is not None and not instrument_ids:
        return {}
    clock = QueryClock.post_close(as_of_date)
    start = _clamp_sub_days(as_of_date, lookback_calendar_days)
    out: dict[int, float] = {}
    for dataset in ("eq_bar_daily", "etf_bar_daily"):
        df = lake_query.query(
            dataset,
            clock=clock,
            start_date=start,
            end_date=as_of_date,
            instrument_ids=instrument_ids,
        )
        if df.is_empty() or "amount" not in df.columns:
            continue
        ordered = (
            df.filter(pl.col("amount").is_finite() & (pl.col("amount") > 0.0))
            .select("instrument_id", "trade_date", "amount")
            .sort(["instrument_id", "trade_date"])
        )
        if ordered.is_empty():
            continue
        tail_avg = (
            ordered.group_by("instrument_id", maintain_order=True)
            .tail(max(1, window_sessions))
            .group_by("instrument_id")
            .agg(pl.col("amount").mean().alias("_adv"))
        )
        for row in tail_avg.iter_rows(named=True):
            raw_adv = row["_adv"]
            if raw_adv is None:
                continue
            val = float(raw_adv)
            if math.isfinite(val) and val > 0.0:
                out[int(row["instrument_id"])] = val
    return out


def _fail_closed_adj_expr(
    columns: Sequence[str], col_name: str = "adj_factor"
) -> pl.Expr:
    if col_name not in columns:
        return pl.lit(None, dtype=pl.Float64)
    raw_adj = pl.col(col_name).cast(pl.Float64, strict=False)
    adj_ok = raw_adj.is_not_null() & (raw_adj > 0.0)
    if "adj_status" in columns:
        adj_ok = adj_ok & (
            ~pl.col("adj_status")
            .cast(pl.String)
            .fill_null("")
            .is_in(["MISSING", "SUSPECT_JUMP"])
        )
    return pl.when(adj_ok).then(raw_adj).otherwise(None)


def _attach_pit_industry(
    panel: pl.DataFrame, lake_query: LakeQueryService, clock: QueryClock
) -> pl.DataFrame:
    ind = lake_query.query_industry_history(clock=clock)
    if not ind.is_empty() and "effective_from" in ind.columns:
        label_expr = _resolve_industry_label_expr(ind, _sector_name_map(lake_query))
        if label_expr is not None:
            ind_sorted = (
                ind.with_columns(label_expr)
                .select(
                    "instrument_id",
                    "effective_from",
                    "effective_to",
                    pl.col("_industry_label").alias("_ind_name"),
                )
                .sort(["instrument_id", "effective_from"])
            )
            joined = panel.sort(["instrument_id", "trade_date"]).join_asof(
                ind_sorted,
                left_on="trade_date",
                right_on="effective_from",
                by="instrument_id",
                strategy="backward",
            )
            active = pl.col("effective_from").is_not_null() & (
                pl.col("effective_to").is_null()
                | (pl.col("trade_date") < pl.col("effective_to"))
            )
            return joined.with_columns(
                pl.when(active)
                .then(pl.col("_ind_name"))
                .otherwise(None)
                .fill_null("Unclassified")
                .alias("industry")
            ).drop(["effective_from", "effective_to", "_ind_name"])
    return panel.with_columns(pl.lit("Unclassified").alias("industry"))


def load_cne6_lite_market_panel(
    lake_query: LakeQueryService,
    *,
    start_date: date,
    end_date: date,
    benchmark_code: str = "000300.SH",
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Assemble a PIT-safe equity panel & benchmark return series for CNE6-Lite.

    Strictly bounded by ``QueryClock.post_close(end_date)`` with backward as-of
    half-open industry intervals ``[effective_from, effective_to)``.
    """
    clock = QueryClock.post_close(end_date)
    eq = lake_query.query(
        "eq_bar_daily",
        clock=clock,
        start_date=start_date,
        end_date=end_date,
    )
    empty_bench = pl.DataFrame(
        schema={"trade_date": pl.Date, "market_return": pl.Float64}
    )
    if eq.is_empty() or "close" not in eq.columns:
        return pl.DataFrame(), empty_bench

    adj_expr = _fail_closed_adj_expr(eq.columns, "adj_factor")
    amt_expr = (
        pl.col("amount").cast(pl.Float64, strict=False)
        if "amount" in eq.columns
        else pl.lit(None, dtype=pl.Float64)
    )
    panel = eq.select(
        "trade_date",
        "instrument_id",
        (pl.col("close").cast(pl.Float64, strict=False) * adj_expr).alias("adj_close"),
        amt_expr.alias("amount"),
    ).sort(["instrument_id", "trade_date"])

    basic = lake_query.query(
        "eq_valuation_daily",
        clock=clock,
        start_date=start_date,
        end_date=end_date,
    )
    if not basic.is_empty():
        basic_cols = [
            c
            for c in ("float_market_cap", "pb", "pe_ttm", "free_float_turnover_rate")
            if c in basic.columns
        ]
        if basic_cols:
            b_clean = (
                basic.select("instrument_id", "trade_date", *basic_cols)
                .unique(subset=["instrument_id", "trade_date"], keep="last")
                .sort(["instrument_id", "trade_date"])
            )
            panel = panel.join(b_clean, on=["instrument_id", "trade_date"], how="left")

    panel = _attach_pit_industry(panel, lake_query, clock)

    ref = lake_query.reference_store
    bench_iid = ref.resolve_instrument_id(benchmark_code) if ref is not None else None
    idx_df = lake_query.query(
        "idx_bar_daily",
        clock=clock,
        start_date=start_date,
        end_date=end_date,
        instrument_ids=[bench_iid] if bench_iid is not None else None,
    )
    bench_df = empty_bench
    if not idx_df.is_empty():
        if bench_iid is not None and "instrument_id" in idx_df.columns:
            sub = idx_df.filter(pl.col("instrument_id") == bench_iid).sort("trade_date")
        elif "index_code" in idx_df.columns:
            sub = idx_df.filter(pl.col("index_code") == benchmark_code).sort(
                "trade_date"
            )
        else:
            sub = idx_df.head(0)
        if not sub.is_empty():
            c_col = pl.col("close").cast(pl.Float64, strict=False)
            p_col = c_col.shift(1)
            bench_df = sub.select(
                "trade_date",
                pl.when(c_col.is_finite() & p_col.is_finite() & (p_col > 0.0))
                .then(c_col / p_col - 1.0)
                .otherwise(None)
                .alias("market_return"),
            )
    return panel.sort(["instrument_id", "trade_date"]), bench_df
