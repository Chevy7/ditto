"""CN/global/SW index bars, valuation, futures basis, weights & industry intervals."""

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
from ditto_kernel.reference import (
    FuturesProductRow,
    MarketRegion,
    ReferenceReaderPort,
    TaxonomySectorRow,
)
from ditto_platform.foundation import failure_detail, logger

from ditto_data.catalog.lake_catalog_store import LakeCatalogStore
from ditto_data.config import DataSourceSettings
from ditto_data.errors.network import DataSourceError, SourceConfigurationError
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _LOTS_TO_SHARES,
    _PCT_TO_DECIMAL,
    _THOUSANDS_TO_YUAN,
    _WEEKDAY_SATURDAY,
    _attach_available_date_next_open,
    _date_expr,
    _enforce_positive_ohlc_envelope,
    _FuturesProductWriterPort,
    _instrument_lookup_df,
    _opt_float,
    _opt_str,
    _query_each,
    _query_range_with_bisection,
    _resolve_or_register_instruments,
    _safe_query,
    _TaxonomySectorWriterPort,
    resolve_equity_instrument_ids,
)
from ditto_data.lake.intervals import build_sw_pit_industry_intervals
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import InstrumentRegistrationSpec, ReferenceStore
from ditto_data.sources.protocols import (
    FuyaoEmergencySourcePort,
    YahooChartClientPort,
)
from ditto_data.sources.tushare import tushare_code_params
from ditto_data.sources.tushare.adapters.futures_basis import (
    FuturesBasisTushareAdapter,
)
from ditto_data.sources.tushare.client import TushareClient

__all__ = [
    "CORE_CN_INDICES",
    "CORE_GLOBAL_INDICES",
    "CORE_INDEX_VALUATION_CODES",
    "SW_DAILY_AVAILABLE_FROM",
    "YAHOO_SUPPLEMENT_GLOBAL_INDICES",
    "derive_index_futures_basis_from_cn_bars",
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

_SW_DAILY_FIELDS: Final[str] = (
    "ts_code,trade_date,name,open,low,high,close,change,pct_change,"
    "vol,amount,pe,pb,float_mv,total_mv"
)

_SW_MARKET_BY_LEVEL: Final[dict[str, str]] = {
    "L1": "SW_L1",
    "L2": "SW_L2",
    "L3": "SW_L3",
}

_FUTURES_PRODUCT_META: Final[dict[str, tuple[str, float, float]]] = {
    "IF": ("000300.SH", 300.0, 0.12),
    "IH": ("000016.SH", 300.0, 0.12),
    "IC": ("000905.SH", 200.0, 0.14),
    "IM": ("000852.SH", 200.0, 0.14),
}

_US_GLOBAL_INDEX_CODES: Final[frozenset[str]] = frozenset(
    {"SPX", "DJI", "IXIC", "RUT", "NDX", "SOX", "VIX"}
)
_HK_GLOBAL_INDEX_CODES: Final[frozenset[str]] = frozenset({"HSI", "HKTECH"})

_SW_CACHE_LOCK: Final[threading.Lock] = threading.Lock()

_SW_LEVEL_MAP_CACHE: weakref.WeakKeyDictionary[TushareClient, dict[str, str]] = (
    weakref.WeakKeyDictionary()
)

_SW_DAILY_RESULT_CACHE: weakref.WeakKeyDictionary[
    TushareClient, dict[tuple[date, date], tuple[pl.DataFrame, pl.DataFrame]]
] = weakref.WeakKeyDictionary()


def _infer_cn_index_exchange(code: str) -> str:
    upper = code.strip().upper()
    if upper.endswith(".SH"):
        return "SSE"
    if upper.endswith(".SZ"):
        return "SZSE"
    if upper.endswith(".CSI"):
        return "CSI"
    if upper.endswith(".SI"):
        return "SW"
    return "SSE"


def _infer_global_index_meta(code: str) -> tuple[str, MarketRegion, str]:
    upper = code.strip().upper()
    if upper in _US_GLOBAL_INDEX_CODES:
        return "US", "US", "USD"
    if upper in _HK_GLOBAL_INDEX_CODES:
        return "HKEX", "HK", "HKD"
    return "GLOBAL", "GLOBAL", "USD"


def _register_index_codes(
    reference_store: ReferenceReaderPort | None,
    codes: Sequence[str],
    *,
    is_global: bool = False,
    names_by_code: Mapping[str, str] | None = None,
) -> dict[str, int]:
    specs: list[InstrumentRegistrationSpec] = []
    for raw_code in codes:
        code = str(raw_code).strip().upper()
        if not code:
            continue
        name = (names_by_code or {}).get(code) or code
        if is_global:
            exchange, region, currency = _infer_global_index_meta(code)
        else:
            exchange, region, currency = _infer_cn_index_exchange(code), "CN", "CNY"
        specs.append(
            InstrumentRegistrationSpec(
                asset_class="index",
                vendor_code=code,
                exchange=exchange,
                ticker=code,
                name=name,
                market_region=region,
                currency=currency,
            )
        )
    return _resolve_or_register_instruments(reference_store, specs)


def _bind_code_to_instrument_id(
    frame: pl.DataFrame,
    *,
    code_col: str,
    id_map: Mapping[str, int],
    target_col: str = "instrument_id",
) -> pl.DataFrame:
    if frame.is_empty() or not id_map:
        return frame.head(0)
    map_df = pl.DataFrame(
        {
            code_col: list(id_map.keys()),
            target_col: [int(v) for v in id_map.values()],
        },
        schema={code_col: pl.String, target_col: pl.Int64},
    )
    return frame.with_columns(
        pl.col(code_col).cast(pl.String).str.strip_chars().str.to_uppercase()
    ).join(map_df, on=code_col, how="inner")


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
    """Drop null/non-finite/non-positive ``close`` rows and clamp OHLC quirks."""
    return _enforce_positive_ohlc_envelope(frame)


def _extract_sw_names_by_code(merged: pl.DataFrame) -> dict[str, str]:
    names_by_code: dict[str, str] = {}
    if "name" not in merged.columns:
        return names_by_code
    for code_v, name_v in (
        merged.select("ts_code", "name")
        .drop_nulls(subset=["ts_code"])
        .unique(subset=["ts_code"], keep="last")
        .iter_rows()
    ):
        if code_v and name_v:
            names_by_code[str(code_v).strip().upper()] = str(name_v).strip()
    return names_by_code


def _empty_sw_pair() -> tuple[pl.DataFrame, pl.DataFrame]:
    return empty_lake_frame("idx_bar_daily"), empty_lake_frame("idx_valuation_daily")


def fetch_sw_daily_and_valuation_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Fetch SW 2021 indices into ``idx_bar_daily`` & ``idx_valuation_daily``."""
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
        return _empty_sw_pair()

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
        empty_pair = _empty_sw_pair()
        if isinstance(client, TushareClient):
            with _SW_CACHE_LOCK:
                _SW_DAILY_RESULT_CACHE.setdefault(client, {})[cache_key] = empty_pair
        return empty_pair

    merged = pl.concat(raw_parts, how="diagonal_relaxed")
    if not {"ts_code", "trade_date"}.issubset(merged.columns):
        return _empty_sw_pair()

    _load_sw_level_market_map(client)
    names_by_code = _extract_sw_names_by_code(merged)
    sw_codes = [
        str(c).strip().upper()
        for c in merged.get_column("ts_code").drop_nulls().unique().to_list()
    ]
    id_map = _register_index_codes(
        reference_store, sw_codes, is_global=False, names_by_code=names_by_code
    )
    bound = _bind_code_to_instrument_id(merged, code_col="ts_code", id_map=id_map)
    if bound.is_empty():
        return _empty_sw_pair()

    close_expr = _opt_float(bound, "close")
    change_expr = _opt_float(bound, "change")
    pre_close_expr = (
        _opt_float(bound, "pre_close")
        if "pre_close" in bound.columns
        else (close_expr - change_expr)
    )
    pct_col = "pct_change" if "pct_change" in bound.columns else "pct_chg"

    daily_df = _normalize_index_ohlc_envelope(
        bound.select(
            pl.col("instrument_id").cast(pl.Int64),
            _date_expr("trade_date").alias("trade_date"),
            _opt_float(bound, "open").alias("open"),
            _opt_float(bound, "high").alias("high"),
            _opt_float(bound, "low").alias("low"),
            close_expr.alias("close"),
            pre_close_expr.alias("pre_close"),
            _opt_float(bound, "vol", 100.0).alias("volume"),
            _opt_float(bound, "amount", 10_000.0).alias("amount"),
            _opt_float(bound, pct_col, 0.01).alias("change_rate"),
        )
        .drop_nulls(subset=["instrument_id", "trade_date"])
        .unique(subset=["instrument_id", "trade_date"], keep="last")
    )
    val_base = (
        bound.select(
            pl.col("instrument_id").cast(pl.Int64),
            _date_expr("trade_date").alias("trade_date"),
            _opt_float(bound, "total_mv", 10_000.0).alias("total_market_cap"),
            _opt_float(bound, "float_mv", 10_000.0).alias("float_market_cap"),
            _opt_float(bound, "pe").alias("pe"),
            pl.lit(None, dtype=pl.Float64).alias("pe_ttm"),
            _opt_float(bound, "pb").alias("pb"),
            pl.lit(None, dtype=pl.Float64).alias("turnover_rate"),
            pl.lit(None, dtype=pl.Float64).alias("free_float_turnover_rate"),
        )
        .drop_nulls(subset=["instrument_id", "trade_date"])
        .unique(subset=["instrument_id", "trade_date"], keep="last")
    )
    val_df = _attach_available_date_next_open(
        val_base, date_col="trade_date", reference_store=reference_store
    ).select(
        "instrument_id",
        "trade_date",
        "available_date",
        "total_market_cap",
        "float_market_cap",
        "pe",
        "pe_ttm",
        "pb",
        "turnover_rate",
        "free_float_turnover_rate",
    )
    result = (daily_df, val_df)
    if isinstance(client, TushareClient):
        with _SW_CACHE_LOCK:
            _SW_DAILY_RESULT_CACHE.setdefault(client, {})[cache_key] = result
    return result


# Global indices missing from Tushare ``index_global`` supplemented via Yahoo v8.
YAHOO_SUPPLEMENT_GLOBAL_INDICES: Final[tuple[tuple[str, str], ...]] = (
    ("NDX", "^NDX"),
    ("SOX", "^SOX"),
    ("VIX", "^VIX"),
    ("STOXX50E", "^STOXX50E"),
)

# Yahoo v8 hot-backup map for Tushare ``index_global`` benchmarks.
_GLOBAL_INDEX_YAHOO_FALLBACK: Final[dict[str, str]] = {
    "SPX": "^GSPC",
    "DJI": "^DJI",
    "IXIC": "^IXIC",
    "RUT": "^RUT",
    "HSI": "^HSI",
    "N225": "^N225",
    "KS11": "^KS11",
    "TWII": "^TWII",
    "FTSE": "^FTSE",
    "GDAXI": "^GDAXI",
    "FCHI": "^FCHI",
    "CSX5P": "^STOXX50E",
    "STOXX50E": "^STOXX50E",
    "AS51": "^AXJO",
    "SENSEX": "^BSESN",
    "SPTSX": "^GSPTSE",
    "IBOVESPA": "^BVSP",
    "CKLSE": "^KLSE",
}

_YAHOO_INDEX_WARMUP_DAYS: Final[int] = 15


def _resolve_global_index_ids(
    reference_store: ReferenceReaderPort | None,
    codes: Sequence[str],
    *,
    source: str,
) -> dict[str, int]:
    if reference_store is None:
        return {}
    resolved: dict[str, int] = {}
    missing: list[str] = []
    for raw_code in codes:
        code = str(raw_code).strip().upper()
        if not code or code in resolved:
            continue
        iid = reference_store.resolve_instrument_id(code, source=source)
        if iid is None:
            iid = reference_store.resolve_instrument_id(code)
        if iid is not None:
            resolved[code] = iid
        else:
            missing.append(code)
    if missing:
        resolved.update(_register_index_codes(reference_store, missing, is_global=True))
    return resolved


def _fetch_one_yahoo_global_bar(
    yahoo_client: YahooChartClientPort,
    *,
    vendor_code: str,
    yahoo_sym: str,
    iid: int,
    fetch_start: date,
    end_date: date,
) -> pl.DataFrame | None:
    try:
        raw = yahoo_client.fetch_daily_bars(
            yahoo_sym, start_date=fetch_start, end_date=end_date
        )
    except SourceConfigurationError:
        raise
    except DataSourceError as exc:
        logger.warning(
            "Yahoo Chart global index fetch failed; continuing",
            event="global_index_yahoo_fetch_failed",
            vendor_code=vendor_code,
            yahoo_symbol=yahoo_sym,
            error=failure_detail(exc),
        )
        return None
    if raw.is_empty():
        return None
    return raw.select(
        pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
        pl.col("trade_date").cast(pl.Date),
        pl.col("open").cast(pl.Float64),
        pl.col("high").cast(pl.Float64),
        pl.col("low").cast(pl.Float64),
        pl.col("close").cast(pl.Float64),
        pl.col("volume").cast(pl.Float64),
    )


def _fetch_yahoo_global_index_bars(
    yahoo_client: YahooChartClientPort,
    *,
    targets: Sequence[tuple[str, str]],
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None,
) -> pl.DataFrame:
    if not targets:
        return empty_lake_frame("idx_global_bar_daily")
    id_map = _resolve_global_index_ids(
        reference_store, [vc for vc, _ in targets], source="yahoo"
    )
    if not id_map:
        return empty_lake_frame("idx_global_bar_daily")
    fetch_start = start_date - timedelta(days=_YAHOO_INDEX_WARMUP_DAYS)
    parts: list[pl.DataFrame] = []
    for vendor_code, yahoo_sym in targets:
        iid = id_map.get(vendor_code)
        if iid is None:
            continue
        bar = _fetch_one_yahoo_global_bar(
            yahoo_client,
            vendor_code=vendor_code,
            yahoo_sym=yahoo_sym,
            iid=iid,
            fetch_start=fetch_start,
            end_date=end_date,
        )
        if bar is not None:
            parts.append(bar)
    if not parts:
        return empty_lake_frame("idx_global_bar_daily")
    merged = (
        _normalize_index_ohlc_envelope(pl.concat(parts, how="vertical"))
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )
    if merged.is_empty():
        return empty_lake_frame("idx_global_bar_daily")
    prev_close = pl.col("close").shift(1).over("instrument_id")
    enriched = merged.with_columns(
        prev_close.alias("pre_close"),
        pl.lit(None, dtype=pl.Float64).alias("amount"),
        pl.when(
            pl.col("close").is_not_null()
            & prev_close.is_not_null()
            & (prev_close > 0.0)
        )
        .then((pl.col("close") - prev_close) / prev_close)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("change_rate"),
    ).filter((pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date))
    if enriched.is_empty():
        return empty_lake_frame("idx_global_bar_daily")
    return enriched.select(
        "instrument_id",
        "trade_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "volume",
        "amount",
        "change_rate",
    )


def _fetch_tushare_global_indices(
    client: TushareClient,
    *,
    index_codes: Sequence[str],
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None,
) -> tuple[pl.DataFrame | None, set[str]]:
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _safe_query(
            client,
            "index_global",
            "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            extra_params=tushare_code_params(code),
            start_date=start_date.strftime("%Y%m%d"),
            end_date=end_date.strftime("%Y%m%d"),
        )
        if not raw.is_empty():
            if "ts_code" not in raw.columns:
                raw = raw.with_columns(pl.lit(code, dtype=pl.String).alias("ts_code"))
            parts.append(raw)
    if not parts:
        return None, set()
    merged = pl.concat(parts, how="diagonal_relaxed")
    codes_seen = [
        str(c).strip().upper()
        for c in merged.get_column("ts_code").drop_nulls().unique().to_list()
    ]
    id_map = _resolve_global_index_ids(reference_store, codes_seen, source="tushare")
    bound = _bind_code_to_instrument_id(merged, code_col="ts_code", id_map=id_map)
    if bound.is_empty():
        return None, set()
    cleaned = _normalize_index_ohlc_envelope(
        bound.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("ts_code").cast(pl.String).alias("_hit_code"),
            _date_expr("trade_date").alias("trade_date"),
            _opt_float(bound, "open").alias("open"),
            _opt_float(bound, "high").alias("high"),
            _opt_float(bound, "low").alias("low"),
            _opt_float(bound, "close").alias("close"),
            _opt_float(bound, "pre_close").alias("pre_close"),
            _opt_float(bound, "vol").alias("volume"),
            _opt_float(bound, "amount").alias("amount"),
            _opt_float(bound, "pct_chg", 0.01).alias("change_rate"),
        )
        .drop_nulls(subset=["instrument_id", "trade_date"])
        .unique(subset=["instrument_id", "trade_date"], keep="last")
    )
    if cleaned.is_empty():
        return None, set()
    hit_codes = {
        str(c).strip().upper()
        for c in cleaned.get_column("_hit_code").drop_nulls().unique().to_list()
    }
    return cleaned.drop("_hit_code"), hit_codes


def _collect_yahoo_global_targets(
    index_codes: Sequence[str], tushare_hit_codes: set[str]
) -> list[tuple[str, str]]:
    targets: list[tuple[str, str]] = []
    seen_vc: set[str] = set()
    for vc, yahoo_sym in YAHOO_SUPPLEMENT_GLOBAL_INDICES:
        if vc == "STOXX50E" and (
            "CSX5P" in tushare_hit_codes or "STOXX50E" in tushare_hit_codes
        ):
            continue
        targets.append((vc, yahoo_sym))
        seen_vc.add(vc)
    for code in index_codes:
        norm = code.strip().upper()
        if norm in tushare_hit_codes:
            continue
        yahoo_sym = _GLOBAL_INDEX_YAHOO_FALLBACK.get(norm)
        canonical_vc = "STOXX50E" if norm == "CSX5P" else norm
        if yahoo_sym is not None and canonical_vc not in seen_vc:
            targets.append((canonical_vc, yahoo_sym))
            seen_vc.add(canonical_vc)
    return targets


def fetch_index_global_range(
    *,
    client: TushareClient | None = None,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_GLOBAL_INDICES,
    reference_store: ReferenceReaderPort | None = None,
    yahoo_client: YahooChartClientPort | None = None,
    provenance_out: list[str] | None = None,
) -> pl.DataFrame:
    """
    Fetch global benchmark indices into ``idx_global_bar_daily``.

    Combines Tushare ``index_global`` (20 codes) with optional Yahoo Finance v8
    supplement for Tushare-missing benchmarks (``NDX / SOX / VIX / STOXX50E``)
    plus automatic Yahoo hot-backup for any benchmark returning 0 Tushare rows.
    """
    if end_date < start_date:
        return empty_lake_frame("idx_global_bar_daily")

    if isinstance(reference_store, ReferenceStore):
        seed_cross_market_instruments(reference_store)

    combined_frames: list[pl.DataFrame] = []
    tushare_hit_codes: set[str] = set()
    sources_used: set[str] = set()
    if client is not None:
        ts_df, tushare_hit_codes = _fetch_tushare_global_indices(
            client,
            index_codes=index_codes,
            start_date=start_date,
            end_date=end_date,
            reference_store=reference_store,
        )
        if ts_df is not None:
            combined_frames.append(ts_df)
            sources_used.add("tushare")

    if yahoo_client is not None:
        yahoo_targets = _collect_yahoo_global_targets(index_codes, tushare_hit_codes)
        yahoo_df = _fetch_yahoo_global_index_bars(
            yahoo_client,
            targets=yahoo_targets,
            start_date=start_date,
            end_date=end_date,
            reference_store=reference_store,
        )
        if not yahoo_df.is_empty():
            combined_frames.append(yahoo_df)
            sources_used.add("yahoo_chart")

    if not combined_frames:
        return empty_lake_frame("idx_global_bar_daily")

    if provenance_out is not None and sources_used:
        provenance_out.extend(sorted(sources_used))

    ordered_frames = (
        [combined_frames[-1], *combined_frames[:-1]]
        if len(combined_frames) > 1 and "tushare" in sources_used
        else combined_frames
    )
    merged_all = (
        pl.concat(ordered_frames, how="diagonal_relaxed")
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )
    return _attach_available_date_next_open(
        merged_all, date_col="trade_date", reference_store=reference_store
    ).select(
        "instrument_id",
        "trade_date",
        "available_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "volume",
        "amount",
        "change_rate",
    )


def fetch_index_daily_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
    include_sw_daily: bool = False,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Fetch CN core indices + optional Shenwan L1/L2/L3 into ``idx_bar_daily``."""
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_daily",
            "ts_code,trade_date,open,high,low,close,pre_close,vol,amount,pct_chg",
            start_date=start_date,
            end_date=end_date,
            extra_params=tushare_code_params(code),
        )
        if not raw.is_empty():
            if "ts_code" not in raw.columns:
                raw = raw.with_columns(pl.lit(code, dtype=pl.String).alias("ts_code"))
            parts.append(raw)
    output_frames: list[pl.DataFrame] = []
    if parts:
        merged = pl.concat(parts, how="diagonal_relaxed")
        codes_seen = [
            str(c).strip().upper()
            for c in merged.get_column("ts_code").drop_nulls().unique().to_list()
        ]
        id_map = _register_index_codes(reference_store, codes_seen, is_global=False)
        bound = _bind_code_to_instrument_id(merged, code_col="ts_code", id_map=id_map)
        if not bound.is_empty():
            output_frames.append(
                _normalize_index_ohlc_envelope(
                    bound.select(
                        pl.col("instrument_id").cast(pl.Int64),
                        _date_expr("trade_date").alias("trade_date"),
                        _opt_float(bound, "open").alias("open"),
                        _opt_float(bound, "high").alias("high"),
                        _opt_float(bound, "low").alias("low"),
                        _opt_float(bound, "close").alias("close"),
                        _opt_float(bound, "pre_close").alias("pre_close"),
                        _opt_float(bound, "vol", 100.0).alias("volume"),
                        _opt_float(bound, "amount", 1000.0).alias("amount"),
                        _opt_float(bound, "pct_chg", 0.01).alias("change_rate"),
                    )
                    .drop_nulls(subset=["instrument_id", "trade_date"])
                    .unique(subset=["instrument_id", "trade_date"], keep="last")
                )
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
    if not output_frames:
        return empty_lake_frame("idx_bar_daily")
    if len(output_frames) == 1:
        return output_frames[0]
    return pl.concat(output_frames, how="diagonal_relaxed").unique(
        subset=["instrument_id", "trade_date"], keep="last"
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
    """Fetch ``index_dailybasic`` + SW valuation into ``idx_valuation_daily``."""
    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_dailybasic",
            "ts_code,trade_date,total_mv,float_mv,pe,pe_ttm,pb,"
            + "turnover_rate,turnover_rate_f",
            start_date=start_date,
            end_date=end_date,
            extra_params=tushare_code_params(code),
        )
        if not raw.is_empty():
            if "ts_code" not in raw.columns:
                raw = raw.with_columns(pl.lit(code, dtype=pl.String).alias("ts_code"))
            parts.append(raw)
    output_frames: list[pl.DataFrame] = []
    if parts:
        merged = pl.concat(parts, how="diagonal_relaxed")
        codes_seen = [
            str(c).strip().upper()
            for c in merged.get_column("ts_code").drop_nulls().unique().to_list()
        ]
        id_map = _register_index_codes(reference_store, codes_seen, is_global=False)
        bound = _bind_code_to_instrument_id(merged, code_col="ts_code", id_map=id_map)
        if not bound.is_empty():
            base = (
                bound.select(
                    pl.col("instrument_id").cast(pl.Int64),
                    _date_expr("trade_date").alias("trade_date"),
                    _opt_float(bound, "total_mv").alias("total_market_cap"),
                    _opt_float(bound, "float_mv").alias("float_market_cap"),
                    _opt_float(bound, "pe").alias("pe"),
                    _opt_float(bound, "pe_ttm").alias("pe_ttm"),
                    _opt_float(bound, "pb").alias("pb"),
                    _opt_float(bound, "turnover_rate", 0.01).alias("turnover_rate"),
                    _opt_float(bound, "turnover_rate_f", 0.01).alias(
                        "free_float_turnover_rate"
                    ),
                )
                .drop_nulls(subset=["instrument_id", "trade_date"])
                .unique(subset=["instrument_id", "trade_date"], keep="last")
            )
            output_frames.append(
                _attach_available_date_next_open(
                    base, date_col="trade_date", reference_store=reference_store
                ).select(
                    "instrument_id",
                    "trade_date",
                    "available_date",
                    "total_market_cap",
                    "float_market_cap",
                    "pe",
                    "pe_ttm",
                    "pb",
                    "turnover_rate",
                    "free_float_turnover_rate",
                )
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
        subset=["instrument_id", "trade_date"], keep="last"
    )


def _prepare_spot_index_for_basis(
    spot_index_daily: pl.DataFrame,
    reference_store: ReferenceReaderPort | None,
) -> pl.DataFrame:
    """Ensure ``spot_index_daily`` carries ``index_code`` for basis adapter."""
    if spot_index_daily.is_empty() or "index_code" in spot_index_daily.columns:
        return spot_index_daily
    if "instrument_id" not in spot_index_daily.columns or reference_store is None:
        return spot_index_daily
    ids = [
        int(i)
        for i in spot_index_daily.get_column("instrument_id")
        .drop_nulls()
        .unique()
        .to_list()
    ]
    id_to_code = reference_store.get_tickers_by_ids(ids)
    if not id_to_code:
        return spot_index_daily
    map_df = pl.DataFrame(
        {
            "instrument_id": list(id_to_code.keys()),
            "index_code": list(id_to_code.values()),
        },
        schema={"instrument_id": pl.Int64, "index_code": pl.String},
    )
    return spot_index_daily.join(map_df, on="instrument_id", how="inner")


def _finalize_basis_output(
    raw: pl.DataFrame,
    reference_store: ReferenceReaderPort | None,
) -> pl.DataFrame:
    if raw.is_empty():
        return empty_lake_frame("fut_index_basis_daily")

    products = [
        str(p).strip().upper()
        for p in raw.get_column("product").drop_nulls().unique().to_list()
    ]
    fut_specs = [
        InstrumentRegistrationSpec(
            asset_class="futures",
            vendor_code=prod,
            exchange="CFFEX",
            ticker=prod,
            name=f"CFFEX {prod} Index Futures",
            market_region="CN",
            currency="CNY",
        )
        for prod in products
        if prod
    ]
    fut_id_map = _resolve_or_register_instruments(reference_store, fut_specs)

    if isinstance(reference_store, _FuturesProductWriterPort) and fut_id_map:
        spot_codes = [
            _FUTURES_PRODUCT_META[p][0] for p in products if p in _FUTURES_PRODUCT_META
        ]
        spot_ids = _register_index_codes(reference_store, spot_codes, is_global=False)
        fp_rows: list[FuturesProductRow] = []
        for prod, fut_iid in fut_id_map.items():
            meta = _FUTURES_PRODUCT_META.get(prod)
            if meta is None:
                continue
            spot_code, mult, margin = meta
            fp_rows.append(
                FuturesProductRow(
                    product_code=prod,
                    instrument_id=fut_iid,
                    spot_instrument_id=spot_ids.get(spot_code),
                    exchange="CFFEX",
                    contract_multiplier=mult,
                    default_margin_ratio=margin,
                )
            )
        if fp_rows:
            reference_store.upsert_futures_products(fp_rows)

    bound = _bind_code_to_instrument_id(raw, code_col="product", id_map=fut_id_map)
    if bound.is_empty():
        return empty_lake_frame("fut_index_basis_daily")
    return (
        bound.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            pl.col("dominant_contract").cast(pl.String),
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
        )
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )


def derive_index_futures_basis_from_cn_bars(
    *,
    settings: DataSourceSettings,
    client: TushareClient,
    fut_cn_bars: pl.DataFrame,
    spot_index_daily: pl.DataFrame,
    reference_store: ReferenceReaderPort,
    prior_dominant_contracts: Mapping[str, str] | None = None,
) -> pl.DataFrame:
    """Derive ``fut_index_basis_daily`` from persisted ``fut_cn_bar_daily`` + spot."""
    if fut_cn_bars.is_empty() or spot_index_daily.is_empty():
        return empty_lake_frame("fut_index_basis_daily")
    min_d = fut_cn_bars.get_column("trade_date").min()
    max_d = fut_cn_bars.get_column("trade_date").max()
    resolved_open_dates = (
        reference_store.list_trading_days(min_d, max_d + timedelta(days=90)) or None
        if isinstance(min_d, date) and isinstance(max_d, date)
        else None
    )
    ids = [
        int(i)
        for i in fut_cn_bars.get_column("instrument_id").drop_nulls().unique().to_list()
    ]
    product_by_id = reference_store.get_tickers_by_ids(ids)
    adapter = FuturesBasisTushareAdapter(settings=settings, _client=client)
    spot_for_adapter = _prepare_spot_index_for_basis(spot_index_daily, reference_store)
    raw = adapter.derive_basis_from_cn_bars(
        fut_cn_bars=fut_cn_bars,
        product_by_instrument_id=product_by_id,
        spot_index_daily=spot_for_adapter,
        open_dates=resolved_open_dates,
        prior_dominant_contracts=prior_dominant_contracts,
    )
    return _finalize_basis_output(raw, reference_store)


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
    """Fetch CFFEX IF/IC/IM/IH continuous basis into ``fut_index_basis_daily``."""
    resolved_open_dates = (
        reference_store.list_trading_days(start_date, end_date + timedelta(days=90))
        or None
        if reference_store is not None
        else None
    )
    adapter = FuturesBasisTushareAdapter(settings=settings, _client=client)
    spot_for_adapter = _prepare_spot_index_for_basis(spot_index_daily, reference_store)
    raw = adapter.fetch_basis(
        start_date=start_date,
        end_date=end_date,
        spot_index_daily=spot_for_adapter,
        open_dates=resolved_open_dates,
        prior_dominant_contracts=prior_dominant_contracts,
    )
    return _finalize_basis_output(raw, reference_store)


_INDEX_MEMBER_FIELDS: Final[str] = (
    "l1_code,l1_name,l2_code,l2_name,l3_code,l3_name,ts_code,in_date,out_date,is_new"
)


def _sync_sw_taxonomy_sectors(
    raw: pl.DataFrame,
    reference_store: ReferenceReaderPort,
    *,
    taxonomy: str,
) -> None:
    if not isinstance(reference_store, _TaxonomySectorWriterPort) or raw.is_empty():
        return
    rows: list[TaxonomySectorRow] = []
    seen: set[tuple[str, str]] = set()
    level_specs = (
        (1, "l1_code", "l1_name", None),
        (2, "l2_code", "l2_name", "l1_code"),
        (3, "l3_code", "l3_name", "l2_code"),
    )
    for level, code_col, name_col, parent_col in level_specs:
        if code_col not in raw.columns or name_col not in raw.columns:
            continue
        cols = [code_col, name_col] + (
            [parent_col] if parent_col and parent_col in raw.columns else []
        )
        subset = raw.select(cols).drop_nulls(subset=[code_col, name_col]).unique()
        for item in subset.iter_rows(named=True):
            code = str(item[code_col]).strip()
            name = str(item[name_col]).strip()
            if not code or not name or (taxonomy, code) in seen:
                continue
            seen.add((taxonomy, code))
            parent = (
                str(item[parent_col]).strip()
                if parent_col and item.get(parent_col) is not None
                else None
            )
            rows.append(
                TaxonomySectorRow(
                    taxonomy=taxonomy,
                    sector_code=code,
                    sector_name=name,
                    level=level,
                    parent_code=parent or None,
                )
            )
    if rows:
        reference_store.upsert_taxonomy_sectors(rows)


def _sync_sw2014_classify_sectors(
    classify_df: pl.DataFrame,
    reference_store: ReferenceReaderPort,
) -> list[str]:
    """Sync SW2014 sector names to ``sw_2014``/``sw_pit`` and return L1 codes."""
    if classify_df.is_empty() or "index_code" not in classify_df.columns:
        return []
    l1_codes: list[str] = []
    rows_2014: list[TaxonomySectorRow] = []
    rows_pit: list[TaxonomySectorRow] = []
    seen: set[str] = set()
    for item in classify_df.iter_rows(named=True):
        code = str(item.get("index_code") or "").strip()
        name = str(item.get("industry_name") or "").strip()
        lvl_raw = str(item.get("level") or "L1").strip().upper()
        level = 1 if lvl_raw == "L1" else (2 if lvl_raw == "L2" else 3)
        parent_raw = item.get("parent_code")
        parent = str(parent_raw).strip() if parent_raw is not None else None
        if not code or code in seen:
            continue
        seen.add(code)
        if level == 1:
            l1_codes.append(code)
        if name:
            for tax, bucket in (("sw_2014", rows_2014), ("sw_pit", rows_pit)):
                bucket.append(
                    TaxonomySectorRow(
                        taxonomy=tax,
                        sector_code=code,
                        sector_name=name,
                        level=level,
                        parent_code=parent or None,
                    )
                )
    if isinstance(reference_store, _TaxonomySectorWriterPort):
        if rows_2014:
            reference_store.upsert_taxonomy_sectors(rows_2014)
        if rows_pit:
            reference_store.upsert_taxonomy_sectors(rows_pit)
    return l1_codes


def _fetch_sw2014_member_frame(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None,
    inst_df: pl.DataFrame,
) -> pl.DataFrame:
    """Fetch SW2014 L1 membership via ``index_classify``/``index_member``."""
    empty = pl.DataFrame(
        schema={
            "instrument_id": pl.Int64,
            "l1_code": pl.String,
            "l2_code": pl.String,
            "l3_code": pl.String,
            "effective_from": pl.Date,
            "effective_to": pl.Date,
        }
    )
    classify_df = _safe_query(
        client,
        "index_classify",
        "index_code,industry_name,level,parent_code",
        src="SW2014",
    )
    l1_codes = _sync_sw2014_classify_sectors(classify_df, reference_store)
    if not l1_codes:
        return empty

    def _query_one_l1(worker: TushareClient, idx_code: str) -> pl.DataFrame:
        sub_parts: list[pl.DataFrame] = []
        for flag in ("Y", "N"):
            part = _safe_query(
                worker,
                "index_member",
                "index_code,con_code,in_date,out_date,is_new",
                index_code=idx_code,
                is_new=flag,
            )
            if not part.is_empty():
                sub_parts.append(part)
        return (
            pl.concat(sub_parts, how="diagonal_relaxed")
            if sub_parts
            else pl.DataFrame()
        )

    member_parts = [
        p for p in _query_each(client, l1_codes, _query_one_l1) if not p.is_empty()
    ]
    if not member_parts:
        return empty
    raw_2014 = pl.concat(member_parts, how="diagonal_relaxed")
    code_col = "con_code" if "con_code" in raw_2014.columns else "ts_code"
    if not {code_col, "index_code", "in_date"}.issubset(raw_2014.columns):
        return empty
    merged = resolve_equity_instrument_ids(
        raw_2014.with_columns(
            pl.col(code_col).cast(pl.String).alias("ts_code"),
            pl.col("index_code").cast(pl.String).alias("_l1_code"),
            _date_expr("in_date").alias("effective_from"),
            (
                _date_expr("out_date").alias("effective_to")
                if "out_date" in raw_2014.columns
                else pl.lit(None, dtype=pl.Date).alias("effective_to")
            ),
        ).drop_nulls(subset=["ts_code", "_l1_code", "effective_from"]),
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="ref_industry_intervals",
    )
    if merged.is_empty():
        return empty
    return merged.select(
        pl.col("instrument_id").cast(pl.Int64),
        pl.col("_l1_code").cast(pl.String).alias("l1_code"),
        pl.lit(None, dtype=pl.String).alias("l2_code"),
        pl.col("_l1_code").cast(pl.String).alias("l3_code"),
        pl.col("effective_from").cast(pl.Date),
        pl.col("effective_to").cast(pl.Date),
    )


def fetch_ref_industry_member(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
) -> pl.DataFrame:
    """Fetch SW2014 & SW2021 membership into ``ref_industry_intervals``."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("ref_industry_intervals")
    sw2014_raw = _fetch_sw2014_member_frame(
        client=client,
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
    )
    parts: list[pl.DataFrame] = []
    for flag in ("Y", "N"):
        page = client.query(
            api_name="index_member_all",
            fields=_INDEX_MEMBER_FIELDS,
            is_new=flag,
        )
        if not page.is_empty():
            parts.append(page)
    sw2021_raw = sw2014_raw.head(0)
    if parts:
        raw = pl.concat(parts, how="diagonal_relaxed")
        for tax in ("sw_2021", "sw_pit"):
            _sync_sw_taxonomy_sectors(raw, reference_store, taxonomy=tax)

        merged = resolve_equity_instrument_ids(
            raw.with_columns(
                pl.col("ts_code").cast(pl.String),
                _date_expr("in_date").alias("effective_from"),
                _date_expr("out_date").alias("effective_to"),
            ).drop_nulls(subset=["ts_code", "effective_from"]),
            reference_store=reference_store,
            catalog_store=catalog_store,
            inst_df=inst_df,
            dataset_key="ref_industry_intervals",
        )
        if not merged.is_empty():
            l1_code = _opt_str(merged, "l1_code", "UNKNOWN")
            l2_code = _opt_str(merged, "l2_code")
            l3_code = (
                pl.coalesce(_opt_str(merged, "l3_code"), l1_code)
                if "l3_code" in merged.columns
                else l1_code
            )
            sw2021_raw = merged.select(
                pl.col("instrument_id").cast(pl.Int64),
                l1_code.alias("l1_code"),
                l2_code.alias("l2_code"),
                l3_code.alias("l3_code"),
                pl.col("effective_from").cast(pl.Date),
                pl.col("effective_to").cast(pl.Date),
            )
    if sw2014_raw.is_empty() and sw2021_raw.is_empty():
        return empty_lake_frame("ref_industry_intervals")
    return build_sw_pit_industry_intervals(
        sw_2014_frame=sw2014_raw,
        sw_2021_frame=sw2021_raw,
    )


def fetch_index_weights_range(
    *,
    client: TushareClient,
    reference_store: ReferenceReaderPort,
    catalog_store: LakeCatalogStore | None = None,
    start_date: date,
    end_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
) -> pl.DataFrame:
    """Fetch monthly index weights into ``idx_constituent_weight_monthly``."""
    inst_df = _instrument_lookup_df(reference_store, asset_class="stock").select(
        "ts_code", "instrument_id"
    )
    if inst_df.is_empty():
        return empty_lake_frame("idx_constituent_weight_monthly")

    parts: list[pl.DataFrame] = []
    for code in index_codes:
        raw = _query_range_with_bisection(
            client,
            "index_weight",
            "index_code,con_code,trade_date,weight",
            start_date=start_date,
            end_date=end_date,
            extra_params={"index_code": code},
        )
        if raw.is_empty():
            continue
        if "index_code" not in raw.columns:
            raw = raw.with_columns(pl.lit(code, dtype=pl.String).alias("index_code"))
        parts.append(raw)

    if not parts:
        return empty_lake_frame("idx_constituent_weight_monthly")

    combined = pl.concat(parts, how="diagonal_relaxed")
    if "con_code" not in combined.columns or "trade_date" not in combined.columns:
        return empty_lake_frame("idx_constituent_weight_monthly")

    idx_codes_seen = [
        str(c).strip().upper()
        for c in combined.get_column("index_code").drop_nulls().unique().to_list()
    ]
    idx_id_map = _register_index_codes(reference_store, idx_codes_seen, is_global=False)

    merged = resolve_equity_instrument_ids(
        combined.select(
            pl.col("index_code").cast(pl.String),
            pl.col("con_code").cast(pl.String).alias("ts_code"),
            _date_expr("trade_date").alias("obs_date"),
            _opt_float(combined, "weight", _PCT_TO_DECIMAL).alias("weight"),
        ).drop_nulls(subset=["index_code", "ts_code", "obs_date"]),
        reference_store=reference_store,
        catalog_store=catalog_store,
        inst_df=inst_df,
        dataset_key="idx_constituent_weight_monthly",
    )
    if merged.is_empty():
        return empty_lake_frame("idx_constituent_weight_monthly")

    bound = _bind_code_to_instrument_id(
        merged,
        code_col="index_code",
        id_map=idx_id_map,
        target_col="index_instrument_id",
    )
    if bound.is_empty():
        return empty_lake_frame("idx_constituent_weight_monthly")

    with_avail = _attach_available_date_next_open(
        bound.select(
            pl.col("index_instrument_id").cast(pl.Int64),
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("obs_date").cast(pl.Date),
            pl.col("weight").cast(pl.Float64),
        ).unique(
            subset=["index_instrument_id", "instrument_id", "obs_date"], keep="last"
        ),
        date_col="obs_date",
        reference_store=reference_store,
    )
    return with_avail.select(
        "index_instrument_id",
        "instrument_id",
        "obs_date",
        "available_date",
        "weight",
    )


def fetch_index_daily_fuyao(
    *,
    fuyao_source: FuyaoEmergencySourcePort,
    target_date: date,
    index_codes: Sequence[str] = CORE_CN_INDICES,
    reference_store: ReferenceReaderPort | None = None,
) -> pl.DataFrame:
    """Emergency fallback fetcher for ``idx_bar_daily`` via Fuyao source port."""
    raw = fuyao_source.fetch_index_daily_bars(
        list(index_codes), target_date.isoformat()
    )
    if raw.is_empty():
        return empty_lake_frame("idx_bar_daily")
    code_col = "ticker" if "ticker" in raw.columns else "index_code"
    codes_seen = [
        str(c).strip().upper()
        for c in raw.get_column(code_col).drop_nulls().unique().to_list()
    ]
    id_map = _register_index_codes(reference_store, codes_seen, is_global=False)
    bound = _bind_code_to_instrument_id(raw, code_col=code_col, id_map=id_map)
    if bound.is_empty():
        return empty_lake_frame("idx_bar_daily")
    return (
        bound.select(
            pl.col("instrument_id").cast(pl.Int64),
            pl.col("trade_date").cast(pl.Date),
            _opt_float(bound, "open").alias("open"),
            _opt_float(bound, "high").alias("high"),
            _opt_float(bound, "low").alias("low"),
            _opt_float(bound, "close").alias("close"),
            pl.lit(None, dtype=pl.Float64).alias("pre_close"),
            _opt_float(bound, "volume", _LOTS_TO_SHARES).alias("volume"),
            _opt_float(bound, "amount", _THOUSANDS_TO_YUAN).alias("amount"),
            pl.lit(None, dtype=pl.Float64).alias("change_rate"),
        )
        .drop_nulls(subset=["instrument_id", "trade_date"])
        .unique(subset=["instrument_id", "trade_date"], keep="last")
    )
