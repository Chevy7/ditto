"""A-share equity daily OHLCV, valuation, moneyflow, CYQ & Fuyao fetchers."""

from __future__ import annotations

from collections.abc import (
    Callable,
    Collection,
    Sequence,
)
from datetime import (
    date,
    timedelta,
)

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _LOTS_TO_SHARES,
    _PCT_TO_DECIMAL,
    _THOUSANDS_TO_YUAN,
    _collect_daily_parts,
    _date_expr,
    _instrument_lookup_df,
    _left_join_ts_date,
    _opt_float,
    _query_each,
    _safe_query,
    assert_exchange_coverage,
    resolve_equity_instrument_ids,
)
from ditto_data.ingestion.fetchers.equities_pit import (
    _STOCK_ST_AVAILABLE_FROM,
    _assert_equity_companion_coverage,
    _attach_pit_names,
    _attach_stock_st_flags,
    _fetch_namechange_cached,
    _fetch_stock_st_keys,
    _fetch_suspended_keys,
    _load_dividend_ex_dates,
    _merge_suspended_equity_rows,
    _price_limit_rule_expr,
    _record_price_limit_divergences,
)
from ditto_data.lake.intervals import (
    OPEN_ENDED_SENTINEL,
    build_security_status_intervals,
)
from ditto_data.lake.price_limits import (
    PriceLimitDivergence,
    apply_stock_price_limits,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.quality.adj_quarantine import (
    ADJ_STATUS_MISSING,
    ADJ_STATUS_OK,
)
from ditto_data.sources.protocols import FuyaoEmergencySourcePort
from ditto_data.sources.tushare import empty_tushare_code_frame, tushare_code_params
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "build_equity_adj_refetcher",
    "fetch_equity_cyq_perf_dates",
    "fetch_equity_daily_basic_dates",
    "fetch_equity_daily_dates",
    "fetch_equity_daily_fuyao",
    "fetch_equity_moneyflow_dates",
    "fetch_ref_security_status_intervals",
]


class _EquityAdjRefetcher:
    """Single-symbol and multi-lane ``_query_each`` ``adj_factor`` refetcher."""

    def __init__(
        self,
        client: TushareClient,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> None:
        self._client = client
        self._start_date = start_date
        self._end_date = end_date

    def _query_one(self, worker: TushareClient, ticker: str) -> pl.DataFrame:
        if self._start_date is not None and self._end_date is not None:
            refetched = _safe_query(
                worker,
                "adj_factor",
                "ts_code,trade_date,adj_factor",
                extra_params=tushare_code_params(ticker),
                start_date=self._start_date.strftime("%Y%m%d"),
                end_date=self._end_date.strftime("%Y%m%d"),
            )
        else:
            refetched = _safe_query(
                worker,
                "adj_factor",
                "ts_code,trade_date,adj_factor",
                extra_params=tushare_code_params(ticker),
            )
        if refetched.is_empty():
            return refetched
        return refetched.select(
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False).alias("adj_factor"),
        )

    def __call__(self, ticker: str) -> pl.DataFrame:
        return self._query_one(self._client, ticker)

    def refetch_batch(self, ts_codes: Sequence[str]) -> dict[str, pl.DataFrame]:
        unique_codes = list(dict.fromkeys(ts_codes))
        if not unique_codes:
            return {}
        frames = _query_each(self._client, unique_codes, self._query_one)
        return dict(zip(unique_codes, frames, strict=True))


def build_equity_adj_refetcher(
    client: TushareClient,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
) -> Callable[[str], pl.DataFrame]:
    """Return a multi-lane ``adj_factor`` refetcher for ``LakeDQGateService``."""
    return _EquityAdjRefetcher(client, start_date=start_date, end_date=end_date)


def fetch_equity_daily_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    dividend_ex_dates: pl.DataFrame | None = None,
    namechange: pl.DataFrame | None = None,
    lake_reader: LakePartitionReader | None = None,
) -> pl.DataFrame:
    """Fetch A-share daily OHLCV + suspend_d + adj_factor + stk_limit with L2 gate."""
    if not trade_dates:
        return empty_lake_frame("eq_bar_daily")
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id", "name", "board", "list_date", "delist_date"
    )
    if inst_df.is_empty():
        return empty_lake_frame("eq_bar_daily")

    bars_raw = _collect_daily_parts(
        client,
        "daily",
        "ts_code,trade_date,open,high,low,close,pre_close,vol,amount",
        trade_dates,
    )
    if bars_raw.is_empty():
        return empty_lake_frame("eq_bar_daily")

    bars_all = (
        bars_raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .unique(subset=["ts_code", "trade_date"], keep="last")
    )
    suspended_keys = _fetch_suspended_keys(client, trade_dates)
    bars_all = _merge_suspended_equity_rows(bars_all, suspended_keys, inst_df)
    adj_raw = _collect_daily_parts(
        client, "adj_factor", "ts_code,trade_date,adj_factor", trade_dates
    )
    bars_all = _left_join_ts_date(
        bars_all,
        adj_raw,
        select_exprs=(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
            pl.col("adj_factor").cast(pl.Float64, strict=False),
        ),
        fallback_exprs=(pl.lit(None, dtype=pl.Float64).alias("adj_factor"),),
    )
    lim_raw = _collect_daily_parts(
        client, "stk_limit", "ts_code,trade_date,up_limit,down_limit", trade_dates
    )
    bars_all = _left_join_ts_date(
        bars_all,
        lim_raw,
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
    joined = resolve_equity_instrument_ids(
        bars_all,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="eq_bar_daily",
    )
    # Exclude pre-listing NEEQ OTC quotes for BSE stocks (trade_date < list_date),
    # which lack exchange adj_factor and daily price limits prior to listing.
    if not joined.is_empty() and {"board", "list_date"}.issubset(joined.columns):
        pre_listing_bse = (
            (pl.col("board").cast(pl.String).str.to_lowercase() == "bse")
            & pl.col("list_date").is_not_null()
            & (pl.col("trade_date") < pl.col("list_date"))
        )
        joined = joined.filter(~pre_listing_bse)
    if joined.is_empty():
        return empty_lake_frame("eq_bar_daily")

    if namechange is not None:
        joined = _attach_pit_names(joined, namechange)
    else:
        st_dates = [d for d in trade_dates if d >= _STOCK_ST_AVAILABLE_FROM]
        st_keys, st_covered_dates = (
            _fetch_stock_st_keys(client, st_dates, catalog_store=catalog_store)
            if st_dates
            else (
                empty_tushare_code_frame(
                    {
                        "trade_date": pl.Date,
                        "_is_st_listed": pl.Boolean,
                    }
                ),
                set(),
            )
        )
        joined = _attach_stock_st_flags(
            joined,
            st_keys,
            st_covered_dates,
            client=client,
            catalog_store=catalog_store,
        )
    eff_div_ex = (
        dividend_ex_dates
        if dividend_ex_dates is not None
        else _load_dividend_ex_dates(lake_reader, "corp_dividend_events")
    )
    open_dates = reference_store.list_trading_days(
        min(trade_dates) - timedelta(days=30),
        max(trade_dates) + timedelta(days=40),
    )
    normalized, limit_divergences = _normalize_equity_daily(
        joined,
        dividend_ex_dates=eff_div_ex,
        open_dates=open_dates or None,
    )
    _assert_equity_companion_coverage(normalized)
    assert_exchange_coverage(
        normalized,
        dataset_key="eq_bar_daily",
        reference_store=reference_store,
        asset_class="stock",
    )
    _record_price_limit_divergences(catalog_store, "eq_bar_daily", limit_divergences)
    return normalized.select(
        "instrument_id",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "volume",
        "amount",
        "adj_factor",
        "up_limit",
        "down_limit",
        "limit_rule",
        "limit_source",
        "is_suspended",
        "suspend_timing",
        "adj_status",
    )


def _normalize_equity_daily(
    joined: pl.DataFrame,
    *,
    dividend_ex_dates: pl.DataFrame | None = None,
    open_dates: Sequence[date] | None = None,
) -> tuple[pl.DataFrame, list[PriceLimitDivergence]]:
    close_col = _opt_float(joined, "close")
    high_col = _opt_float(joined, "high")
    low_col = _opt_float(joined, "low")
    up_col = _opt_float(joined, "up_limit")
    down_col = _opt_float(joined, "down_limit")
    vol_shares = _opt_float(joined, "vol", 100.0)
    amt_yuan = _opt_float(joined, "amount", 1000.0)
    if "_is_st_flag" in joined.columns:
        is_st_expr = pl.col("_is_st_flag").cast(pl.Boolean).fill_null(False)
    else:
        name_col = "_pit_name" if "_pit_name" in joined.columns else "name"
        is_st_expr = (
            pl.col(name_col)
            .cast(pl.String)
            .fill_null("")
            .str.to_uppercase()
            .str.contains("ST")
        )
    susp_announced = (
        pl.col("_is_suspend_announced").fill_null(False)
        if "_is_suspend_announced" in joined.columns
        else pl.lit(False)
    )
    list_date_expr = (
        pl.col("list_date").cast(pl.Date)
        if "list_date" in joined.columns
        else pl.lit(None, dtype=pl.Date).alias("list_date")
    )
    delist_date_expr = (
        pl.col("delist_date").cast(pl.Date)
        if "delist_date" in joined.columns
        else pl.lit(None, dtype=pl.Date).alias("delist_date")
    )
    # Never fall back to current instrument_master.name for historical bars:
    # final delisted names (e.g. "退市海润") would leak backward and corrupt
    # earlier years' limit_rule; delist_date drives the 15d delisting window.
    stock_name_expr = (
        pl.col("_pit_name").cast(pl.String).alias("stock_name")
        if "_pit_name" in joined.columns
        else pl.lit(None, dtype=pl.String).alias("stock_name")
    )
    suspend_timing_expr = (
        pl.col("suspend_timing").cast(pl.String).alias("suspend_timing")
        if "suspend_timing" in joined.columns
        else pl.lit(None, dtype=pl.String).alias("suspend_timing")
    )
    staged = joined.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("board").cast(pl.String).alias("board"),
        list_date_expr,
        delist_date_expr,
        stock_name_expr,
        _opt_float(joined, "open").alias("open"),
        high_col.alias("high"),
        low_col.alias("low"),
        close_col.alias("close"),
        _opt_float(joined, "pre_close").alias("pre_close"),
        vol_shares.alias("volume"),
        amt_yuan.alias("amount"),
        _opt_float(joined, "adj_factor").alias("adj_factor"),
        up_col.alias("up_limit"),
        down_col.alias("down_limit"),
        ((vol_shares.fill_null(0.0) <= 0.0) | susp_announced).alias("is_suspended"),
        suspend_timing_expr,
        is_st_expr.alias("is_st"),
        pl.lit(ADJ_STATUS_OK, dtype=pl.String).alias("adj_status"),
        pl.lit("tushare", dtype=pl.String).alias("source"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")
    applied, divergences = apply_stock_price_limits(
        staged,
        dividend_ex_dates=dividend_ex_dates,
        open_dates=open_dates,
    )
    return (
        applied.select(
            "instrument_id",
            "trade_date",
            "board",
            "open",
            "high",
            "low",
            "close",
            "pre_close",
            "volume",
            "amount",
            "adj_factor",
            "up_limit",
            "down_limit",
            "limit_rule",
            "limit_source",
            "is_suspended",
            "suspend_timing",
            "adj_status",
        ),
        divergences,
    )


def _collect_suspended_codes_from_partition(
    part: pl.DataFrame,
    target_days: Sequence[date],
    *,
    reference_store: ReferenceReaderPort | None,
    out: dict[date, set[str]],
) -> None:
    if part.is_empty() or not {"trade_date", "is_suspended"}.issubset(part.columns):
        return
    susp_mask = pl.col("is_suspended").fill_null(False) & pl.col("trade_date").is_in(
        list(target_days)
    )
    code_col = (
        "ticker"
        if "ticker" in part.columns
        else ("ts_code" if "ts_code" in part.columns else None)
    )
    if code_col is not None:
        for day_val, code_val in (
            part.filter(susp_mask).select("trade_date", code_col).iter_rows()
        ):
            if isinstance(day_val, date) and code_val:
                out.setdefault(day_val, set()).add(str(code_val).strip().upper())
        return
    if "instrument_id" not in part.columns or reference_store is None:
        return
    susp = part.filter(susp_mask).select("trade_date", "instrument_id")
    if susp.is_empty():
        return
    ids = [
        int(i) for i in susp.get_column("instrument_id").drop_nulls().unique().to_list()
    ]
    id_to_code = reference_store.get_tickers_by_ids(ids)
    for day_val, iid_val in susp.iter_rows():
        if isinstance(day_val, date) and iid_val is not None:
            code = id_to_code.get(int(iid_val))
            if code:
                out.setdefault(day_val, set()).add(code.strip().upper())


def _load_suspended_equity_codes(
    lake_reader: LakePartitionReader | None,
    trade_dates: Sequence[date],
    *,
    reference_store: ReferenceReaderPort | None = None,
) -> dict[date, set[str]]:
    """Load persisted suspended ``ts_code`` sets by ``trade_date``."""
    if lake_reader is None or not trade_dates:
        return {}
    target_days = sorted(set(trade_dates))
    years = sorted({str(d.year) for d in target_days})
    available = set(lake_reader.list_partitions("eq_bar_daily"))
    out: dict[date, set[str]] = {}
    for yr in years:
        if yr in available:
            _collect_suspended_codes_from_partition(
                lake_reader.read_partition("eq_bar_daily", yr),
                target_days,
                reference_store=reference_store,
                out=out,
            )
    return out


def fetch_equity_daily_basic_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
    lake_reader: LakePartitionReader | None = None,
) -> pl.DataFrame:
    """Fetch A-share daily_basic valuation & turnover metrics (RMB yuan / decimal)."""
    if not trade_dates:
        return empty_lake_frame("eq_valuation_daily")
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("eq_valuation_daily")

    fields = (
        "ts_code,trade_date,pe,pe_ttm,pb,ps,ps_ttm,dv_ratio,dv_ttm,"
        "total_mv,circ_mv,total_share,float_share,free_share,turnover_rate_f,volume_ratio"
    )
    raw = _collect_daily_parts(client, "daily_basic", fields, trade_dates)
    if raw.is_empty():
        return empty_lake_frame("eq_valuation_daily")

    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_valuation_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_valuation_daily")
    out = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        _opt_float(merged, "pe").alias("pe"),
        _opt_float(merged, "pe_ttm").alias("pe_ttm"),
        _opt_float(merged, "pb").alias("pb"),
        _opt_float(merged, "ps").alias("ps"),
        _opt_float(merged, "ps_ttm").alias("ps_ttm"),
        _opt_float(merged, "dv_ratio", 0.01).alias("dividend_yield"),
        _opt_float(merged, "dv_ttm", 0.01).alias("dividend_yield_ttm"),
        _opt_float(merged, "total_mv", 10_000.0).alias("total_market_cap"),
        _opt_float(merged, "circ_mv", 10_000.0).alias("float_market_cap"),
        _opt_float(merged, "total_share", 10_000.0).alias("total_shares"),
        _opt_float(merged, "float_share", 10_000.0).alias("float_shares"),
        _opt_float(merged, "free_share", 10_000.0).alias("free_float_shares"),
        _opt_float(merged, "turnover_rate_f", 0.01).alias("free_float_turnover_rate"),
        _opt_float(merged, "volume_ratio").alias("volume_ratio"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")
    suspended_by_date = _load_suspended_equity_codes(
        lake_reader, trade_dates, reference_store=reference_store
    )
    assert_exchange_coverage(
        out,
        dataset_key="eq_valuation_daily",
        reference_store=reference_store,
        asset_class="stock",
        excluded_codes_by_date=suspended_by_date or None,
    )
    return out


def fetch_equity_moneyflow_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch A-share daily moneyflow (converted from 万元 to RMB yuan)."""
    if not trade_dates:
        return empty_lake_frame("eq_moneyflow_daily")
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("eq_moneyflow_daily")
    fields = (
        "ts_code,trade_date,buy_sm_amount,sell_sm_amount,buy_md_amount,"
        "sell_md_amount,buy_lg_amount,sell_lg_amount,buy_elg_amount,"
        "sell_elg_amount,net_mf_amount"
    )
    raw = _collect_daily_parts(
        client,
        "moneyflow",
        fields,
        trade_dates,
    )
    if raw.is_empty():
        return empty_lake_frame("eq_moneyflow_daily")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_moneyflow_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_moneyflow_daily")
    net_amt = _opt_float(merged, "net_mf_amount", 10_000.0)
    buy_elg = _opt_float(merged, "buy_elg_amount", 10_000.0)
    sell_elg = _opt_float(merged, "sell_elg_amount", 10_000.0)
    buy_lg = _opt_float(merged, "buy_lg_amount", 10_000.0)
    sell_lg = _opt_float(merged, "sell_lg_amount", 10_000.0)
    buy_md = _opt_float(merged, "buy_md_amount", 10_000.0)
    sell_md = _opt_float(merged, "sell_md_amount", 10_000.0)
    buy_sm = _opt_float(merged, "buy_sm_amount", 10_000.0)
    sell_sm = _opt_float(merged, "sell_sm_amount", 10_000.0)
    total_turnover = 0.5 * (
        buy_elg.fill_null(0.0)
        + sell_elg.fill_null(0.0)
        + buy_lg.fill_null(0.0)
        + sell_lg.fill_null(0.0)
        + buy_md.fill_null(0.0)
        + sell_md.fill_null(0.0)
        + buy_sm.fill_null(0.0)
        + sell_sm.fill_null(0.0)
    )
    net_rate = (
        pl.when(net_amt.is_not_null() & (total_turnover > 0.0))
        .then(net_amt / total_turnover)
        .otherwise(None)
        .cast(pl.Float64)
    )
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.lit("tushare_standard", dtype=pl.String).alias("source_caliber"),
        net_amt.alias("net_amount"),
        buy_elg.alias("buy_elg_amount"),
        sell_elg.alias("sell_elg_amount"),
        buy_lg.alias("buy_lg_amount"),
        sell_lg.alias("sell_lg_amount"),
        buy_md.alias("buy_md_amount"),
        sell_md.alias("sell_md_amount"),
        buy_sm.alias("buy_sm_amount"),
        sell_sm.alias("sell_sm_amount"),
        net_rate.alias("net_amount_rate"),
    ).unique(subset=["instrument_id", "trade_date", "source_caliber"], keep="last")


def fetch_equity_cyq_perf_dates(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch daily chip distribution ``cyq_perf`` with ``winner_rate`` as decimal."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("eq_chip_distribution_daily")

    raw = _collect_daily_parts(
        client,
        "cyq_perf",
        "ts_code,trade_date,his_low,his_high,cost_5pct,cost_15pct,"
        + "cost_50pct,cost_85pct,cost_95pct,weight_avg,winner_rate",
        trade_dates,
    )
    if raw.is_empty():
        return empty_lake_frame("eq_chip_distribution_daily")

    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_chip_distribution_daily",
    )
    if merged.is_empty():
        return empty_lake_frame("eq_chip_distribution_daily")

    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        _opt_float(merged, "his_low").alias("hist_low_price"),
        _opt_float(merged, "his_high").alias("hist_high_price"),
        _opt_float(merged, "cost_5pct").alias("chip_cost_p05"),
        _opt_float(merged, "cost_15pct").alias("chip_cost_p15"),
        _opt_float(merged, "cost_50pct").alias("chip_cost_p50"),
        _opt_float(merged, "cost_85pct").alias("chip_cost_p85"),
        _opt_float(merged, "cost_95pct").alias("chip_cost_p95"),
        _opt_float(merged, "weight_avg").alias("weighted_avg_cost"),
        _opt_float(merged, "winner_rate", _PCT_TO_DECIMAL).alias("winner_rate"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def fetch_equity_daily_fuyao(
    *,
    fuyao_source: FuyaoEmergencySourcePort,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    target_date: date,
) -> pl.DataFrame:
    """Emergency fallback fetcher for ``eq_bar_daily`` via Fuyao source port."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id", "name", "board"
    )
    if inst_df.is_empty():
        return empty_lake_frame("eq_bar_daily")

    raw = fuyao_source.fetch_stock_daily(trade_date=target_date.isoformat())
    if raw.is_empty():
        return empty_lake_frame("eq_bar_daily")

    code_col = "source_ticker" if "source_ticker" in raw.columns else "ts_code"
    joined = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col(code_col).cast(pl.String).alias("ts_code"),
            pl.col("trade_date").cast(pl.Date),
        ).drop_nulls(subset=["ts_code", "trade_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="eq_bar_daily",
    )
    if joined.is_empty():
        return empty_lake_frame("eq_bar_daily")

    vol_shares = _opt_float(joined, "volume", _LOTS_TO_SHARES)
    amt_yuan = _opt_float(joined, "amount", _THOUSANDS_TO_YUAN)
    is_st_expr = (
        pl.col("name")
        .cast(pl.String)
        .fill_null("")
        .str.to_uppercase()
        .str.contains("ST")
    )
    return joined.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        _opt_float(joined, "open").alias("open"),
        _opt_float(joined, "high").alias("high"),
        _opt_float(joined, "low").alias("low"),
        _opt_float(joined, "close").alias("close"),
        _opt_float(joined, "pre_close").alias("pre_close"),
        vol_shares.alias("volume"),
        amt_yuan.alias("amount"),
        pl.lit(None, dtype=pl.Float64).alias("adj_factor"),
        pl.lit(None, dtype=pl.Float64).alias("up_limit"),
        pl.lit(None, dtype=pl.Float64).alias("down_limit"),
        _price_limit_rule_expr(is_st_expr).alias("limit_rule"),
        pl.lit("rule_fallback", dtype=pl.String).alias("limit_source"),
        (vol_shares.fill_null(0.0) <= 0.0).alias("is_suspended"),
        pl.lit(None, dtype=pl.String).alias("suspend_timing"),
        pl.lit(ADJ_STATUS_MISSING, dtype=pl.String).alias("adj_status"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def _build_namechange_status_part(
    nc_raw: pl.DataFrame,
    *,
    inst_df: pl.DataFrame,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None,
) -> pl.DataFrame | None:
    if nc_raw.is_empty() or not {"ts_code", "name", "start_date"}.issubset(
        nc_raw.columns
    ):
        return None
    end_expr = (
        (_date_expr("end_date") + pl.duration(days=1)).alias("effective_to")
        if "end_date" in nc_raw.columns
        else pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date).alias("effective_to")
    )
    reason_expr = (
        pl.col("change_reason").cast(pl.String).alias("status_reason")
        if "change_reason" in nc_raw.columns
        else pl.lit(None, dtype=pl.String).alias("status_reason")
    )
    nc_resolved = resolve_equity_instrument_ids(
        nc_raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            pl.col("name").cast(pl.String).alias("_sec_name"),
            _date_expr("start_date").alias("effective_from"),
            end_expr,
            reason_expr,
        ).drop_nulls(subset=["ts_code", "effective_from"]),
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df.select("ts_code", "instrument_id"),
        dataset_key="ref_security_status_intervals",
    )
    if nc_resolved.is_empty():
        return None
    return nc_resolved.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("effective_from").cast(pl.Date),
        pl.col("effective_to")
        .cast(pl.Date)
        .fill_null(OPEN_ENDED_SENTINEL)
        .alias("effective_to"),
        pl.col("_sec_name").cast(pl.String).alias("historical_name"),
        pl.col("_sec_name")
        .cast(pl.String)
        .fill_null("")
        .str.to_uppercase()
        .str.contains("ST")
        .alias("is_st"),
        pl.col("status_reason").cast(pl.String),
    )


def _build_stock_st_status_part(
    client: TushareClient,
    *,
    st_dates: Sequence[date],
    inst_df: pl.DataFrame,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None,
    existing_st_ids: Collection[int] | None,
) -> pl.DataFrame | None:
    st_keys, _ = _fetch_stock_st_keys(client, st_dates, catalog_store=catalog_store)
    if st_keys.is_empty():
        return None
    st_resolved = resolve_equity_instrument_ids(
        st_keys,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df.select("ts_code", "instrument_id", "name"),
        dataset_key="ref_security_status_intervals",
    )
    if st_resolved.is_empty():
        return None
    name_by_id: dict[int, str | None] = {
        int(row[0]): (str(row[1]) if row[1] is not None else None)
        for row in inst_df.select("instrument_id", "name").iter_rows()
        if row[0] is not None
    }
    st_by_date: dict[date, set[int]] = {}
    for row in st_resolved.select("instrument_id", "trade_date").iter_rows():
        iid_raw, d_raw = row
        if isinstance(d_raw, date) and iid_raw is not None:
            st_by_date.setdefault(d_raw, set()).add(int(iid_raw))
    if not st_by_date:
        return None
    prev_st: set[int] = {int(i) for i in existing_st_ids} if existing_st_ids else set()
    rows: list[tuple[int, date, date, str | None, bool, str]] = []
    for d in sorted(st_by_date):
        today_st = st_by_date[d]
        for iid in sorted(today_st):
            rows.append(
                (iid, d, OPEN_ENDED_SENTINEL, name_by_id.get(iid), True, "stock_st")
            )
        for iid in sorted(prev_st - today_st):
            rows.append(
                (iid, d, OPEN_ENDED_SENTINEL, name_by_id.get(iid), False, "st_removed")
            )
        prev_st = today_st
    return pl.DataFrame(
        {
            "instrument_id": [r[0] for r in rows],
            "effective_from": [r[1] for r in rows],
            "effective_to": [r[2] for r in rows],
            "historical_name": [r[3] for r in rows],
            "is_st": [r[4] for r in rows],
            "status_reason": [r[5] for r in rows],
        },
        schema={
            "instrument_id": pl.Int64,
            "effective_from": pl.Date,
            "effective_to": pl.Date,
            "historical_name": pl.String,
            "is_st": pl.Boolean,
            "status_reason": pl.String,
        },
    )


def fetch_ref_security_status_intervals(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    trade_dates: Sequence[date] = (),
    existing_st_ids: Collection[int] | None = None,
) -> pl.DataFrame:
    """Build SCD2 ``ref_security_status_intervals`` from namechange & stock_st."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id", "name", "list_date"
    )
    if inst_df.is_empty():
        return empty_lake_frame("ref_security_status_intervals")
    parts: list[pl.DataFrame] = []
    nc_part = _build_namechange_status_part(
        _fetch_namechange_cached(client),
        inst_df=inst_df,
        reference_store=reference_store,
        catalog_store=catalog_store,
    )
    if nc_part is not None:
        parts.append(nc_part)
    st_dates = [d for d in trade_dates if d >= _STOCK_ST_AVAILABLE_FROM]
    if st_dates:
        st_part = _build_stock_st_status_part(
            client,
            st_dates=st_dates,
            inst_df=inst_df,
            reference_store=reference_store,
            catalog_store=catalog_store,
            existing_st_ids=existing_st_ids,
        )
        if st_part is not None:
            parts.append(st_part)
    if not parts:
        fallback_date = min(trade_dates) if trade_dates else date(2010, 1, 1)
        obs = inst_df.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.coalesce("list_date", pl.lit(fallback_date, dtype=pl.Date)).alias(
                "effective_from"
            ),
            pl.lit(OPEN_ENDED_SENTINEL, dtype=pl.Date).alias("effective_to"),
            pl.col("name").cast(pl.String).alias("historical_name"),
            pl.col("name")
            .cast(pl.String)
            .fill_null("")
            .str.to_uppercase()
            .str.contains("ST")
            .alias("is_st"),
            pl.lit(None, dtype=pl.String).alias("status_reason"),
        )
    else:
        obs = pl.concat(parts, how="diagonal_relaxed").unique(
            subset=["instrument_id", "effective_from"], keep="last"
        )
    return build_security_status_intervals(obs)
