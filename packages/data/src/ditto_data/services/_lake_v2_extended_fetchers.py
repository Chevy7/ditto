"""Extended Data Layer v2 wave fetchers (CN macro, 7 added tables, Fuyao fallback)."""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

import polars as pl

from ditto_data.lake.financial_ttm import (
    build_financial_ttm,
    deduplicate_financial_disclosures,
)
from ditto_data.lake.reader import LakePartitionReader
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.quality.adj_quarantine import ADJ_STATUS_MISSING
from ditto_data.services._lake_v2_fetchers import (
    _FINA_INDICATOR_VIP_FIELDS,
    CORE_CN_INDICES,
    _collect_daily_parts,
    _date_expr,
    _instrument_lookup_df,
    _normalize_fina_indicator_parts,
    _opt_float,
    _opt_str,
    _query_range_with_bisection,
    _safe_query,
    _statement_frame,
)
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.state.control_store import StateControlStore

__all__ = [
    "CORE_COMMODITY_CODES",
    "CORE_FX_CODES",
    "fetch_cn_macro_series_range",
    "fetch_equity_cyq_perf_dates",
    "fetch_equity_daily_fuyao",
    "fetch_equity_financial_raw_window",
    "fetch_equity_financial_ttm_incremental",
    "fetch_etf_dividend_range",
    "fetch_index_daily_fuyao",
    "fetch_index_weights_range",
    "fetch_macro_fx_commodity_range",
    "fetch_smart_top_list_inst_dates",
]

CORE_FX_CODES: Final[tuple[str, ...]] = (
    "USDCNH.FXCM",
    "EURUSD.FXCM",
    "GBPUSD.FXCM",
    "USDJPY.FXCM",
    "AUDUSD.FXCM",
    "USDCAD.FXCM",
)
CORE_COMMODITY_CODES: Final[tuple[str, ...]] = (
    "XAUUSD.FXCM",
    "XAGUSD.FXCM",
)

_MIN_YYYYMM_LEN: Final[int] = 6
_MIN_MONTH: Final[int] = 1
_MAX_MONTH: Final[int] = 12
_PCT_TO_DECIMAL: Final[float] = 0.01
_LOTS_TO_SHARES: Final[float] = 100.0
_THOUSANDS_TO_YUAN: Final[float] = 1000.0
_FX_PCT_CHANGE_WARMUP_DAYS: Final[int] = 10
_CN_MACRO_DAILY_LOOKBACK_DAYS: Final[int] = 45
_CN_MACRO_MONTHLY_LOOKBACK_DAYS: Final[int] = 95


@dataclass(frozen=True, slots=True)
class _CnMonthlySeriesSpec:
    indicator_code: str
    api_name: str
    field: str
    release_lag_days: int
    scale: float


# Empirical publication lag table from Data Layer v2 architecture:
# PMI +1d, CPI/PPI +12d, M2 +15d; percentage values normalized to decimal.
_CN_MONTHLY_SPECS: Final[tuple[_CnMonthlySeriesSpec, ...]] = (
    _CnMonthlySeriesSpec("CN_CPI", "cn_cpi", "nt_yoy", 12, _PCT_TO_DECIMAL),
    _CnMonthlySeriesSpec("CN_PPI", "cn_ppi", "ppi_yoy", 12, _PCT_TO_DECIMAL),
    _CnMonthlySeriesSpec("CN_PMI", "cn_pmi", "pmi010000", 1, 1.0),
    _CnMonthlySeriesSpec("CN_M2", "cn_m", "m2_yoy", 15, _PCT_TO_DECIMAL),
)


def _parse_yyyymm(raw_value: object) -> tuple[date, date] | None:
    if raw_value is None:
        return None
    digits = "".join(ch for ch in str(raw_value) if ch.isdigit())
    if len(digits) < _MIN_YYYYMM_LEN:
        return None
    year = int(digits[:4])
    month = int(digits[4:6])
    if not (_MIN_MONTH <= month <= _MAX_MONTH):
        return None
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last_day)


def _to_float_or_none(value: object) -> float | None:
    if value is None:
        return None
    try:
        return float(str(value))
    except ValueError:
        return None


def _parse_cn_monthly_frame(
    raw: pl.DataFrame,
    spec: _CnMonthlySeriesSpec,
) -> pl.DataFrame:
    if raw.is_empty() or "month" not in raw.columns or spec.field not in raw.columns:
        return empty_lake_frame("macro_cn_macro")
    rows: list[dict[str, object]] = []
    for item in raw.select("month", spec.field).iter_rows(named=True):
        parsed_dates = _parse_yyyymm(item["month"])
        numeric = _to_float_or_none(item[spec.field])
        if parsed_dates is None or numeric is None:
            continue
        obs_date, period_end = parsed_dates
        rows.append(
            {
                "indicator_code": spec.indicator_code,
                "obs_date": obs_date,
                "period_end": period_end,
                "available_date": period_end + timedelta(days=spec.release_lag_days),
                "value": numeric * spec.scale,
                "frequency": "monthly",
                "source": "tushare",
            }
        )
    if not rows:
        return empty_lake_frame("macro_cn_macro")
    return pl.DataFrame(rows)


def _parse_daily_rate_series(
    raw: pl.DataFrame,
    *,
    indicator_code: str,
    candidate_fields: Sequence[str],
    frequency: str,
) -> pl.DataFrame:
    if raw.is_empty() or "date" not in raw.columns:
        return empty_lake_frame("macro_cn_macro")
    field = next((col for col in candidate_fields if col in raw.columns), None)
    if field is None:
        return empty_lake_frame("macro_cn_macro")
    parsed = raw.select(
        pl.lit(indicator_code, dtype=pl.String).alias("indicator_code"),
        _date_expr("date").alias("obs_date"),
        (pl.col(field).cast(pl.Float64, strict=False) * _PCT_TO_DECIMAL).alias("value"),
    ).drop_nulls(subset=["obs_date", "value"])
    if parsed.is_empty():
        return empty_lake_frame("macro_cn_macro")
    return parsed.with_columns(
        pl.col("obs_date").alias("period_end"),
        # SHIBOR and LPR publish on the observation date (+0d lag).
        pl.col("obs_date").alias("available_date"),
        pl.lit(frequency, dtype=pl.String).alias("frequency"),
        pl.lit("tushare", dtype=pl.String).alias("source"),
    ).select(
        "indicator_code",
        "obs_date",
        "period_end",
        "available_date",
        "value",
        "frequency",
        "source",
    )


def fetch_cn_macro_series_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """Fetch CN macro 6 series (CPI/PPI/PMI/M2/SHIBOR/LPR) with empirical PIT lags."""
    monthly_start = min(
        start_date, end_date - timedelta(days=_CN_MACRO_MONTHLY_LOOKBACK_DAYS)
    )
    daily_start = min(
        start_date, end_date - timedelta(days=_CN_MACRO_DAILY_LOOKBACK_DAYS)
    )
    start_m = monthly_start.strftime("%Y%m")
    end_m = end_date.strftime("%Y%m")
    frames: list[pl.DataFrame] = []

    for spec in _CN_MONTHLY_SPECS:
        raw = _safe_query(
            client,
            spec.api_name,
            f"month,{spec.field}",
            start_m=start_m,
            end_m=end_m,
        )
        parsed = _parse_cn_monthly_frame(raw, spec)
        if not parsed.is_empty():
            frames.append(parsed)

    shibor_raw = _query_range_with_bisection(
        client,
        "shibor",
        "date,on",
        start_date=daily_start,
        end_date=end_date,
    )
    shibor_df = _parse_daily_rate_series(
        shibor_raw,
        indicator_code="SHIBOR_ON",
        candidate_fields=("on",),
        frequency="daily",
    )
    if not shibor_df.is_empty():
        frames.append(shibor_df)

    lpr_raw = _query_range_with_bisection(
        client,
        "shibor_lpr",
        "date,1y,5y",
        start_date=daily_start,
        end_date=end_date,
    )
    for code, candidates in (
        ("LPR_1Y", ("1y", "lpr_1y")),
        ("LPR_5Y", ("5y", "lpr_5y")),
    ):
        lpr_df = _parse_daily_rate_series(
            lpr_raw,
            indicator_code=code,
            candidate_fields=candidates,
            frequency="monthly",
        )
        if not lpr_df.is_empty():
            frames.append(lpr_df)

    if not frames:
        return empty_lake_frame("macro_cn_macro")
    return pl.concat(frames, how="diagonal_relaxed").unique(
        subset=["indicator_code", "obs_date"], keep="last"
    )


def fetch_equity_financial_raw_window(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """Fetch VIP income/balance/cashflow disclosures announced in ``[start, end]``."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("equity_financial_raw")

    raw_parts: list[pl.DataFrame] = []
    inc = _query_range_with_bisection(
        client,
        "income_vip",
        "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
        + "total_revenue,operate_profit,n_income_attr_p,basic_eps",
        start_date=start_date,
        end_date=end_date,
    )
    if not inc.is_empty():
        raw_parts.append(
            _statement_frame(
                inc,
                "income",
                value_map={
                    "total_revenue": "total_revenue",
                    "operate_profit": "operate_profit",
                    "n_income": "n_income_attr_p",
                    "basic_eps": "basic_eps",
                },
            )
        )
    bs = _query_range_with_bisection(
        client,
        "balancesheet_vip",
        "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
        + "total_assets,total_liab,total_hldr_eqy_exc_min_int",
        start_date=start_date,
        end_date=end_date,
    )
    if not bs.is_empty():
        raw_parts.append(
            _statement_frame(
                bs,
                "balance",
                value_map={
                    "total_assets": "total_assets",
                    "total_liab": "total_liab",
                    "total_hldr_eqy_exc_min_int": "total_hldr_eqy_exc_min_int",
                },
            )
        )
    cf = _query_range_with_bisection(
        client,
        "cashflow_vip",
        "ts_code,ann_date,f_ann_date,end_date,report_type,update_flag,"
        + "n_cashflow_act",
        start_date=start_date,
        end_date=end_date,
    )
    if not cf.is_empty():
        raw_parts.append(
            _statement_frame(
                cf,
                "cashflow",
                value_map={"n_cashflow_act": "n_cashflow_act"},
            )
        )
    if not raw_parts:
        return empty_lake_frame("equity_financial_raw")

    joined = (
        pl.concat(raw_parts, how="diagonal_relaxed")
        .with_columns(
            pl.coalesce("f_ann_date", "ann_date").alias("f_ann_date"),
            pl.coalesce("ann_date", "f_ann_date").alias("ann_date"),
        )
        .drop_nulls(subset=["ts_code", "end_date", "f_ann_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if joined.is_empty():
        return empty_lake_frame("equity_financial_raw")

    return deduplicate_financial_disclosures(
        joined,
        control_store=control_store,
        dataset_key="equity_financial_raw",
        include_statement_type=True,
    ).frame


def _load_all_financial_raw_from_lake(
    lake_reader: LakePartitionReader | None,
) -> pl.DataFrame:
    if lake_reader is None:
        return pl.DataFrame()
    parts = [
        lake_reader.read_partition("equity_financial_raw", part_key)
        for part_key in lake_reader.list_partitions("equity_financial_raw")
    ]
    non_empty = [df for df in parts if not df.is_empty()]
    if not non_empty:
        return pl.DataFrame()
    return pl.concat(non_empty, how="diagonal_relaxed")


def _load_existing_ttm_prior_ids(
    lake_reader: LakePartitionReader | None,
    *,
    window_start: date,
) -> set[int]:
    if lake_reader is None:
        return set()
    if "all" not in lake_reader.list_partitions("equity_financial_ttm"):
        return set()
    existing = lake_reader.read_partition("equity_financial_ttm", "all")
    if existing.is_empty() or "instrument_id" not in existing.columns:
        return set()
    eff_ann = pl.coalesce("f_ann_date", "ann_date")
    prior = existing.filter(eff_ann < window_start)
    if prior.is_empty():
        return set()
    return {int(iid) for iid in prior["instrument_id"].drop_nulls().unique().to_list()}


def _filter_affected_financial_raw(
    lake_raw: pl.DataFrame,
    fina_df: pl.DataFrame,
    *,
    window_start: date,
    target_date: date,
) -> pl.DataFrame:
    eff_ann = pl.coalesce("f_ann_date", "ann_date")
    asof_raw = lake_raw.filter(eff_ann <= target_date)
    in_win = asof_raw.filter(eff_ann >= window_start)
    affected_ids: set[int] = {
        int(iid) for iid in in_win["instrument_id"].drop_nulls().unique().to_list()
    }
    if not fina_df.is_empty():
        affected_ids.update(
            int(iid) for iid in fina_df["instrument_id"].drop_nulls().unique().to_list()
        )
    if not affected_ids:
        return asof_raw.head(0)
    return asof_raw.filter(pl.col("instrument_id").is_in(list(affected_ids)))


def fetch_equity_financial_ttm_incremental(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    target_date: date,
    lake_reader: LakePartitionReader | None = None,
    lookback_days: int = 14,
) -> pl.DataFrame:
    """Incrementally rebuild causal PIT TTM rows for recently announced instruments."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("equity_financial_ttm")

    window_start = target_date - timedelta(days=lookback_days)
    fina_raw = _query_range_with_bisection(
        client,
        "fina_indicator_vip",
        _FINA_INDICATOR_VIP_FIELDS,
        start_date=window_start,
        end_date=target_date,
    )
    fina_df = (
        _normalize_fina_indicator_parts([fina_raw], inst_df)
        if not fina_raw.is_empty()
        else pl.DataFrame()
    )

    lake_raw = _load_all_financial_raw_from_lake(lake_reader)
    if lake_raw.is_empty():
        lake_raw = fetch_equity_financial_raw_window(
            client=client,
            control_store=control_store,
            start_date=window_start,
            end_date=target_date,
        )
    if lake_raw.is_empty():
        return empty_lake_frame("equity_financial_ttm")

    raw_subset = _filter_affected_financial_raw(
        lake_raw,
        fina_df,
        window_start=window_start,
        target_date=target_date,
    )
    if raw_subset.is_empty():
        return empty_lake_frame("equity_financial_ttm")

    rebuilt = build_financial_ttm(
        raw_subset,
        fina_indicator=fina_df if not fina_df.is_empty() else None,
        control_store=control_store,
    ).frame
    if rebuilt.is_empty():
        return empty_lake_frame("equity_financial_ttm")

    # Preserve historical TTM rows (and their historical fina_indicator columns)
    # for instruments that already have pre-window TTM persisted on disk.
    prior_ttm_ids = _load_existing_ttm_prior_ids(lake_reader, window_start=window_start)
    if prior_ttm_ids:
        eff_ann = pl.coalesce("f_ann_date", "ann_date")
        rebuilt = rebuilt.filter(
            (~pl.col("instrument_id").is_in(list(prior_ttm_ids)))
            | (eff_ann >= window_start)
        )
    return rebuilt


def _null_preserving_sum(col_name: str, alias: str) -> pl.Expr:
    return (
        pl.when(pl.col(col_name).is_not_null().any())
        .then(pl.col(col_name).sum())
        .otherwise(pl.lit(None, dtype=pl.Float64))
        .alias(alias)
    )


def fetch_smart_top_list_inst_dates(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch ``top_inst`` institutional seat rows aggregated by Lake v2 PK."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("smart_top_list_inst")

    raw = _collect_daily_parts(
        client,
        "top_inst",
        "trade_date,ts_code,exalter,side,buy,sell,net_buy,reason",
        trade_dates,
        propagate_permission=True,
    )
    if raw.is_empty():
        return empty_lake_frame("smart_top_list_inst")

    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("smart_top_list_inst")

    prepared = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String),
        _opt_str(merged, "side", "").alias("side"),
        _opt_str(merged, "exalter", "").alias("exalter"),
        _opt_str(merged, "reason", "").alias("reason"),
        _opt_float(merged, "buy").alias("_buy"),
        _opt_float(merged, "sell").alias("_sell"),
        _opt_float(merged, "net_buy").alias("_net_buy"),
    )
    pk_group = ["instrument_id", "trade_date", "ts_code", "side", "exalter", "reason"]
    return prepared.group_by(pk_group, maintain_order=True).agg(
        _null_preserving_sum("_buy", "buy_amount"),
        _null_preserving_sum("_sell", "sell_amount"),
        _null_preserving_sum("_net_buy", "net_buy_amount"),
    )


def fetch_equity_cyq_perf_dates(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    trade_dates: Sequence[date],
) -> pl.DataFrame:
    """Fetch daily chip distribution ``cyq_perf`` with ``winner_rate`` as decimal."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or not trade_dates:
        return empty_lake_frame("equity_cyq_perf")

    raw = _collect_daily_parts(
        client,
        "cyq_perf",
        "ts_code,trade_date,his_low,his_high,cost_5pct,cost_15pct,"
        + "cost_50pct,cost_85pct,cost_95pct,weight_avg,winner_rate",
        trade_dates,
        propagate_permission=True,
    )
    if raw.is_empty():
        return empty_lake_frame("equity_cyq_perf")

    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("trade_date").alias("trade_date"),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("equity_cyq_perf")

    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("trade_date").cast(pl.Date),
        pl.col("ts_code").cast(pl.String),
        _opt_float(merged, "his_low").alias("his_low"),
        _opt_float(merged, "his_high").alias("his_high"),
        _opt_float(merged, "cost_5pct").alias("cost_5pct"),
        _opt_float(merged, "cost_15pct").alias("cost_15pct"),
        _opt_float(merged, "cost_50pct").alias("cost_50pct"),
        _opt_float(merged, "cost_85pct").alias("cost_85pct"),
        _opt_float(merged, "cost_95pct").alias("cost_95pct"),
        _opt_float(merged, "weight_avg").alias("weight_avg"),
        _opt_float(merged, "winner_rate", _PCT_TO_DECIMAL).alias("winner_rate"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def fetch_etf_dividend_range(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    """Fetch ``fund_div`` announcements filtered to registered ETFs with ex_date."""
    inst_df = _instrument_lookup_df(control_store, asset_class="etf").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty() or end_date < start_date:
        return empty_lake_frame("etf_dividend")

    dates: list[date] = []
    cur = start_date
    while cur <= end_date:
        dates.append(cur)
        cur += timedelta(days=1)

    raw = _collect_daily_parts(
        client,
        "fund_div",
        "ts_code,ann_date,ex_date,record_date,pay_date,div_cash,div_proc",
        dates,
        date_param="ann_date",
        propagate_permission=True,
    )
    if raw.is_empty():
        return empty_lake_frame("etf_dividend")

    merged = (
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("ann_date").alias("ann_date"),
            _date_expr("ex_date").alias("ex_date"),
            _date_expr("record_date").alias("record_date"),
            _date_expr("pay_date").alias("pay_date"),
            _opt_str(raw, "div_proc", "").alias("_div_proc"),
        )
        .drop_nulls(subset=["ts_code", "ann_date", "ex_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("etf_dividend")

    prioritized = (
        merged.with_columns((pl.col("_div_proc") == "实施").alias("_is_implemented"))
        .sort("_is_implemented")
        .unique(subset=["instrument_id", "ann_date", "ex_date"], keep="last")
    )
    return prioritized.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String),
        pl.col("ann_date").cast(pl.Date),
        pl.col("ex_date").cast(pl.Date),
        pl.col("record_date").cast(pl.Date),
        pl.col("pay_date").cast(pl.Date),
        _opt_float(prioritized, "div_cash").alias("div_cash"),
    )


def fetch_index_weights_range(
    *,
    client: TushareClient,
    control_store: StateControlStore,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
) -> pl.DataFrame:
    """Fetch monthly index constituent weights (normalized to decimal ``[0, 1]``)."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("index_weights")

    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_weight",
            "index_code,con_code,trade_date,weight",
            start_date=start_date,
            end_date=end_date,
            extra_params={"index_code": code},
            propagate_permission=True,
        )
        if raw.is_empty():
            continue
        if "index_code" not in raw.columns:
            raw = raw.with_columns(pl.lit(code, dtype=pl.String).alias("index_code"))
        parts.append(raw)

    if not parts:
        return empty_lake_frame("index_weights")

    combined = pl.concat(parts, how="diagonal_relaxed")
    if "con_code" not in combined.columns or "trade_date" not in combined.columns:
        return empty_lake_frame("index_weights")

    merged = (
        combined.select(
            pl.col("index_code").cast(pl.String),
            pl.col("con_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("obs_date"),
            _opt_float(combined, "weight", _PCT_TO_DECIMAL).alias("weight"),
        )
        .drop_nulls(subset=["index_code", "ts_code", "obs_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if merged.is_empty():
        return empty_lake_frame("index_weights")

    return merged.select(
        "index_code",
        "instrument_id",
        "ts_code",
        "obs_date",
        "weight",
    ).unique(subset=["index_code", "instrument_id", "obs_date"], keep="last")


def fetch_macro_fx_commodity_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    fx_codes: Sequence[str] = CORE_FX_CODES,
    commodity_codes: Sequence[str] = CORE_COMMODITY_CODES,
) -> pl.DataFrame:
    """Fetch FX pairs and metal proxies via ``fx_daily`` with ``pct_change``."""
    fetch_start = start_date - timedelta(days=_FX_PCT_CHANGE_WARMUP_DAYS)
    symbol_specs: list[tuple[str, str]] = [
        *((code, "fx") for code in fx_codes),
        *((code, "commodity") for code in commodity_codes),
    ]
    parts: list[pl.DataFrame] = []
    for raw_code, category in symbol_specs:
        raw = _query_range_with_bisection(
            client,
            "fx_daily",
            "ts_code,trade_date,bid_close",
            start_date=fetch_start,
            end_date=end_date,
            extra_params={"ts_code": raw_code},
            propagate_permission=True,
        )
        if raw.is_empty() or "trade_date" not in raw.columns:
            continue
        close_col = "bid_close" if "bid_close" in raw.columns else "close"
        clean_symbol = raw_code.split(".", maxsplit=1)[0].upper()
        parts.append(
            raw.select(
                pl.lit(clean_symbol, dtype=pl.String).alias("symbol"),
                _date_expr("trade_date").alias("trade_date"),
                pl.lit(category, dtype=pl.String).alias("category"),
                _opt_float(raw, close_col).alias("close"),
            ).drop_nulls(subset=["symbol", "trade_date"])
        )

    if not parts:
        return empty_lake_frame("macro_fx_commodity")

    merged = (
        pl.concat(parts, how="diagonal_relaxed")
        .unique(subset=["symbol", "trade_date"], keep="last")
        .sort(["symbol", "trade_date"])
    )
    prev_close = pl.col("close").shift(1).over("symbol")
    with_pct = merged.with_columns(
        pl.when(
            pl.col("close").is_not_null()
            & prev_close.is_not_null()
            & (prev_close > 0.0)
        )
        .then((pl.col("close") - prev_close) / prev_close)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("pct_change"),
        pl.lit("tushare_fxcm", dtype=pl.String).alias("source"),
    )
    return with_pct.filter(
        (pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date)
    ).select("symbol", "trade_date", "category", "close", "pct_change", "source")


def fetch_equity_daily_fuyao(
    *,
    fuyao_source: FuyaoSource,
    control_store: StateControlStore,
    target_date: date,
) -> pl.DataFrame:
    """Emergency fallback fetcher for ``equity_daily`` via ``FuyaoSource``."""
    inst_df = _instrument_lookup_df(control_store, asset_class="stock").select(
        "ts_code", "instrument_id", "name", "board"
    )
    if inst_df.is_empty():
        return empty_lake_frame("equity_daily")

    raw = fuyao_source.fetch_stock_daily(trade_date=target_date.isoformat())
    if raw.is_empty():
        return empty_lake_frame("equity_daily")

    code_col = "source_ticker" if "source_ticker" in raw.columns else "ts_code"
    joined = (
        raw.with_columns(
            pl.col(code_col).cast(pl.String).alias("ts_code"),
            pl.col("trade_date").cast(pl.Date),
        )
        .drop_nulls(subset=["ts_code", "trade_date"])
        .join(inst_df, on="ts_code", how="inner")
    )
    if joined.is_empty():
        return empty_lake_frame("equity_daily")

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
        pl.col("ts_code").cast(pl.String),
        pl.col("board").cast(pl.String).fill_null("main").alias("board"),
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
        pl.when(is_st_expr)
        .then(pl.lit("st_5pct"))
        .when(pl.col("ts_code").str.ends_with(".BJ"))
        .then(pl.lit("bse_30pct"))
        .when(
            pl.col("ts_code").str.starts_with("688")
            | pl.col("ts_code").str.starts_with("300")
            | pl.col("ts_code").str.starts_with("301")
        )
        .then(pl.lit("star_chinext_20pct"))
        .otherwise(pl.lit("main_10pct"))
        .alias("limit_rule"),
        (vol_shares.fill_null(0.0) <= 0.0).alias("is_suspended"),
        is_st_expr.alias("is_st"),
        pl.lit(False, dtype=pl.Boolean).alias("is_limit_up"),
        pl.lit(False, dtype=pl.Boolean).alias("is_limit_down"),
        pl.lit(False, dtype=pl.Boolean).alias("is_one_word_limit"),
        pl.lit(ADJ_STATUS_MISSING, dtype=pl.String).alias("adj_status"),
        pl.lit("fuyao_fallback", dtype=pl.String).alias("source"),
    ).unique(subset=["instrument_id", "trade_date"], keep="last")


def fetch_index_daily_fuyao(
    *,
    fuyao_source: FuyaoSource,
    target_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
) -> pl.DataFrame:
    """Emergency fallback fetcher for ``index_daily`` via ``FuyaoSource``."""
    raw = fuyao_source.fetch_index_daily_bars(
        list(index_codes), target_date.isoformat()
    )
    if raw.is_empty():
        return empty_lake_frame("index_daily")
    code_col = "ticker" if "ticker" in raw.columns else "index_code"
    return (
        raw.select(
            pl.col(code_col).cast(pl.String).alias("index_code"),
            pl.col("trade_date").cast(pl.Date),
            pl.lit("CN", dtype=pl.String).alias("market"),
            _opt_float(raw, "open").alias("open"),
            _opt_float(raw, "high").alias("high"),
            _opt_float(raw, "low").alias("low"),
            _opt_float(raw, "close").alias("close"),
            pl.lit(None, dtype=pl.Float64).alias("pre_close"),
            _opt_float(raw, "volume", _LOTS_TO_SHARES).alias("volume"),
            _opt_float(raw, "amount", _THOUSANDS_TO_YUAN).alias("amount"),
            pl.lit(None, dtype=pl.Float64).alias("pct_change"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )
