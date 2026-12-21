"""A-share microstructure fetchers (limit list, margin, industry flow, top list)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers._common import (
    _LOGGER,
    _SPARSE_DAILY_RANGE_MIN_DAYS,
    _bisect_date_range,
    _collect_daily_parts,
    _collect_sparse_daily_range,
    _DailyCollectOptions,
    _date_expr,
    _instrument_lookup_df,
    _is_bisectable_range_error,
    _null_preserving_sum,
    _opt_float,
    _opt_int,
    _opt_str,
    _query_each,
    _split_date_windows,
    resolve_equity_instrument_ids,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.tushare.adapters.smart_money import (
    SmartMoneyTushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "fetch_eq_margin_daily_dates",
    "fetch_smart_industry_flow_dates",
    "fetch_smart_industry_flow_day",
    "fetch_smart_limit_list_dates",
    "fetch_smart_top_list_inst_dates",
]


_VALID_LIMIT_TYPES: Final[frozenset[str]] = frozenset({"U", "D", "Z"})


def fetch_smart_limit_list_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """
    Fetch ``limit_list_d`` (limit-up / limit-down / broken-limit events).

    IMPORTANT (``local-214`` D3):
    - Tushare ``limit_list_d`` excludes ST stocks; authoritative limit-hit
      status for all stocks (including ST) lives in ``eq_bars_daily.is_limit_*``.
    - Rows with null or unknown ``limit`` (outside ``{"U", "D", "Z"}``) are
      NEVER fabricated as ``"U"`` — they are dropped and recorded as an L3
      ``LIMIT_LIST_INVALID_TYPE_DROPPED`` DQ anomaly.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("eq_limit_hit_daily")
    raw = _collect_sparse_daily_range(
        client,
        "limit_list_d",
        "ts_code,trade_date,limit,close,pct_chg,amount,limit_amount,"
        + "fd_amount,first_time,last_time,open_times,up_stat,limit_times,"
        + "turnover_ratio",
        trade_dates,
        max_window_days=14,
        options=_DailyCollectOptions(
            catalog_store=catalog_store,
            dataset_key="eq_limit_hit_daily",
        ),
    )
    if raw.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_limit_hit_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")

    limit_col = (
        pl.col("limit").cast(pl.String).str.strip_chars().str.to_uppercase()
        if "limit" in merged.columns
        else pl.lit(None, dtype=pl.String)
    )
    with_limit = merged.with_columns(limit_col.alias("_limit_type"))
    valid_mask = pl.col("_limit_type").is_in(list(_VALID_LIMIT_TYPES))
    invalid_count = with_limit.filter(~valid_mask).height
    if invalid_count > 0:
        _LOGGER.warning(
            "Dropping %d eq_limit_hit_daily row(s) with null/unknown limit_type",
            invalid_count,
        )
        if catalog_store is not None:
            catalog_store.record_dq_anomaly(
                DQAnomalyInput(
                    dataset_key="eq_limit_hit_daily",
                    trade_date=max(trade_dates),
                    severity="L3_DEGRADE_WITH_BADGE",
                    rule_code="LIMIT_LIST_INVALID_TYPE_DROPPED",
                    reason=(
                        f"Dropped {invalid_count} limit_list_d row(s) with null or "
                        "non-U/D/Z limit flag instead of fabricating 'U'"
                    ),
                    disposition="open",
                )
            )
    cleaned = with_limit.filter(valid_mask)
    if cleaned.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")
    projected = cleaned.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("_limit_type").cast(pl.String).alias("limit_type"),
        _opt_float(cleaned, "close").alias("close"),
        _opt_float(cleaned, "pct_chg", 0.01).alias("change_rate"),
        _opt_float(cleaned, "amount").alias("amount"),
        _opt_float(cleaned, "limit_amount").alias("limit_turnover_amount"),
        _opt_float(cleaned, "fd_amount").alias("seal_order_amount"),
        _opt_str(cleaned, "first_time").alias("first_seal_time"),
        _opt_str(cleaned, "last_time").alias("last_seal_time"),
        pl.col("open_times").cast(pl.Int64, strict=False)
        if "open_times" in cleaned.columns
        else pl.lit(None, dtype=pl.Int64).alias("open_times"),
        _opt_str(cleaned, "up_stat").alias("limit_streak_stat"),
        pl.col("limit_times").cast(pl.Int64, strict=False)
        if "limit_times" in cleaned.columns
        else pl.lit(None, dtype=pl.Int64).alias("limit_times"),
        _opt_float(cleaned, "turnover_ratio", 0.01).alias("turnover_ratio"),
    )
    # Tushare ``limit_list_d`` occasionally emits suspended-day placeholder rows
    # with ``close == 0.0`` and ``amount == 0.0``; drop non-positive closes.
    positive_close = pl.col("close").is_not_null() & (pl.col("close") > 0.0)
    ghost_count = projected.filter(~positive_close).height
    if ghost_count > 0:
        _LOGGER.info(
            "Dropping %d eq_limit_hit_daily placeholder row(s) with close <= 0",
            ghost_count,
        )
    filtered = projected.filter(positive_close)
    if filtered.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")
    return filtered.unique(
        subset=["instrument_id", "trade_date", "limit_type"], keep="last"
    )


def _fetch_margin_secs_eligible_keys(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    inst_df: pl.DataFrame,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch ``margin_secs`` PIT pool keyed by ``(instrument_id, trade_date)``."""
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "trade_date": pl.Date,
            "ticker": pl.String,
            "is_margin_eligible": pl.Boolean,
        }
    )
    if not trade_dates:
        return empty
    raw = _collect_daily_parts(
        client,
        "margin_secs",
        "ts_code,trade_date,name,exchange",
        sorted(set(trade_dates)),
        options=_DailyCollectOptions(
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="eq_margin_daily",
        ),
    )
    if raw.is_empty() or not {"ts_code", "trade_date"}.issubset(raw.columns):
        return empty
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_margin_daily",
    )
    if merged.is_empty():
        return empty
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.lit(True, dtype=pl.Boolean).alias("is_margin_eligible"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def fetch_eq_margin_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    margin_secs_dates: Sequence[date] = (),
) -> pl.DataFrame:
    """Fetch ``margin_detail`` + optional ``margin_secs`` into ``eq_margin_daily``."""
    inst_df = _instrument_lookup_df(reference_store).select("ts_code", "instrument_id")
    if inst_df.is_empty() or (not trade_dates and not margin_secs_dates):
        return empty_lake_frame("eq_margin_daily")

    margin_df = empty_lake_frame("eq_margin_daily")
    if trade_dates:
        raw = _collect_daily_parts(
            client,
            "margin_detail",
            "ts_code,trade_date,rzye,rqye,rzmre,rzche,rqyl,rqmcl,rzrqye",
            trade_dates,
            options=_DailyCollectOptions(
                catalog_store=catalog_store,
                dataset_key="eq_margin_daily",
            ),
        )
        if not raw.is_empty():
            merged = resolve_equity_instrument_ids(
                raw.with_columns(
                    pl.col("ts_code").cast(pl.String),
                    _date_expr("trade_date").alias("trade_date"),
                ).drop_nulls(subset=["ts_code", "trade_date"]),
                reference_store=reference_store,
                inst_df=inst_df,
                dataset_key="eq_margin_daily",
            )
            if not merged.is_empty():
                margin_df = merged.select(
                    pl.col("instrument_id").cast(pl.Int64),
                    pl.col("trade_date").cast(pl.Date),
                    pl.col("ts_code").cast(pl.String).alias("ticker"),
                    _opt_float(merged, "rzye").alias("margin_buy_balance"),
                    _opt_float(merged, "rzmre").alias("margin_buy_amount"),
                    _opt_float(merged, "rzche").alias("margin_repay_amount"),
                    _opt_float(merged, "rqye").alias("short_sell_balance"),
                    _opt_float(merged, "rqmcl").alias("short_sell_volume"),
                    _opt_float(merged, "rqyl").alias("short_sell_balance_shares"),
                    _opt_float(merged, "rzrqye").alias("total_margin_short_balance"),
                    pl.lit(None, dtype=pl.Boolean).alias("is_margin_eligible"),
                ).unique(subset=["instrument_id", "trade_date"], keep="last")

    secs_df = (
        _fetch_margin_secs_eligible_keys(
            client=client,
            reference_store=reference_store,
            catalog_store=catalog_store,
            inst_df=inst_df,
            trade_dates=margin_secs_dates,
        )
        if margin_secs_dates
        else pl.DataFrame()
    )
    if margin_df.is_empty() and secs_df.is_empty():
        return empty_lake_frame("eq_margin_daily")
    if secs_df.is_empty():
        return margin_df
    if margin_df.is_empty():
        return secs_df.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("ticker").cast(pl.String),
            pl.lit(None, dtype=pl.Float64).alias("margin_buy_balance"),
            pl.lit(None, dtype=pl.Float64).alias("margin_buy_amount"),
            pl.lit(None, dtype=pl.Float64).alias("margin_repay_amount"),
            pl.lit(None, dtype=pl.Float64).alias("short_sell_balance"),
            pl.lit(None, dtype=pl.Float64).alias("short_sell_volume"),
            pl.lit(None, dtype=pl.Float64).alias("short_sell_balance_shares"),
            pl.lit(None, dtype=pl.Float64).alias("total_margin_short_balance"),
            pl.col("is_margin_eligible").cast(pl.Boolean),
        )
    joined = margin_df.join(
        secs_df,
        on=["instrument_id", "trade_date"],
        how="full",
        coalesce=True,
        suffix="__secs",
    )
    return joined.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.coalesce([pl.col("ticker"), pl.col("ticker__secs")]).alias("ticker"),
        pl.col("margin_buy_balance").cast(pl.Float64),
        pl.col("margin_buy_amount").cast(pl.Float64),
        pl.col("margin_repay_amount").cast(pl.Float64),
        pl.col("short_sell_balance").cast(pl.Float64),
        pl.col("short_sell_volume").cast(pl.Float64),
        pl.col("short_sell_balance_shares").cast(pl.Float64),
        pl.col("total_margin_short_balance").cast(pl.Float64),
        pl.coalesce(
            [pl.col("is_margin_eligible__secs"), pl.col("is_margin_eligible")]
        ).alias("is_margin_eligible"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def _shape_ths_sector_moneyflow_frame(raw: pl.DataFrame) -> pl.DataFrame:
    if raw.is_empty():
        return empty_lake_frame("idx_ths_sector_moneyflow_daily")
    return raw.select(
        pl.col("trade_date").cast(pl.Date),
        _opt_str(raw, "ts_code").alias("sector_code"),
        _opt_str(raw, "industry").alias("sector_name"),
        _opt_str(raw, "lead_stock").alias("lead_stock"),
        _opt_float(raw, "pct_change").alias("change_rate"),
        _opt_int(raw, "company_num").alias("constituent_count"),
        _opt_float(raw, "net_buy_amount").alias("net_buy_amount"),
        _opt_float(raw, "net_sell_amount").alias("net_sell_amount"),
        _opt_float(raw, "net_amount").alias("net_amount"),
    ).drop_nulls(subset=["trade_date", "sector_code"])


def fetch_smart_industry_flow_day(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    target_date: date,
) -> pl.DataFrame:
    """Fetch daily THS industry capital flow."""
    adapter = SmartMoneyTushareAdapter(settings=settings, _client=client)
    raw = adapter.fetch_industry_flow_ths(trade_date=target_date.strftime("%Y%m%d"))
    return _shape_ths_sector_moneyflow_frame(raw)


_THS_INDUSTRY_FLOW_WINDOW_DAYS: Final[int] = 45


def _fetch_ths_industry_flow_window(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    adapter = SmartMoneyTushareAdapter(settings=settings, _client=client)
    try:
        raw = adapter.fetch_industry_flow_ths(
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
        )
    except Exception as exc:
        if start_date >= end_date or not _is_bisectable_range_error(exc):
            raise
        _LOGGER.warning(
            "moneyflow_ind_ths range %s..%s hit %s (%s); bisecting window",
            start_date,
            end_date,
            type(exc).__name__,
            exc,
        )
        return _bisect_date_range(
            lambda s, e: _fetch_ths_industry_flow_window(
                settings=settings,
                client=client,
                start_date=s,
                end_date=e,
            ),
            start_date,
            end_date,
        )
    return _shape_ths_sector_moneyflow_frame(raw)


def fetch_smart_industry_flow_dates(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch THS industry capital flow across ``trade_dates`` (range-batched)."""
    if not trade_dates:
        return empty_lake_frame("idx_ths_sector_moneyflow_daily")
    if len(trade_dates) > _SPARSE_DAILY_RANGE_MIN_DAYS:
        windows = _split_date_windows(
            min(trade_dates), max(trade_dates), _THS_INDUSTRY_FLOW_WINDOW_DAYS
        )
        parts = [
            part
            for part in _query_each(
                client,
                windows,
                lambda worker, win: _fetch_ths_industry_flow_window(
                    settings=settings,
                    client=worker,
                    start_date=win[0],
                    end_date=win[1],
                ),
            )
            if not part.is_empty()
        ]
        if not parts:
            return empty_lake_frame("idx_ths_sector_moneyflow_daily")
        allowed = list(dict.fromkeys(trade_dates))
        combined = (
            pl.concat(parts, how="diagonal_relaxed")
            .filter(pl.col("trade_date").is_in(allowed))
            .unique(subset=["sector_code", "trade_date"], keep="last")
        )
        return (
            combined
            if not combined.is_empty()
            else empty_lake_frame("idx_ths_sector_moneyflow_daily")
        )
    parts = [
        part
        for part in _query_each(
            client,
            list(trade_dates),
            lambda worker, day: fetch_smart_industry_flow_day(
                settings=settings, client=worker, target_date=day
            ),
        )
        if not part.is_empty()
    ]
    if not parts:
        return empty_lake_frame("idx_ths_sector_moneyflow_daily")
    return pl.concat(parts, how="diagonal_relaxed").unique(
        subset=["sector_code", "trade_date"], keep="last"
    )


def fetch_smart_top_list_inst_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch ``top_inst`` institutional seat rows aggregated by Lake v2 PK."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("eq_dragon_tiger_inst_daily")

    raw = _collect_daily_parts(
        client,
        "top_inst",
        "trade_date,ts_code,exalter,side,buy,sell,net_buy,reason",
        trade_dates,
    )
    if raw.is_empty():
        return empty_lake_frame("eq_dragon_tiger_inst_daily")

    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_dragon_tiger_inst_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_dragon_tiger_inst_daily")

    prepared = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        _opt_str(merged, "side", "").alias("side"),
        _opt_str(merged, "exalter", "").alias("seat_name"),
        _opt_str(merged, "reason", "").alias("reason"),
        _opt_float(merged, "buy").alias("_buy"),
        _opt_float(merged, "sell").alias("_sell"),
        _opt_float(merged, "net_buy").alias("_net_buy"),
    )
    pk_group = ["instrument_id", "trade_date", "ticker", "side", "seat_name", "reason"]
    return prepared.group_by(pk_group, maintain_order=True).agg(
        _null_preserving_sum("_buy", "buy_amount"),
        _null_preserving_sum("_sell", "sell_amount"),
        _null_preserving_sum("_net_buy", "net_buy_amount"),
    )
