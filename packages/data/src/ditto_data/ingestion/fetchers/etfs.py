"""ETF daily bars, NAV/shares zone collection, overlap coalescing & dividends."""

from __future__ import annotations

from collections.abc import (
    Callable,
    Sequence,
)
from datetime import (
    date,
    timedelta,
)
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.fetchers._common import (
    _ETF_EXCHANGE_COVERAGE_MIN_RATIO,
    _collect_daily_parts,
    _collect_sparse_daily_range,
    _DailyCollectOptions,
    _date_expr,
    _instrument_lookup_df,
    _left_join_ts_date,
    _opt_float,
    _opt_str,
    _query_range_with_bisection,
    assert_exchange_coverage,
)
from ditto_data.ingestion.fetchers.equities_pit import _record_price_limit_divergences
from ditto_data.ingestion.fetchers.etfs_normalize import (
    _ETF_KEYS,
    _load_existing_etf_overlap,
    _normalize_etf_daily,
)
from ditto_data.lake.price_limits import ETF_LIMIT_AVAILABLE_FROM
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "build_etf_adj_refetcher",
    "fetch_etf_daily_dates",
    "fetch_etf_dividend_range",
]


def build_etf_adj_refetcher(
    client: TushareClient,
) -> Callable[[str], pl.DataFrame]:
    """Build single-ETF ``fund_adj`` refetcher for L2 adj-jump quarantine recovery."""

    def _refetch(ts_code: str) -> pl.DataFrame:
        raw = client.query(
            api_name="fund_adj",
            fields="ts_code,trade_date,adj_factor",
            ts_code=ts_code,
        )
        if raw.is_empty() or not {"trade_date", "adj_factor"}.issubset(raw.columns):
            return pl.DataFrame(
                schema={"trade_date": pl.Date, "adj_factor": pl.Float64}
            )
        return (
            raw.select(
                _date_expr("trade_date").alias("trade_date"),
                _opt_float(raw, "adj_factor").alias("adj_factor"),
            )
            .drop_nulls(subset=["trade_date", "adj_factor"])
            .unique(subset=["trade_date"], keep="last")
            .sort("trade_date")
        )

    return _refetch


_ETF_FALLBACK_CODES_PER_CALL: Final[int] = 100

_FUND_NAV_FIELDS: Final[str] = (
    "ts_code,nav_date,ann_date,unit_nav,accum_nav,update_flag"
)

_FUND_SHARE_FIELDS: Final[str] = "ts_code,trade_date,fd_share"


def _empty_nav_rows() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "nav_as_of_date": pl.Date,
            "nav_ann_date": pl.Date,
            "unit_nav": pl.Float64,
            "accum_nav": pl.Float64,
        }
    )


def _empty_share_rows() -> pl.DataFrame:
    return pl.DataFrame(
        schema={
            "ts_code": pl.String,
            "trade_date": pl.Date,
            "fund_shares": pl.Float64,
            "share_as_of_date": pl.Date,
        }
    )


def _shape_fund_nav_rows(raw: pl.DataFrame) -> pl.DataFrame:
    """Shape ``fund_nav``-like rows; retain ``ann_date`` and ``accum_nav``."""
    if raw.is_empty():
        return _empty_nav_rows()
    ann_expr = (
        _date_expr("ann_date").alias("nav_ann_date")
        if "ann_date" in raw.columns
        else pl.lit(None, dtype=pl.Date).alias("nav_ann_date")
    )
    accum_expr = (
        pl.col("accum_nav").cast(pl.Float64, strict=False).alias("accum_nav")
        if "accum_nav" in raw.columns
        else pl.lit(None, dtype=pl.Float64).alias("accum_nav")
    )
    update_expr = (
        pl.col("update_flag").cast(pl.String).fill_null("").alias("_update_flag")
        if "update_flag" in raw.columns
        else pl.lit("", dtype=pl.String).alias("_update_flag")
    )
    return (
        raw.select(
            pl.col("ts_code").cast(pl.String),
            _date_expr("nav_date").alias("trade_date"),
            ann_expr,
            pl.col("unit_nav").cast(pl.Float64, strict=False),
            accum_expr,
            update_expr,
        )
        .drop_nulls(subset=[*_ETF_KEYS, "unit_nav"])
        .sort(
            ["ts_code", "trade_date", "nav_ann_date", "_update_flag"],
            nulls_last=False,
        )
        .unique(subset=_ETF_KEYS, keep="last", maintain_order=True)
        .select(
            "ts_code",
            "trade_date",
            pl.col("trade_date").alias("nav_as_of_date"),
            "nav_ann_date",
            "unit_nav",
            "accum_nav",
        )
    )


def _shape_fund_share_rows(raw: pl.DataFrame) -> pl.DataFrame:
    """Shape ``fund_share``-like rows; shares arrive in 万份, the lake holds 份."""
    if raw.is_empty():
        return _empty_share_rows()
    return (
        raw.select(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("_day"),
            (pl.col("fd_share").cast(pl.Float64, strict=False) * 10_000.0).alias(
                "fund_shares"
            ),
        )
        .drop_nulls(subset=["ts_code", "_day", "fund_shares"])
        .unique(subset=["ts_code", "_day"], keep="last", maintain_order=True)
        .select(
            "ts_code",
            pl.col("_day").alias("trade_date"),
            "fund_shares",
            pl.col("_day").alias("share_as_of_date"),
        )
    )


def _shape_etf_zone_rows(zone: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Split ``etf_share_size`` rows into the fund NAV and share shapes.

    The zone table is keyed by trading day and its ``nav`` is that day's fund NAV
    (2026-06-12: equal to ``fund_nav.unit_nav`` for all 1,518 shared instruments),
    so the trading day is the NAV's as-of date. Rows without a value are dropped:
    the fund fallback only fills the pairs the zone left without one.
    """
    if zone.is_empty():
        return _empty_nav_rows(), _empty_share_rows()
    dated = (
        zone.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("_day"),
        )
        .drop_nulls(subset=["ts_code", "_day"])
        .unique(subset=["ts_code", "_day"], keep="last", maintain_order=True)
    )
    nav_rows = _shape_fund_nav_rows(
        dated.filter(pl.col("nav").is_not_null()).select(
            "ts_code",
            pl.col("_day").alias("nav_date"),
            pl.col("nav").alias("unit_nav"),
        )
    )
    share_rows = _shape_fund_share_rows(
        dated.filter(pl.col("total_share").is_not_null()).select(
            "ts_code",
            pl.col("_day").alias("trade_date"),
            pl.col("total_share").alias("fd_share"),
        )
    )
    return nav_rows, share_rows


def _published_days(zone: pl.DataFrame) -> list[date]:
    if zone.is_empty():
        return []
    return sorted(
        set(zone.select(_date_expr("trade_date"))["trade_date"].drop_nulls().to_list())
    )


def _etf_zone_gap_codes(
    bars: pl.DataFrame,
    zone_nav: pl.DataFrame,
    zone_share: pl.DataFrame,
    published: Sequence[date],
) -> list[str]:
    """Codes with a bar on a zone-published day but no zone NAV or no zone share."""
    pairs = bars.select(_ETF_KEYS).filter(pl.col("trade_date").is_in(list(published)))
    lacking = pl.concat(
        [
            pairs.join(zone_nav, on=_ETF_KEYS, how="anti"),
            pairs.join(zone_share, on=_ETF_KEYS, how="anti"),
        ]
    )
    return lacking["ts_code"].unique().sort().to_list()


def _fetch_fund_rows_by_code(
    client: TushareClient,
    api_name: str,
    fields: str,
    codes: Sequence[str],
    *,
    start: date,
    end: date,
) -> pl.DataFrame:
    parts = [
        _query_range_with_bisection(
            client,
            api_name,
            fields,
            start_date=start,
            end_date=end,
            extra_params={
                "ts_code": ",".join(codes[index : index + _ETF_FALLBACK_CODES_PER_CALL])
            },
        )
        for index in range(0, len(codes), _ETF_FALLBACK_CODES_PER_CALL)
    ]
    return pl.concat(parts, how="diagonal_relaxed")


def _collect_etf_nav_and_shares(
    client: TushareClient,
    *,
    bars: pl.DataFrame,
    trade_dates: Sequence[date],
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    NAV and shares from the ETF zone; the generic fund interfaces fill the gaps.

    Exchanges publish a session's ``etf_share_size`` rows the next morning, so a
    session with no rows yet (the evening wave fetching today) keeps the by-date
    ``fund_nav``/``fund_share`` path. On published sessions, instruments the zone
    left without a NAV (cross-border ETFs) or without shares (REITs, LOF feeders)
    are filled per code over the batch's date range. The fallback only fills the
    pairs the zone left without a value, so the zone wins wherever it has one and
    the frames carry no duplicates.
    """
    zone = _collect_daily_parts(
        client,
        "etf_share_size",
        "trade_date,ts_code,total_share,nav",
        trade_dates,
        options=_DailyCollectOptions(fail_closed=False),
    )
    zone_nav, zone_share = _shape_etf_zone_rows(zone)
    published = _published_days(zone)
    pending = [day for day in trade_dates if day not in published]

    nav_parts = [zone_nav]
    share_parts = [zone_share]
    gap_codes = _etf_zone_gap_codes(bars, zone_nav, zone_share, published)
    if gap_codes:
        start = min(trade_dates)
        end = max(trade_dates)
        on_published = pl.col("trade_date").is_in(published)
        nav_parts.append(
            _shape_fund_nav_rows(
                _fetch_fund_rows_by_code(
                    client,
                    "fund_nav",
                    _FUND_NAV_FIELDS,
                    gap_codes,
                    start=start,
                    end=end,
                )
            )
            .filter(on_published)
            .join(zone_nav, on=_ETF_KEYS, how="anti")
        )
        share_parts.append(
            _shape_fund_share_rows(
                _fetch_fund_rows_by_code(
                    client,
                    "fund_share",
                    _FUND_SHARE_FIELDS,
                    gap_codes,
                    start=start,
                    end=end,
                )
            )
            .filter(on_published)
            .join(zone_share, on=_ETF_KEYS, how="anti")
        )
    if pending:
        on_pending = pl.col("trade_date").is_in(pending)
        nav_parts.append(
            _shape_fund_nav_rows(
                _collect_daily_parts(
                    client,
                    "fund_nav",
                    _FUND_NAV_FIELDS,
                    pending,
                    options=_DailyCollectOptions(
                        date_param="nav_date",
                        fail_closed=False,
                        check_single_date=False,
                    ),
                )
            )
            .filter(on_pending)
            .join(zone_nav, on=_ETF_KEYS, how="anti")
        )
        share_parts.append(
            _shape_fund_share_rows(
                _collect_daily_parts(
                    client,
                    "fund_share",
                    _FUND_SHARE_FIELDS,
                    pending,
                    options=_DailyCollectOptions(
                        fail_closed=False,
                        check_single_date=False,
                    ),
                )
            )
            .filter(on_pending)
            .join(zone_share, on=_ETF_KEYS, how="anti")
        )
    nav_all = pl.concat(nav_parts).unique(
        subset=_ETF_KEYS, keep="first", maintain_order=True
    )
    share_all = pl.concat(share_parts).unique(
        subset=_ETF_KEYS, keep="first", maintain_order=True
    )
    return nav_all, share_all


_ETF_SPARSE_HISTORY_CUTOFF_YEAR: Final[int] = 2019


def fetch_etf_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    lake_reader: LakePartitionReader | None = None,
    coalesce_existing: bool = True,
) -> pl.DataFrame:
    """Fetch ETF daily bars, adj (fail-closed), NAV, and shares with coalesce merge."""
    if not trade_dates:
        return empty_lake_frame("etf_bars_nav_daily")
    inst_df = _instrument_lookup_df(reference_store, asset_class="etf").select(
        "ts_code",
        "instrument_id",
        "etf_category",
        "settlement_cycle",
        "price_limit_rate",
        "nav_lag_days",
    )
    if inst_df.is_empty():
        return empty_lake_frame("etf_bars_nav_daily")

    max_year = max(trade_dates).year
    fund_daily_window = 14 if max_year <= _ETF_SPARSE_HISTORY_CUTOFF_YEAR else 3
    bars_raw = _collect_sparse_daily_range(
        client,
        "fund_daily",
        "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
        trade_dates,
        max_window_days=fund_daily_window,
    )
    if bars_raw.is_empty():
        return empty_lake_frame("etf_bars_nav_daily")

    bars_all = (
        bars_raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    fund_adj_window = 10 if max_year <= _ETF_SPARSE_HISTORY_CUTOFF_YEAR else 1
    bars_all = _left_join_ts_date(
        bars_all,
        _collect_sparse_daily_range(
            client,
            "fund_adj",
            "ts_code,trade_date,adj_factor",
            trade_dates,
            max_window_days=fund_adj_window,
        ),
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False).alias("adj_factor"),
        ),
        fallback_exprs=(pl.lit(None, dtype=pl.Float64).alias("adj_factor"),),
    )
    etf_limit_dates = [d for d in trade_dates if d >= ETF_LIMIT_AVAILABLE_FROM]
    etf_lim_raw = (
        _collect_daily_parts(
            client,
            "etf_limit",
            "ts_code,trade_date,up_limit,down_limit",
            etf_limit_dates,
        )
        if etf_limit_dates
        else pl.DataFrame()
    )
    bars_all = _left_join_ts_date(
        bars_all,
        etf_lim_raw,
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("up_limit").cast(pl.Float64, strict=False),
            pl.col("down_limit").cast(pl.Float64, strict=False),
        ),
        fallback_exprs=(
            pl.lit(None, dtype=pl.Float64).alias("up_limit"),
            pl.lit(None, dtype=pl.Float64).alias("down_limit"),
        ),
    )
    nav_rows, share_rows = _collect_etf_nav_and_shares(
        client,
        bars=bars_all.join(inst_df.select("ts_code"), on="ts_code", how="semi"),
        trade_dates=trade_dates,
    )
    bars_all = bars_all.join(nav_rows, on=_ETF_KEYS, how="left").join(
        share_rows, on=_ETF_KEYS, how="left"
    )

    joined = bars_all.join(inst_df, on="ts_code", how="inner")
    if joined.is_empty():
        return empty_lake_frame("etf_bars_nav_daily")

    old_overlap = (
        _load_existing_etf_overlap(lake_reader, trade_dates)
        if coalesce_existing
        else pl.DataFrame()
    )
    normalized, etf_divergences = _normalize_etf_daily(
        joined,
        lake_reader=lake_reader,
        min_trade_date=min(trade_dates),
        reference_store=reference_store,
        existing_overlap=old_overlap if not old_overlap.is_empty() else None,
        inst_df=inst_df,
    )
    assert_exchange_coverage(
        normalized,
        dataset_key="etf_bars_nav_daily",
        reference_store=reference_store,
        asset_class="etf",
        min_coverage=_ETF_EXCHANGE_COVERAGE_MIN_RATIO,
    )
    _record_price_limit_divergences(
        catalog_store, "etf_bars_nav_daily", etf_divergences
    )
    return normalized


_FUND_DIV_OFFICIAL_FIELDS: Final[str] = (
    "ts_code,ann_date,imp_anndate,base_date,div_proc,record_date,ex_date,"
    "pay_date,earpay_date,net_ex_date,div_cash,base_unit,ear_distr,"
    "ear_amount,account_date,base_year"
)


def fetch_etf_dividend_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """
    Fetch ``fund_div`` announcements aligned to Tushare's 16 official fields.

    Per ``local-214`` D3:
    - Explicitly requests official fields (no phantom ``ex_base``/``baseline_year``).
    - Preserves proposal rows where ``ex_date`` may be null; consumers filter
      strictly on ``stage == '实施'`` for ex-date/backtest payout logic.
    - Deduplicates on ``(instrument_id, ann_date, ex_date, stage)``.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="etf").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or end_date < start_date:
        return empty_lake_frame("etf_dividend_events")

    dates: list[date] = []
    cur = start_date
    while cur <= end_date:
        dates.append(cur)
        cur += timedelta(days=1)

    raw = _collect_daily_parts(
        client,
        "fund_div",
        _FUND_DIV_OFFICIAL_FIELDS,
        dates,
        options=_DailyCollectOptions(
            date_param="ann_date",
            check_single_date=False,
        ),
    )
    if raw.is_empty():
        return empty_lake_frame("etf_dividend_events")

    def _opt_date(col_name: str) -> pl.Expr:
        return (
            _date_expr(col_name)
            if col_name in raw.columns
            else pl.lit(None, dtype=pl.Date)
        )

    imp_expr = _opt_date("imp_anndate")
    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            pl.max_horizontal(_date_expr("ann_date"), imp_expr).alias("ann_date"),
            imp_expr.alias("imp_ann_date"),
            _opt_date("base_date").alias("base_date"),
            _opt_str(raw, "div_proc")
            .str.strip_chars()
            .replace("", None)
            .alias("stage"),
            _opt_date("ex_date").alias("ex_date"),
            _opt_date("record_date").alias("record_date"),
            _opt_date("pay_date").alias("pay_date"),
            _opt_date("earpay_date").alias("earnings_pay_date"),
            _opt_date("net_ex_date").alias("net_ex_date"),
            _opt_date("account_date").alias("account_date"),
        )
        .drop_nulls(subset=["ts_code", "ann_date"])
        .filter(pl.col("ann_date") <= end_date)
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("etf_dividend_events")

    prioritized = merged.sort(
        ["net_ex_date", "base_unit"]
        if {"net_ex_date", "base_unit"}.issubset(merged.columns)
        else ["ann_date"],
        descending=True,
        nulls_last=True,
    ).unique(
        subset=["instrument_id", "ann_date", "ex_date", "stage"],
        keep="first",
        maintain_order=True,
    )
    return prioritized.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("ann_date").cast(pl.Date),
        pl.col("imp_ann_date").cast(pl.Date),
        pl.col("base_date").cast(pl.Date),
        pl.col("stage").cast(pl.String),
        pl.col("ex_date").cast(pl.Date),
        pl.col("record_date").cast(pl.Date),
        pl.col("pay_date").cast(pl.Date),
        pl.col("earnings_pay_date").cast(pl.Date),
        pl.col("net_ex_date").cast(pl.Date),
        _opt_float(prioritized, "div_cash").alias("cash_div_per_unit"),
        _opt_float(prioritized, "base_unit").alias("base_unit"),
        _opt_float(prioritized, "ear_distr").alias("distributable_earnings"),
        _opt_float(prioritized, "ear_amount").alias("distributed_amount"),
        pl.col("account_date").cast(pl.Date),
        _opt_str(prioritized, "base_year").alias("base_year"),
    )
