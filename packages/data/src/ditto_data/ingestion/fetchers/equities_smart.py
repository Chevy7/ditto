"""A-share microstructure fetchers (limit list, margin, industry flow, top list)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort, TaxonomySectorRow
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.lake_catalog_store import (
    DQAnomalyInput,
    LakeCatalogStore,
)
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _SPARSE_DAILY_RANGE_MIN_DAYS,
    _attach_available_date_next_open,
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
    _TaxonomySectorWriterPort,
    resolve_equity_instrument_ids,
)
from ditto_data.lake.intervals import build_margin_eligibility_intervals
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.tushare.adapters.smart_money import (
    SmartMoneyTushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "fetch_eq_margin_daily_dates",
    "fetch_ref_margin_eligibility_intervals",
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
      status for all stocks (including ST) is derived on-read from ``eq_bar_daily``.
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
        logger.warning(
            "Dropping eq_limit_hit_daily rows with null/unknown limit_type",
            event="limit_hit_invalid_type_dropped",
            dropped_row_count=invalid_count,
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
        pl.col("_limit_type").cast(pl.String).alias("limit_type"),
        _opt_float(cleaned, "close").alias("_close"),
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
    )
    # Tushare ``limit_list_d`` occasionally emits suspended-day placeholder rows
    # with ``close == 0.0`` and ``amount == 0.0``; drop non-positive closes.
    positive_close = pl.col("_close").is_not_null() & (pl.col("_close") > 0.0)
    ghost_count = projected.filter(~positive_close).height
    if ghost_count > 0:
        logger.info(
            "Dropping eq_limit_hit_daily placeholder rows with close <= 0",
            event="limit_hit_placeholder_dropped",
            dropped_row_count=ghost_count,
        )
    filtered = projected.filter(positive_close).drop("_close")
    if filtered.is_empty():
        return empty_lake_frame("eq_limit_hit_daily")
    return filtered.unique(
        subset=["instrument_id", "trade_date", "limit_type"], keep="last"
    )


def fetch_ref_margin_eligibility_intervals(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    existing_active_ids: Collection[int] | None = None,
) -> pl.DataFrame:
    """Fetch ``margin_secs`` into SCD2 ``ref_margin_eligibility_intervals``."""
    inst_df = _instrument_lookup_df(reference_store).select("ts_code", "instrument_id")
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("ref_margin_eligibility_intervals")
    raw = _collect_daily_parts(
        client,
        "margin_secs",
        "ts_code,trade_date,name,exchange",
        sorted(set(trade_dates)),
        options=_DailyCollectOptions(
            auxiliary_permission_degradable=True,
            catalog_store=catalog_store,
            dataset_key="ref_margin_eligibility_intervals",
        ),
    )
    if raw.is_empty() or not {"ts_code", "trade_date"}.issubset(raw.columns):
        return empty_lake_frame("ref_margin_eligibility_intervals")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="ref_margin_eligibility_intervals",
    )
    if merged.is_empty():
        return empty_lake_frame("ref_margin_eligibility_intervals")
    active_by_date: dict[date, set[int]] = {}
    for row in merged.select("instrument_id", "trade_date").iter_rows():
        iid_raw, d_raw = row
        if isinstance(d_raw, date) and iid_raw is not None:
            active_by_date.setdefault(d_raw, set()).add(int(iid_raw))
    if not active_by_date:
        return empty_lake_frame("ref_margin_eligibility_intervals")

    prev_active: set[int] = (
        {int(i) for i in existing_active_ids} if existing_active_ids else set()
    )
    obs_rows: list[tuple[int, date, bool, bool]] = []
    for d in sorted(active_by_date):
        today_active = active_by_date[d]
        for iid in sorted(today_active):
            obs_rows.append((iid, d, True, True))
        for iid in sorted(prev_active - today_active):
            obs_rows.append((iid, d, False, False))
        prev_active = today_active

    obs = pl.DataFrame(
        {
            "instrument_id": [r[0] for r in obs_rows],
            "trade_date": [r[1] for r in obs_rows],
            "is_margin_buy_eligible": [r[2] for r in obs_rows],
            "is_short_sell_eligible": [r[3] for r in obs_rows],
        },
        schema={
            "instrument_id": pl.Int64,
            "trade_date": pl.Date,
            "is_margin_buy_eligible": pl.Boolean,
            "is_short_sell_eligible": pl.Boolean,
        },
    )
    return build_margin_eligibility_intervals(obs, reference_store=reference_store)


def fetch_eq_margin_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    margin_secs_dates: Sequence[date] = (),
) -> pl.DataFrame:
    """Fetch ``margin_detail`` into ``eq_margin_daily`` with ``available_date``."""
    _ = margin_secs_dates
    inst_df = _instrument_lookup_df(reference_store).select("ts_code", "instrument_id")
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("eq_margin_daily")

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
    if raw.is_empty():
        return empty_lake_frame("eq_margin_daily")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="eq_margin_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_margin_daily")
    shaped = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        _opt_float(merged, "rzye").alias("margin_buy_balance"),
        _opt_float(merged, "rzmre").alias("margin_buy_amount"),
        _opt_float(merged, "rzche").alias("margin_repay_amount"),
        _opt_float(merged, "rqye").alias("short_sell_balance"),
        _opt_float(merged, "rqmcl").alias("short_sell_volume"),
        _opt_float(merged, "rqyl").alias("short_sell_balance_shares"),
        _opt_float(merged, "rzrqye").alias("total_margin_short_balance"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")
    with_avail = _attach_available_date_next_open(
        shaped, date_col="trade_date", reference_store=reference_store
    )
    return with_avail.select(
        "instrument_id",
        "trade_date",
        "available_date",
        "margin_buy_balance",
        "margin_buy_amount",
        "margin_repay_amount",
        "short_sell_balance",
        "short_sell_volume",
        "short_sell_balance_shares",
        "total_margin_short_balance",
    )


def _sync_ths_taxonomy_sectors(
    raw: pl.DataFrame,
    reference_store: ReferenceReaderPort | None,
) -> None:
    if (
        not isinstance(reference_store, _TaxonomySectorWriterPort)
        or raw.is_empty()
        or not {"ts_code", "industry"}.issubset(raw.columns)
    ):
        return
    pairs = (
        raw.select(
            pl.col("ts_code").cast(pl.String).str.strip_chars().alias("sector_code"),
            pl.col("industry").cast(pl.String).str.strip_chars().alias("sector_name"),
        )
        .drop_nulls()
        .filter((pl.col("sector_code") != "") & (pl.col("sector_name") != ""))
        .unique(subset=["sector_code"], keep="last")
    )
    if pairs.is_empty():
        return
    reference_store.upsert_taxonomy_sectors(
        [
            TaxonomySectorRow(
                taxonomy="ths",
                sector_code=str(code),
                sector_name=str(name),
                level=1,
            )
            for code, name in pairs.iter_rows()
        ]
    )


def _shape_ths_sector_moneyflow_frame(
    raw: pl.DataFrame,
    *,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    if raw.is_empty():
        return empty_lake_frame("idx_sector_moneyflow_daily")
    _sync_ths_taxonomy_sectors(raw, reference_store)
    return raw.select(
        pl.lit("ths", dtype=pl.String).alias("taxonomy"),
        _opt_str(raw, "ts_code").alias("sector_code"),
        pl.col("trade_date").cast(pl.Date),
        _opt_float(raw, "pct_change").alias("change_rate"),
        _opt_int(raw, "company_num").alias("constituent_count"),
        _opt_float(raw, "net_buy_amount").alias("net_buy_amount"),
        _opt_float(raw, "net_sell_amount").alias("net_sell_amount"),
        _opt_float(raw, "net_amount").alias("net_amount"),
    ).drop_nulls(subset=["taxonomy", "sector_code", "trade_date"])


def fetch_smart_industry_flow_day(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    target_date: date,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Fetch daily THS industry capital flow into ``idx_sector_moneyflow_daily``."""
    adapter = SmartMoneyTushareAdapter(settings=settings, _client=client)
    raw = adapter.fetch_industry_flow_ths(trade_date=target_date.strftime("%Y%m%d"))
    return _shape_ths_sector_moneyflow_frame(raw, reference_store=reference_store)


_THS_INDUSTRY_FLOW_WINDOW_DAYS: Final[int] = 45


def _fetch_ths_industry_flow_window(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None = None,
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
        logger.warning(
            "moneyflow_ind_ths range query failed; bisecting window",
            event="ths_industry_flow_range_bisected",
            start_date=str(start_date),
            end_date=str(end_date),
            error_type=type(exc).__name__,
            error=failure_detail(exc),
        )
        return _bisect_date_range(
            lambda s, e: _fetch_ths_industry_flow_window(
                settings=settings,
                client=client,
                start_date=s,
                end_date=e,
                reference_store=reference_store,
            ),
            start_date,
            end_date,
        )
    return _shape_ths_sector_moneyflow_frame(raw, reference_store=reference_store)


def fetch_smart_industry_flow_dates(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    trade_dates: Sequence[date],
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Fetch THS industry capital flow across ``trade_dates`` (range-batched)."""
    if not trade_dates:
        return empty_lake_frame("idx_sector_moneyflow_daily")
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
                    reference_store=reference_store,
                ),
            )
            if not part.is_empty()
        ]
        if not parts:
            return empty_lake_frame("idx_sector_moneyflow_daily")
        allowed = list(dict.fromkeys(trade_dates))
        combined = (
            pl.concat(parts, how="diagonal_relaxed")
            .filter(pl.col("trade_date").is_in(allowed))
            .unique(subset=["taxonomy", "sector_code", "trade_date"], keep="last")
        )
        return (
            combined
            if not combined.is_empty()
            else empty_lake_frame("idx_sector_moneyflow_daily")
        )
    parts = [
        part
        for part in _query_each(
            client,
            list(trade_dates),
            lambda worker, day: fetch_smart_industry_flow_day(
                settings=settings,
                client=worker,
                target_date=day,
                reference_store=reference_store,
            ),
        )
        if not part.is_empty()
    ]
    if not parts:
        return empty_lake_frame("idx_sector_moneyflow_daily")
    return pl.concat(parts, how="diagonal_relaxed").unique(
        subset=["taxonomy", "sector_code", "trade_date"], keep="last"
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
        return empty_lake_frame("eq_dragon_tiger_seat_daily")

    raw = _collect_daily_parts(
        client,
        "top_inst",
        "trade_date,ts_code,exalter,side,buy,sell,net_buy,reason",
        trade_dates,
    )
    if raw.is_empty():
        return empty_lake_frame("eq_dragon_tiger_seat_daily")

    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_dragon_tiger_seat_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_dragon_tiger_seat_daily")

    prepared = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        _opt_str(merged, "side", "").alias("side"),
        _opt_str(merged, "exalter", "").alias("seat_name"),
        _opt_str(merged, "reason", "").alias("reason"),
        _opt_float(merged, "buy").alias("_buy"),
        _opt_float(merged, "sell").alias("_sell"),
        _opt_float(merged, "net_buy").alias("_net_buy"),
    )
    pk_group = ["instrument_id", "trade_date", "side", "seat_name", "reason"]
    return prepared.group_by(pk_group, maintain_order=True).agg(
        _null_preserving_sum("_buy", "buy_amount"),
        _null_preserving_sum("_sell", "sell_amount"),
        _null_preserving_sum("_net_buy", "net_buy_amount"),
    )
