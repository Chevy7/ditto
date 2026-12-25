"""FX (fx_bar_daily) and commodity spot (commodity_spot_bar_daily) fetchers."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceAssetClass, ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.errors.network import (
    DataSourceError,
    SourceAuthenticationError,
    SourceConfigurationError,
    SourceRateLimitError,
)
from ditto_data.ingestion.fetchers._fetcher_primitives import (
    _attach_available_date_next_open,
    _date_expr,
    _enforce_positive_ohlc_envelope,
    _opt_float,
    _query_range_with_bisection,
    _resolve_or_register_instruments,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import InstrumentRegistrationSpec, ReferenceStore
from ditto_data.sources.protocols import (
    TwelveDataClientPort,
    YahooChartClientPort,
)
from ditto_data.sources.tushare import tushare_code_params
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.tushare.proxy_probe import is_permission_denied_error

__all__ = [
    "CORE_COMMODITY_CODES",
    "CORE_FX_CODES",
    "CORE_SGE_SPOT_CODES",
    "FX_BENCHMARK_SPECS",
    "SPOT_METAL_SPECS",
    "CrossMarketFetchOptions",
    "FXBenchmarkSpec",
    "SpotMetalSpec",
    "clean_fx_commodity_weekend_noise",
    "fetch_commodity_spot_bar_daily_range",
    "fetch_fx_bar_daily_range",
]


@dataclass(frozen=True, slots=True)
class CrossMarketFetchOptions:
    """Optional external clients & provenance hook for FX/commodity fetchers."""

    twelvedata_client: TwelveDataClientPort | None = None
    yahoo_client: YahooChartClientPort | None = None
    include_sge: bool = False
    provenance_out: list[str] | None = None


@dataclass(frozen=True, slots=True)
class FXBenchmarkSpec:
    """Multi-source symbol bindings for one canonical FX / DXY benchmark."""

    vendor_code: str
    twelvedata_symbol: str | None = None
    tushare_fxcm_code: str | None = None
    yahoo_symbol: str | None = None


@dataclass(frozen=True, slots=True)
class SpotMetalSpec:
    """Multi-source symbol bindings for one canonical spot precious metal."""

    vendor_code: str
    twelvedata_symbol: str | None = None
    tushare_fxcm_code: str | None = None
    sge_ts_code: str | None = None


FX_BENCHMARK_SPECS: Final[tuple[FXBenchmarkSpec, ...]] = (
    FXBenchmarkSpec(
        "DXY", twelvedata_symbol=None, tushare_fxcm_code=None, yahoo_symbol="DX-Y.NYB"
    ),
    FXBenchmarkSpec(
        "USDCNH",
        twelvedata_symbol="USD/CNH",
        tushare_fxcm_code="USDCNH.FXCM",
        yahoo_symbol=None,
    ),
    FXBenchmarkSpec(
        "USDCNY",
        twelvedata_symbol="USD/CNY",
        tushare_fxcm_code=None,
        yahoo_symbol="CNY=X",
    ),
    FXBenchmarkSpec(
        "EURUSD",
        twelvedata_symbol="EUR/USD",
        tushare_fxcm_code="EURUSD.FXCM",
        yahoo_symbol="EURUSD=X",
    ),
    FXBenchmarkSpec(
        "USDJPY",
        twelvedata_symbol="USD/JPY",
        tushare_fxcm_code="USDJPY.FXCM",
        yahoo_symbol="JPY=X",
    ),
    FXBenchmarkSpec(
        "GBPUSD",
        twelvedata_symbol="GBP/USD",
        tushare_fxcm_code="GBPUSD.FXCM",
        yahoo_symbol="GBPUSD=X",
    ),
    FXBenchmarkSpec(
        "AUDUSD",
        twelvedata_symbol="AUD/USD",
        tushare_fxcm_code="AUDUSD.FXCM",
        yahoo_symbol="AUDUSD=X",
    ),
    FXBenchmarkSpec(
        "USDCAD",
        twelvedata_symbol="USD/CAD",
        tushare_fxcm_code="USDCAD.FXCM",
        yahoo_symbol="CAD=X",
    ),
)

SPOT_METAL_SPECS: Final[tuple[SpotMetalSpec, ...]] = (
    SpotMetalSpec(
        "XAUUSD", twelvedata_symbol="XAU/USD", tushare_fxcm_code="XAUUSD.FXCM"
    ),
    SpotMetalSpec(
        "XAGUSD", twelvedata_symbol="XAG/USD", tushare_fxcm_code="XAGUSD.FXCM"
    ),
    SpotMetalSpec("AU9999", sge_ts_code="Au99.99"),
    SpotMetalSpec("AUTD", sge_ts_code="Au(T+D)"),
    SpotMetalSpec("AGTD", sge_ts_code="Ag(T+D)"),
)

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

CORE_SGE_SPOT_CODES: Final[tuple[str, ...]] = (
    "Au99.99",
    "Au(T+D)",
    "Ag(T+D)",
)

_FX_PCT_CHANGE_WARMUP_DAYS: Final[int] = 15
_POLARS_SATURDAY: Final[int] = 6
_POLARS_SUNDAY: Final[int] = 7

_FX_SPEC_BY_ALIAS: Final[dict[str, FXBenchmarkSpec]] = {
    alias.strip().upper(): spec
    for spec in FX_BENCHMARK_SPECS
    for alias in (
        spec.vendor_code,
        spec.twelvedata_symbol,
        spec.tushare_fxcm_code,
        spec.yahoo_symbol,
    )
    if alias
}
_SPOT_SPEC_BY_ALIAS: Final[dict[str, SpotMetalSpec]] = {
    alias.strip().upper(): spec
    for spec in SPOT_METAL_SPECS
    for alias in (
        spec.vendor_code,
        spec.twelvedata_symbol,
        spec.tushare_fxcm_code,
        spec.sge_ts_code,
    )
    if alias
}
_FX_DAILY_FIELDS: Final[str] = (
    "ts_code,trade_date,bid_open,bid_high,bid_low,bid_close,"
    "ask_open,ask_high,ask_low,ask_close,tick_qty"
)
_SGE_DAILY_FIELDS: Final[str] = "ts_code,trade_date,open,high,low,close,vol,amount"


def _midpoint_expr(raw: pl.DataFrame, field: str) -> pl.Expr:
    """Compute FXCM midpoint ``0.5 * (bid + ask)`` falling back to ``bid``/raw."""
    bid_col = f"bid_{field}"
    ask_col = f"ask_{field}"
    has_bid = bid_col in raw.columns
    has_ask = ask_col in raw.columns
    if has_bid and has_ask:
        bid = _opt_float(raw, bid_col)
        ask = _opt_float(raw, ask_col)
        return (
            pl.when(bid.is_not_null() & ask.is_not_null())
            .then((bid + ask) * 0.5)
            .otherwise(pl.coalesce(bid, ask))
        )
    if has_bid:
        return _opt_float(raw, bid_col)
    if has_ask:
        return _opt_float(raw, ask_col)
    return _opt_float(raw, field)


def clean_fx_commodity_weekend_noise(frame: pl.DataFrame) -> pl.DataFrame:
    """
    Strip Saturday/Sunday weekend noise bars and clamp OHLC envelope bounds.

    Standard FX and spot precious-metal daily sessions are Mon-Fri; dropping both
    Saturday (ISO weekday 6) and Sunday (ISO weekday 7) guarantees zero weekend
    ghost rows ever persist into Parquet before Monday closes.
    """
    cleaned = _enforce_positive_ohlc_envelope(frame)
    if cleaned.is_empty():
        return cleaned
    weekday = pl.col("trade_date").dt.weekday()
    return cleaned.filter((weekday != _POLARS_SATURDAY) & (weekday != _POLARS_SUNDAY))


def _resolve_cross_ids(
    reference_store: ReferenceReaderPort | None,
    *,
    codes: Sequence[str],
    asset_class: ReferenceAssetClass,
    alias_sources: Sequence[str],
    exchange_default: str = "OTC",
) -> dict[str, int]:
    if reference_store is None:
        return {}
    if isinstance(reference_store, ReferenceStore):
        seed_cross_market_instruments(reference_store)
    resolved: dict[str, int] = {}
    missing: list[InstrumentRegistrationSpec] = []
    for code in codes:
        canonical = code.strip().upper()
        if not canonical:
            continue
        iid = reference_store.resolve_instrument_id(canonical)
        if iid is None:
            for src in alias_sources:
                iid = reference_store.resolve_instrument_id(canonical, source=src)
                if iid is not None:
                    break
        if iid is not None:
            resolved[canonical] = iid
        else:
            missing.append(
                InstrumentRegistrationSpec(
                    asset_class=asset_class,
                    vendor_code=canonical,
                    exchange=exchange_default,
                    ticker=canonical,
                    name=canonical,
                    market_region="GLOBAL",
                    currency="USD",
                )
            )
    if missing:
        resolved.update(_resolve_or_register_instruments(reference_store, missing))
    return resolved


def _fetch_single_fxcm_series(
    client: TushareClient,
    *,
    raw_code: str,
    iid: int,
    fetch_start: date,
    end_date: date,
    include_volume_amount: bool,
) -> pl.DataFrame | None:
    try:
        raw = _query_range_with_bisection(
            client,
            "fx_daily",
            _FX_DAILY_FIELDS,
            start_date=fetch_start,
            end_date=end_date,
            extra_params=tushare_code_params(raw_code),
        )
    except (
        SourceAuthenticationError,
        SourceConfigurationError,
        SourceRateLimitError,
    ) as exc:
        if not is_permission_denied_error(exc):
            raise
        logger.info(
            "Tushare fx_daily permission denied; falling back to next source",
            event="fx_daily_permission_denied",
            ticker=raw_code,
        )
        return None
    except DataSourceError as exc:
        logger.warning(
            "Tushare fx_daily fetch failed; falling back to next source",
            event="fx_daily_fetch_fallback",
            ticker=raw_code,
            error=failure_detail(exc),
        )
        return None
    if raw.is_empty() or "trade_date" not in raw.columns:
        return None
    close_expr = _midpoint_expr(raw, "close")
    open_expr = pl.coalesce(_midpoint_expr(raw, "open"), close_expr)
    high_expr = pl.max_horizontal(
        pl.coalesce(_midpoint_expr(raw, "high"), close_expr),
        open_expr,
        close_expr,
    )
    low_expr = pl.min_horizontal(
        pl.coalesce(_midpoint_expr(raw, "low"), close_expr),
        open_expr,
        close_expr,
    )
    exprs: list[pl.Expr] = [
        pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
        _date_expr("trade_date").alias("trade_date"),
        open_expr.alias("open"),
        high_expr.alias("high"),
        low_expr.alias("low"),
        close_expr.alias("close"),
    ]
    if include_volume_amount:
        exprs.append(_opt_float(raw, "tick_qty").alias("volume"))
        exprs.append(pl.lit(None, dtype=pl.Float64).alias("amount"))
    df = raw.select(exprs).drop_nulls(subset=["instrument_id", "trade_date", "close"])
    return df if not df.is_empty() else None


def _fetch_single_twelvedata_series(
    td_client: TwelveDataClientPort,
    *,
    td_symbol: str,
    iid: int,
    fetch_start: date,
    end_date: date,
    include_volume_amount: bool,
) -> tuple[pl.DataFrame | None, str | None]:
    if not td_client.is_configured:
        return None, "twelvedata_api_key_unconfigured"
    try:
        res = td_client.fetch_daily_bars(
            td_symbol, start_date=fetch_start, end_date=end_date
        )
    except SourceConfigurationError:
        raise
    except DataSourceError as exc:
        logger.warning(
            "Twelve Data daily bars failed; falling back to secondary source",
            event="twelvedata_fetch_fallback",
            symbol=td_symbol,
            error=failure_detail(exc),
        )
        return None, "twelvedata_fetch_error"
    if res.degraded_reason is not None:
        return None, res.degraded_reason
    if res.frame.is_empty():
        return None, None
    exprs: list[pl.Expr] = [
        pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
        pl.col("trade_date").cast(pl.Date),
        pl.col("open").cast(pl.Float64),
        pl.col("high").cast(pl.Float64),
        pl.col("low").cast(pl.Float64),
        pl.col("close").cast(pl.Float64),
    ]
    if include_volume_amount:
        exprs.append(pl.lit(None, dtype=pl.Float64).alias("volume"))
        exprs.append(pl.lit(None, dtype=pl.Float64).alias("amount"))
    return res.frame.select(exprs), None


def _fetch_single_yahoo_series(
    yahoo_client: YahooChartClientPort,
    *,
    yahoo_symbol: str,
    iid: int,
    fetch_start: date,
    end_date: date,
    include_volume_amount: bool,
) -> pl.DataFrame | None:
    try:
        raw = yahoo_client.fetch_daily_bars(
            yahoo_symbol, start_date=fetch_start, end_date=end_date
        )
    except SourceConfigurationError:
        raise
    except DataSourceError as exc:
        logger.warning(
            "Yahoo Chart daily bars failed for FX/spot series",
            event="yahoo_fx_fetch_failed",
            yahoo_symbol=yahoo_symbol,
            error=failure_detail(exc),
        )
        return None
    if raw.is_empty():
        return None
    exprs: list[pl.Expr] = [
        pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
        pl.col("trade_date").cast(pl.Date),
        pl.col("open").cast(pl.Float64),
        pl.col("high").cast(pl.Float64),
        pl.col("low").cast(pl.Float64),
        pl.col("close").cast(pl.Float64),
    ]
    if include_volume_amount:
        exprs.append(pl.col("volume").cast(pl.Float64))
        exprs.append(pl.lit(None, dtype=pl.Float64).alias("amount"))
    return raw.select(exprs)


def _fetch_sge_spot_series(
    client: TushareClient,
    *,
    sge_code: str,
    iid: int,
    fetch_start: date,
    end_date: date,
) -> pl.DataFrame | None:
    try:
        raw = _query_range_with_bisection(
            client,
            "sge_daily",
            _SGE_DAILY_FIELDS,
            start_date=fetch_start,
            end_date=end_date,
            extra_params=tushare_code_params(sge_code),
        )
    except (
        SourceAuthenticationError,
        SourceConfigurationError,
        SourceRateLimitError,
    ) as exc:
        if not is_permission_denied_error(exc):
            raise
        logger.info(
            "Tushare sge_daily permission denied; skipping SGE spot contract",
            event="sge_daily_permission_denied",
            ticker=sge_code,
        )
        return None
    except DataSourceError as exc:
        if is_permission_denied_error(exc):
            logger.info(
                "Tushare sge_daily permission denied; skipping SGE spot contract",
                event="sge_daily_permission_denied",
                ticker=sge_code,
            )
            return None
        logger.warning(
            "Tushare sge_daily fetch failed; continuing with remaining spot metals",
            event="sge_daily_fetch_failed",
            ticker=sge_code,
            error=failure_detail(exc),
        )
        return None
    if raw.is_empty() or "trade_date" not in raw.columns:
        return None
    close_expr = _opt_float(raw, "close")
    open_expr = pl.coalesce(_opt_float(raw, "open"), close_expr)
    high_expr = pl.max_horizontal(
        pl.coalesce(_opt_float(raw, "high"), close_expr), open_expr, close_expr
    )
    low_expr = pl.min_horizontal(
        pl.coalesce(_opt_float(raw, "low"), close_expr), open_expr, close_expr
    )
    df = raw.select(
        pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
        _date_expr("trade_date").alias("trade_date"),
        open_expr.alias("open"),
        high_expr.alias("high"),
        low_expr.alias("low"),
        close_expr.alias("close"),
        _opt_float(raw, "vol").alias("volume"),
        _opt_float(raw, "amount").alias("amount"),
    ).drop_nulls(subset=["instrument_id", "trade_date", "close"])
    return df if not df.is_empty() else None


def _finalize_cross_daily_frame(
    parts: list[pl.DataFrame],
    *,
    dataset_key: str,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None,
    include_volume_amount: bool,
) -> pl.DataFrame:
    if not parts:
        return empty_lake_frame(dataset_key)
    cleaned = clean_fx_commodity_weekend_noise(
        pl.concat(parts, how="diagonal_relaxed")
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )
    if cleaned.is_empty():
        return empty_lake_frame(dataset_key)
    prev_close = pl.col("close").shift(1).over("instrument_id")
    with_pct = cleaned.with_columns(
        prev_close.alias("pre_close"),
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
    if with_pct.is_empty():
        return empty_lake_frame(dataset_key)
    with_avail = _attach_available_date_next_open(
        with_pct, date_col="trade_date", reference_store=reference_store
    )
    cols = [
        "instrument_id",
        "trade_date",
        "available_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
    ]
    if include_volume_amount:
        cols.extend(["volume", "amount"])
    cols.append("change_rate")
    return with_avail.select(cols)


def _fx_specs_from_codes(fx_codes: Sequence[str] | None) -> list[FXBenchmarkSpec]:
    if fx_codes is None:
        return list(FX_BENCHMARK_SPECS)
    specs: list[FXBenchmarkSpec] = []
    seen: set[str] = set()
    for raw in fx_codes:
        full_norm = raw.strip().upper()
        if not full_norm:
            continue
        known = _FX_SPEC_BY_ALIAS.get(full_norm)
        if known is None:
            clean = full_norm.split(".", maxsplit=1)[0]
            known = _FX_SPEC_BY_ALIAS.get(clean)
        if known is not None:
            if known.vendor_code not in seen:
                specs.append(known)
                seen.add(known.vendor_code)
            continue
        clean = full_norm.split(".", maxsplit=1)[0]
        if clean and clean not in seen:
            seen.add(clean)
            specs.append(
                FXBenchmarkSpec(
                    vendor_code=clean,
                    tushare_fxcm_code=full_norm,
                )
            )
    return specs


def _fetch_one_fx_spec(
    spec: FXBenchmarkSpec,
    *,
    iid: int,
    client: TushareClient | None,
    opts: CrossMarketFetchOptions,
    date_range: tuple[date, date],
    td_exhausted: list[bool],
    sources_used: set[str],
) -> pl.DataFrame | None:
    fetch_start, end_date = date_range
    if (
        opts.twelvedata_client is not None
        and spec.twelvedata_symbol is not None
        and not td_exhausted[0]
    ):
        series_df, degraded = _fetch_single_twelvedata_series(
            opts.twelvedata_client,
            td_symbol=spec.twelvedata_symbol,
            iid=iid,
            fetch_start=fetch_start,
            end_date=end_date,
            include_volume_amount=False,
        )
        if degraded == "twelvedata_daily_quota_exhausted":
            td_exhausted[0] = True
        if series_df is not None:
            sources_used.add("twelvedata")
            return series_df

    if client is not None and spec.tushare_fxcm_code is not None:
        series_df = _fetch_single_fxcm_series(
            client,
            raw_code=spec.tushare_fxcm_code,
            iid=iid,
            fetch_start=fetch_start,
            end_date=end_date,
            include_volume_amount=False,
        )
        if series_df is not None:
            sources_used.add("tushare_fxcm")
            return series_df

    if opts.yahoo_client is not None and spec.yahoo_symbol is not None:
        series_df = _fetch_single_yahoo_series(
            opts.yahoo_client,
            yahoo_symbol=spec.yahoo_symbol,
            iid=iid,
            fetch_start=fetch_start,
            end_date=end_date,
            include_volume_amount=False,
        )
        if series_df is not None:
            sources_used.add("yahoo_chart")
            return series_df
    return None


def fetch_fx_bar_daily_range(
    *,
    client: TushareClient | None = None,
    reference_store: ReferenceReaderPort | None = None,
    start_date: date,
    end_date: date,
    fx_codes: Sequence[str] | None = None,
    options: CrossMarketFetchOptions | None = None,
) -> pl.DataFrame:
    """
    Fetch DXY + G10/CNH/CNY standard OHLC daily bars into ``fx_bar_daily``.

    Source hierarchy (per ``local-224`` §1 & §3.2):
    - ``DXY``: Yahoo Finance v8 (``DX-Y.NYB``) when ``yahoo_client`` is supplied.
    - FX pairs: Twelve Data Free REST (primary when configured & within 700/day
      quota) -> automatic fallback to Tushare ``fx_daily`` midpoint OHLC
      (``0.5 * (bid + ask)``) -> Yahoo v8 (``CNY=X`` / G10; ``CNH=X`` forbidden).
    """
    if end_date < start_date:
        return empty_lake_frame("fx_bar_daily")

    opts = options or CrossMarketFetchOptions()
    has_external = opts.twelvedata_client is not None or opts.yahoo_client is not None
    effective_specs = (
        list(FX_BENCHMARK_SPECS)
        if fx_codes is None and has_external
        else _fx_specs_from_codes(fx_codes if fx_codes is not None else CORE_FX_CODES)
    )
    if not effective_specs:
        return empty_lake_frame("fx_bar_daily")

    id_map = _resolve_cross_ids(
        reference_store,
        codes=[s.vendor_code for s in effective_specs],
        asset_class="fx",
        alias_sources=("twelvedata", "tushare", "yahoo"),
        exchange_default="OTC",
    )
    if not id_map:
        return empty_lake_frame("fx_bar_daily")

    fetch_start = start_date - timedelta(days=_FX_PCT_CHANGE_WARMUP_DAYS)
    parts: list[pl.DataFrame] = []
    sources_used: set[str] = set()
    td_exhausted = [False]

    for spec in effective_specs:
        iid = id_map.get(spec.vendor_code)
        if iid is None:
            continue
        series_df = _fetch_one_fx_spec(
            spec,
            iid=iid,
            client=client,
            opts=opts,
            date_range=(fetch_start, end_date),
            td_exhausted=td_exhausted,
            sources_used=sources_used,
        )
        if series_df is not None:
            parts.append(series_df)

    if opts.provenance_out is not None and sources_used:
        opts.provenance_out.extend(sorted(sources_used))

    return _finalize_cross_daily_frame(
        parts,
        dataset_key="fx_bar_daily",
        start_date=start_date,
        end_date=end_date,
        reference_store=reference_store,
        include_volume_amount=False,
    )


def _fetch_one_spot_spec(
    spec: SpotMetalSpec,
    *,
    iid: int,
    client: TushareClient | None,
    opts: CrossMarketFetchOptions,
    date_range: tuple[date, date],
    td_exhausted: list[bool],
    sources_used: set[str],
) -> pl.DataFrame | None:
    fetch_start, end_date = date_range
    if spec.sge_ts_code is not None:
        if client is None:
            return None
        series_df = _fetch_sge_spot_series(
            client,
            sge_code=spec.sge_ts_code,
            iid=iid,
            fetch_start=fetch_start,
            end_date=end_date,
        )
        if series_df is not None:
            sources_used.add("tushare_sge")
        return series_df

    if (
        opts.twelvedata_client is not None
        and spec.twelvedata_symbol is not None
        and not td_exhausted[0]
    ):
        series_df, degraded = _fetch_single_twelvedata_series(
            opts.twelvedata_client,
            td_symbol=spec.twelvedata_symbol,
            iid=iid,
            fetch_start=fetch_start,
            end_date=end_date,
            include_volume_amount=True,
        )
        if degraded == "twelvedata_daily_quota_exhausted":
            td_exhausted[0] = True
        if series_df is not None:
            sources_used.add("twelvedata")
            return series_df

    if client is not None and spec.tushare_fxcm_code is not None:
        series_df = _fetch_single_fxcm_series(
            client,
            raw_code=spec.tushare_fxcm_code,
            iid=iid,
            fetch_start=fetch_start,
            end_date=end_date,
            include_volume_amount=True,
        )
        if series_df is not None:
            sources_used.add("tushare_fxcm")
            return series_df
    return None


def _resolve_spot_spec(raw: str) -> SpotMetalSpec | None:
    full_norm = raw.strip().upper()
    if not full_norm:
        return None
    known = _SPOT_SPEC_BY_ALIAS.get(full_norm)
    if known is not None:
        return known
    clean = full_norm.split(".", maxsplit=1)[0]
    if not clean:
        return None
    return _SPOT_SPEC_BY_ALIAS.get(clean) or SpotMetalSpec(
        vendor_code=clean,
        tushare_fxcm_code=full_norm,
    )


def _spot_specs_from_codes(
    commodity_codes: Sequence[str] | None, *, include_sge: bool
) -> list[SpotMetalSpec]:
    if commodity_codes is None:
        return [s for s in SPOT_METAL_SPECS if include_sge or s.sge_ts_code is None]
    specs: list[SpotMetalSpec] = []
    seen: set[str] = set()
    for raw in commodity_codes:
        resolved = _resolve_spot_spec(raw)
        if resolved is not None and resolved.vendor_code not in seen:
            specs.append(resolved)
            seen.add(resolved.vendor_code)
    if include_sge:
        for s in SPOT_METAL_SPECS:
            if s.sge_ts_code is not None and s.vendor_code not in seen:
                specs.append(s)
                seen.add(s.vendor_code)
    return specs


def fetch_commodity_spot_bar_daily_range(
    *,
    client: TushareClient | None = None,
    reference_store: ReferenceReaderPort | None = None,
    start_date: date,
    end_date: date,
    commodity_codes: Sequence[str] | None = None,
    options: CrossMarketFetchOptions | None = None,
) -> pl.DataFrame:
    """
    Fetch spot precious metals (``XAUUSD/XAGUSD`` + SGE ``Au99.99/Au(T+D)/Ag(T+D)``).

    - London spot metals: Twelve Data Free REST primary -> Tushare ``fx_daily``
      midpoint OHLC automatic fallback.
    - SGE domestic spot metals (when ``options.include_sge=True``): ``sge_daily``.
    - All rows carry ``available_date = first_trading_day_strictly_after(trade_date)``.
    """
    if end_date < start_date:
        return empty_lake_frame("commodity_spot_bar_daily")

    opts = options or CrossMarketFetchOptions()
    effective_specs = _spot_specs_from_codes(
        commodity_codes if commodity_codes is not None else CORE_COMMODITY_CODES,
        include_sge=opts.include_sge,
    )
    if not effective_specs:
        return empty_lake_frame("commodity_spot_bar_daily")

    id_map = _resolve_cross_ids(
        reference_store,
        codes=[s.vendor_code for s in effective_specs],
        asset_class="commodity",
        alias_sources=("twelvedata", "tushare"),
        exchange_default="OTC",
    )
    if not id_map:
        return empty_lake_frame("commodity_spot_bar_daily")

    fetch_start = start_date - timedelta(days=_FX_PCT_CHANGE_WARMUP_DAYS)
    parts: list[pl.DataFrame] = []
    sources_used: set[str] = set()
    td_exhausted = [False]

    for spec in effective_specs:
        iid = id_map.get(spec.vendor_code)
        if iid is None:
            continue
        series_df = _fetch_one_spot_spec(
            spec,
            iid=iid,
            client=client,
            opts=opts,
            date_range=(fetch_start, end_date),
            td_exhausted=td_exhausted,
            sources_used=sources_used,
        )
        if series_df is not None:
            parts.append(series_df)

    if opts.provenance_out is not None and sources_used:
        opts.provenance_out.extend(sorted(sources_used))

    return _finalize_cross_daily_frame(
        parts,
        dataset_key="commodity_spot_bar_daily",
        start_date=start_date,
        end_date=end_date,
        reference_store=reference_store,
        include_volume_amount=True,
    )
