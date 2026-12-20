"""ETF daily bar normalization, QDII NAV lag & premium helpers."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.ingestion.fetchers._common import (
    _next_trading_day_or_weekday,
    _offset_trading_days_or_weekdays,
    _opt_float,
)
from ditto_data.ingestion.fetchers.equities_pit import _load_dividend_ex_dates
from ditto_data.lake.price_limits import (
    PriceLimitDivergence,
    apply_etf_price_limits,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.quality.adj_quarantine import ADJ_STATUS_OK

__all__ = ["ETF_DAILY_COALESCE_COLUMNS"]


def _load_prior_etf_shares(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
) -> pl.DataFrame:
    """Load latest persisted ``(trade_date, fund_shares)`` prior to ``before_date``."""
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "_prior_share_date": pl.Date,
            "_prior_share": pl.Float64,
        }
    )
    if lake_reader is None:
        return empty
    parts: list[pl.DataFrame] = []
    available = set(lake_reader.list_partitions("etf_bars_nav_daily"))
    for yr in (before_date.year - 1, before_date.year):
        key = str(yr)
        if key not in available:
            continue
        part = lake_reader.read_partition("etf_bars_nav_daily", key)
        if not part.is_empty() and {
            "instrument_id",
            "trade_date",
            "fund_shares",
        }.issubset(part.columns):
            filtered = part.filter(
                (pl.col("trade_date") < before_date)
                & pl.col("fund_shares").is_not_null()
            ).select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("trade_date").cast(pl.Date).alias("_prior_share_date"),
                pl.col("fund_shares")
                .cast(pl.Float64, strict=False)
                .alias("_prior_share"),
            )
            if not filtered.is_empty():
                parts.append(filtered)
    if not parts:
        return empty
    return (
        pl.concat(parts, how="diagonal_relaxed")
        .sort(["instrument_id", "_prior_share_date"])
        .group_by("instrument_id")
        .agg(
            pl.col("_prior_share_date").last().alias("_prior_share_date"),
            pl.col("_prior_share").last().alias("_prior_share"),
        )
    )


def _load_prior_qdii_navs(
    lake_reader: LakePartitionReader | None,
    *,
    before_date: date,
) -> pl.DataFrame:
    """Load persisted QDII NAVs whose nav_available_date <= recent window."""
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "_known_nav_date": pl.Date,
            "_known_unit_nav": pl.Float64,
        }
    )
    if lake_reader is None:
        return empty
    parts: list[pl.DataFrame] = []
    available = set(lake_reader.list_partitions("etf_bars_nav_daily"))
    for yr in (before_date.year - 1, before_date.year):
        key = str(yr)
        if key not in available:
            continue
        part = lake_reader.read_partition("etf_bars_nav_daily", key)
        if not part.is_empty() and {
            "instrument_id",
            "trade_date",
            "nav_available_date",
            "unit_nav",
        }.issubset(part.columns):
            filtered = part.filter(
                (pl.col("trade_date") < before_date)
                & pl.col("nav_available_date").is_not_null()
                & pl.col("unit_nav").is_not_null()
                & (pl.col("unit_nav") > 0.0)
            ).select(
                pl.col("instrument_id").cast(pl.Int64),
                pl.col("nav_available_date").cast(pl.Date).alias("_known_nav_date"),
                pl.col("unit_nav").cast(pl.Float64).alias("_known_unit_nav"),
            )
            if not filtered.is_empty():
                parts.append(filtered)
    if not parts:
        return empty
    return pl.concat(parts, how="vertical")


def _attach_etf_nav_available_date(
    frame: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None,
) -> pl.DataFrame:
    """Compute ``nav_available_date = max(ann_date, offset_trading_days(as_of))``."""
    lag_col = pl.col("nav_lag_days").cast(pl.Int64).fill_null(0)
    working = frame.with_columns(
        lag_col.alias("_nav_lag_days"),
        pl.col("nav_as_of_date").cast(pl.Date),
        (
            pl.col("nav_ann_date").cast(pl.Date)
            if "nav_ann_date" in frame.columns
            else pl.lit(None, dtype=pl.Date).alias("nav_ann_date")
        ),
    )
    pairs = (
        working.filter(pl.col("nav_as_of_date").is_not_null())
        .select("nav_as_of_date", "_nav_lag_days")
        .unique()
    )
    if pairs.is_empty():
        return working.with_columns(
            pl.lit(None, dtype=pl.Date).alias("nav_available_date")
        )
    lagged_rows = [
        {
            "nav_as_of_date": row["nav_as_of_date"],
            "_nav_lag_days": int(row["_nav_lag_days"]),
            "_lagged_nav_avail": _offset_trading_days_or_weekdays(
                reference_store,
                row["nav_as_of_date"],
                int(row["_nav_lag_days"]),
            ),
        }
        for row in pairs.to_dicts()
        if isinstance(row["nav_as_of_date"], date)
    ]
    if not lagged_rows:
        return working.with_columns(
            pl.lit(None, dtype=pl.Date).alias("nav_available_date")
        )
    lookup = pl.DataFrame(
        lagged_rows,
        schema={
            "nav_as_of_date": pl.Date,
            "_nav_lag_days": pl.Int64,
            "_lagged_nav_avail": pl.Date,
        },
    )
    return (
        working.join(lookup, on=["nav_as_of_date", "_nav_lag_days"], how="left")
        .with_columns(
            pl.when(pl.col("nav_as_of_date").is_not_null())
            .then(
                pl.max_horizontal([pl.col("nav_ann_date"), pl.col("_lagged_nav_avail")])
            )
            .otherwise(None)
            .cast(pl.Date)
            .alias("nav_available_date")
        )
        .drop("_lagged_nav_avail")
    )


def _compute_etf_nav_premium_expr() -> pl.Expr:
    close_col = pl.col("close")
    nav_col = pl.col("unit_nav")
    cat_col = pl.col("etf_category").cast(pl.String).fill_null("broad_index")
    is_mm_quote = (cat_col == "money_market") | (
        close_col.is_between(50.0, 150.0) & nav_col.is_between(0.5, 2.0)
    )
    mm_tol = 0.05
    scaled_nav = nav_col * 100.0
    mm_prem = (
        pl.when(((scaled_nav - close_col).abs() / scaled_nav) < mm_tol)
        .then(close_col / scaled_nav - 1.0)
        .when(((nav_col - close_col).abs() / nav_col) < mm_tol)
        .then(close_col / nav_col - 1.0)
        .otherwise(None)
    )
    prem_expr = (
        pl.when(nav_col.is_not_null() & (nav_col > 0.0) & close_col.is_not_null())
        .then(
            pl.when(is_mm_quote)
            .then(mm_prem)
            .otherwise((close_col - nav_col) / nav_col)
        )
        .otherwise(None)
    )
    return (
        pl.when(pl.col("_nav_lag_days") == 0)
        .then(prem_expr)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("nav_premium_rate")
    )


def _attach_expected_prev_open_date(
    base: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None,
) -> tuple[pl.DataFrame, bool]:
    """Attach ``_expected_prev_open`` from ``trading_calendar`` when seeded."""
    if reference_store is None or base.is_empty():
        return base.with_columns(
            pl.lit(None, dtype=pl.Date).alias("_expected_prev_open")
        ), False
    unique_days = base.get_column("trade_date").drop_nulls().unique().to_list()
    mapping: list[dict[str, object]] = []
    any_seeded = False
    for day in unique_days:
        if not isinstance(day, date):
            continue
        try:
            prev_open = reference_store.prev_trading_day(day)
            any_seeded = True
        except LookupError:
            prev_open = None
        mapping.append({"trade_date": day, "_expected_prev_open": prev_open})
    if not any_seeded or not mapping:
        return base.with_columns(
            pl.lit(None, dtype=pl.Date).alias("_expected_prev_open")
        ), False
    lookup = pl.DataFrame(
        mapping,
        schema={"trade_date": pl.Date, "_expected_prev_open": pl.Date},
    )
    return base.join(lookup, on="trade_date", how="left"), True


def _normalize_etf_daily(
    joined: pl.DataFrame,
    *,
    lake_reader: LakePartitionReader | None = None,
    min_trade_date: date | None = None,
    reference_store: ReferenceReaderPort | None = None,
    existing_overlap: pl.DataFrame | None = None,
    inst_df: pl.DataFrame | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    with_avail = _attach_etf_nav_available_date(joined, reference_store=reference_store)
    staged = (
        with_avail.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("ts_code").cast(pl.String).alias("ticker"),
            pl.col("etf_category").cast(pl.String).fill_null("broad_index"),
            _opt_float(with_avail, "open").alias("open"),
            _opt_float(with_avail, "high").alias("high"),
            _opt_float(with_avail, "low").alias("low"),
            _opt_float(with_avail, "close").alias("close"),
            _opt_float(with_avail, "pre_close").alias("pre_close"),
            _opt_float(with_avail, "vol", 100.0).alias("volume"),
            _opt_float(with_avail, "amount", 1000.0).alias("amount"),
            _opt_float(with_avail, "adj_factor").alias("adj_factor"),
            pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias("adj_status"),
            _opt_float(with_avail, "unit_nav").alias("unit_nav"),
            _opt_float(with_avail, "accum_nav").alias("accum_nav"),
            pl.col("nav_as_of_date").cast(pl.Date),
            pl.col("nav_available_date").cast(pl.Date),
            pl.col("_nav_lag_days").cast(pl.Int64).fill_null(0),
            _opt_float(with_avail, "fund_shares").alias("fund_shares"),
            pl.col("share_as_of_date").cast(pl.Date),
            pl.col("settlement_cycle").cast(pl.Int64).fill_null(1),
            pl.col("price_limit_rate")
            .cast(pl.Float64)
            .fill_null(0.10)
            .alias("price_limit_rate"),
            _opt_float(with_avail, "up_limit").alias("up_limit"),
            _opt_float(with_avail, "down_limit").alias("down_limit"),
            pl.lit("tushare", dtype=pl.String).alias("source"),
        )
        .unique(
            subset=["instrument_id", "trade_date"],
            keep="last",
            maintain_order=True,
        )
        .sort(["instrument_id", "trade_date"])
    )
    etf_div_ex = _load_dividend_ex_dates(lake_reader, "etf_dividend_events")
    base, divergences = apply_etf_price_limits(staged, dividend_ex_dates=etf_div_ex)
    if existing_overlap is not None and not existing_overlap.is_empty():
        base = _coalesce_etf_with_existing(
            base,
            existing_overlap,
            inst_df=inst_df if inst_df is not None else pl.DataFrame(),
        )
    base = base.sort(["instrument_id", "trade_date"]).with_columns(
        _compute_etf_nav_premium_expr()
    )

    # Causal QDII lagged_premium_rate aligned with Batch A PRE_OPEN(next_trading_day):
    # each NAV with nav_available_date=B becomes visible at PRE_OPEN(next_open(B)),
    # so bar D sees NAVs with next_trading_day(B) <= D.
    batch_avail_navs = base.filter(
        (pl.col("_nav_lag_days") > 0)
        & pl.col("nav_available_date").is_not_null()
        & pl.col("unit_nav").is_not_null()
        & (pl.col("unit_nav") > 0.0)
    ).select(
        pl.col("instrument_id"),
        pl.col("nav_available_date").alias("_known_nav_date"),
        pl.col("unit_nav").alias("_known_unit_nav"),
    )
    prior_avail_navs = (
        _load_prior_qdii_navs(lake_reader, before_date=min_trade_date)
        if min_trade_date is not None
        else pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "_known_nav_date": pl.Date,
                "_known_unit_nav": pl.Float64,
            }
        )
    )
    avail_navs = (
        pl.concat([prior_avail_navs, batch_avail_navs], how="vertical")
        .unique(subset=["instrument_id", "_known_nav_date"], keep="last")
        .sort(["_known_nav_date", "instrument_id"])
    )
    if not avail_navs.is_empty():
        unique_avail_days = (
            avail_navs.get_column("_known_nav_date").drop_nulls().unique().to_list()
        )
        vis_lookup = pl.DataFrame(
            [
                {
                    "_known_nav_date": d,
                    "_nav_visible_day": _next_trading_day_or_weekday(
                        reference_store, d
                    ),
                }
                for d in unique_avail_days
                if isinstance(d, date)
            ],
            schema={"_known_nav_date": pl.Date, "_nav_visible_day": pl.Date},
        )
        avail_navs = (
            avail_navs.join(vis_lookup, on="_known_nav_date", how="left")
            .drop_nulls(subset=["_nav_visible_day"])
            .sort(["_nav_visible_day", "_known_nav_date", "instrument_id"])
            .unique(subset=["instrument_id", "_nav_visible_day"], keep="last")
            .sort(["_nav_visible_day", "instrument_id"])
        )
    if not avail_navs.is_empty():
        base = (
            base.sort(["trade_date", "instrument_id"])
            .join_asof(
                avail_navs,
                left_on="trade_date",
                right_on="_nav_visible_day",
                by="instrument_id",
                strategy="backward",
                allow_exact_matches=True,
            )
            .with_columns(
                pl.when(
                    (pl.col("_nav_lag_days") > 0)
                    & pl.col("_known_unit_nav").is_not_null()
                    & (pl.col("_known_unit_nav") > 0.0)
                    & pl.col("close").is_not_null()
                )
                .then(
                    (pl.col("close") - pl.col("_known_unit_nav"))
                    / pl.col("_known_unit_nav")
                )
                .otherwise(None)
                .cast(pl.Float64)
                .alias("lagged_premium_rate")
            )
            .drop(["_known_nav_date", "_nav_visible_day"])
            .sort(["instrument_id", "trade_date"])
        )
    else:
        base = base.with_columns(
            pl.lit(None, dtype=pl.Float64).alias("lagged_premium_rate"),
            pl.lit(None, dtype=pl.Float64).alias("_known_unit_nav"),
        )

    prior_shares = (
        _load_prior_etf_shares(lake_reader, before_date=min_trade_date)
        if min_trade_date is not None
        else pl.DataFrame(
            schema={
                "instrument_id": pl.Int64,
                "_prior_share_date": pl.Date,
                "_prior_share": pl.Float64,
            }
        )
    )
    if not prior_shares.is_empty():
        base = base.join(prior_shares, on="instrument_id", how="left")
    else:
        base = base.with_columns(
            pl.lit(None, dtype=pl.Date).alias("_prior_share_date"),
            pl.lit(None, dtype=pl.Float64).alias("_prior_share"),
        )
    base, cal_seeded = _attach_expected_prev_open_date(
        base, reference_store=reference_store
    )
    is_first_in_batch = pl.int_range(pl.len()).over("instrument_id") == 0
    prev_share = (
        pl.when(is_first_in_batch)
        .then(pl.col("_prior_share"))
        .otherwise(pl.col("fund_shares").shift(1).over("instrument_id"))
    )
    prev_date = (
        pl.when(is_first_in_batch)
        .then(pl.col("_prior_share_date"))
        .otherwise(pl.col("trade_date").shift(1).over("instrument_id"))
    )
    # Strictly verify previous share date == prev_open_date when calendar is seeded.
    adjacent_ok = (
        prev_date.is_not_null()
        & pl.col("_expected_prev_open").is_not_null()
        & (prev_date == pl.col("_expected_prev_open"))
        if cal_seeded
        else prev_date.is_not_null()
    )
    causal_flow_nav = (
        pl.when(pl.col("_nav_lag_days") > 0)
        .then(pl.col("_known_unit_nav"))
        .otherwise(pl.col("unit_nav"))
    )
    with_delta = (
        base.with_columns(
            pl.when(
                pl.col("fund_shares").is_not_null()
                & prev_share.is_not_null()
                & adjacent_ok
            )
            .then(pl.col("fund_shares") - prev_share)
            .otherwise(None)
            .cast(pl.Float64)
            .alias("share_change_1d")
        )
        .with_columns(
            pl.when(
                pl.col("share_change_1d").is_not_null()
                & causal_flow_nav.is_not_null()
                & (causal_flow_nav > 0.0)
            )
            .then(pl.col("share_change_1d") * causal_flow_nav)
            .otherwise(None)
            .cast(pl.Float64)
            .alias("est_net_flow_cny")
        )
        .drop(
            [
                "_prior_share",
                "_prior_share_date",
                "_expected_prev_open",
                "_nav_lag_days",
                "_known_unit_nav",
            ]
        )
    )
    return (
        with_delta.select(
            "instrument_id",
            "trade_date",
            "ticker",
            "etf_category",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "volume",
            "amount",
            "adj_factor",
            "adj_status",
            "unit_nav",
            "accum_nav",
            "nav_as_of_date",
            "nav_available_date",
            "nav_premium_rate",
            "lagged_premium_rate",
            "fund_shares",
            "share_as_of_date",
            "share_change_1d",
            "est_net_flow_cny",
            "settlement_cycle",
            "price_limit_rate",
            "up_limit",
            "down_limit",
            "limit_rule",
            "limit_source",
            "is_limit_up",
            "is_limit_down",
            "source",
        ),
        divergences,
    )


_ETF_KEYS: Final[list[str]] = ["ts_code", "trade_date"]

ETF_DAILY_COALESCE_COLUMNS: Final[tuple[str, ...]] = (
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "volume",
    "amount",
    "up_limit",
    "down_limit",
    "limit_rule",
    "limit_source",
    "adj_factor",
    "unit_nav",
    "accum_nav",
    "nav_as_of_date",
    "nav_available_date",
    "fund_shares",
    "share_as_of_date",
)


def _load_existing_etf_overlap(
    lake_reader: LakePartitionReader | None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Load persisted ``etf_bars_nav_daily`` rows overlapping ``trade_dates``."""
    if lake_reader is None or not trade_dates:
        return pl.DataFrame()
    target_days = sorted(set(trade_dates))
    years = sorted({str(d.year) for d in target_days})
    available = set(lake_reader.list_partitions("etf_bars_nav_daily"))
    parts: list[pl.DataFrame] = []
    for yr in years:
        if yr not in available:
            continue
        part = lake_reader.read_partition("etf_bars_nav_daily", yr)
        if part.is_empty() or "trade_date" not in part.columns:
            continue
        matched = part.filter(pl.col("trade_date").is_in(target_days))
        if not matched.is_empty():
            parts.append(matched)
    if not parts:
        return pl.DataFrame()
    return parts[0] if len(parts) == 1 else pl.concat(parts, how="diagonal_relaxed")


def _coalesce_etf_with_existing(
    new_frame: pl.DataFrame,
    old_frame: pl.DataFrame,
    *,
    inst_df: pl.DataFrame,
) -> pl.DataFrame:
    """Outer-join ``new_frame`` and ``old_frame`` on PK and coalesce non-null cols."""
    if old_frame.is_empty():
        return new_frame
    pk = ["instrument_id", "trade_date"]
    old_clean = old_frame.unique(subset=pk, keep="last")
    joined = new_frame.join(old_clean, on=pk, how="full", coalesce=True, suffix="__old")
    meta_cols = (
        "ticker",
        "etf_category",
        "settlement_cycle",
        "price_limit_rate",
        "adj_status",
        "source",
    )
    coalesce_all = (
        set(ETF_DAILY_COALESCE_COLUMNS)
        | set(meta_cols)
        | {
            "is_limit_up",
            "is_limit_down",
        }
    )
    exprs: list[pl.Expr] = []
    for col in new_frame.columns:
        old_col = f"{col}__old"
        if col in coalesce_all and old_col in joined.columns:
            exprs.append(pl.coalesce([pl.col(col), pl.col(old_col)]).alias(col))
        else:
            exprs.append(pl.col(col))
    merged = joined.select(exprs)
    # Restore _nav_lag_days for any old-only rows from inst_df (default 0).
    if "_nav_lag_days" in merged.columns and "nav_lag_days" in inst_df.columns:
        lag_lookup = inst_df.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("nav_lag_days").cast(pl.Int64).fill_null(0).alias("_inst_lag"),
        ).unique(subset=["instrument_id"], keep="last")
        merged = (
            merged.join(lag_lookup, on="instrument_id", how="left")
            .with_columns(
                pl.coalesce([pl.col("_nav_lag_days"), pl.col("_inst_lag")])
                .fill_null(0)
                .alias("_nav_lag_days")
            )
            .drop("_inst_lag")
        )
    # Recompute limit-hit flags when close and coalesced limits are present.
    eps = 1e-4
    return merged.with_columns(
        pl.when(
            pl.col("close").is_not_null()
            & pl.col("up_limit").is_not_null()
            & (pl.col("up_limit") > 0.0)
        )
        .then(pl.col("close") >= pl.col("up_limit") - eps)
        .otherwise(pl.col("is_limit_up").fill_null(False))
        .alias("is_limit_up"),
        pl.when(
            pl.col("close").is_not_null()
            & pl.col("down_limit").is_not_null()
            & (pl.col("down_limit") > 0.0)
        )
        .then(pl.col("close") <= pl.col("down_limit") + eps)
        .otherwise(pl.col("is_limit_down").fill_null(False))
        .alias("is_limit_down"),
    )
