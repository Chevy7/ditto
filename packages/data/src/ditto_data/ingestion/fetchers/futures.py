"""Global (fut_global_bar_daily) and CN (fut_cn_bar_daily) futures fetchers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.errors.network import DataSourceError
from ditto_data.ingestion.fetchers._common import (
    _attach_available_date_next_open,
    _date_expr,
    _opt_float,
    _query_range_with_bisection,
    _resolve_or_register_instruments,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import InstrumentRegistrationSpec, ReferenceStore
from ditto_data.sources.tushare.client import TushareClient
from ditto_data.sources.yahoo import YahooChartClient

__all__ = [
    "CORE_CN_FUTURES",
    "CORE_GLOBAL_FUTURES",
    "CnFuturesSpec",
    "GlobalFuturesSpec",
    "fetch_fut_cn_bar_daily_range",
    "fetch_fut_global_bar_daily_range",
]


@dataclass(frozen=True, slots=True)
class GlobalFuturesSpec:
    """Canonical global continuous futures product and its Yahoo v8 symbol."""

    vendor_code: str
    yahoo_symbol: str
    exchange: str
    currency: str = "USD"


@dataclass(frozen=True, slots=True)
class CnFuturesSpec:
    """Canonical domestic CN continuous futures product and Tushare ``ts_code``."""

    vendor_code: str
    tushare_ts_code: str
    exchange: str


CORE_GLOBAL_FUTURES: Final[tuple[GlobalFuturesSpec, ...]] = (
    GlobalFuturesSpec("ES", "ES=F", "CME"),
    GlobalFuturesSpec("NQ", "NQ=F", "CME"),
    GlobalFuturesSpec("YM", "YM=F", "CBOT"),
    GlobalFuturesSpec("GC", "GC=F", "COMEX"),
    GlobalFuturesSpec("SI", "SI=F", "COMEX"),
    GlobalFuturesSpec("HG", "HG=F", "COMEX"),
    GlobalFuturesSpec("CL", "CL=F", "NYMEX"),
    GlobalFuturesSpec("BZ", "BZ=F", "ICE"),
)

CORE_CN_FUTURES: Final[tuple[CnFuturesSpec, ...]] = (
    CnFuturesSpec("IF", "IF.CFX", "CFFEX"),
    CnFuturesSpec("IH", "IH.CFX", "CFFEX"),
    CnFuturesSpec("IC", "IC.CFX", "CFFEX"),
    CnFuturesSpec("IM", "IM.CFX", "CFFEX"),
    CnFuturesSpec("AU", "AU.SHF", "SHFE"),
    CnFuturesSpec("AG", "AG.SHF", "SHFE"),
    CnFuturesSpec("CU", "CU.SHF", "SHFE"),
    CnFuturesSpec("SC", "SC.INE", "INE"),
    CnFuturesSpec("RB", "RB.SHF", "SHFE"),
    CnFuturesSpec("I", "I.DCE", "DCE"),
)

_FUT_WARMUP_DAYS: Final[int] = 10
_FUT_DAILY_FIELDS: Final[str] = (
    "ts_code,trade_date,open,high,low,close,settle,pre_close,pre_settle,vol,amount,oi"
)
_FUT_AMOUNT_SCALE_YUAN: Final[float] = 10_000.0  # Tushare fut_daily.amount is in 万元


def _enforce_ohlc_envelope(frame: pl.DataFrame) -> pl.DataFrame:
    if frame.is_empty():
        return frame
    valid = frame.filter(
        pl.col("close").is_not_null()
        & pl.col("close").is_finite()
        & (pl.col("close") > 0.0)
    )
    if valid.is_empty():
        return valid
    open_c = (
        pl.when(pl.col("open").is_not_null() & (pl.col("open") > 0.0))
        .then(pl.col("open"))
        .otherwise(pl.col("close"))
    )
    high_c = (
        pl.when(pl.col("high").is_not_null() & (pl.col("high") > 0.0))
        .then(pl.col("high"))
        .otherwise(pl.col("close"))
    )
    low_c = (
        pl.when(pl.col("low").is_not_null() & (pl.col("low") > 0.0))
        .then(pl.col("low"))
        .otherwise(pl.col("close"))
    )
    return valid.with_columns(
        open_c.alias("open"),
        pl.max_horizontal(high_c, open_c, pl.col("close")).alias("high"),
        pl.min_horizontal(low_c, open_c, pl.col("close")).alias("low"),
    )


def _resolve_global_futures_ids(
    reference_store: ReferenceReaderPort | None,
    products: Sequence[GlobalFuturesSpec],
) -> dict[str, int]:
    if reference_store is None:
        return {}
    if isinstance(reference_store, ReferenceStore):
        seed_cross_market_instruments(reference_store)
    resolved: dict[str, int] = {}
    missing: list[InstrumentRegistrationSpec] = []
    for spec in products:
        iid = reference_store.resolve_instrument_id(spec.yahoo_symbol, source="yahoo")
        if iid is None:
            iid = reference_store.resolve_instrument_id(spec.vendor_code)
        if iid is not None:
            resolved[spec.vendor_code] = iid
        else:
            missing.append(
                InstrumentRegistrationSpec(
                    asset_class="futures",
                    vendor_code=spec.vendor_code,
                    exchange=spec.exchange,
                    ticker=spec.vendor_code,
                    name=spec.vendor_code,
                    market_region="US" if spec.exchange != "ICE" else "GLOBAL",
                    currency=spec.currency,
                )
            )
    if missing:
        resolved.update(_resolve_or_register_instruments(reference_store, missing))
    return resolved


def _fetch_global_futures_frames(
    active_client: YahooChartClient,
    *,
    products: Sequence[GlobalFuturesSpec],
    id_map: dict[str, int],
    fetch_start: date,
    end_date: date,
) -> tuple[list[pl.DataFrame], list[tuple[str, BaseException]]]:
    parts: list[pl.DataFrame] = []
    errors: list[tuple[str, BaseException]] = []
    for spec in products:
        iid = id_map.get(spec.vendor_code)
        if iid is None:
            continue
        try:
            raw = active_client.fetch_daily_bars(
                spec.yahoo_symbol,
                start_date=fetch_start,
                end_date=end_date,
            )
        except DataSourceError as exc:
            errors.append((spec.vendor_code, exc))
            logger.warning(
                "Yahoo Chart daily bars fetch failed for global futures product",
                event="fut_global_fetch_product_failed",
                product=spec.vendor_code,
                yahoo_symbol=spec.yahoo_symbol,
                error=failure_detail(exc),
            )
            continue
        if raw.is_empty():
            continue
        parts.append(
            raw.select(
                pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
                pl.col("trade_date").cast(pl.Date),
                pl.col("open").cast(pl.Float64),
                pl.col("high").cast(pl.Float64),
                pl.col("low").cast(pl.Float64),
                pl.col("close").cast(pl.Float64),
                pl.col("volume").cast(pl.Float64),
            )
        )
    return parts, errors


def fetch_fut_global_bar_daily_range(
    *,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None = None,
    yahoo_client: YahooChartClient | None = None,
    products: Sequence[GlobalFuturesSpec] = CORE_GLOBAL_FUTURES,
) -> pl.DataFrame:
    """Fetch global continuous futures (ES/NQ/YM/GC/SI/HG/CL/BZ) via Yahoo v8."""
    if end_date < start_date or not products:
        return empty_lake_frame("fut_global_bar_daily")

    id_map = _resolve_global_futures_ids(reference_store, products)
    if not id_map:
        return empty_lake_frame("fut_global_bar_daily")

    fetch_start = start_date - timedelta(days=_FUT_WARMUP_DAYS)
    owns_client = yahoo_client is None
    active_client = yahoo_client if yahoo_client is not None else YahooChartClient()
    try:
        parts, errors = _fetch_global_futures_frames(
            active_client,
            products=products,
            id_map=id_map,
            fetch_start=fetch_start,
            end_date=end_date,
        )
    finally:
        if owns_client:
            active_client.close()

    if not parts:
        if errors and len(errors) == len(id_map):
            raise errors[0][1]
        return empty_lake_frame("fut_global_bar_daily")

    merged = (
        _enforce_ohlc_envelope(pl.concat(parts, how="vertical"))
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )
    if merged.is_empty():
        return empty_lake_frame("fut_global_bar_daily")

    prev_close = pl.col("close").shift(1).over("instrument_id")
    enriched = merged.with_columns(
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
    if enriched.is_empty():
        return empty_lake_frame("fut_global_bar_daily")

    with_avail = _attach_available_date_next_open(
        enriched, date_col="trade_date", reference_store=reference_store
    )
    return with_avail.select(
        "instrument_id",
        "trade_date",
        "available_date",
        "open",
        "high",
        "low",
        "close",
        "pre_close",
        "volume",
        "change_rate",
    )


def _resolve_cn_futures_ids(
    reference_store: ReferenceReaderPort | None,
    products: Sequence[CnFuturesSpec],
) -> dict[str, int]:
    if reference_store is None:
        return {}
    if isinstance(reference_store, ReferenceStore):
        seed_cross_market_instruments(reference_store)
    resolved: dict[str, int] = {}
    missing: list[InstrumentRegistrationSpec] = []
    for spec in products:
        iid = reference_store.resolve_instrument_id(
            spec.tushare_ts_code, source="tushare"
        )
        if iid is None:
            iid = reference_store.resolve_instrument_id(spec.vendor_code)
        if iid is not None:
            resolved[spec.vendor_code] = iid
        else:
            missing.append(
                InstrumentRegistrationSpec(
                    asset_class="futures",
                    vendor_code=spec.vendor_code,
                    exchange=spec.exchange,
                    ticker=spec.vendor_code,
                    name=f"{spec.exchange} {spec.vendor_code} Futures",
                    market_region="CN",
                    currency="CNY",
                )
            )
    if missing:
        resolved.update(_resolve_or_register_instruments(reference_store, missing))
    return resolved


def _fetch_cn_dominant_mapping(
    client: TushareClient,
    *,
    continuous_ts_code: str,
    start_date: date,
    end_date: date,
) -> pl.DataFrame:
    raw = _query_range_with_bisection(
        client,
        "fut_mapping",
        "ts_code,trade_date,mapping_ts_code",
        start_date=start_date,
        end_date=end_date,
        extra_params={"ts_code": continuous_ts_code},
    )
    if raw.is_empty() or not {"trade_date", "mapping_ts_code"}.issubset(raw.columns):
        return pl.DataFrame(
            schema={"trade_date": pl.Date, "_mapping_contract": pl.String}
        )
    return (
        raw.select(
            _date_expr("trade_date").alias("trade_date"),
            pl.col("mapping_ts_code")
            .cast(pl.String)
            .str.strip_chars()
            .str.to_uppercase()
            .alias("_mapping_contract"),
        )
        .drop_nulls(subset=["trade_date", "_mapping_contract"])
        .unique(subset=["trade_date"], keep="last")
    )


def _attach_cn_roll_flags(
    frame: pl.DataFrame,
    prior_dominant_contracts: Mapping[int, str] | None,
) -> pl.DataFrame:
    if frame.is_empty():
        return frame.with_columns(pl.lit(False, dtype=pl.Boolean).alias("is_roll_day"))
    prior_map = {
        int(k): str(v).strip().upper()
        for k, v in (prior_dominant_contracts or {}).items()
        if v
    }
    prev_in_batch = pl.col("dominant_contract").shift(1).over("instrument_id")
    working = frame
    if prior_map:
        prior_series = pl.Series(
            "_prior_dom",
            [
                prior_map.get(int(iid))
                for iid in frame.get_column("instrument_id").to_list()
            ],
            dtype=pl.String,
        )
        working = working.with_columns(prior_series)
        prev_contract = pl.coalesce(prev_in_batch, pl.col("_prior_dom"))
    else:
        prev_contract = prev_in_batch
    is_roll = (
        prev_contract.is_not_null()
        & pl.col("dominant_contract").is_not_null()
        & (pl.col("dominant_contract") != prev_contract)
    ).fill_null(False)
    out = working.with_columns(is_roll.cast(pl.Boolean).alias("is_roll_day"))
    return out.drop("_prior_dom") if "_prior_dom" in out.columns else out


def _fetch_single_cn_futures_product(
    client: TushareClient,
    *,
    spec: CnFuturesSpec,
    iid: int,
    fetch_start: date,
    end_date: date,
) -> pl.DataFrame | None:
    raw = _query_range_with_bisection(
        client,
        "fut_daily",
        _FUT_DAILY_FIELDS,
        start_date=fetch_start,
        end_date=end_date,
        extra_params={"ts_code": spec.tushare_ts_code},
    )
    if raw.is_empty() or "trade_date" not in raw.columns:
        return None
    close_expr = _opt_float(raw, "close")
    settle_expr = pl.coalesce(_opt_float(raw, "settle"), close_expr)
    base = (
        raw.select(
            pl.lit(iid, dtype=pl.Int64).alias("instrument_id"),
            _date_expr("trade_date").alias("trade_date"),
            pl.lit(spec.tushare_ts_code, dtype=pl.String).alias("_fallback_ts"),
            _opt_float(raw, "open").alias("open"),
            _opt_float(raw, "high").alias("high"),
            _opt_float(raw, "low").alias("low"),
            close_expr.alias("close"),
            settle_expr.alias("settle"),
            _opt_float(raw, "pre_close").alias("pre_close"),
            _opt_float(raw, "pre_settle").alias("pre_settle"),
            _opt_float(raw, "vol").alias("volume"),
            _opt_float(raw, "amount", _FUT_AMOUNT_SCALE_YUAN).alias("amount"),
            _opt_float(raw, "oi").alias("open_interest"),
        )
        .drop_nulls(subset=["instrument_id", "trade_date", "close"])
        .unique(subset=["instrument_id", "trade_date"], keep="last")
    )
    if base.is_empty():
        return None
    mapping = _fetch_cn_dominant_mapping(
        client,
        continuous_ts_code=spec.tushare_ts_code,
        start_date=fetch_start,
        end_date=end_date,
    )
    if not mapping.is_empty():
        return (
            base.join(mapping, on="trade_date", how="left")
            .with_columns(
                pl.coalesce("_mapping_contract", "_fallback_ts").alias(
                    "dominant_contract"
                )
            )
            .drop("_mapping_contract", "_fallback_ts")
        )
    return base.with_columns(pl.col("_fallback_ts").alias("dominant_contract")).drop(
        "_fallback_ts"
    )


def fetch_fut_cn_bar_daily_range(
    *,
    client: TushareClient,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None = None,
    products: Sequence[CnFuturesSpec] = CORE_CN_FUTURES,
    prior_dominant_contracts: Mapping[int, str] | None = None,
) -> pl.DataFrame:
    """
    Fetch authentic unadjusted CN continuous dominant futures into ``fut_cn_bar_daily``.

    Preserves exact unadjusted daily contract prices (never back-adjusting
    history) and marks ``is_roll_day`` whenever ``fut_mapping.mapping_ts_code``
    switches dominant contract.
    """
    if end_date < start_date or not products:
        return empty_lake_frame("fut_cn_bar_daily")

    id_map = _resolve_cn_futures_ids(reference_store, products)
    if not id_map:
        return empty_lake_frame("fut_cn_bar_daily")

    fetch_start = start_date - timedelta(days=_FUT_WARMUP_DAYS)
    parts: list[pl.DataFrame] = []
    for spec in products:
        iid = id_map.get(spec.vendor_code)
        if iid is None:
            continue
        part = _fetch_single_cn_futures_product(
            client, spec=spec, iid=iid, fetch_start=fetch_start, end_date=end_date
        )
        if part is not None:
            parts.append(part)

    if not parts:
        return empty_lake_frame("fut_cn_bar_daily")

    merged = (
        _enforce_ohlc_envelope(pl.concat(parts, how="diagonal_relaxed"))
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )
    if merged.is_empty():
        return empty_lake_frame("fut_cn_bar_daily")

    prev_close_shift = pl.col("close").shift(1).over("instrument_id")
    eff_pre_close = pl.coalesce(pl.col("pre_close"), prev_close_shift)
    with_roll = _attach_cn_roll_flags(merged, prior_dominant_contracts)
    enriched = with_roll.with_columns(
        eff_pre_close.alias("pre_close"),
        pl.when(
            pl.col("close").is_not_null()
            & eff_pre_close.is_not_null()
            & (eff_pre_close > 0.0)
        )
        .then((pl.col("close") - eff_pre_close) / eff_pre_close)
        .otherwise(None)
        .cast(pl.Float64)
        .alias("change_rate"),
    ).filter((pl.col("trade_date") >= start_date) & (pl.col("trade_date") <= end_date))
    if enriched.is_empty():
        return empty_lake_frame("fut_cn_bar_daily")

    return enriched.select(
        "instrument_id",
        "trade_date",
        "dominant_contract",
        "open",
        "high",
        "low",
        "close",
        "settle",
        "pre_close",
        "pre_settle",
        "volume",
        "amount",
        "open_interest",
        "change_rate",
        "is_roll_day",
    )
