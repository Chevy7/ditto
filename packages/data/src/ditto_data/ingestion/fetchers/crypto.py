"""Cryptocurrency daily bar fetcher (BTCUSDT/ETHUSDT/SOLUSDT -> crypto_bar_daily)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Final

import polars as pl
from ditto_kernel.reference import ReferenceReaderPort
from ditto_platform.foundation import failure_detail, logger

from ditto_data.errors.network import DataSourceError
from ditto_data.ingestion.fetchers._common import (
    _attach_available_date_next_open,
    _resolve_or_register_instruments,
)
from ditto_data.lake.schemas import empty_lake_frame
from ditto_data.reference.cross_market_seed import seed_cross_market_instruments
from ditto_data.reference.store import InstrumentRegistrationSpec, ReferenceStore
from ditto_data.sources.binance import (
    DEFAULT_CRYPTO_SYMBOLS,
    BinanceVisionClient,
)

__all__ = [
    "CORE_CRYPTO_SYMBOLS",
    "fetch_crypto_bar_daily_range",
]

CORE_CRYPTO_SYMBOLS: Final[tuple[str, ...]] = DEFAULT_CRYPTO_SYMBOLS
_CRYPTO_WARMUP_DAYS: Final[int] = 5


def _resolve_crypto_instrument_ids(
    reference_store: ReferenceReaderPort | None,
    symbols: Sequence[str],
) -> dict[str, int]:
    if reference_store is None:
        return {}
    if isinstance(reference_store, ReferenceStore):
        seed_cross_market_instruments(reference_store)
    resolved: dict[str, int] = {}
    missing_specs: list[InstrumentRegistrationSpec] = []
    for raw in symbols:
        sym = raw.strip().upper()
        if not sym:
            continue
        iid = reference_store.resolve_instrument_id(sym, source="binance")
        if iid is None:
            iid = reference_store.resolve_instrument_id(sym)
        if iid is not None:
            resolved[sym] = iid
        else:
            missing_specs.append(
                InstrumentRegistrationSpec(
                    asset_class="crypto",
                    vendor_code=sym,
                    exchange="BINANCE",
                    ticker=sym,
                    name=sym,
                    market_region="GLOBAL",
                    currency="USDT",
                )
            )
    if missing_specs:
        resolved.update(
            _resolve_or_register_instruments(reference_store, missing_specs)
        )
    return resolved


def _normalize_crypto_ohlc(frame: pl.DataFrame) -> pl.DataFrame:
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


def _fetch_crypto_symbol_frames(
    active_client: BinanceVisionClient,
    *,
    symbols: Sequence[str],
    id_map: dict[str, int],
    fetch_start: date,
    end_date: date,
) -> tuple[list[pl.DataFrame], list[tuple[str, BaseException]]]:
    parts: list[pl.DataFrame] = []
    errors: list[tuple[str, BaseException]] = []
    for raw_sym in symbols:
        sym = raw_sym.strip().upper()
        iid = id_map.get(sym)
        if iid is None:
            continue
        try:
            raw = active_client.fetch_daily_klines(
                sym, start_date=fetch_start, end_date=end_date
            )
        except DataSourceError as exc:
            if exc.__class__.__name__ == "SourceConfigurationError":
                raise
            errors.append((sym, exc))
            logger.warning(
                "Binance Vision daily klines fetch failed for symbol",
                event="crypto_bar_fetch_symbol_failed",
                symbol=sym,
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
                pl.col("quote_amount").cast(pl.Float64),
                pl.col("trade_count").cast(pl.Int64),
            )
        )
    return parts, errors


def fetch_crypto_bar_daily_range(
    *,
    start_date: date,
    end_date: date,
    reference_store: ReferenceReaderPort | None = None,
    client: BinanceVisionClient | None = None,
    symbols: Sequence[str] = CORE_CRYPTO_SYMBOLS,
) -> pl.DataFrame:
    """
    Fetch UTC 1d bars for whitelisted crypto symbols into ``crypto_bar_daily``.

    Binance UTC 1d candle ``trade_date = t`` closes at ``t + 1 08:00 CST``
    (strictly after A-share ``POST_CLOSE(t)`` and 1h before ``PRE_OPEN(t + 1)``),
    so ``available_date`` is anchored to ``first_trading_day_strictly_after(t)``.
    """
    if end_date < start_date or not symbols:
        return empty_lake_frame("crypto_bar_daily")

    id_map = _resolve_crypto_instrument_ids(reference_store, symbols)
    if not id_map:
        return empty_lake_frame("crypto_bar_daily")

    fetch_start = start_date - timedelta(days=_CRYPTO_WARMUP_DAYS)
    owns_client = client is None
    active_client = client if client is not None else BinanceVisionClient()
    try:
        parts, errors = _fetch_crypto_symbol_frames(
            active_client,
            symbols=symbols,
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
        return empty_lake_frame("crypto_bar_daily")

    merged = (
        _normalize_crypto_ohlc(pl.concat(parts, how="vertical"))
        .unique(subset=["instrument_id", "trade_date"], keep="last")
        .sort(["instrument_id", "trade_date"])
    )
    if merged.is_empty():
        return empty_lake_frame("crypto_bar_daily")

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
        return empty_lake_frame("crypto_bar_daily")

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
        "quote_amount",
        "trade_count",
        "change_rate",
    )
