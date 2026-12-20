"""CN/global/SW index bars, valuation, futures basis, weights & industry members."""

from __future__ import annotations

import threading
import weakref
from collections.abc import (
    Mapping,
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
from ditto_data.config import DataSourceSettings
from ditto_data.ingestion.fetchers._common import (
    _LOTS_TO_SHARES,
    _PCT_TO_DECIMAL,
    _THOUSANDS_TO_YUAN,
    _WEEKDAY_SATURDAY,
    _date_expr,
    _instrument_lookup_df,
    _opt_float,
    _opt_str,
    _query_each,
    _query_range_with_bisection,
    _safe_query,
    resolve_equity_instrument_ids,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.sources.fuyao.source import FuyaoSource
from ditto_data.sources.tushare.adapters.futures_basis import FuturesBasisTushareAdapter
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "CORE_CN_INDICES",
    "CORE_GLOBAL_INDICES",
    "CORE_INDEX_VALUATION_CODES",
    "SW_DAILY_AVAILABLE_FROM",
    "fetch_index_daily_fuyao",
    "fetch_index_daily_range",
    "fetch_index_futures_basis_range",
    "fetch_index_global_range",
    "fetch_index_valuation_range",
    "fetch_index_weights_range",
    "fetch_ref_industry_member",
    "fetch_sw_daily_and_valuation_range",
]


CORE_CN_INDICES: Final[tuple[str, ...]] = (
    "000300.SH",  # 沪深300
    "000905.SH",  # 中证500
    "000852.SH",  # 中证1000
    "399006.SZ",  # 创业板指
    "000001.SH",  # 上证指数
    "399001.SZ",  # 深证成指
    "000016.SH",  # 上证50
    "000688.SH",  # 科创50
    "000922.CSI",  # 中证红利
)

# 20 official Tushare ``index_global`` benchmark codes (HSCEI is unsupported).
CORE_GLOBAL_INDICES: Final[tuple[str, ...]] = (
    "SPX",
    "DJI",
    "IXIC",
    "RUT",
    "HSI",
    "HKTECH",
    "XIN9",
    "N225",
    "KS11",
    "TWII",
    "FTSE",
    "GDAXI",
    "FCHI",
    "CSX5P",
    "AS51",
    "SENSEX",
    "SPTSX",
    "IBOVESPA",
    "RTS",
    "CKLSE",
)

CORE_INDEX_VALUATION_CODES: Final[tuple[str, ...]] = (
    "000300.SH",
    "000905.SH",
    "000852.SH",
    "000688.SH",
    "000016.SH",
    "000001.SH",
    "399001.SZ",
    "399006.SZ",
)

SW_DAILY_AVAILABLE_FROM: Final[date] = date(2012, 8, 1)

_TUSHARE_INDEX_MEMBER_PAGE_CAP: Final[int] = 2000

_TUSHARE_INDEX_MEMBER_MAX_OFFSET: Final[int] = 50_000

_SW_DAILY_FIELDS: Final[str] = (
    "ts_code,trade_date,name,open,low,high,close,change,pct_change,"
    "vol,amount,pe,pb,float_mv,total_mv"
)

_SW_MARKET_BY_LEVEL: Final[dict[str, str]] = {
    "L1": "SW_L1",
    "L2": "SW_L2",
    "L3": "SW_L3",
}

_SW_CACHE_LOCK: Final[threading.Lock] = threading.Lock()

_SW_LEVEL_MAP_CACHE: weakref.WeakKeyDictionary[TushareClient, dict[str, str]] = (
    weakref.WeakKeyDictionary()
)

_SW_DAILY_RESULT_CACHE: weakref.WeakKeyDictionary[
    TushareClient, dict[tuple[date, date], tuple[pl.DataFrame, pl.DataFrame]]
] = weakref.WeakKeyDictionary()


def _load_sw_level_market_map(client: TushareClient) -> dict[str, str]:
    """Map Shenwan 2021 index codes to ``SW_L1`` / ``SW_L2`` / ``SW_L3``."""
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            cached = _SW_LEVEL_MAP_CACHE.get(client)
        if cached is not None:
            return cached
    level_map: dict[str, str] = {}
    for level, market_tag in _SW_MARKET_BY_LEVEL.items():
        raw = _safe_query(
            client,
            "index_classify",
            "index_code,industry_name,level,src",
            level=level,
            src="SW2021",
        )
        if raw.is_empty():
            continue
        code_col = "index_code" if "index_code" in raw.columns else "ts_code"
        if code_col not in raw.columns:
            continue
        for code in raw.get_column(code_col).drop_nulls().to_list():
            norm = str(code).strip().upper()
            if norm:
                level_map[norm] = market_tag
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            _SW_LEVEL_MAP_CACHE[client] = level_map
    return level_map


def _iter_sw_trade_dates(
    *,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None,
) -> list[date]:
    eff_start = max(start_date, SW_DAILY_AVAILABLE_FROM)
    if eff_start > end_date:
        return []
    if reference_store is not None:
        open_days = reference_store.list_trading_days(eff_start, end_date)
        if open_days:
            return open_days
    days: list[date] = []
    cur = eff_start
    while cur <= end_date:
        if cur.weekday() < _WEEKDAY_SATURDAY:
            days.append(cur)
        cur += timedelta(days=1)
    return days


def _normalize_index_ohlc_envelope(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Drop null/non-positive ``close`` ghost rows and clamp upstream OHLC quirks.

    Preserves ``close``, ``pre_close``, and ``pct_change`` verbatim while:
    - Dropping discontinued-index ghost rows with ``close IS NULL`` or ``<= 0``
      (e.g. ``sw_daily`` ``801144.SI`` in 2015).
    - Replacing missing/non-positive ``open``/``high``/``low`` with ``close``
      (e.g. ``index_global`` holiday carry rows such as ``IBOVESPA``).
    - Enforcing ``high = max(high, open, close)`` and ``low = min(low, open, close)``
      so minor vendor quote-rounding inversions never degrade ``index_daily``.
    """
    if frame.is_empty():
        return frame
    valid = frame.filter(pl.col("close").is_not_null() & (pl.col("close") > 0))
    if valid.is_empty():
        return valid
    open_clean = (
        pl.when(pl.col("open").is_not_null() & (pl.col("open") > 0))
        .then(pl.col("open"))
        .otherwise(pl.col("close"))
    )
    high_clean = (
        pl.when(pl.col("high").is_not_null() & (pl.col("high") > 0))
        .then(pl.col("high"))
        .otherwise(pl.col("close"))
    )
    low_clean = (
        pl.when(pl.col("low").is_not_null() & (pl.col("low") > 0))
        .then(pl.col("low"))
        .otherwise(pl.col("close"))
    )
    return valid.with_columns(
        open_clean.alias("open"),
        pl.max_horizontal(high_clean, open_clean, pl.col("close")).alias("high"),
        pl.min_horizontal(low_clean, open_clean, pl.col("close")).alias("low"),
    )


def fetch_sw_daily_and_valuation_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """
    Fetch all 439 Shenwan 2021 L1/L2/L3 industry indices in ONE ``sw_daily`` pass.

    Returns ``(index_daily_frame, index_valuation_frame)`` and caches the result
    on the shared ``TushareClient`` for the wave/year window so ``index_daily``
    and ``index_valuation`` never issue duplicate ``sw_daily`` HTTP requests.
    """
    cache_key = (start_date, end_date)
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            client_cache = _SW_DAILY_RESULT_CACHE.get(client)
            cached_pair = client_cache.get(cache_key) if client_cache else None
        if cached_pair is not None:
            return cached_pair

    trade_dates = _iter_sw_trade_dates(
        start_date=start_date, end_date=end_date, reference_store=reference_store
    )
    if not trade_dates:
        empty_pair = (
            empty_lake_frame("idx_bars_daily"),
            empty_lake_frame("idx_valuation_daily"),
        )
        return empty_pair

    raw_parts = [
        part
        for part in _query_each(
            client,
            trade_dates,
            lambda worker, day: _safe_query(
                worker,
                "sw_daily",
                _SW_DAILY_FIELDS,
                trade_date=day.strftime("%Y%m%d"),
            ),
        )
        if not part.is_empty()
    ]
    if not raw_parts:
        empty_pair = (
            empty_lake_frame("idx_bars_daily"),
            empty_lake_frame("idx_valuation_daily"),
        )
        if isinstance(client, TushareClient):
            with _SW_CACHE_LOCK:
                _SW_DAILY_RESULT_CACHE.setdefault(client, {})[cache_key] = empty_pair
        return empty_pair

    merged = pl.concat(raw_parts, how="diagonal_relaxed")
    if not {"ts_code", "trade_date"}.issubset(merged.columns):
        return (
            empty_lake_frame("idx_bars_daily"),
            empty_lake_frame("idx_valuation_daily"),
        )

    level_map = _load_sw_level_market_map(client)
    close_expr = _opt_float(merged, "close")
    change_expr = _opt_float(merged, "change")
    pre_close_expr = (
        _opt_float(merged, "pre_close")
        if "pre_close" in merged.columns
        else (close_expr - change_expr)
    )
    pct_col = "pct_change" if "pct_change" in merged.columns else "pct_chg"
    market_expr = (
        pl.col("ts_code")
        .cast(pl.String)
        .str.strip_chars()
        .str.to_uppercase()
        .replace_strict(level_map, default="SW_L1")
        if level_map
        else pl.lit("SW_L1", dtype=pl.String)
    )

    daily_df = _normalize_index_ohlc_envelope(
        merged.select(
            pl.col("ts_code").cast(pl.String).alias("index_code"),
            _date_expr("trade_date").alias("trade_date"),
            market_expr.alias("market"),
            _opt_float(merged, "open").alias("open"),
            _opt_float(merged, "high").alias("high"),
            _opt_float(merged, "low").alias("low"),
            close_expr.alias("close"),
            pre_close_expr.alias("pre_close"),
            _opt_float(merged, "vol", 100.0).alias("volume"),
            _opt_float(merged, "amount", 10_000.0).alias("amount"),
            _opt_float(merged, pct_col, 0.01).alias("change_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )
    val_df = (
        merged.select(
            pl.col("ts_code").cast(pl.String).alias("index_code"),
            _date_expr("trade_date").alias("trade_date"),
            _opt_float(merged, "total_mv", 10_000.0).alias("total_market_cap"),
            _opt_float(merged, "float_mv", 10_000.0).alias("float_market_cap"),
            _opt_float(merged, "pe").alias("pe"),
            pl.lit(None, dtype=pl.Float64).alias("pe_ttm"),
            _opt_float(merged, "pb").alias("pb"),
            pl.lit(None, dtype=pl.Float64).alias("turnover_rate"),
            pl.lit(None, dtype=pl.Float64).alias("free_float_turnover_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )
    result = (daily_df, val_df)
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            _SW_DAILY_RESULT_CACHE.setdefault(client, {})[cache_key] = result
    return result


def fetch_index_global_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_GLOBAL_INDICES,
) -> pl.DataFrame:
    """Fetch 20 official global benchmark indices via ``index_global`` (no HSCEI)."""
    if end_date < start_date:
        return empty_lake_frame("idx_bars_daily")
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _safe_query(
            client,
            "index_global",
            "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            ts_code=code,
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
        )
        if not raw.is_empty():
            if "ts_code" not in raw.columns:
                raw = raw.with_columns(pl.lit(code, dtype=pl.String).alias("ts_code"))
            parts.append(raw)
    if not parts:
        return empty_lake_frame("idx_bars_daily")
    merged = pl.concat(parts, how="diagonal_relaxed")
    return _normalize_index_ohlc_envelope(
        merged.select(
            pl.col("ts_code").cast(pl.String).alias("index_code"),
            _date_expr("trade_date").alias("trade_date"),
            pl.lit("GLOBAL", dtype=pl.String).alias("market"),
            _opt_float(merged, "open").alias("open"),
            _opt_float(merged, "high").alias("high"),
            _opt_float(merged, "low").alias("low"),
            _opt_float(merged, "close").alias("close"),
            _opt_float(merged, "pre_close").alias("pre_close"),
            _opt_float(merged, "vol").alias("volume"),
            _opt_float(merged, "amount").alias("amount"),
            _opt_float(merged, "pct_chg", 0.01).alias("change_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )


def fetch_index_daily_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
    include_sw_daily: bool = False,
    include_global: bool = False,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Fetch CN core indices + optional Shenwan L1/L2/L3 & global benchmarks."""
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_daily",
            "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            start_date=start_date,
            end_date=end_date,
            extra_params={"ts_code": code},
        )
        if not raw.is_empty():
            parts.append(raw)
    output_frames: list[pl.DataFrame] = []
    if parts:
        merged = pl.concat(parts, how="diagonal_relaxed")
        output_frames.append(
            merged.select(
                pl.col("ts_code").cast(pl.String).alias("index_code"),
                _date_expr("trade_date").alias("trade_date"),
                pl.lit("CN", dtype=pl.String).alias("market"),
                _opt_float(merged, "open").alias("open"),
                _opt_float(merged, "high").alias("high"),
                _opt_float(merged, "low").alias("low"),
                _opt_float(merged, "close").alias("close"),
                _opt_float(merged, "pre_close").alias("pre_close"),
                _opt_float(merged, "vol", 100.0).alias("volume"),
                _opt_float(merged, "amount", 1000.0).alias("amount"),
                _opt_float(merged, "pct_chg", 0.01).alias("change_rate"),
            )
            .drop_nulls(subset=["index_code", "trade_date"])
            .unique(subset=["index_code", "trade_date"], keep="last")
        )
    if include_sw_daily:
        sw_daily_df, _ = fetch_sw_daily_and_valuation_range(
            client=client,
            start_date=start_date,
            end_date=end_date,
            reference_store=reference_store,
        )
        if not sw_daily_df.is_empty():
            output_frames.append(sw_daily_df)
    if include_global:
        global_df = fetch_index_global_range(
            client=client,
            start_date=start_date,
            end_date=end_date,
        )
        if not global_df.is_empty():
            output_frames.append(global_df)
    if not output_frames:
        return empty_lake_frame("idx_bars_daily")
    if len(output_frames) == 1:
        return output_frames[0]
    return pl.concat(output_frames, how="diagonal_relaxed").unique(
        subset=["index_code", "trade_date"], keep="last"
    )


def fetch_index_valuation_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_INDEX_VALUATION_CODES,
    include_sw_daily: bool = False,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Fetch ``index_dailybasic`` + optional Shenwan L1/L2/L3 PE/PB/MV valuation."""
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_dailybasic",
            "ts_code,trade_date,total_mv,float_mv,pe,pe_ttm,pb,"
            + "turnover_rate,turnover_rate_f",
            start_date=start_date,
            end_date=end_date,
            extra_params={"ts_code": code},
        )
        if not raw.is_empty():
            parts.append(raw)
    output_frames: list[pl.DataFrame] = []
    if parts:
        merged = pl.concat(parts, how="diagonal_relaxed")
        output_frames.append(
            merged.select(
                pl.col("ts_code").cast(pl.String).alias("index_code"),
                _date_expr("trade_date").alias("trade_date"),
                _opt_float(merged, "total_mv").alias("total_market_cap"),
                _opt_float(merged, "float_mv").alias("float_market_cap"),
                _opt_float(merged, "pe").alias("pe"),
                _opt_float(merged, "pe_ttm").alias("pe_ttm"),
                _opt_float(merged, "pb").alias("pb"),
                _opt_float(merged, "turnover_rate", 0.01).alias("turnover_rate"),
                _opt_float(merged, "turnover_rate_f", 0.01).alias(
                    "free_float_turnover_rate"
                ),
            )
            .drop_nulls(subset=["index_code", "trade_date"])
            .unique(subset=["index_code", "trade_date"], keep="last")
        )
    if include_sw_daily:
        _, sw_val_df = fetch_sw_daily_and_valuation_range(
            client=client,
            start_date=start_date,
            end_date=end_date,
            reference_store=reference_store,
        )
        if not sw_val_df.is_empty():
            output_frames.append(sw_val_df)
    if not output_frames:
        return empty_lake_frame("idx_valuation_daily")
    if len(output_frames) == 1:
        return output_frames[0]
    return pl.concat(output_frames, how="diagonal_relaxed").unique(
        subset=["index_code", "trade_date"], keep="last"
    )


def fetch_index_futures_basis_range(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    start_date: date,
    end_date: date,
    spot_index_daily: pl.DataFrame,
    reference_store: ReferenceReaderPort | None = None,
    prior_dominant_contracts: Mapping[str, str] | None = None,
) -> pl.DataFrame:
    """Fetch CFFEX IF/IC/IM/IH continuous futures basis against spot index closes."""
    resolved_open_dates = (
        reference_store.list_trading_days(start_date, end_date + timedelta(days=90))
        or None
        if reference_store is not None
        else None
    )
    adapter = FuturesBasisTushareAdapter(settings=settings, _client=client)
    raw = adapter.fetch_basis(
        start_date=start_date,
        end_date=end_date,
        spot_index_daily=spot_index_daily,
        open_dates=resolved_open_dates,
        prior_dominant_contracts=prior_dominant_contracts,
    )
    if raw.is_empty():
        return empty_lake_frame("fut_index_basis_daily")
    return raw.select(
        pl.col("trade_date").cast(pl.Date),
        pl.col("product").cast(pl.String),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        pl.col("dominant_contract").cast(pl.String),
        pl.col("spot_index_code").cast(pl.String),
        pl.col("futures_close").cast(pl.Float64),
        pl.col("futures_settle").cast(pl.Float64),
        pl.col("pre_settle").cast(pl.Float64),
        pl.col("spot_close").cast(pl.Float64),
        pl.col("basis").cast(pl.Float64),
        pl.col("basis_rate").cast(pl.Float64),
        pl.col("annualized_basis_rate").cast(pl.Float64),
        pl.col("days_to_expiry").cast(pl.Int32),
        pl.col("is_roll_day").cast(pl.Boolean),
        pl.col("volume").cast(pl.Float64),
        pl.col("open_interest").cast(pl.Float64),
    ).unique(subset=["product", "trade_date"], keep="last")


_INDEX_MEMBER_FIELDS: Final[str] = (
    "l1_code,l1_name,l2_code,l2_name,l3_code,l3_name,ts_code,in_date,out_date,is_new"
)


def _normalize_industry_half_open_boundaries(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Ensure seamless half-open ``[effective_from, effective_to)`` intervals.

    When Tushare ``out_date`` is the inclusive last day before an adjacent
    ``in_date`` (``effective_to + 1d == next_effective_from``), advance
    ``effective_to`` to ``next_effective_from`` so PIT queries never suffer a
    1-day gap on transition days.
    """
    if frame.is_empty():
        return frame
    ordered = frame.sort(["instrument_id", "effective_from", "l3_code"])
    next_from = pl.col("effective_from").shift(-1).over("instrument_id")
    return ordered.with_columns(
        pl.when(
            pl.col("effective_to").is_not_null()
            & next_from.is_not_null()
            & ((pl.col("effective_to") + pl.duration(days=1)) == next_from)
        )
        .then(next_from)
        .otherwise(pl.col("effective_to"))
        .cast(pl.Date)
        .alias("effective_to")
    )


def fetch_ref_industry_member(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """
    Fetch full historical + current SW L1/L2/L3 industry membership (PIT half-open).

    Per ``local-214`` D3:
    - Uses ``client.query`` directly (relying on built-in offset pagination
      instead of a redundant manual ``while`` loop).
    - Preserves full ``l1_*``, ``l2_*``, ``l3_*``, and ``is_new`` columns.
    - Sorts ``effective_to.is_null()`` descending before PK deduplication on
      ``(instrument_id, l3_code, effective_from)`` so active records win.
    """
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("ref_industry_membership_intervals")
    parts: list[pl.DataFrame] = []
    for flag in ("Y", "N"):
        page = client.query(
            api_name="index_member_all",
            fields=_INDEX_MEMBER_FIELDS,
            is_new=flag,
        )
        if not page.is_empty():
            if "is_new" not in page.columns:
                page = page.with_columns(pl.lit(flag, dtype=pl.String).alias("is_new"))
            parts.append(page)
    if not parts:
        return empty_lake_frame("ref_industry_membership_intervals")
    raw = pl.concat(parts, how="diagonal_relaxed")
    merged = resolve_equity_instrument_ids(
        raw.with_columns(
            pl.col("ts_code").cast(pl.String),
            _date_expr("in_date").alias("effective_from"),
            _date_expr("out_date").alias("effective_to"),
        ).drop_nulls(subset=["ts_code", "effective_from"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="ref_industry_membership_intervals",
    )
    if merged.is_empty():
        return empty_lake_frame("ref_industry_membership_intervals")
    l1_code = _opt_str(merged, "l1_code", "UNKNOWN")
    l1_name = _opt_str(merged, "l1_name", "未分类")
    l2_code = _opt_str(merged, "l2_code")
    l2_name = _opt_str(merged, "l2_name")
    l3_code = (
        pl.coalesce(_opt_str(merged, "l3_code"), l1_code)
        if "l3_code" in merged.columns
        else l1_code
    )
    l3_name = (
        pl.coalesce(_opt_str(merged, "l3_name"), l1_name)
        if "l3_name" in merged.columns
        else l1_name
    )
    is_new_raw = _opt_str(merged, "is_new").str.strip_chars().str.to_uppercase()
    is_new_bool = (
        pl.when(is_new_raw == "Y")
        .then(pl.lit(True, dtype=pl.Boolean))
        .when(is_new_raw == "N")
        .then(pl.lit(False, dtype=pl.Boolean))
        .otherwise(pl.lit(None, dtype=pl.Boolean))
    )
    shaped = merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("ts_code").cast(pl.String).alias("ticker"),
        l1_code.alias("industry_code"),
        l1_name.alias("industry_name"),
        l1_code.alias("l1_code"),
        l1_name.alias("l1_name"),
        l2_code.alias("l2_code"),
        l2_name.alias("l2_name"),
        l3_code.alias("l3_code"),
        l3_name.alias("l3_name"),
        is_new_bool.alias("is_new"),
        pl.col("effective_from").cast(pl.Date),
        pl.col("effective_to").cast(pl.Date),
    )
    deduped = (
        shaped.with_columns(pl.col("effective_to").is_null().alias("_is_active_member"))
        .sort(
            ["instrument_id", "l3_code", "effective_from", "_is_active_member"],
            descending=[False, False, False, True],
        )
        .unique(
            subset=["instrument_id", "l3_code", "effective_from"],
            keep="first",
            maintain_order=True,
        )
        .drop("_is_active_member")
    )
    return _normalize_industry_half_open_boundaries(deduped)


def fetch_index_weights_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
) -> pl.DataFrame:
    """Fetch monthly index constituent weights (normalized to decimal ``[0, 1]``)."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("idx_constituent_weights_monthly")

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
        return empty_lake_frame("idx_constituent_weights_monthly")

    combined = pl.concat(parts, how="diagonal_relaxed")
    if "con_code" not in combined.columns or "trade_date" not in combined.columns:
        return empty_lake_frame("idx_constituent_weights_monthly")

    merged = resolve_equity_instrument_ids(
        combined.select(
            pl.col("index_code").cast(pl.String),
            pl.col("con_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("obs_date"),
            _opt_float(combined, "weight", _PCT_TO_DECIMAL).alias("weight"),
        ).drop_nulls(subset=["index_code", "ts_code", "obs_date"]),
        reference_store=reference_store,
        inst_df=inst_df,
        dataset_key="idx_constituent_weights_monthly",
    )
    if merged.is_empty():
        return empty_lake_frame("idx_constituent_weights_monthly")

    return merged.select(
        "index_code",
        "instrument_id",
        pl.col("ts_code").alias("ticker"),
        "obs_date",
        "weight",
    ).unique(subset=["index_code", "instrument_id", "obs_date"], keep="last")


def fetch_index_daily_fuyao(
    *,
    fuyao_source: FuyaoSource,
    target_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
) -> pl.DataFrame:
    """Emergency fallback fetcher for ``idx_bars_daily`` via ``FuyaoSource``."""
    raw = fuyao_source.fetch_index_daily_bars(
        list(index_codes), target_date.isoformat()
    )
    if raw.is_empty():
        return empty_lake_frame("idx_bars_daily")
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
            pl.lit(None, dtype=pl.Float64).alias("change_rate"),
        )
        .drop_nulls(subset=["index_code", "trade_date"])
        .unique(subset=["index_code", "trade_date"], keep="last")
    )
